"""uninstall."""

import json

from . import azure, discovery, prompts
from .constants import (
    CONTAINER_NAME,
    DELETE_AFTER_SUBNET,
    DELETE_API_VERSIONS,
    DELETE_ORDER,
    DELETE_SKIP,
    TEMPLATE_SPEC_NAME,
    WORKLOAD_TAG,
)
from .errors import BridgectlError, fail

# tools/connect_targets.py's default subnet for the private endpoints it adds to the bridge's network.
ENDPOINT_SUBNET = "private-endpoints"
NOT_FOUND = "No Quovy Private Bridge installation was found"
MALFORMED = f" has no container named {CONTAINER_NAME} "


def deployed_subnet(subscription, resource_group):
    """The bridge subnet the newest bridge deployment put in a network of yours, or why it is unknown."""
    try:
        deployments = azure.az_json(
            "deployment",
            "group",
            "list",
            *azure.subscription_args(subscription),
            "--resource-group",
            resource_group,
            "--query",
            "[?properties.provisioningState=='Succeeded' && properties.outputs.containerAppName]"
            ".{name:name,timestamp:properties.timestamp,parameters:properties.parameters}",
        ) or []
    except BridgectlError as error:
        return None, f"its deployment history could not be read ({error})"
    if not deployments:
        return None, f"resource group {resource_group} has no deployment of the bridge template left"
    newest = max(deployments, key=lambda d: d.get("timestamp") or "")
    parameters = {k: (v or {}).get("value") for k, v in (newest.get("parameters") or {}).items()}
    if parameters.get("networkMode") == "new" or not parameters.get("virtualNetworkResourceId"):
        return None, None
    base = parameters.get("baseName") or "quovy-bridge"
    return f"{parameters['virtualNetworkResourceId']}/subnets/{base}-subnet", None


def bridge_subnet(subscription, resource_group, environment_id, vnet):
    """The bridge subnet's id, read from whatever a stopped uninstall left; else None and why."""
    if environment_id:
        return discovery.environment_subnet(environment_id), None
    if vnet:
        return None, None
    return deployed_subnet(subscription, resource_group)


def endpoints_in(subnet_id):
    return {e.lower() for e in azure.az_json("network", "vnet", "subnet", "show", "--ids", subnet_id,
                                             "--query", "privateEndpoints[].id") or []}


def network_subnets(subnet_id, vnet, endpoint_ids):
    """The installer's subnets in the bridge's network, the others it holds, and what is left for a person."""
    if subnet_id:
        vnet_id, base = subnet_id.rsplit("/subnets/", 1)
        base = base.removesuffix("-subnet")
    elif vnet:
        vnet_id, base = vnet["id"], vnet["name"].removesuffix("-vnet")
    else:
        return [], [], []
    names = azure.az_json("network", "vnet", "show", "--ids", vnet_id, "--query", "subnets[].name") or []
    ours = [f"{base}-vault-subnet", f"{base}-subnet"]
    by_hand = []
    if ENDPOINT_SUBNET in names:
        endpoint_subnet = f"{vnet_id}/subnets/{ENDPOINT_SUBNET}"
        held = endpoints_in(endpoint_subnet)
        if held <= endpoint_ids:
            if vnet:
                ours.insert(0, ENDPOINT_SUBNET)
            elif held:
                # connect_targets.py reuses a subnet of that name it did not create, so in
                # your network only you know whose it is.
                by_hand.append(
                    f"{endpoint_subnet}: empty once this bridge's endpoints are deleted. If "
                    f"tools/connect_targets.py created it: az network vnet subnet delete --ids {endpoint_subnet}"
                )
    owned = [f"{vnet_id}/subnets/{name}" for name in ours if name in names]
    # A listed network without the subnet means an earlier run already deleted it.
    already_deleted = names and subnet_id and subnet_id.rsplit("/", 1)[-1] not in names
    if subnet_id and subnet_id not in owned and not already_deleted:
        owned.append(subnet_id)
    return owned, [name for name in names if name not in ours], by_hand


def other_apps(subscription, environment_id, bridge_names):
    names = azure.az_json(
        "containerapp", "list", *azure.subscription_args(subscription), "--environment", environment_id,
        "--query", "[].name",
    ) or []
    return [name for name in names if name not in bridge_names]


