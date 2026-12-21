"""Unit tests for tools/connect_targets.py with every Azure call stubbed."""

import contextlib
import io
import json
import shlex
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import connect_targets
from bridgectl_fakes import assert_az_accepts

import bridgectl
from bridgectl_lib import cli

SUBSCRIPTION = "00000000-0000-0000-0000-000000000000"
VNET_ID = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-network/providers/Microsoft.Network/virtualNetworks/hub-vnet"
RECORD = {
    "name": "quovy-bridge",
    "resourceGroup": "rg-bridge",
    "subscriptionId": SUBSCRIPTION,
    "environmentId": f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-bridge/providers/Microsoft.App/managedEnvironments/env",
}
FILES = {
    "name": "files",
    "resourceId": f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-data/providers/Microsoft.Storage/storageAccounts/contosofiles",
    "groupId": "file",
    "dnsZone": "privatelink.file.core.windows.net",
}


def targets_file(targets):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
        json.dump(targets, handle)
    return handle.name


class FakeAzure:
    """Records az calls; `show` succeeds only for names listed in `existing`."""

    def __init__(self, existing=(), connection="Approved", records=True):
        self.existing = set(existing)
        self.connection = connection
        self.records = records
        self.calls = []
        # az's message for every show call when it fails for a reason other than absence.
        self.show_failure = None

    def run_az(self, args, allow_failure=False):
        self.calls.append(args)
        if "show" in args:
            if self.show_failure:
                return self.show_failure, False
            found = any(name in args for name in self.existing)
            return ("/subnet-id" if found else "ERROR: (ResourceNotFound) not found"), found
        return ""

    def az_json(self, *args):
        self.calls.append(list(args))
        if args[:3] == ("containerapp", "env", "show"):
            return {"properties": {"vnetConfiguration": {"infrastructureSubnetId": f"{VNET_ID}/subnets/quovy-bridge-subnet"}}}
        if args[:3] == ("network", "vnet", "show"):
            return "eastus"
        if args[:4] == ("network", "vnet", "subnet", "create"):
            return f"{VNET_ID}/subnets/private-endpoints"
        if args[:4] == ("network", "private-endpoint", "dns-zone-group", "list"):
            if "default" not in self.existing and not any(c[:4] == ["network", "private-endpoint", "dns-zone-group", "create"] for c in self.calls):
                return []
            record_set = {"recordSetName": "contosofiles", "recordType": "A", "ipAddresses": ["10.0.251.4"]}
            return [{"name": "default", "privateDnsZoneConfigs": [{"recordSets": [record_set]}]}]
        if args[:5] == ("network", "private-dns", "record-set", "a", "list"):
            return [{"name": "contosofiles", "aRecords": [{"ipv4Address": "10.0.251.4"}]}] if self.records else []
        if args[:3] == ("network", "private-endpoint", "show"):
            return {"privateLinkServiceConnections": [{"privateLinkServiceConnectionState": {"status": self.connection}}]}
        return None

    def creates(self):
        return [" ".join(c[: c.index("create") + 1]) for c in self.calls if "create" in c]


def run(fake, argv):
    out = io.StringIO()
    # Checked here, not in FakeAzure, so a test that swaps fake.az_json is still checked.
    def run_az(args, allow_failure=False):
        assert_az_accepts(args)
        return fake.run_az(args, allow_failure)

    def az_json(*args):
        assert_az_accepts(args)
        return fake.az_json(*args)

    with mock.patch.object(connect_targets, "run_az", run_az), \
            mock.patch.object(connect_targets, "az_json", az_json), \
            mock.patch.object(bridgectl, "installation", return_value=RECORD), \
            contextlib.redirect_stdout(out):
        connect_targets.main(argv)
    return out.getvalue()


class LoadTargetsTest(unittest.TestCase):
    def test_rejects_targets_that_would_create_the_wrong_thing(self):
        for targets, message in [
            ([], "non-empty"),
            ([{**FILES, "groupId": ""}], "missing groupId"),
            ([{**FILES, "name": "Files_1"}], "lowercase"),
            ([FILES, FILES], "appears twice"),
            ([{**FILES, "dnsZone": "file.core.windows.net"}], "privatelink"),
        ]:
            with self.subTest(message=message), self.assertRaisesRegex(bridgectl.BridgectlError, message):
                connect_targets.load_targets(targets_file(targets))


