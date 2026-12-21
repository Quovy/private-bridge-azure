#!/usr/bin/env python3
"""Reach private-link targets in another network from one bridge, with no peering.

For each target in a JSON file (a MySQL server, a storage account, a Container
Apps environment, ... anywhere in the tenant), this creates a private endpoint
in the bridge's own virtual network and a private DNS zone in the bridge's
resource group, linked only to that network. Every bridge gets its own
endpoints and zones, so any number of bridges can reach the same targets
without their DNS records overwriting each other, and networks stay unpeered.

    python3 tools/connect_targets.py -g <bridge resource group> \
        --targets targets.local.json --subnet-prefix 10.0.251.0/28
    python3 tools/connect_targets.py -g <bridge resource group> --targets targets.local.json --remove

targets.local.json (gitignored):

    [{"name": "files", "resourceId": "/subscriptions/.../storageAccounts/contosofiles",
      "groupId": "file", "dnsZone": "privatelink.file.core.windows.net"}]

Everything created is tagged, so --remove deletes exactly what this tool added
for that bridge, and 'bridgectl.py uninstall' removes it with the bridge. Subnets
take no tags: in a network the template created, uninstall also deletes the default
private-endpoints subnet after its endpoints, while it holds only this bridge's; in
a network of yours it names it for you to delete. --remove leaves it.
Standard library only.
"""

import argparse
import json
import os
import re
import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bridgectl
from bridgectl import (
    az_failure,
    az_json,
    fail,
    not_found,
    run,
    run_az,
    subscription_args,
)
from bridgectl_lib import placeholders

TARGET_TAG = "connectTarget"
# bridgectl_lib.uninstall.ENDPOINT_SUBNET: uninstall deletes this subnet with the bridge.
DEFAULT_SUBNET = "private-endpoints"
TARGET_KEYS = ("name", "resourceId", "groupId", "dnsZone")
NAME = re.compile(r"^[a-z][a-z0-9-]{0,30}[a-z0-9]$")


def load_targets(path):
    try:
        targets = json.loads(Path(path).read_text())
    except FileNotFoundError:
        fail(f"No targets file at {path}. Create it from the example in this script's header.")
    except json.JSONDecodeError as error:
        fail(f"{path} is not valid JSON: {error}")
    if not isinstance(targets, list) or not targets:
        fail(f"{path} must be a non-empty JSON list of targets.")
    seen = set()
    for target in targets:
        missing = [k for k in TARGET_KEYS if not target.get(k)]
        if missing:
            fail(f"Target {target.get('name', '?')} in {path} is missing {', '.join(missing)}.")
        placeholders.refuse((f"{path} {key}", target[key]) for key in TARGET_KEYS)
        if not NAME.match(target["name"]):
            fail(f"Target name '{target['name']}' must be 2-32 lowercase letters, digits or hyphens.")
        if target["name"] in seen:
            fail(f"Target name '{target['name']}' appears twice in {path}.")
        if not target["dnsZone"].startswith("privatelink."):
            fail(f"Target {target['name']}: dnsZone must be the service's privatelink.* zone.")
        seen.add(target["name"])
    return targets


def bridge_network(record):
    """The bridge's virtual network, from its Container Apps environment's subnet."""
    environment = az_json("containerapp", "env", "show", "--ids", record["environmentId"])
    subnet_id = (environment["properties"].get("vnetConfiguration") or {}).get("infrastructureSubnetId")
    if not subnet_id:
        fail("The bridge's environment has no virtual network, so there is nowhere to place endpoints.")
    vnet_id = subnet_id.split("/subnets/")[0]
    return {"id": vnet_id, "name": vnet_id.rsplit("/", 1)[1], "resourceGroup": vnet_id.split("/")[4]}


def ensure_subnet(subscription, vnet, name, prefix):
    subnet = lookup(["network", "vnet", "subnet", "show", *subscription_args(subscription), "-g", vnet["resourceGroup"],
                     "--vnet-name", vnet["name"], "-n", name, "--query", "id", "-o", "tsv", "--only-show-errors"])
    if subnet is not None:
        return subnet
    if not prefix:
        fail(f"{vnet['name']} has no subnet {name}. Pass --subnet-prefix with an unused /28 or larger.")
    print(f"Creating subnet {name} ({prefix}) in {vnet['name']}")
    return az_json("network", "vnet", "subnet", "create", *subscription_args(subscription), "-g", vnet["resourceGroup"],
                   "--vnet-name", vnet["name"], "-n", name, "--address-prefixes", prefix, "--query", "id")


def tags_for(bridge_name, target_name):
    return ["--tags", f"workload={bridgectl.WORKLOAD_TAG}", f"{TARGET_TAG}={target_name}", f"bridge={bridge_name}"]


