"""Unit tests for bridgectl_lib/uninstall.py with every Azure call stubbed."""

import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

from bridgectl_fakes import (
    REGISTRY_ID,
    SUBNET_ID,
    SUBSCRIPTION,
    VNET_ID,
    FakeAzure,
    arg_after,
    az_call,
    container_app,
    fake_azure,
    run_main,
    tagged,
)
from bridgectl_names import bridgectl

from bridgectl_lib import discovery, prompts, uninstall

INSTALL_RESOURCES = [
    tagged("Microsoft.KeyVault/vaults", "quovy-bridge-abc123"),
    tagged("Microsoft.Network/publicIPAddresses", "quovy-bridge-egress-ip"),
    tagged("Microsoft.App/managedEnvironments", "quovy-bridge-environment"),
    tagged("Microsoft.Network/natGateways", "quovy-bridge-nat"),
    tagged("Microsoft.App/containerApps", "quovy-bridge"),
    tagged("Microsoft.OperationalInsights/workspaces", "quovy-bridge-logs"),
    tagged("Microsoft.ManagedIdentity/userAssignedIdentities", "quovy-bridge-identity"),
]
VAULT_SUBNET = SUBNET_ID.replace("quovy-bridge-subnet", "quovy-bridge-vault-subnet")
ENDPOINT_SUBNET = f"{VNET_ID}/subnets/private-endpoints"
EXISTING_NETWORK_DEPLOYMENT = {
    "name": "bridge",
    "timestamp": "2026-10-20T00:00:00Z",
    "parameters": {
        "networkMode": {"value": "existing"},
        "virtualNetworkResourceId": {"value": VNET_ID},
        "baseName": {"value": "quovy-bridge"},
    },
}