VALUES = ("<VNET_RESOURCE_ID>", "VNET_RESOURCE_ID")


class PlaceholderTest(unittest.TestCase):
    """A placeholder left in an option or the targets file stops before the first az call, as in bridgectl."""

    def refused(self, argv):
        fake = FakeAzure()
        installation = mock.Mock(side_effect=AssertionError("looked up the bridge"))
        stderr = io.StringIO()
        with mock.patch.object(connect_targets, "run_az", fake.run_az), \
                mock.patch.object(connect_targets, "az_json", fake.az_json), \
                mock.patch.object(bridgectl, "installation", installation), contextlib.redirect_stderr(stderr):
            code = bridgectl.run(connect_targets.main, argv)
        self.assertEqual(fake.calls, [])
        installation.assert_not_called()
        self.assertEqual(code, 2)
        return stderr.getvalue()

    def test_every_option_refuses_a_placeholder_and_a_legacy_name(self):
        # Walks the parser, so an option added later is checked too.
        good = targets_file([FILES])
        for action in connect_targets.build_parser()._actions:
            if not action.option_strings or action.nargs == 0:
                continue
            name = action.option_strings[0]
            for value in VALUES:
                argv = ["-g", "rg-bridge", "--targets", good, name, value]
                with self.subTest(option=name, value=value):
                    self.assertEqual(
                        self.refused(argv),
                        f"\nStopped: {name}: '{value}' is a placeholder from the instructions; replace it with "
                        "your value.\n",
                    )

    def test_the_subscription_from_the_environment_is_checked_too(self):
        with mock.patch.dict("os.environ", {"AZURE_SUBSCRIPTION_ID": "<subscription id>"}):
            stderr = self.refused(["-g", "rg-bridge", "--targets", targets_file([FILES])])
        self.assertIn("--subscription: '<subscription id>' is a placeholder", stderr)

    def test_every_target_field_refuses_a_placeholder(self):
        for key in connect_targets.TARGET_KEYS:
            for value in VALUES:
                path = targets_file([{**FILES, key: value}])
                with self.subTest(key=key, value=value):
                    stderr = self.refused(["-g", "rg-bridge", "--targets", path])
                    self.assertIn(f"{path} {key}: '{value}' is a placeholder from the instructions", stderr)