def lookup(args):
    """stdout of a show command, or None when az says the resource does not exist; any other failure stops."""
    output, found = run_az(args, allow_failure=True)
    if found:
        return output
    if not_found(output):
        return None
    fail(az_failure(args, output))


def exists(args):
    return lookup([*args, "--only-show-errors", "-o", "none"]) is not None


def ensure_zone(subscription, record, vnet, target):
    group, bridge_name = record["resourceGroup"], record["name"]
    zone = target["dnsZone"]
    sub = subscription_args(subscription)
    if not exists(["network", "private-dns", "zone", "show", *sub, "-g", group, "-n", zone]):
        print(f"  creating zone {zone}")
        run_az(["network", "private-dns", "zone", "create", *sub, "-g", group, "-n", zone,
                *tags_for(bridge_name, target["name"]), "-o", "none", "--only-show-errors"])
    link = f"{vnet['name']}-link"
    if not exists(["network", "private-dns", "link", "vnet", "show", *sub, "-g", group, "-z", zone, "-n", link]):
        print(f"  linking {zone} to {vnet['name']}")
        run_az(["network", "private-dns", "link", "vnet", "create", *sub, "-g", group, "-z", zone, "-n", link,
                "-v", vnet["id"], "-e", "false", *tags_for(bridge_name, target["name"]), "-o", "none",
                "--only-show-errors"])
    return f"/subscriptions/{record['subscriptionId']}/resourceGroups/{group}/providers/Microsoft.Network/privateDnsZones/{zone}"


def endpoint_name(target):
    return f"pe-{target['name']}"


def ensure_endpoint(subscription, group, subnet_id, zone_id, bridge_name, target, location):
    sub = subscription_args(subscription)
    name = endpoint_name(target)
    if not exists(["network", "private-endpoint", "show", *sub, "-g", group, "-n", name]):
        print(f"  creating endpoint {name}")
        run_az(["network", "private-endpoint", "create", *sub, "-g", group, "-n", name, "-l", location,
                "--subnet", subnet_id, "--private-connection-resource-id", target["resourceId"],
                "--group-id", target["groupId"], "--connection-name", name, *tags_for(bridge_name, target["name"]),
                "-o", "none", "--only-show-errors"])
    # 'dns-zone-group show' exits 0 with {} for a group that does not exist, so list instead.
    zone_groups = az_json("network", "private-endpoint", "dns-zone-group", "list", *sub, "-g", group,
                          "--endpoint-name", name) or []
    if not any(g.get("name") == "default" for g in zone_groups):
        run_az(["network", "private-endpoint", "dns-zone-group", "create", *sub, "-g", group,
                "--endpoint-name", name, "-n", "default", "--zone-name", target["name"],
                "--private-dns-zone", zone_id, "-o", "none", "--only-show-errors"])
    endpoint = az_json("network", "private-endpoint", "show", *sub, "-g", group, "-n", name)
    state = endpoint["privateLinkServiceConnections"][0]["privateLinkServiceConnectionState"]["status"] \
        if endpoint.get("privateLinkServiceConnections") else "Pending"
    names = verify_records(sub, group, name, target["dnsZone"]) if state == "Approved" else []
    return state, names


def verify_records(sub, group, endpoint, zone):
    """The A records the zone group says it wrote, checked against the zone itself; without them
    the target's name never resolves inside the bridge's network."""
    zone_groups = az_json("network", "private-endpoint", "dns-zone-group", "list", *sub, "-g", group,
                          "--endpoint-name", endpoint) or []
    expected = {
        record_set["recordSetName"]: set(record_set.get("ipAddresses") or [])
        for zone_group in zone_groups
        for config in zone_group.get("privateDnsZoneConfigs") or []
        for record_set in config.get("recordSets") or []
        if record_set.get("recordType") == "A"
    }
    records = az_json("network", "private-dns", "record-set", "a", "list", *sub, "-g", group, "-z", zone) or []
    actual = {r["name"]: {a["ipv4Address"] for a in r.get("aRecords") or []} for r in records}
    missing = sorted(n for n, ips in expected.items() if not ips or not ips <= actual.get(n, set()))
    if not expected or missing:
        fail(f"Endpoint {endpoint} is connected but zone {zone} has no A record for "
             f"{', '.join(missing) or 'it'}, so its name will not resolve in the bridge's network. "
             "Run this again; if it repeats, check the endpoint's DNS configuration in the portal.")
    return [f"{n}.{zone} -> {', '.join(sorted(ips))}" for n, ips in sorted(expected.items())]


