"""Tests for scripts/preflight.sh with a fake `az` on PATH.

The fake reads its scenario from FAKE_AZ_* environment variables and appends
every invocation to FAKE_AZ_LOG, so a test can assert both what the script
printed and what it asked Azure.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bridgectl_names import bridgectl

from bridgectl_lib import azure, errors

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT_ROOT / "scripts" / "preflight.sh"

SUBSCRIPTION = "00000000-0000-0000-0000-000000000000"
VNET_ID = (
    f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-network/providers/"
    "Microsoft.Network/virtualNetworks/vnet-internal"
)

FAKE_AZ = r'''
import json, os, sys

args = sys.argv[1:]
with open(os.environ["FAKE_AZ_LOG"], "a") as log:
    log.write(json.dumps(args) + "\n")

def value_after(flag):
    return args[args.index(flag) + 1]

def scenario(name, default=""):
    # <NAME>_FILE carries output too large for an environment variable.
    path = os.environ.get(name + "_FILE")
    return open(path).read() if path else os.environ.get(name, default)

if args[:2] == ["provider", "show"] and "managedEnvironments" in value_after("--query"):
    regions = os.environ.get("FAKE_AZ_APP_REGIONS", "West Europe\nNorth Europe")
    if not regions:
        sys.exit(3)
    print(regions)
elif args[:2] == ["provider", "show"]:
    states = json.loads(os.environ.get("FAKE_AZ_PROVIDERS", "{}"))
    print(states.get(value_after("--namespace"), "Registered"))
elif args[:3] == ["network", "vnet", "show"]:
    vnet = scenario("FAKE_AZ_VNET")
    if not vnet:
        print("ResourceNotFound", file=sys.stderr)
        sys.exit(3)
    print(vnet)
elif args[:2] == ["group", "show"]:
    location = os.environ.get("FAKE_AZ_GROUP_LOCATION", "")
    if not location:
        print("ResourceGroupNotFound", file=sys.stderr)
        sys.exit(3)
    if value_after("--query") == "id":
        print("/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/" + value_after("--name"))
    else:
        print(location)
elif args[:2] == ["rest", "--method"]:
    if os.environ.get("FAKE_AZ_PERMISSIONS_EXIT"):
        sys.exit(1)
    print(scenario("FAKE_AZ_PERMISSIONS", '{"value": [{"actions": ["*"], "notActions": []}]}'))
elif args[:2] == ["keyvault", "list-deleted"]:
    if os.environ.get("FAKE_AZ_DELETED_EXIT"):
        print("AuthorizationFailed", file=sys.stderr)
        sys.exit(1)
    print(scenario("FAKE_AZ_DELETED_VAULTS", "[]"))
elif args[:3] == ["deployment", "group", "what-if"]:
    sys.stderr.write(os.environ.get("FAKE_AZ_WHATIF_OUTPUT", ""))
    sys.exit(int(os.environ.get("FAKE_AZ_WHATIF_EXIT", "0")))
else:
    print("unexpected az call: " + " ".join(args), file=sys.stderr)
    sys.exit(9)
'''


def vnet(location="westeurope", prefixes=("10.0.0.0/16",), subnets=None):
    subnets = subnets if subnets is not None else [{"name": "default", "addressPrefix": "10.0.0.0/24"}]
    return json.dumps({"location": location, "addressSpace": {"addressPrefixes": list(prefixes)}, "subnets": subnets})


class FakeAzTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.temp, ignore_errors=True)
        fake = self.temp / "az"
        # A shebang on the interpreter running the tests skips the mise shim on every az call.
        fake.write_text(f"#!{sys.executable}" + FAKE_AZ)
        fake.chmod(0o755)
        self.log = self.temp / "az.log"

    def az_calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def private_endpoint_parameters(self, **values):
        parameters = {"keyVaultPrivateEndpoint": {"value": True}}
        parameters.update({name: {"value": value} for name, value in values.items()})
        path = self.temp / "my-parameters.json"
        path.write_text(json.dumps({"parameters": parameters}))
        return str(path)


class PreflightTest(FakeAzTestCase):
    def run_preflight(self, *extra, env=None, group_location="westeurope", vnet_json=None):
        scenario = {
            "PATH": f"{self.temp}{os.pathsep}{os.environ['PATH']}",
            "FAKE_AZ_LOG": str(self.log),
            "FAKE_AZ_GROUP_LOCATION": group_location,
            "FAKE_AZ_VNET": vnet() if vnet_json is None else vnet_json,
        }
        scenario.update(env or {})
        command = [str(SCRIPT), "-g", "rg-private-bridge", "--vnet", VNET_ID, "--subnet", "10.0.250.0/27", *extra]
        return subprocess.run(command, capture_output=True, text=True, env={**os.environ, **scenario}, check=False)

    def test_everything_passes(self):
        result = self.run_preflight()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = [line for line in result.stdout.splitlines() if line.startswith(("PASS", "FAIL"))]
        self.assertEqual(len(lines), 10)
        self.assertTrue(all(line.startswith("PASS") for line in lines), result.stdout)
        self.assertIn("All checks passed. Next: ./bridgectl.py install -g rg-private-bridge, or the what-if", result.stdout)
        self.assertNotIn("vault subnet", result.stdout)

    def test_under_install_the_footer_is_left_to_install(self):
        # install runs this mid-way; telling the admin to run install next read as "start over".
        result = self.run_preflight("--from-install")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("Next: ./bridgectl.py install", result.stdout)
        self.assertNotIn("All checks passed", result.stdout)

    def test_what_if_uses_the_template_and_the_given_network_values(self):
        self.run_preflight()
        what_if = next(call for call in self.az_calls() if call[:3] == ["deployment", "group", "what-if"])
        self.assertIn(str(PROJECT_ROOT / "infra" / "main.json"), what_if)
        self.assertIn(f"virtualNetworkResourceId={VNET_ID}", what_if)
        self.assertIn("bridgeSubnetPrefix=10.0.250.0/27", what_if)
        self.assertIn("allowUnpinnedImage=true", what_if)
        self.assertIn(f"@{PROJECT_ROOT / 'infra' / 'main.parameters.json'}", what_if)
        self.assertIn("rg-private-bridge", what_if)

    def test_parameters_file_replaces_the_placeholders(self):
        parameters = self.temp / "my-parameters.json"
        parameters.write_text("{}")
        self.run_preflight("--parameters", str(parameters))
        what_if = next(call for call in self.az_calls() if call[:3] == ["deployment", "group", "what-if"])
        self.assertIn(f"@{parameters}", what_if)
        self.assertNotIn("allowUnpinnedImage=true", what_if)

    def test_template_spec_rights_pass_for_a_contributor(self):
        contributor = {"value": [{"actions": ["*"], "notActions": ["Microsoft.Authorization/*/Write"]}]}
        result = self.run_preflight(env={"FAKE_AZ_PERMISSIONS": json.dumps(contributor)})
        self.assertIn("PASS you may create the installer's Template Spec in rg-private-bridge", result.stdout)
        rest = next(call for call in self.az_calls() if call[:1] == ["rest"])
        self.assertIn(
            f"https://management.azure.com/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-private-bridge"
            "/providers/Microsoft.Authorization/permissions?api-version=2022-04-01",
            rest,
        )

    def test_template_spec_rights_warn_a_reader_with_the_fix(self):
        # install runs after preflight; without these rights it fails only after the image import.
        reader = {"value": [{"actions": ["*/read"], "notActions": []}]}
        result = self.run_preflight(env={"FAKE_AZ_PERMISSIONS": json.dumps(reader)})
        # Only install needs the right; the CLI appendix path deploys without it.
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("WARN you may create the installer's Template Spec in rg-private-bridge", result.stdout)
        self.assertIn("Microsoft.Resources/templateSpecs/write", result.stdout)
        self.assertIn("fix: bridgectl.py install needs Contributor", result.stdout)

    def test_template_spec_rights_honour_not_actions(self):
        denied = {"value": [{"actions": ["*"], "notActions": ["Microsoft.Resources/templateSpecs/*"]}]}
        result = self.run_preflight(env={"FAKE_AZ_PERMISSIONS": json.dumps(denied)})
        self.assertIn("WARN you may create the installer's Template Spec", result.stdout)
        self.assertIn("templateSpecs/versions/write", result.stdout)

    def test_unreadable_permissions_fail_with_the_command_to_check(self):
        result = self.run_preflight(env={"FAKE_AZ_PERMISSIONS_EXIT": "1"})
        self.assertIn("WARN you may create the installer's Template Spec", result.stdout)
        self.assertIn("az role assignment list", result.stdout)

    def test_unregistered_provider_prints_the_register_command(self):
        result = self.run_preflight(env={"FAKE_AZ_PROVIDERS": json.dumps({"Microsoft.App": "NotRegistered"})})
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL resource provider Microsoft.App is NotRegistered", result.stdout)
        self.assertIn("fix: az provider register --namespace Microsoft.App --wait", result.stdout)
        self.assertIn("PASS resource provider Microsoft.KeyVault is registered", result.stdout)

    def test_subnet_outside_the_address_space_fails(self):
        result = self.run_preflight(vnet_json=vnet(prefixes=("192.0.2.0/24",)))
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL subnet 10.0.250.0/27", result.stdout)
        self.assertIn("outside the address space 192.0.2.0/24 of the network", result.stdout)

    def test_subnet_overlapping_an_existing_subnet_fails(self):
        taken = vnet(subnets=[{"name": "apps", "addressPrefixes": ["10.0.250.0/26"]}])
        result = self.run_preflight(vnet_json=taken)
        self.assertEqual(result.returncode, 1)
        self.assertIn("overlaps subnet apps (10.0.250.0/26)", result.stdout)
        self.assertIn("az network vnet subnet list", result.stdout)

    def test_vault_subnet_is_checked_in_an_existing_network(self):
        # The template creates <baseName>-vault-subnet in the customer's network too.
        result = self.run_preflight("--parameters", self.private_endpoint_parameters())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS vault subnet 10.0.250.32/28 is a free /28 inside the network", result.stdout)

    def test_vault_subnet_taken_in_an_existing_network_fails(self):
        taken = vnet(subnets=[{"name": "apps", "addressPrefix": "10.0.250.32/27"}])
        result = self.run_preflight("--parameters", self.private_endpoint_parameters(), vnet_json=taken)
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL vault subnet 10.0.250.32/28 is a free /28 inside the network", result.stdout)
        self.assertIn("overlaps subnet apps (10.0.250.32/27)", result.stdout)
        self.assertIn("set keyVaultSubnetPrefix in", result.stdout)

    def test_vault_subnet_overlapping_the_bridge_subnet_fails_in_an_existing_network(self):
        parameters = self.private_endpoint_parameters(keyVaultSubnetPrefix="10.0.250.16/28")
        result = self.run_preflight("--parameters", parameters)
        self.assertEqual(result.returncode, 1)
        self.assertIn("overlaps the bridge subnet 10.0.250.0/27", result.stdout)

    def test_vault_subnet_outside_an_existing_network_fails(self):
        parameters = self.private_endpoint_parameters(keyVaultSubnetPrefix="192.0.2.0/28")
        result = self.run_preflight("--parameters", parameters)
        self.assertEqual(result.returncode, 1)
        self.assertIn("outside the address space 10.0.0.0/16 of the network", result.stdout)

    def test_subnet_smaller_than_a_27_fails(self):
        result = self.run_preflight("--subnet", "10.0.250.0/28")
        self.assertEqual(result.returncode, 1)
        self.assertIn("/28 is smaller than the /27 Container Apps needs", result.stdout)

    def test_region_mismatch_names_the_network_region(self):
        result = self.run_preflight("--location", "northeurope")
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL deployment region northeurope matches the network's region westeurope", result.stdout)
        self.assertIn("deploy into westeurope", result.stdout)

    def test_region_defaults_to_the_resource_group(self):
        result = self.run_preflight(group_location="northeurope")
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL deployment region northeurope matches the network's region westeurope", result.stdout)

    def test_missing_resource_group_skips_what_if_with_a_create_command(self):
        result = self.run_preflight(group_location="")
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL what-if deployment", result.stdout)
        self.assertIn("az group create --name rg-private-bridge --location westeurope", result.stdout)
        self.assertIn("PASS deployment region westeurope", result.stdout)
        self.assertFalse(any(call[:3] == ["deployment", "group", "what-if"] for call in self.az_calls()))

    def test_unreadable_network_fails_both_network_checks(self):
        result = self.run_preflight(vnet_json="")
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL virtual network", result.stdout)
        self.assertIn("Network Contributor", result.stdout)
        self.assertIn("FAIL deployment region matches", result.stdout)

    def test_policy_denial_in_what_if_is_explained(self):
        output = (
            'ERROR: {"code": "InvalidTemplateDeployment", "message": "Resource kv was disallowed by policy. '
            'Error code: RequestDisallowedByPolicy."}\n'
        )
        result = self.run_preflight(env={"FAKE_AZ_WHATIF_EXIT": "1", "FAKE_AZ_WHATIF_OUTPUT": output})
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL what-if deployment against infra/main.json", result.stdout)
        self.assertIn("RequestDisallowedByPolicy", result.stdout)
        self.assertIn("policy exemption on rg-private-bridge", result.stdout)

    def deleted_vault(self, name="quovy-bridge-c6hfkufgzhe", group="RG-Private-Bridge", protected=None):
        return {
            "name": name,
            "properties": {
                "location": "westeurope",
                "purgeProtectionEnabled": protected,
                "scheduledPurgeDate": "2026-11-03T21:22:29+00:00",
                "vaultId": f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{group}/providers/Microsoft.KeyVault/vaults/{name}",
            },
        }

    def test_soft_deleted_vault_from_the_same_group_fails_with_the_purge_command(self):
        # A re-created resource group computes the same vault name, and Azure
        # refuses it while the old vault is soft-deleted.
        deleted = [self.deleted_vault()]
        result = self.run_preflight(env={"FAKE_AZ_DELETED_VAULTS": json.dumps(deleted)})
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL Key Vault name quovy-bridge-c6hfkufgzhe is free", result.stdout)
        self.assertIn("fix: az keyvault purge --name quovy-bridge-c6hfkufgzhe --location westeurope", result.stdout)
        self.assertIn("deletedVaults/purge/action", result.stdout)
        self.assertIn("(Contributor or Owner there, or a custom role with that action)", result.stdout)

    def test_purge_protected_vault_names_the_date_instead_of_a_purge(self):
        deleted = [self.deleted_vault(protected=True)]
        result = self.run_preflight(env={"FAKE_AZ_DELETED_VAULTS": json.dumps(deleted)})
        self.assertEqual(result.returncode, 1)
        self.assertIn("soft-deleted with purge protection", result.stdout)
        self.assertIn("Azure purges it on 2026-11-03T21:22:29+00:00", result.stdout)
        self.assertNotIn("az keyvault purge", result.stdout)

    def test_deleted_vaults_of_other_groups_or_base_names_pass(self):
        deleted = [
            self.deleted_vault(group="rg-other"),
            self.deleted_vault(name="quovy-bridge-b-c6hfkufgzhe"),
            self.deleted_vault(name="qpbnew1-dj5qhvjwxujc2"),
        ]
        result = self.run_preflight(env={"FAKE_AZ_DELETED_VAULTS": json.dumps(deleted)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS no soft-deleted Key Vault blocks the vault name", result.stdout)

    def test_base_name_comes_from_the_parameters_file(self):
        parameters = self.temp / "my-parameters.json"
        parameters.write_text(json.dumps({"parameters": {"baseName": {"value": "qpbnew1"}}}))
        deleted = [self.deleted_vault(name="qpbnew1-dj5qhvjwxujc2"), self.deleted_vault()]
        result = self.run_preflight("--parameters", str(parameters), env={"FAKE_AZ_DELETED_VAULTS": json.dumps(deleted)})
        self.assertIn("FAIL Key Vault name qpbnew1-dj5qhvjwxujc2 is free", result.stdout)
        self.assertNotIn("quovy-bridge-c6hfkufgzhe", result.stdout)

    def test_malformed_parameters_file_still_runs_every_check(self):
        # Step 2 already fell back on an unreadable file; step 5 used to exit with a traceback
        # under set -e, before the Template Spec check and the summary.
        parameters = self.temp / "my-parameters.json"
        parameters.write_text("{not json")
        deleted = [self.deleted_vault()]
        result = self.run_preflight("--parameters", str(parameters), env={"FAKE_AZ_DELETED_VAULTS": json.dumps(deleted)})
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("FAIL Key Vault name quovy-bridge-c6hfkufgzhe is free", result.stdout)
        self.assertIn("PASS you may create the installer's Template Spec", result.stdout)
        self.assertIn("1 check(s) failed", result.stderr)

    def test_large_az_output_reaches_python_whole(self):
        # Over 1 MB each: past Linux's 128 KB per-argument limit and macOS's 1 MB ARG_MAX.
        filler = [self.deleted_vault(name=f"other-{n:03}-{'x' * 3000}", group="rg-other") for n in range(400)]
        subnets = [{"name": f"s{n}-{'x' * 3000}", "addressPrefix": f"10.1.{n // 16}.{n % 16 * 16}/28"} for n in range(400)]
        permissions = {"value": [{"actions": [f"Microsoft.Other/{'x' * 3000}/{n}" for n in range(400)], "notActions": []}]}
        files = {}
        for name, value in (
            ("FAKE_AZ_DELETED_VAULTS", [*filler, self.deleted_vault()]),
            ("FAKE_AZ_VNET", json.loads(vnet(subnets=subnets))),
            ("FAKE_AZ_PERMISSIONS", permissions),
        ):
            path = self.temp / f"{name}.json"
            path.write_text(json.dumps(value))
            self.assertGreater(path.stat().st_size, 1024 * 1024)
            files[name + "_FILE"] = str(path)
        result = self.run_preflight(env=files)
        self.assertNotIn("Argument list too long", result.stderr)
        self.assertIn("PASS subnet 10.0.250.0/27 is a free /27 inside the network", result.stdout)
        self.assertIn("FAIL Key Vault name quovy-bridge-c6hfkufgzhe is free", result.stdout)
        self.assertIn("WARN you may create the installer's Template Spec", result.stdout)

    def test_unreadable_deleted_vault_list_names_the_right(self):
        result = self.run_preflight(env={"FAKE_AZ_DELETED_EXIT": "1"})
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL no soft-deleted Key Vault blocks the vault name", result.stdout)
        self.assertIn("deletedVaults/read", result.stdout)

    def test_usage_without_required_arguments(self):
        result = subprocess.run([str(SCRIPT), "-g", "rg"], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("Usage:", result.stderr)
        self.assertIn("--vnet-prefix <cidr> --location <region>", result.stderr)


VALUES = ("<VNET_RESOURCE_ID>", "VNET_RESOURCE_ID")


class PlaceholderTest(FakeAzTestCase):
    """Run directly, the script refuses what bridgectl_lib.placeholders refuses, before any az call."""

    EXISTING = ("--resource-group", "--vnet", "--subnet", "--location", "--parameters")
    NEW = ("--resource-group", "--vnet-prefix", "--subnet", "--location")

    def run_script(self, argv):
        env = {"PATH": f"{self.temp}{os.pathsep}{os.environ['PATH']}", "FAKE_AZ_LOG": str(self.log),
               "FAKE_AZ_GROUP_LOCATION": "westeurope", "FAKE_AZ_VNET": vnet()}
        return subprocess.run([str(SCRIPT), *argv], capture_output=True, text=True, env={**os.environ, **env}, check=False)

    def test_every_option_refuses_a_placeholder_and_a_legacy_name(self):
        # Every option set to one at once: refuse names each in its own line.
        for options in (self.EXISTING, self.NEW):
            for value in VALUES:
                with self.subTest(options=options, value=value):
                    result = self.run_script([x for name in options for x in (name, value)])
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertEqual(result.stderr, "\nStopped: " + "".join(
                        f"{name}: '{value}' is a placeholder from the instructions; replace it with your value.\n"
                        for name in options
                    ))
                    self.assertEqual(result.stdout, "")
                    self.assertFalse(self.log.exists(), "az was called")

    def test_the_short_resource_group_flag_is_named_by_its_long_form(self):
        result = self.run_script(["-g", "<RESOURCE_GROUP>", "--vnet", VNET_ID, "--subnet", "10.0.250.0/27"])
        self.assertEqual(result.returncode, 2)
        self.assertIn("--resource-group: '<RESOURCE_GROUP>' is a placeholder", result.stderr)
        self.assertFalse(self.log.exists(), "az was called")

    def test_a_real_value_that_resembles_a_legacy_name_runs(self):
        result = self.run_script(["-g", "rg-REGION", "--vnet", VNET_ID, "--subnet", "10.0.250.0/27"])
        self.assertNotIn("placeholder", result.stderr)
        self.assertTrue(self.log.exists(), "az was never called")

    def test_bridgectl_refuses_before_the_script_so_the_customer_reads_it_once(self):
        started = mock.Mock(side_effect=AssertionError("preflight.sh started"))
        with mock.patch.object(azure, "run_process", started), self.assertRaises(errors.UsageError):
            bridgectl.main(["preflight", "-g", "rg", "--vnet", "<VNET_RESOURCE_ID>", "--subnet", "10.0.250.0/27"])
        started.assert_not_called()


class NewNetworkPreflightTest(FakeAzTestCase):
    """networkMode=new: --vnet-prefix instead of --vnet, and no network to read."""

    def run_new(self, *extra, location="westeurope", prefix="10.0.0.0/16", subnet="10.0.250.0/27", env=None, group_location="westeurope"):
        scenario = {
            "PATH": f"{self.temp}{os.pathsep}{os.environ['PATH']}",
            "FAKE_AZ_LOG": str(self.log),
            "FAKE_AZ_GROUP_LOCATION": group_location,
        }
        scenario.update(env or {})
        command = [str(SCRIPT), "-g", "rg-private-bridge", "--vnet-prefix", prefix, "--subnet", subnet]
        if location:
            command += ["--location", location]
        command += list(extra)
        return subprocess.run(command, capture_output=True, text=True, env={**os.environ, **scenario}, check=False)

    def what_if(self):
        return next(call for call in self.az_calls() if call[:3] == ["deployment", "group", "what-if"])

    def test_everything_passes_without_reading_a_network(self):
        result = self.run_new()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = [line for line in result.stdout.splitlines() if line.startswith(("PASS", "FAIL"))]
        self.assertEqual(len(lines), 11)
        self.assertTrue(all(line.startswith("PASS") for line in lines), result.stdout)
        self.assertIn("PASS subnet 10.0.250.0/27 is a free /27 inside the new network", result.stdout)
        self.assertIn("PASS Container Apps environments are offered in westeurope", result.stdout)
        self.assertFalse(any(call[:3] == ["network", "vnet", "show"] for call in self.az_calls()))

    def test_what_if_builds_a_new_network_deployment(self):
        self.run_new()
        what_if = self.what_if()
        self.assertIn("networkMode=new", what_if)
        self.assertIn("vnetAddressPrefix=10.0.0.0/16", what_if)
        self.assertIn("bridgeSubnetPrefix=10.0.250.0/27", what_if)
        self.assertIn("location=westeurope", what_if)
        self.assertFalse(any(arg.startswith("virtualNetworkResourceId=") for arg in what_if), what_if)
        self.assertIn("allowUnpinnedImage=true", what_if)

    def test_vnet_and_vnet_prefix_are_mutually_exclusive(self):
        result = self.run_new("--vnet", VNET_ID)
        self.assertEqual(result.returncode, 2)
        self.assertIn("--vnet and --vnet-prefix are mutually exclusive", result.stderr)
        self.assertFalse(self.log.exists())

    def test_location_is_required(self):
        result = self.run_new(location=None)
        self.assertEqual(result.returncode, 2)
        self.assertIn("--vnet-prefix needs --location", result.stderr)
        self.assertFalse(self.log.exists())

    def test_subnet_outside_the_new_network_fails(self):
        result = self.run_new(subnet="192.0.2.0/27")
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL subnet 192.0.2.0/27 is a free /27 inside the new network", result.stdout)
        self.assertIn("outside the address space 10.0.0.0/16 of the new network", result.stdout)

    def test_subnet_smaller_than_a_27_fails(self):
        result = self.run_new(subnet="10.0.250.0/28")
        self.assertEqual(result.returncode, 1)
        self.assertIn("/28 is smaller than the /27 Container Apps needs", result.stdout)

    def test_invalid_network_prefix_fails(self):
        result = self.run_new(prefix="10.0.0.1/16")
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL network address space 10.0.0.1/16 is a valid CIDR", result.stdout)

    def test_region_without_container_apps_fails(self):
        result = self.run_new(location="antarctica")
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL Container Apps environments are offered in antarctica", result.stdout)
        self.assertIn("pick a region from: az provider show --namespace Microsoft.App", result.stdout)

    def test_unreadable_regions_fail_with_the_command_to_check(self):
        result = self.run_new(env={"FAKE_AZ_APP_REGIONS": ""})
        self.assertEqual(result.returncode, 1)
        self.assertIn("could not read the Microsoft.App regions", result.stdout)

    def test_missing_resource_group_names_the_given_region(self):
        result = self.run_new(group_location="")
        self.assertEqual(result.returncode, 1)
        self.assertIn("az group create --name rg-private-bridge --location westeurope", result.stdout)

    def test_vault_subnet_is_checked_when_the_private_endpoint_is_on(self):
        result = self.run_new("--parameters", self.private_endpoint_parameters())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS vault subnet 10.0.250.32/28 is a free /28 inside the new network", result.stdout)
        self.assertIn(f"@{self.temp / 'my-parameters.json'}", self.what_if())

    def test_vault_subnet_overlapping_the_bridge_subnet_fails(self):
        result = self.run_new("--parameters", self.private_endpoint_parameters(keyVaultSubnetPrefix="10.0.250.16/28"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL vault subnet 10.0.250.16/28", result.stdout)
        self.assertIn("overlaps the bridge subnet 10.0.250.0/27", result.stdout)
        self.assertIn("set keyVaultSubnetPrefix in", result.stdout)

    def test_vault_subnet_outside_the_network_fails(self):
        result = self.run_new("--parameters", self.private_endpoint_parameters(keyVaultSubnetPrefix="192.0.2.0/28"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("outside the address space 10.0.0.0/16 of the new network", result.stdout)

    def test_no_vault_line_without_the_private_endpoint(self):
        path = self.temp / "my-parameters.json"
        path.write_text(json.dumps({"parameters": {"keyVaultPrivateEndpoint": {"value": False}}}))
        result = self.run_new("--parameters", str(path))
        self.assertNotIn("vault subnet", result.stdout)


if __name__ == "__main__":
    unittest.main()