class ConnectTest(unittest.TestCase):
    def test_first_run_creates_the_subnet_zone_link_endpoint_and_zone_group_in_the_bridge_group(self):
        fake = FakeAzure()
        output = run(fake, ["-g", "rg-bridge", "--targets", targets_file([FILES]), "--subnet-prefix", "10.0.251.0/28"])

        self.assertEqual(fake.creates(), [
            "network vnet subnet create",
            "network private-dns zone create",
            "network private-dns link vnet create",
            "network private-endpoint create",
            "network private-endpoint dns-zone-group create",
        ])
        endpoint = next(c for c in fake.calls if c[:3] == ["network", "private-endpoint", "create"])
        self.assertIn("rg-bridge", endpoint)
        self.assertIn(f"{VNET_ID}/subnets/private-endpoints", endpoint)
        self.assertIn("connectTarget=files", endpoint)
        self.assertIn("workload=quovy-private-bridge", endpoint)
        link = next(c for c in fake.calls if c[:4] == ["network", "private-dns", "link", "vnet"] and "create" in c)
        self.assertIn(VNET_ID, link)
        self.assertIn("contosofiles.privatelink.file.core.windows.net -> 10.0.251.4", output)

    def test_a_show_az_cannot_run_stops_instead_of_creating(self):
        # Read as "absent", a signed-out az went on to create a subnet that already existed.
        fake = FakeAzure()
        fake.show_failure = "ERROR: Please run 'az login' to setup account."
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            run(fake, ["-g", "rg-bridge", "--targets", targets_file([FILES]), "--subnet-prefix", "10.0.251.0/28"])
        self.assertIn("az login", str(caught.exception))
        self.assertEqual(fake.creates(), [])

    def test_a_second_run_creates_nothing(self):
        fake = FakeAzure(existing={"private-endpoints", "privatelink.file.core.windows.net", "hub-vnet-link", "pe-files", "default"})
        run(fake, ["-g", "rg-bridge", "--targets", targets_file([FILES])])
        self.assertEqual(fake.creates(), [])

    def test_an_existing_endpoint_without_a_zone_group_gets_one(self):
        # The az CLI's 'dns-zone-group show' succeeds for a missing group, so a check built on
        # it skipped every zone group and left the zone with no A records.
        fake = FakeAzure(existing={"private-endpoints", "privatelink.file.core.windows.net", "hub-vnet-link", "pe-files"})
        run(fake, ["-g", "rg-bridge", "--targets", targets_file([FILES])])
        self.assertEqual(fake.creates(), ["network private-endpoint dns-zone-group create"])

    def test_a_connected_endpoint_whose_zone_lacks_its_record_fails(self):
        fake = FakeAzure(existing={"private-endpoints"}, records=False)
        with self.assertRaisesRegex(bridgectl.BridgectlError, "no A record for contosofiles"):
            run(fake, ["-g", "rg-bridge", "--targets", targets_file([FILES])])

    def test_a_missing_subnet_without_a_prefix_stops_before_creating_anything(self):
        fake = FakeAzure()
        with self.assertRaisesRegex(bridgectl.BridgectlError, "--subnet-prefix"):
            run(fake, ["-g", "rg-bridge", "--targets", targets_file([FILES])])
        self.assertEqual(fake.creates(), [])

    def test_an_unapproved_connection_is_called_out(self):
        fake = FakeAzure(existing={"private-endpoints"}, connection="Pending")
        output = run(fake, ["-g", "rg-bridge", "--targets", targets_file([FILES])])
        self.assertIn("Awaiting approval on the target side: files", output)

    def test_next_hint_points_at_bridgectl_connect_with_bridge_flags(self):
        cases = [
            ("default discovery", [], "-g rg-bridge", None),
            ("explicit -g", ["-g", "rg-bridge"], "-g rg-bridge", None),
            (
                "explicit --subscription and -g",
                ["--subscription", SUBSCRIPTION, "-g", "rg-bridge"],
                f"--subscription {SUBSCRIPTION} -g rg-bridge",
                SUBSCRIPTION,
            ),
        ]
        for label, extra_args, expected_flags, expected_subscription in cases:
            with self.subTest(label=label), mock.patch.dict("os.environ", {"AZURE_SUBSCRIPTION_ID": ""}):
                fake = FakeAzure(existing={"private-endpoints"})
                output = run(fake, [*extra_args, "--targets", targets_file([FILES])])
                self.assertIn(
                    f"Next: connect each target to the bridge with 'bridgectl.py connect <type> {expected_flags}' "
                    "(grants target access such as storage roles or credentials and adds the address to the allowlist).",
                    output,
                )
                self.assertNotIn("allow add", output)
                if expected_subscription is None:
                    self.assertNotIn("--subscription", output)
                parsed = cli.build_parser().parse_args(["connect", "azure-files", *shlex.split(expected_flags)])
                self.assertEqual(parsed.resource_group, "rg-bridge")
                self.assertEqual(parsed.subscription or None, expected_subscription)