def held_assignments(subscription, identities):
    """Every role assignment the identities hold, wherever its scope, and the identities it could not read."""
    assignments, unread = [], []
    for identity in identities:
        principal = azure.az_json("identity", "show", "--ids", identity["id"], "--query", "principalId")
        output, ok = azure.run_az(
            ["role", "assignment", "list", *azure.subscription_args(subscription), "--assignee-object-id", principal,
             "--all", "--query", "[].{id:id,role:roleDefinitionName,scope:scope}", "--only-show-errors", "--output", "json"],
            allow_failure=True,
        )
        if ok:
            assignments += json.loads(output) if output else []
        else:
            unread.append(f"{identity['name']}: {output}")
    return assignments, unread


ORPHANED_GRANTS = (
    "Once the identity is gone they show as \"Identity not found\" in the Access control (IAM) of their scope, "
    "such as your container registry, and only their id removes them"
)


def delete_assignments(subscription, assignments):
    left = []
    for assignment in assignments:
        output, ok = azure.run_az(
            ["role", "assignment", "delete", *azure.subscription_args(subscription), "--ids", assignment["id"],
             "--only-show-errors", "--output", "none"],
            allow_failure=True,
        )
        if ok:
            print(f"Deleted the role assignment {assignment['role']} on {assignment['scope']}")
            continue
        if "AuthorizationFailed" in output or "does not have authorization" in output:
            output = (
                "needs Microsoft.Authorization/roleAssignments/delete there (Owner, User Access Administrator "
                "or Role Based Access Control Administrator)"
            )
        print(f"Not deleted: the role assignment {assignment['role']} on {assignment['scope']}: {output}")
        left.append(assignment["id"])
    if left:
        print(f"{ORPHANED_GRANTS}:\n  az role assignment delete --ids {' '.join(left)}")


def purge_protected(subscription, vault):
    # 'az keyvault show' takes no --ids. 'az resource' takes its token from the default tenant
    # even with --ids, so a subscription in another tenant needs --subscription.
    return bool(
        azure.az_json(
            "resource", "show", *azure.subscription_args(subscription), "--ids", vault["id"],
            "--api-version", DELETE_API_VERSIONS["Microsoft.KeyVault/vaults"],
            "--query", "properties.enablePurgeProtection",
        )
    )


def purge_command(vault):
    return f"az keyvault purge --name {vault['name']} --location {vault['location']}"


def purge_vault(subscription, vault):
    output, ok = azure.run_az(
        ["keyvault", "purge", *azure.subscription_args(subscription), "--name", vault["name"],
         "--location", vault["location"], "--only-show-errors", "--output", "none"],
        allow_failure=True,
    )
    if ok:
        print(f"Purged the soft-deleted Key Vault {vault['name']}; a reinstall into this resource group can reuse its name")
        return
    if "AuthorizationFailed" in output or "does not have authorization" in output:
        reason = (
            "purging needs Microsoft.KeyVault/locations/deletedVaults/purge/action on the subscription "
            "(Contributor or Owner there, or a custom role with that action; a role on the resource group is not enough)"
        )
    else:
        reason = output
    print(
        f"\nThe Key Vault {vault['name']} is soft-deleted but was not purged: {reason}.\n"
        "Its name stays taken for 7 days, so a reinstall into this resource group fails until then. "
        f"Free it now with:\n  {purge_command(vault)}"
    )


def delete_resources(subscription, resources, deleted):
    for resource in resources:
        version = DELETE_API_VERSIONS.get(resource["type"])
        azure.run_az(
            ["resource", "delete", *azure.subscription_args(subscription), "--ids", resource["id"],
             *(["--api-version", version] if version else []), "--only-show-errors", "--output", "none"]
        )
        deleted.append(resource["id"])
        print(f"Deleted {resource['name']} ({resource['type']})")


def purge_deleted(subscription, vaults, protected, deleted):
    for vault in vaults:
        if vault not in protected and vault["id"] in deleted:
            purge_vault(subscription, vault)