class UninstallTest(unittest.TestCase):
    def deletes(self, fake):
        return [
            c[c.index("--ids") + 1]
            for c in fake.az_calls
            if c[:2] == ["resource", "delete"] or c[:4] == ["network", "vnet", "subnet", "delete"]
        ]

    def test_wrong_confirmation_deletes_nothing(self):
        fake = FakeAzure([container_app()])
        fake.resources = INSTALL_RESOURCES
        with fake_azure(fake), mock.patch("builtins.input", return_value="yes"), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["uninstall"])
        self.assertIn("Nothing was changed", str(caught.exception))
        self.assertEqual(self.deletes(fake), [])

    def run_without_terminal(self, fake, stdin):
        argv = ["uninstall", "-g", "rg-bridge"]
        with fake_azure(fake), mock.patch.object(prompts, "stdin_is_terminal", return_value=False), mock.patch.object(
            sys, "stdin", io.StringIO(stdin)
        ), mock.patch.object(sys, "argv", ["bridgectl.py", *argv]), mock.patch(
            "builtins.input", side_effect=AssertionError("input() raises EOFError without a terminal")
        ):
            return run_main(argv)

    def test_without_a_terminal_the_piped_group_name_confirms(self):
        fake = FakeAzure([container_app()])
        fake.resources = INSTALL_RESOURCES
        self.run_without_terminal(fake, "rg-bridge\n")
        self.assertIn("/rg/quovy-bridge", self.deletes(fake))

    def test_without_a_terminal_a_wrong_or_empty_answer_names_the_pipe_form(self):
        for stdin in ("yes\n", ""):
            fake = FakeAzure([container_app()])
            fake.resources = INSTALL_RESOURCES
            with self.subTest(stdin=stdin), self.assertRaises(bridgectl.BridgectlError) as caught:
                self.run_without_terminal(fake, stdin)
            self.assertIn("Nothing was changed", str(caught.exception))
            self.assertIn("echo rg-bridge | python3 bridgectl.py uninstall -g rg-bridge", str(caught.exception))
            self.assertEqual(self.deletes(fake), [])

    def test_deletes_in_dependency_order_with_the_subnet_before_the_nat_gateway(self):
        fake = FakeAzure([container_app()])
        fake.resources = INSTALL_RESOURCES
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge") as asked:
            output = run_main(["uninstall"])
        self.assertIn("rg-bridge", asked.call_args.args[0])
        self.assertEqual(
            self.deletes(fake),
            [
                "/rg/quovy-bridge",
                "/rg/quovy-bridge-environment",
                "/rg/quovy-bridge-identity",
                "/rg/quovy-bridge-abc123",
                "/rg/quovy-bridge-logs",
                SUBNET_ID,
                "/rg/quovy-bridge-nat",
                "/rg/quovy-bridge-egress-ip",
            ],
        )
        self.assertIn("quovy-bridge-abc123 is purged after it is deleted", output)
        self.assertIn("remove the bridge in Quovy", output)
        self.assertIn(SUBNET_ID, output)

    def test_ends_with_the_template_spec_delete_line_and_the_guides_removal_order(self):
        # The wizard stays for a reinstall, so a full cleanup needs its own command. An admin may already have
        # removed the bridge in Quovy, so the last line must not present that as the next step.
        fake = FakeAzure([container_app()])
        fake.resources = INSTALL_RESOURCES
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            output = run_main(["uninstall"])
        self.assertIn("  az ts delete --resource-group rg-bridge --name quovy-private-bridge --yes\n", output)
        self.assertFalse([c for c in fake.az_calls if c[0] == "ts"])
        self.assertTrue(output.rstrip().endswith(
            "If you have not already, remove the bridge in Quovy (Settings → Private bridges) so it stops showing as offline."
        ))
        self.assertNotIn("Now remove the bridge", output)

    def test_template_spec_delete_line_names_the_subscription_uninstall_ran_in(self):
        fake = FakeAzure([container_app()])
        fake.resources = INSTALL_RESOURCES
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            output = run_main(["uninstall", "--subscription", "sub-b"])
        self.assertIn("  az ts delete --subscription sub-b --resource-group rg-bridge --name quovy-private-bridge --yes\n", output)

    def purges(self, fake):
        return [c for c in fake.az_calls if c[:2] == ["keyvault", "purge"]]

    def test_purges_the_vault_last_so_a_reinstall_can_reuse_its_name(self):
        # The vault name derives from the resource group, so a soft-deleted
        # vault blocks every reinstall into a group with the same name.
        fake = FakeAzure([container_app()])
        fake.resources = INSTALL_RESOURCES
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            output = run_main(["uninstall"])
        purge = self.purges(fake)
        self.assertEqual(len(purge), 1)
        self.assertEqual(arg_after(purge[0], "--name"), "quovy-bridge-abc123")
        self.assertEqual(arg_after(purge[0], "--location"), "westeurope")
        egress_delete = next(c for c in fake.az_calls if c[:2] == ["resource", "delete"] and "/rg/quovy-bridge-egress-ip" in c)
        self.assertGreater(fake.az_calls.index(purge[0]), fake.az_calls.index(egress_delete))
        self.assertIn("Purged the soft-deleted Key Vault quovy-bridge-abc123", output)

    def test_purge_protection_skips_the_purge_and_states_the_wait(self):
        fake = FakeAzure([container_app()])
        fake.resources = INSTALL_RESOURCES
        fake.purge_protection = True
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            output = run_main(["uninstall"])
        self.assertEqual(self.purges(fake), [])
        self.assertIn("/rg/quovy-bridge-abc123", self.deletes(fake))
        self.assertIn("has purge protection, so it stays soft-deleted for 7 days", output)
        self.assertIn("fails until the 7 days end", output)

    def test_forbidden_purge_names_the_right_and_prints_the_command(self):
        fake = FakeAzure([container_app()])
        fake.resources = INSTALL_RESOURCES
        denied = (
            "(AuthorizationFailed) The client 'admin@example.com' does not have authorization to perform action "
            "'Microsoft.KeyVault/locations/deletedVaults/purge/action'"
        )
        fake.purge_result = (denied, False)
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            output = run_main(["uninstall"])
        self.assertIn("was not purged", output)
        self.assertIn("deletedVaults/purge/action on the subscription", output)
        self.assertIn("(Contributor or Owner there, or a custom role with that action", output)
        self.assertIn("az keyvault purge --name quovy-bridge-abc123 --location westeurope", output)
        self.assertIn("remove the bridge in Quovy", output)

    def test_other_purge_failure_prints_the_error_and_the_command(self):
        fake = FakeAzure([container_app()])
        fake.resources = INSTALL_RESOURCES
        fake.purge_result = ("ERROR: (ConflictError) Operation in progress", False)
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            output = run_main(["uninstall"])
        self.assertIn("was not purged: ERROR: (ConflictError) Operation in progress", output)
        self.assertIn("az keyvault purge --name quovy-bridge-abc123 --location westeurope", output)

    def test_each_delete_pins_the_template_api_version(self):
        # az otherwise picks the newest version a type lists, which eastus2 refused for
        # privateEndpoints, so uninstall stopped halfway.
        template = json.loads((Path(__file__).resolve().parents[1] / "infra" / "main.json").read_text())
        versions = {}

        def walk(resources):
            for resource in resources.values() if isinstance(resources, dict) else resources:
                versions[resource["type"]] = resource["apiVersion"]
                if resource["type"] == "Microsoft.Resources/deployments":
                    walk(resource["properties"]["template"]["resources"])

        walk(template["resources"])
        for kind in (*bridgectl.DELETE_ORDER, *bridgectl.DELETE_AFTER_SUBNET):
            self.assertEqual(bridgectl.DELETE_API_VERSIONS[kind], versions[kind], kind)
        fake = FakeAzure([container_app()])
        fake.resources = INSTALL_RESOURCES
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            run_main(["uninstall"])
        self.assertEqual(arg_after(az_call(fake, "resource", "show"), "--api-version"), versions["Microsoft.KeyVault/vaults"])
        resource_deletes = [c for c in fake.az_calls if c[:2] == ["resource", "delete"]]
        self.assertEqual(len(resource_deletes), len(INSTALL_RESOURCES))
        for call in resource_deletes:
            kind = next(r["type"] for r in INSTALL_RESOURCES if r["id"] == arg_after(call, "--ids"))
            self.assertEqual(arg_after(call, "--api-version"), versions[kind])

    def test_a_failed_delete_still_purges_the_deleted_vault_and_says_to_rerun(self):
        # Rehearsal wizard-01: the vault was gone, the next delete failed, and the
        # soft-deleted vault then blocked a reinstall into the group.
        fake = FakeAzure([container_app()])
        fake.resources = INSTALL_RESOURCES
        fake.delete_failures = {"/rg/quovy-bridge-logs": "Command failed: az resource delete\n(NoRegisteredProviderFound)"}
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"), self.assertRaises(
            bridgectl.BridgectlError
        ) as caught:
            run_main(["uninstall"])
        self.assertEqual([arg_after(c, "--name") for c in self.purges(fake)], ["quovy-bridge-abc123"])
        self.assertIn("NoRegisteredProviderFound", str(caught.exception))
        self.assertIn("uninstall -g rg-bridge` again", str(caught.exception))
        self.assertIn("Already deleted: quovy-bridge, quovy-bridge-environment, quovy-bridge-identity, quovy-bridge-abc123.", str(caught.exception))
        self.assertNotIn("/rg/quovy-bridge-nat", self.deletes(fake))

    def test_a_delete_failing_before_the_vault_purges_nothing(self):
        fake = FakeAzure([container_app()])
        fake.resources = INSTALL_RESOURCES
        fake.delete_failures = {"/rg/quovy-bridge-identity": "Command failed: az resource delete"}
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"), self.assertRaises(bridgectl.BridgectlError):
            run_main(["uninstall"])
        self.assertEqual(self.purges(fake), [])

    def test_new_network_mode_deletes_the_vnet_instead_of_the_subnet(self):
        fake = FakeAzure([container_app()])
        fake.resources = [*INSTALL_RESOURCES, tagged("Microsoft.Network/virtualNetworks", "quovy-bridge-vnet")]
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            run_main(["uninstall"])
        deletes = self.deletes(fake)
        self.assertNotIn(SUBNET_ID, deletes)
        self.assertEqual(deletes[-1], "/rg/quovy-bridge-vnet")

    def test_network_holding_other_subnets_is_kept_and_only_the_bridge_subnets_go(self):
        # networkMode=new: a customer who later puts private endpoints for their
        # own targets into the template's network must not lose them.
        fake = FakeAzure([container_app()])
        fake.resources = [*INSTALL_RESOURCES, tagged("Microsoft.Network/virtualNetworks", "quovy-bridge-vnet")]
        fake.subnets = ["quovy-bridge-subnet", "quovy-bridge-vault-subnet", "targets"]
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            output = run_main(["uninstall"])
        deletes = self.deletes(fake)
        vault_subnet = SUBNET_ID.replace("quovy-bridge-subnet", "quovy-bridge-vault-subnet")
        self.assertNotIn("/rg/quovy-bridge-vnet", deletes)
        self.assertEqual(deletes[-4:], [vault_subnet, SUBNET_ID, "/rg/quovy-bridge-nat", "/rg/quovy-bridge-egress-ip"])
        self.assertIn("quovy-bridge-vnet is kept: it also holds subnet(s) targets", output)

    def test_existing_network_mode_also_deletes_the_vault_subnet(self):
        fake = FakeAzure([container_app()])
        fake.resources = INSTALL_RESOURCES
        fake.subnets = ["default", "quovy-bridge-subnet", "quovy-bridge-vault-subnet"]
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            output = run_main(["uninstall"])
        vault_subnet = SUBNET_ID.replace("quovy-bridge-subnet", "quovy-bridge-vault-subnet")
        self.assertIn(vault_subnet, self.deletes(fake))
        self.assertIn(SUBNET_ID, self.deletes(fake))
        self.assertNotIn("is kept", output)

    def test_vault_endpoint_goes_before_its_dns_link_and_the_link_before_the_zone(self):
        fake = FakeAzure([container_app()])
        fake.resources = [
            tagged("Microsoft.Network/privateDnsZones", "privatelink.vaultcore.azure.net"),
            tagged("Microsoft.Network/networkInterfaces", "quovy-bridge-vault-pe.nic.1"),
            tagged("Microsoft.Network/privateDnsZones/virtualNetworkLinks", "privatelink.vaultcore.azure.net/quovy-bridge-link"),
            tagged("Microsoft.Network/privateEndpoints", "quovy-bridge-vault-pe"),
            *INSTALL_RESOURCES,
        ]
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            run_main(["uninstall"])
        deletes = self.deletes(fake)
        order = [
            "/rg/quovy-bridge-logs",
            "/rg/quovy-bridge-vault-pe",
            "/rg/privatelink.vaultcore.azure.net/quovy-bridge-link",
            "/rg/privatelink.vaultcore.azure.net",
        ]
        self.assertEqual([d for d in deletes if d in order], order)
        self.assertNotIn("/rg/quovy-bridge-vault-pe.nic.1", deletes)

    def test_environment_running_other_apps_is_refused(self):
        fake = FakeAzure([container_app()])
        fake.resources = INSTALL_RESOURCES
        fake.environment_apps = ["quovy-bridge", "ims-mock"]
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["uninstall"])
        self.assertIn("also runs ims-mock", str(caught.exception))
        self.assertEqual(self.deletes(fake), [])

    def test_tag_is_filtered_in_the_query_not_with_the_tag_flag(self):
        # az refuses '--tag' together with '--resource-group'.
        fake = FakeAzure([container_app()])
        fake.resources = INSTALL_RESOURCES
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            run_main(["uninstall"])
        listing = az_call(fake, "resource", "list")
        self.assertNotIn("--tag", listing)
        self.assertIn("tags.workload=='quovy-private-bridge'", arg_after(listing, "--query"))

    def with_registry_grants(self, fake):
        """The template's grants on a registry in another resource group, as the CLI lists them."""
        fake.resources = [
            *INSTALL_RESOURCES,
            tagged("Microsoft.ManagedIdentity/userAssignedIdentities", "quovy-bridge-import-identity"),
        ]
        acr_pull = {"id": f"{REGISTRY_ID}/providers/Microsoft.Authorization/roleAssignments/pull", "role": "AcrPull", "scope": REGISTRY_ID}
        importer = {
            "id": f"{REGISTRY_ID}/providers/Microsoft.Authorization/roleAssignments/import",
            "role": "Container Registry Data Importer and Data Reader",
            "scope": REGISTRY_ID,
        }
        fake.held_assignments = {"principal-quovy-bridge-identity": [acr_pull], "principal-quovy-bridge-import-identity": [importer]}
        return acr_pull["id"], importer["id"]

    def role_deletes(self, fake):
        return [arg_after(c, "--ids") for c in fake.az_calls if c[:3] == ["role", "assignment", "delete"]]

    def test_registry_grants_of_both_identities_go_before_the_identities(self):
        # The registry outlives the bridge; a grant left after its identity is deleted
        # shows as "Identity not found" and can only be removed by id.
        fake = FakeAzure([container_app()])
        acr_pull, importer = self.with_registry_grants(fake)
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            output = run_main(["uninstall"])
        self.assertEqual(sorted(self.role_deletes(fake)), sorted([acr_pull, importer]))
        listings = [c for c in fake.az_calls if c[:3] == ["role", "assignment", "list"]]
        self.assertEqual(
            sorted(arg_after(c, "--assignee-object-id") for c in listings),
            ["principal-quovy-bridge-identity", "principal-quovy-bridge-import-identity"],
        )
        self.assertTrue(all("--all" in c for c in listings))
        last_grant = max(i for i, c in enumerate(fake.az_calls) if c[:3] == ["role", "assignment", "delete"])
        first_identity = min(
            i for i, c in enumerate(fake.az_calls)
            if c[:2] == ["resource", "delete"] and arg_after(c, "--ids").endswith("identity")
        )
        self.assertLess(last_grant, first_identity)
        self.assertIn(f"AcrPull on {REGISTRY_ID}", output.split("Type the resource group")[0])

    def test_a_grant_it_may_not_delete_is_named_with_its_command_and_the_rest_still_goes(self):
        fake = FakeAzure([container_app()])
        acr_pull, importer = self.with_registry_grants(fake)
        fake.role_delete_failures = {
            acr_pull: "(AuthorizationFailed) The client does not have authorization to perform action "
            "'Microsoft.Authorization/roleAssignments/delete'"
        }
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            output = run_main(["uninstall"])
        self.assertIn(importer, self.role_deletes(fake))
        self.assertIn("/rg/quovy-bridge-identity", self.deletes(fake))
        self.assertIn("/rg/quovy-bridge-egress-ip", self.deletes(fake))
        self.assertIn("Microsoft.Authorization/roleAssignments/delete", output)
        self.assertIn(f"az role assignment delete --ids {acr_pull}", output)
        self.assertNotIn(f"--ids {importer}", output)

    def test_unreadable_grants_do_not_stop_the_uninstall_and_say_where_to_look(self):
        fake = FakeAzure([container_app()])
        acr_pull, _ = self.with_registry_grants(fake)
        fake.held_assignments["principal-quovy-bridge-import-identity"] = "(AuthorizationFailed) roleAssignments/read"
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            output = run_main(["uninstall"])
        self.assertEqual(self.role_deletes(fake), [acr_pull])
        self.assertIn("/rg/quovy-bridge-identity", self.deletes(fake))
        self.assertIn("roleAssignments/read", output)
        self.assertIn("Identity not found", output)

    def test_rerun_after_the_app_is_gone_cleans_up_with_the_group_named(self):
        fake = FakeAzure([])
        fake.resources = [tagged("Microsoft.KeyVault/vaults", "quovy-bridge-abc123")]
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            run_main(["uninstall", "-g", "rg-bridge"])
        self.assertEqual(self.deletes(fake), ["/rg/quovy-bridge-abc123"])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError):
            run_main(["uninstall"])


    def test_other_apps_are_read_in_the_named_subscription(self):
        # Without --subscription on the list, az reads the active subscription, finds no
        # environment there and lets the delete take the other app down.
        fake = FakeAzure([container_app()])
        fake.resources = INSTALL_RESOURCES
        fake.active_subscription = "another-subscription"
        fake.environment_apps = ["quovy-bridge", "ims-mock"]
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["uninstall", "--subscription", SUBSCRIPTION])
        self.assertIn("also runs ims-mock", str(caught.exception))
        self.assertEqual(arg_after(az_call(fake, "containerapp", "list", "--subscription", SUBSCRIPTION, "--environment"), "--subscription"), SUBSCRIPTION)
        self.assertEqual(self.deletes(fake), [])

    def test_az_resource_calls_name_the_subscription(self):
        # 'az resource' takes its token from the default tenant even with --ids, so the
        # purge-protection read failed with InvalidAuthenticationTokenTenant for a
        # subscription in another tenant, and each delete would fail the same way.
        fake = FakeAzure([container_app()])
        fake.resources = INSTALL_RESOURCES
        fake.active_subscription = "another-subscription"
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            run_main(["uninstall", "--subscription", SUBSCRIPTION])
        calls = [c for c in fake.az_calls if c[0] == "resource" and c[1] in ("show", "delete")]
        self.assertEqual({c[1] for c in calls}, {"show", "delete"})
        for call in calls:
            with self.subTest(call=call[:2]):
                self.assertEqual(arg_after(call, "--subscription"), SUBSCRIPTION)

    def test_rerun_after_a_failed_environment_delete_still_finds_the_subnet_in_your_network(self):
        fake = FakeAzure([container_app()])
        fake.resources = INSTALL_RESOURCES
        fake.delete_failures = {"/rg/quovy-bridge-environment": "Command failed: az resource delete\n(Conflict)"}
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["uninstall"])
        self.assertIn("Already deleted: quovy-bridge.", str(caught.exception))
        self.assertIn("`./bridgectl.py uninstall -g rg-bridge` again", str(caught.exception))
        fake.apps, fake.delete_failures, fake.az_calls = [], {}, []
        fake.resources = [r for r in INSTALL_RESOURCES if r["type"] != "Microsoft.App/containerApps"]
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            output = run_main(["uninstall", "-g", "rg-bridge"])
        self.assertEqual(arg_after(az_call(fake, "containerapp", "env", "show"), "--ids"), "/rg/quovy-bridge-environment")
        self.assertIn("/rg/quovy-bridge-environment", self.deletes(fake))
        self.assertIn(SUBNET_ID, self.deletes(fake))
        self.assertIn(SUBNET_ID, output.split("Type the resource group")[0])
        self.assertIn("\nDone.", output)

    def test_rerun_with_the_environment_gone_takes_the_subnets_from_the_deployment(self):
        fake = FakeAzure([])
        fake.resources = [tagged("Microsoft.Network/natGateways", "quovy-bridge-nat")]
        fake.deployments = [EXISTING_NETWORK_DEPLOYMENT]
        fake.subnets = ["default", "quovy-bridge-subnet", "quovy-bridge-vault-subnet"]
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            output = run_main(["uninstall", "-g", "rg-bridge"])
        self.assertEqual(self.deletes(fake), [VAULT_SUBNET, SUBNET_ID, "/rg/quovy-bridge-nat"])
        self.assertEqual(arg_after(az_call(fake, "network", "vnet", "show"), "--ids"), VNET_ID)
        self.assertIn("\nDone.", output)

    def test_rerun_with_only_the_subnets_left_still_deletes_them(self):
        fake = FakeAzure([])
        fake.deployments = [EXISTING_NETWORK_DEPLOYMENT]
        fake.subnets = ["default", "quovy-bridge-subnet"]
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            run_main(["uninstall", "-g", "rg-bridge"])
        self.assertEqual(self.deletes(fake), [SUBNET_ID])

    def test_rerun_skips_a_subnet_an_earlier_run_already_deleted(self):
        fake = FakeAzure([])
        fake.resources = [tagged("Microsoft.Network/publicIPAddresses", "quovy-bridge-egress-ip")]
        fake.deployments = [EXISTING_NETWORK_DEPLOYMENT]
        fake.subnets = ["default"]
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            run_main(["uninstall", "-g", "rg-bridge"])
        self.assertEqual(self.deletes(fake), ["/rg/quovy-bridge-egress-ip"])

    def test_rerun_with_no_trace_of_the_network_names_the_subnets_to_remove_and_does_not_say_done(self):
        fake = FakeAzure([])
        fake.resources = [tagged("Microsoft.KeyVault/vaults", "quovy-bridge-abc123")]
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            output = run_main(["uninstall", "-g", "rg-bridge"])
        self.assertEqual(self.deletes(fake), ["/rg/quovy-bridge-abc123"])
        self.assertIn("no deployment of the bridge template left", output)
        self.assertIn("<baseName>-subnet and <baseName>-vault-subnet", output.split("Type the resource group")[0])
        self.assertIn("Finished, except what is listed above as not deleted", output)
        self.assertNotIn("Done.", output)

    def test_plan_only_reads(self):
        fake = FakeAzure([container_app()])
        fake.resources = INSTALL_RESOURCES
        fake.subnets = ["default", "quovy-bridge-subnet", "quovy-bridge-vault-subnet"]
        args = bridgectl.build_parser().parse_args(["uninstall"])
        with fake_azure(fake):
            plan = uninstall.plan_uninstall(args)
        self.assertEqual(plan["resourceGroup"], "rg-bridge")
        self.assertEqual(plan["subnets"], [VAULT_SUBNET, SUBNET_ID])
        self.assertIsNone(plan["vnet"])
        self.assertEqual(plan["byHand"], [])
        writes = [c for c in fake.az_calls if {"delete", "purge"} & set(c[:4])]
        self.assertEqual(writes, [])

    def test_a_discovery_failure_other_than_not_found_stops_before_any_read_of_the_group(self):
        fake = FakeAzure([container_app()])
        fake.resources = INSTALL_RESOURCES
        failure = bridgectl.BridgectlError("Command failed: az containerapp list\nAADSTS700082: The refresh token has expired")
        with fake_azure(fake), mock.patch.object(discovery, "installation", side_effect=failure), self.assertRaises(
            bridgectl.BridgectlError
        ) as caught:
            run_main(["uninstall", "-g", "rg-bridge"])
        self.assertIn("AADSTS700082", str(caught.exception))
        self.assertIn("Nothing was deleted.", str(caught.exception))
        self.assertEqual([c for c in fake.az_calls if c[:2] == ["resource", "list"]], [])

    def broken_app(self):
        """A tagged app a bad redeploy left without its bridge container."""
        app = container_app()
        app["properties"]["template"]["containers"][0]["name"] = "app"
        return app

    def test_an_app_without_the_bridge_container_is_deleted_with_the_group_named(self):
        fake = FakeAzure([self.broken_app()])
        fake.resources = INSTALL_RESOURCES
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            output = run_main(["uninstall", "-g", "rg-bridge"])
        self.assertIn("/rg/quovy-bridge", self.deletes(fake))
        self.assertIn(SUBNET_ID, self.deletes(fake))
        self.assertIn("\nDone.", output)

    def test_an_app_without_the_bridge_container_and_no_group_says_how_to_delete_it(self):
        fake = FakeAzure([self.broken_app()])
        fake.resources = INSTALL_RESOURCES
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["uninstall"])
        self.assertIn("has no container named quovy-bridge", str(caught.exception))
        self.assertIn("To delete it anyway: re-run with the resource group", str(caught.exception))
        self.assertEqual(self.deletes(fake), [])

    def test_not_found_without_the_group_says_to_name_it(self):
        fake = FakeAzure([])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["uninstall"])
        self.assertIn("`./bridgectl.py uninstall -g <resource group>`", str(caught.exception))

    def with_connected_target(self, fake, network_resources=()):
        """tools/connect_targets.py's endpoint and zone for one target, beside a full install."""
        fake.resources = [
            *INSTALL_RESOURCES,
            *network_resources,
            tagged("Microsoft.Network/privateEndpoints", "pe-files"),
            tagged("Microsoft.Network/privateDnsZones", "privatelink.file.core.windows.net"),
        ]

    def test_connect_targets_subnet_in_the_template_network_no_longer_keeps_the_network(self):
        fake = FakeAzure([container_app()])
        self.with_connected_target(fake, [tagged("Microsoft.Network/virtualNetworks", "quovy-bridge-vnet")])
        fake.subnets = ["quovy-bridge-subnet", "quovy-bridge-vault-subnet", "private-endpoints"]
        fake.subnet_endpoints = {"private-endpoints": ["/RG/pe-files"]}
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            output = run_main(["uninstall"])
        deletes = self.deletes(fake)
        self.assertEqual(deletes[-1], "/rg/quovy-bridge-vnet")
        self.assertLess(deletes.index("/rg/pe-files"), deletes.index("/rg/quovy-bridge-vnet"))
        self.assertNotIn("is kept", output)

    def test_connect_targets_subnet_holding_another_endpoint_keeps_the_network(self):
        fake = FakeAzure([container_app()])
        self.with_connected_target(fake, [tagged("Microsoft.Network/virtualNetworks", "quovy-bridge-vnet")])
        fake.subnets = ["quovy-bridge-subnet", "quovy-bridge-vault-subnet", "private-endpoints"]
        fake.subnet_endpoints = {"private-endpoints": ["/rg/pe-files", "/other/pe-theirs"]}
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            output = run_main(["uninstall"])
        self.assertNotIn("/rg/quovy-bridge-vnet", self.deletes(fake))
        self.assertNotIn(ENDPOINT_SUBNET.replace(VNET_ID, "/rg/quovy-bridge-vnet"), self.deletes(fake))
        self.assertIn("holds subnet(s) private-endpoints", output)

    def test_connect_targets_subnet_in_your_network_is_named_not_deleted(self):
        # connect_targets.py reuses a private-endpoints subnet it finds, so one in your
        # network may be yours (with your NSG or route table) even when it holds only ours.
        fake = FakeAzure([container_app()])
        self.with_connected_target(fake)
        fake.subnets = ["default", "quovy-bridge-subnet", "private-endpoints"]
        fake.subnet_endpoints = {"private-endpoints": ["/rg/pe-files"]}
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            output = run_main(["uninstall"])
        self.assertIn("/rg/pe-files", self.deletes(fake))
        self.assertNotIn(ENDPOINT_SUBNET, self.deletes(fake))
        self.assertIn(f"az network vnet subnet delete --ids {ENDPOINT_SUBNET}", output.split("Type the resource group")[0])
        self.assertIn("Finished, except what is listed above as not deleted.", output)

    def test_an_unrelated_endpoints_subnet_in_your_network_is_not_mentioned(self):
        for held in ([], ["/other/pe-theirs"]):
            fake = FakeAzure([container_app()])
            self.with_connected_target(fake)
            fake.subnets = ["default", "quovy-bridge-subnet", "private-endpoints"]
            fake.subnet_endpoints = {"private-endpoints": held}
            with self.subTest(held=held), fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
                output = run_main(["uninstall"])
                self.assertNotIn(ENDPOINT_SUBNET, self.deletes(fake))
                self.assertNotIn(ENDPOINT_SUBNET, output)
                self.assertIn("\nDone.", output)

    def test_rerun_whose_network_cannot_be_read_still_deletes_the_rest_and_names_the_subnets(self):
        fake = FakeAzure([])
        fake.resources = [tagged("Microsoft.Network/natGateways", "quovy-bridge-nat")]
        fake.deployments = [EXISTING_NETWORK_DEPLOYMENT]
        fake.vnet_read_failure = "Command failed: az network vnet show\n(ResourceNotFound)"
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            output = run_main(["uninstall", "-g", "rg-bridge"])
        self.assertEqual(self.deletes(fake), ["/rg/quovy-bridge-nat"])
        self.assertIn("(ResourceNotFound)", output)
        self.assertIn(f"az network vnet subnet delete --ids {SUBNET_ID} (and {VAULT_SUBNET} if it exists)", output)
        self.assertNotIn("Done.", output)

    def test_connect_targets_default_subnet_is_the_one_uninstall_recognises(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
        import connect_targets

        self.assertEqual(connect_targets.DEFAULT_SUBNET, uninstall.ENDPOINT_SUBNET)

    def test_customer_sentinel_workspace_in_same_or_different_rg_is_never_deleted(self):
        # Different RG / subscription: never in rg-bridge's tagged resources, so never deleted.
        sentinel_other_rg = "/subscriptions/sec-sub/resourceGroups/rg-sec/providers/Microsoft.OperationalInsights/workspaces/sentinel-ws"
        fake = FakeAzure([container_app()])
        fake.resources = [r for r in INSTALL_RESOURCES if r["type"] != "Microsoft.OperationalInsights/workspaces"]
        fake.diagnostic_workspace = sentinel_other_rg
        with fake_azure(fake), mock.patch("builtins.input", return_value="rg-bridge"):
            run_main(["uninstall"])
        self.assertNotIn(sentinel_other_rg, self.deletes(fake))
        self.assertFalse(any("sentinel-ws" in d for d in self.deletes(fake)))

        # Same RG, even if mistakenly tagged with workload=quovy-private-bridge: name != <baseName>-logs, so excluded.
        sentinel_same_rg = tagged("Microsoft.OperationalInsights/workspaces", "sentinel-ws")
        fake_same = FakeAzure([container_app()])
        fake_same.resources = [*fake.resources, sentinel_same_rg]
        with fake_azure(fake_same), mock.patch("builtins.input", return_value="rg-bridge"):
            output = run_main(["uninstall"])
        self.assertNotIn("/rg/sentinel-ws", self.deletes(fake_same))
        self.assertNotIn("sentinel-ws", output)

        # Same RG without workload tag is also rejected by the guard directly.
        untagged = {"id": "/rg/quovy-bridge-logs", "type": "Microsoft.OperationalInsights/workspaces", "name": "quovy-bridge-logs", "tags": {}}
        self.assertTrue(uninstall.is_external_workspace(untagged, "quovy-bridge"))
        self.assertFalse(uninstall.is_external_workspace(tagged("Microsoft.OperationalInsights/workspaces", "quovy-bridge-logs"), "quovy-bridge"))

if __name__ == "__main__":
    unittest.main()