class RemoveTest(unittest.TestCase):
    def test_filters_on_the_bridge_tag_inside_its_resource_group(self):
        fake = FakeAzure()

        run(fake, ["-g", "rg-bridge", "--targets", targets_file([FILES]), "--remove"])

        (args,) = [c for c in fake.calls if c[:2] == ["resource", "list"]]
        self.assertIn("rg-bridge", args)
        self.assertIn("[?tags.bridge=='quovy-bridge']", args)

    def test_deletes_only_this_bridges_resources_for_the_listed_targets(self):
        group = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-bridge/providers"
        tagged = [
            {"type": "Microsoft.Network/privateEndpoints", "name": "pe-files", "id": f"{group}/pe-files",
             "tags": {"connectTarget": "files", "bridge": "quovy-bridge"}},
            {"type": "Microsoft.Network/privateEndpoints", "name": "pe-other", "id": f"{group}/pe-other",
             "tags": {"connectTarget": "other", "bridge": "quovy-bridge"}},
            {"type": "Microsoft.Network/privateDnsZones", "name": FILES["dnsZone"], "id": f"{group}/zone",
             "tags": {"connectTarget": "files", "bridge": "quovy-bridge"}},
        ]
        links = [{"id": f"{group}/zone/link", "tags": {"bridge": "quovy-bridge"}}]
        fake = FakeAzure()
        original = fake.az_json
        fake.az_json = lambda *a: tagged if a[:2] == ("resource", "list") else links if a[:4] == ("network", "private-dns", "link", "vnet") else original(*a)

        run(fake, ["-g", "rg-bridge", "--targets", targets_file([FILES]), "--remove"])

        deleted = [c[c.index("--ids") + 1] for c in fake.calls if "delete" in c]
        self.assertEqual(deleted, [f"{group}/pe-files", f"{group}/zone/link", f"{group}/zone"])

    def test_never_deletes_anything_it_did_not_tag(self):
        group = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-bridge/providers"
        # What the bridge installer itself made, and another bridge's endpoint for the same target.
        listed = [
            {"type": "Microsoft.Network/privateEndpoints", "name": "quovy-bridge-vault-pe", "id": f"{group}/vault-pe",
             "tags": {"workload": "quovy-private-bridge"}},
            {"type": "Microsoft.Network/privateDnsZones", "name": "privatelink.vaultcore.azure.net", "id": f"{group}/kv-zone",
             "tags": {"workload": "quovy-private-bridge", "bridge": "quovy-bridge"}},
            {"type": "Microsoft.Network/privateEndpoints", "name": "pe-files", "id": f"{group}/other-bridge-pe",
             "tags": {"connectTarget": "files", "bridge": "other-bridge"}},
        ]
        fake = FakeAzure()
        original = fake.az_json
        fake.az_json = lambda *a: listed if a[:2] == ("resource", "list") else original(*a)

        output = run(fake, ["-g", "rg-bridge", "--targets", targets_file([FILES]), "--remove"])

        self.assertEqual([c for c in fake.calls if "delete" in c], [])
        self.assertIn("Nothing to remove", output)

    def test_keeps_a_zone_another_target_still_resolves_through(self):
        group = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-bridge/providers"
        zone = "privatelink.mysql.database.azure.com"
        policies = {**FILES, "name": "policies-db", "groupId": "mysqlServer", "dnsZone": zone}
        tagged = [
            {"type": "Microsoft.Network/privateEndpoints", "name": "pe-policies-db", "id": f"{group}/pe-policies-db",
             "tags": {"connectTarget": "policies-db", "bridge": "quovy-bridge"}},
            # The zone was created by the first MySQL target; a second one shares it.
            {"type": "Microsoft.Network/privateDnsZones", "name": zone, "id": f"{group}/mysql-zone",
             "tags": {"connectTarget": "policies-db", "bridge": "quovy-bridge"}},
            {"type": "Microsoft.Network/privateEndpoints", "name": "pe-claims-db", "id": f"{group}/pe-claims-db",
             "tags": {"connectTarget": "claims-db", "bridge": "quovy-bridge"}},
        ]
        zone_groups = [{"privateDnsZoneConfigs": [{"privateDnsZoneId": f"{group}/Microsoft.Network/privateDnsZones/{zone}"}]}]
        fake = FakeAzure()
        original = fake.az_json

        def az_json(*a):
            if a[:2] == ("resource", "list"):
                return tagged
            if a[:4] == ("network", "private-endpoint", "dns-zone-group", "list"):
                return zone_groups if "pe-claims-db" in a else []
            return original(*a)

        fake.az_json = az_json
        output = run(fake, ["-g", "rg-bridge", "--targets", targets_file([policies]), "--remove"])

        deleted = [c[c.index("--ids") + 1] for c in fake.calls if "delete" in c]
        self.assertEqual(deleted, [f"{group}/pe-policies-db"])
        self.assertIn(f"Keeping zone {zone}: still used by pe-claims-db", output)


if __name__ == "__main__":
    unittest.main()