def find_installation(args):
    try:
        return discovery.installation(args.subscription, args.resource_group)
    except BridgectlError as error:
        not_found = str(error).startswith(NOT_FOUND)
        # A tagged app a bad redeploy left without the bridge container can still be deleted.
        malformed = MALFORMED in str(error)
        if not (not_found or malformed):
            fail(f"{error}\n\nNothing was deleted.")
        if not args.resource_group:
            why = (
                "If an earlier uninstall stopped partway, its container app is already gone"
                if not_found else "To delete it anyway"
            )
            fail(f"{error}\n\n{why}: re-run with the resource group, `./bridgectl.py uninstall -g <resource group>`.")
        # With the resource group named, whatever is tagged there can still be cleaned up.
        return None


def is_external_workspace(resource, base_name):
    """True when a Log Analytics workspace is customer-owned rather than the template's <baseName>-logs."""
    if resource["type"] != "Microsoft.OperationalInsights/workspaces":
        return False
    if "tags" in resource and (resource["tags"] or {}).get("workload") != WORKLOAD_TAG:
        return True
    if base_name:
        return resource["name"].lower() != f"{base_name}-logs".lower()
    return not resource["name"].lower().endswith("-logs")


def plan_uninstall(args):
    """Everything uninstall would delete or leave, from reads only."""
    record = find_installation(args)
    resource_group = args.resource_group or record["resourceGroup"]
    resources = [r for r in discovery.tagged_resources(args.subscription, resource_group) if r["type"] not in DELETE_SKIP]
    environment = next((r for r in resources if r["type"] == "Microsoft.App/managedEnvironments"), None)
    app = next((r for r in resources if r["type"] == "Microsoft.App/containerApps"), None)
    base_name = (record or app or {}).get("name")
    if not base_name and environment and environment["name"].endswith("-environment"):
        base_name = environment["name"].removesuffix("-environment")
    resources = [r for r in resources if not is_external_workspace(r, base_name)]
    environment_id = record["environmentId"] if record else environment and environment["id"]
    if environment_id:
        bridge_apps = {r["name"] for r in resources if r["type"] == "Microsoft.App/containerApps"}
        hosted = other_apps(args.subscription, environment_id, bridge_apps | ({record["name"]} if record else set()))
        if hosted:
            fail(
                f"The bridge environment also runs {', '.join(hosted)}, which deleting it would take down. "
                "Move or delete those container apps first. Nothing was changed."
            )
    vnet = next((r for r in resources if r["type"] == "Microsoft.Network/virtualNetworks"), None)
    subnet_id, unknown = bridge_subnet(args.subscription, resource_group, environment_id, vnet)
    endpoint_ids = {r["id"].lower() for r in resources if r["type"] == "Microsoft.Network/privateEndpoints"}
    try:
        subnets, foreign, by_hand = network_subnets(subnet_id, vnet, endpoint_ids)
    except BridgectlError as error:
        if vnet or not subnet_id:
            raise
        # The rest of the group can still go when your network cannot be read.
        vault_subnet = discovery.vault_subnet_id(subnet_id)
        note = (
            f"The bridge subnets: their network could not be read ({error}). If they are still there: "
            f"az network vnet subnet delete --ids {subnet_id} (and {vault_subnet} if it exists)"
        )
        subnets, foreign, by_hand = [], [], [note]
    if unknown:
        by_hand.append(
            f"The bridge subnet: {unknown}, so which network of yours held it is unknown. If the bridge used "
            "one, delete its <baseName>-subnet and <baseName>-vault-subnet there: az network vnet subnet delete --ids <subnet id>"
        )
    if vnet and foreign:
        # The template created this network, but something else now lives in it.
        resources = [r for r in resources if r is not vnet]
    elif vnet:
        # Deleting the template's network deletes its subnets.
        subnets = []
    identities = [r for r in resources if r["type"] == "Microsoft.ManagedIdentity/userAssignedIdentities"]
    # Read while the identities exist: a grant outlives its identity, and its scope (the
    # customer's registry, a vault of theirs) is not deleted with this group.
    assignments, unread = held_assignments(args.subscription, identities)
    vaults = [r for r in resources if r["type"] == "Microsoft.KeyVault/vaults"]
    return {
        "resourceGroup": resource_group,
        "resources": resources,
        "vnet": vnet,
        "foreign": foreign,
        "subnets": subnets,
        "byHand": by_hand,
        "assignments": assignments,
        "unread": unread,
        "vaults": vaults,
        "protected": [v for v in vaults if purge_protected(args.subscription, v)],
    }