def cmd_connect(args):
    targets = load_targets(args.targets)
    record = bridgectl.installation(args.subscription, args.resource_group)
    group = record["resourceGroup"]
    vnet = bridge_network(record)
    location = az_json("network", "vnet", "show", "--ids", vnet["id"], "--query", "location")
    subnet_id = ensure_subnet(args.subscription, vnet, args.subnet_name, args.subnet_prefix)
    pending = []
    for target in targets:
        print(f"{target['name']}:")
        zone_id = ensure_zone(args.subscription, record, vnet, target)
        state, names = ensure_endpoint(args.subscription, group, subnet_id, zone_id, record["name"], target, location)
        print(f"  connection {state}")
        for line in names:
            print(f"  {line}")
        if state != "Approved":
            pending.append(target["name"])
    if pending:
        print(f"\nAwaiting approval on the target side: {', '.join(pending)}. The target's owner approves it "
              "under Networking → Private endpoint connections.")
    flags = shlex.join([*subscription_args(args.subscription), "-g", group])
    print(
        f"\nNext: connect each target to the bridge with 'bridgectl.py connect <type> {flags}' "
        "(grants target access such as storage roles or credentials and adds the address to the allowlist)."
    )


def zones_used_by(sub, group, endpoints):
    """Zone name (lowercase) -> names of the given endpoints whose DNS zone group points at it."""
    used = {}
    for endpoint in endpoints:
        zone_groups = az_json("network", "private-endpoint", "dns-zone-group", "list", *sub, "-g", group,
                              "--endpoint-name", endpoint["name"]) or []
        for zone_group in zone_groups:
            for config in zone_group.get("privateDnsZoneConfigs") or []:
                zone = config.get("privateDnsZoneId", "").rsplit("/", 1)[-1].lower()
                used.setdefault(zone, set()).add(endpoint["name"])
    return used


def cmd_remove(args):
    targets = load_targets(args.targets)
    record = bridgectl.installation(args.subscription, args.resource_group)
    group, sub = record["resourceGroup"], subscription_args(args.subscription)
    names = {t["name"] for t in targets}
    # az rejects --tag together with --resource-group, so the tag is filtered in the query; checking
    # both tags below as well keeps a bad filter from widening the delete.
    tagged = az_json("resource", "list", *sub, "-g", group, "--query", f"[?tags.bridge=='{record['name']}']") or []
    mine = [
        r for r in tagged
        if (r.get("tags") or {}).get(TARGET_TAG) in names and (r.get("tags") or {}).get("bridge") == record["name"]
    ]
    endpoints = [r for r in mine if r["type"] == "Microsoft.Network/privateEndpoints"]
    zones = [r for r in mine if r["type"] == "Microsoft.Network/privateDnsZones"]
    # A zone is tagged with the first target that created it; another target of the same
    # service (a second MySQL server) may still resolve through it.
    kept = [
        r for r in tagged
        if r["type"] == "Microsoft.Network/privateEndpoints" and (r.get("tags") or {}).get("bridge") == record["name"]
        and (r.get("tags") or {}).get(TARGET_TAG) not in names
    ]
    in_use = zones_used_by(sub, group, kept)
    for endpoint in endpoints:
        print(f"Deleting endpoint {endpoint['name']}")
        run_az(["network", "private-endpoint", "delete", *sub, "--ids", endpoint["id"], "--only-show-errors"])
    for zone in zones:
        if zone["name"].lower() in in_use:
            print(f"Keeping zone {zone['name']}: still used by {', '.join(sorted(in_use[zone['name'].lower()]))}")
            continue
        links = az_json("network", "private-dns", "link", "vnet", "list", *sub, "-g", group, "-z", zone["name"]) or []
        for link in links:
            if (link.get("tags") or {}).get("bridge") == record["name"]:
                run_az(["network", "private-dns", "link", "vnet", "delete", *sub, "--ids", link["id"], "--yes",
                        "--only-show-errors"])
        print(f"Deleting zone {zone['name']}")
        run_az(["network", "private-dns", "zone", "delete", *sub, "--ids", zone["id"], "--yes", "--only-show-errors"])
    if not endpoints and not zones:
        print("Nothing to remove: no endpoints or zones tagged for these targets on this bridge.")
    print(f"The {args.subnet_name} subnet is left in place.")


def build_parser():
    parser = argparse.ArgumentParser(prog="connect_targets.py", description=__doc__.split("\n\n")[0])
    parser.add_argument("--resource-group", "-g", help="Resource group holding the bridge.")
    parser.add_argument("--subscription", default=os.environ.get("AZURE_SUBSCRIPTION_ID"))
    parser.add_argument("--targets", default="targets.local.json", help="JSON list of targets (default %(default)s).")
    parser.add_argument("--subnet-name", default=DEFAULT_SUBNET, help="Subnet for the endpoints (default %(default)s).")
    parser.add_argument("--subnet-prefix", help="Address range for that subnet, used only when it does not exist yet.")
    parser.add_argument("--remove", action="store_true", help="Delete this bridge's endpoints and zones for the targets.")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    placeholders.refuse_in_args(parser, args)
    (cmd_remove if args.remove else cmd_connect)(args)


if __name__ == "__main__":
    sys.exit(run(main))