def print_plan(plan):
    print(f"This deletes from resource group {plan['resourceGroup']}:")
    for resource in plan["resources"]:
        print(f"  {resource['type']:<50} {resource['name']}")
    for subnet in plan["subnets"]:
        print(f"  {'subnet in your network':<50} {subnet}")
    for assignment in plan["assignments"]:
        print(f"  {'role assignment':<50} {assignment['role']} on {assignment['scope']}")
    if plan["vnet"] and plan["foreign"]:
        print(
            f"\nThe network {plan['vnet']['name']} is kept: it also holds subnet(s) {', '.join(plan['foreign'])}, "
            "which this installer did not create."
        )
    if plan["byHand"]:
        print("\nNot deleted, and left for you to check:\n  " + "\n  ".join(plan["byHand"]))
    if plan["unread"]:
        print("\nThese role assignments could not be listed, so they are not deleted:\n  " + "\n  ".join(plan["unread"]))
        print(f"{ORPHANED_GRANTS}: `az role assignment delete --ids <assignment id>`.")
    for vault in plan["vaults"]:
        if vault in plan["protected"]:
            print(
                f"\nThe Key Vault {vault['name']} has purge protection, so it stays soft-deleted for 7 days "
                "('az keyvault recover' brings it back) and nobody can purge it. Its name stays taken: "
                "a reinstall into this resource group with the same baseName fails until the 7 days end."
            )
        else:
            print(
                f"\nThe Key Vault {vault['name']} is purged after it is deleted, so it cannot be recovered. "
                "A soft-deleted vault keeps its name, which would block a reinstall into this resource group."
            )


def delete_subnets(subnets, deleted):
    for subnet in subnets:
        azure.run_az(["network", "vnet", "subnet", "delete", "--ids", subnet, "--only-show-errors", "--output", "none"])
        deleted.append(subnet)
        print(f"Deleted the subnet {subnet.rsplit('/', 1)[-1]} from your network")


def execute_plan(subscription, plan):
    resources = plan["resources"]
    by_type = {}
    for resource in resources:
        by_type.setdefault(resource["type"], []).append(resource)
    known = set(DELETE_ORDER) | set(DELETE_AFTER_SUBNET)
    delete_assignments(subscription, plan["assignments"])
    deleted = []
    try:
        delete_resources(subscription, [r for kind in DELETE_ORDER for r in by_type.get(kind, [])], deleted)
        delete_resources(subscription, [r for r in resources if r["type"] not in known], deleted)
        delete_subnets(plan["subnets"], deleted)
        delete_resources(subscription, [r for kind in DELETE_AFTER_SUBNET for r in by_type.get(kind, [])], deleted)
    except BridgectlError as error:
        # The vault goes early, so purge it even when a later delete fails.
        purge_deleted(subscription, plan["vaults"], plan["protected"], deleted)
        done = ", ".join(d.rsplit("/", 1)[-1] for d in deleted) or "nothing"
        fail(
            f"{error}\n\nThe uninstall stopped partway. Already deleted: {done}. Run "
            f"`./bridgectl.py uninstall -g {plan['resourceGroup']}` again to delete what is left."
        )
    purge_deleted(subscription, plan["vaults"], plan["protected"], deleted)


def cmd_uninstall(args):
    plan = plan_uninstall(args)
    resource_group = plan["resourceGroup"]
    if not plan["resources"] and not plan["subnets"]:
        left = "".join(f"\n  {item}" for item in plan["byHand"])
        fail(f"Nothing tagged workload={WORKLOAD_TAG} remains in resource group {resource_group}.{left}")
    print_plan(plan)
    prompts.confirm(resource_group, f"\nType the resource group name ({resource_group}) to delete everything above: ")
    execute_plan(args.subscription, plan)
    lead = "Finished, except what is listed above as not deleted." if plan["byHand"] else "Done."
    print(
        f"\n{lead} The install wizard (Template Spec {TEMPLATE_SPEC_NAME}, if 'bridgectl.py install' created one) "
        "stays for a reinstall into this group. For a full cleanup, delete it:\n"
        f"  az ts delete {' '.join(azure.subscription_args(args.subscription) + ('--resource-group', resource_group))} "
        f"--name {TEMPLATE_SPEC_NAME} --yes"
    )
    print("If you have not already, remove the bridge in Quovy (Settings → Private bridges) so it stops showing as offline.")
