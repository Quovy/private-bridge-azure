"""Unit tests for bridgectl_lib/redeployment.py with every Azure call stubbed."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bridgectl_fakes import (
    DIGEST,
    IMAGE_A,
    JOB_IMAGE,
    REGISTRY_ID,
    SUBNET_ID,
    SUBSCRIPTION,
    FakeAzure,
    arg_after,
    az_call,
    container_app,
    fake_azure,
    import_job,
    run_main,
    with_agent,
    with_quovy_agent,
)
from bridgectl_names import bridgectl

from bridgectl_lib import azure, constants, prompts


def deployment(name, timestamp, parameters, outputs=True):
    return {
        "name": name,
        "timestamp": timestamp,
        "parameters": {k: {"type": "String", "value": v} for k, v in parameters.items()},
        "outputs": {"containerAppName": {"value": "quovy-bridge"}} if outputs else {},
    }


class RedeployTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        template = Path(self.directory.name) / "main.json"
        template.write_text("{}")
        patcher = mock.patch.object(constants, "TEMPLATE_PATH", template)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.template = template

    def test_reruns_the_latest_bridge_deployment_with_key_stored_from_the_tag(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.deployments = [
            deployment("older", "2026-10-01T00:00:00Z", {"containerImage": "old", "keyStored": False, "replicas": 2}),
            deployment("newer", "2026-10-20T00:00:00Z", {"containerImage": "contosoacr.azurecr.io/quovy-bridge@" + DIGEST, "keyStored": False, "allowedAddresses": ["https://a"]}),
        ]
        with fake_azure(fake), mock.patch("builtins.input", return_value="yes") as asked:
            output = run_main(["redeploy"])
        self.assertIn("deployment newer", output)
        what_if = az_call(fake, "deployment", "group", "what-if")
        create = az_call(fake, "deployment", "group", "create")
        self.assertLess(fake.az_calls.index(what_if), fake.az_calls.index(create))
        self.assertEqual(arg_after(what_if, "--template-file"), str(self.template))
        parameters_arg = arg_after(create, "--parameters")
        self.assertTrue(parameters_arg.startswith("@"))
        # The file is gone with the temp dir; the values are what the printed summary shows.
        self.assertIn('keyStored                    true', output)
        self.assertIn('["https://ims.internal.example.com", "rdp://desk-1.corp.internal"]', output)
        self.assertNotIn('"https://a"', output)
        self.assertIn("what-if output", output)
        self.assertTrue(arg_after(create, "--name").startswith("bridgectl-redeploy-"))
        self.assertIn("yes", asked.call_args.args[0])
        self.assertNotIn("still parked", output)

    def tagged_fake(self, before, after):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.deployments = [deployment("newer", "2026-10-20T00:00:00Z", {"replicas": 2})]
        fake.resources = [{"id": rid, "name": rid.rsplit("/", 1)[-1], "tags": tags} for rid, tags in before.items()]
        fake.resources_after_deploy = [{"id": rid, "name": rid.rsplit("/", 1)[-1], "tags": tags} for rid, tags in after.items()]
        return fake

    def tag_updates(self, fake):
        return [call for call in fake.az_calls if call[:2] == ["tag", "update"]]

    def test_puts_back_the_tags_the_deployment_dropped(self):
        # A deployment PUT replaces each resource's whole tag set (measured 2026-11-02 on a throwaway install).
        app, vault = "/subscriptions/s/rg/app", "/subscriptions/s/rg/vault"
        fake = self.tagged_fake(
            {
                app: {"workload": "quovy-private-bridge", "costCenter": "cc-42"},
                vault: {"workload": "quovy-private-bridge", "owner": "ops team"},
            },
            {app: {"workload": "quovy-private-bridge"}, vault: {"workload": "quovy-private-bridge"}},
        )
        with fake_azure(fake), mock.patch("builtins.input", return_value="yes"):
            output = run_main(["redeploy"])
        updates = self.tag_updates(fake)
        self.assertEqual([arg_after(call, "--resource-id") for call in updates], [app, vault])
        self.assertEqual(arg_after(updates[0], "--tags"), "costCenter=cc-42")
        self.assertEqual(arg_after(updates[1], "--tags"), "owner=ops team")
        self.assertTrue(all(arg_after(call, "--operation") == "Merge" for call in updates))
        create = az_call(fake, "deployment", "group", "create")
        self.assertLess(fake.az_calls.index(create), fake.az_calls.index(updates[0]))
        self.assertIn("costCenter", output)

    def test_never_overwrites_a_tag_the_template_sets(self):
        app = "/subscriptions/s/rg/app"
        fake = self.tagged_fake(
            {app: {"workload": "quovy-private-bridge", "keyStored": "false"}},
            {app: {"workload": "quovy-private-bridge", "keyStored": "true"}},
        )
        with fake_azure(fake), mock.patch("builtins.input", return_value="yes"):
            run_main(["redeploy"])
        self.assertEqual(self.tag_updates(fake), [])

    def test_failed_tag_restore_names_the_command_to_rerun(self):
        app = "/subscriptions/s/rg/app"
        fake = self.tagged_fake(
            {app: {"workload": "quovy-private-bridge", "costCenter": "cc-42"}},
            {app: {"workload": "quovy-private-bridge"}},
        )
        with fake_azure(fake), mock.patch("builtins.input", return_value="yes"):
            answer = azure.run_az

            def refuse(args, allow_failure=False):
                if args[:2] == ["tag", "update"]:
                    raise bridgectl.BridgectlError("AuthorizationFailed")
                return answer(args, allow_failure)

            with mock.patch.object(azure, "run_az", refuse), self.assertRaises(bridgectl.BridgectlError) as caught:
                run_main(["redeploy"])
        message = str(caught.exception)
        self.assertIn("Redeployed", message)
        self.assertIn(f"az tag update --resource-id {app} --operation Merge --tags costCenter=cc-42", message)

    def test_resource_tags_carry_each_resources_customer_tags_by_name(self):
        # The deployment re-applies the customer's tags itself (no window, a deny-on-missing-tag
        # policy passes), so the template keys are stripped and only the customer's ride along.
        app, vault = "/subscriptions/s/rg/quovy-bridge", "/subscriptions/s/rg/quovy-bridge-abc123"
        fake = self.tagged_fake(
            {
                app: {"workload": "quovy-private-bridge", "keyStored": "true", "replicas": "2", "costCenter": "cc-42"},
                vault: {"workload": "quovy-private-bridge", "owner": "ops team"},
            },
            {},  # unused: a happy-path deployment keeps every tag, so nothing is dropped
        )
        fake.resources_after_deploy = fake.resources
        with fake_azure(fake), mock.patch("builtins.input", return_value="yes"):
            run_main(["redeploy"])
        self.assertEqual(
            fake.parameters_seen["parameters"]["resourceTags"],
            {"value": {"quovy-bridge": {"costCenter": "cc-42"}, "quovy-bridge-abc123": {"owner": "ops team"}}},
        )
        # resourceTags carried them, so the backstop finds nothing to put back.
        self.assertEqual(self.tag_updates(fake), [])

    NETWORK = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-network/providers/Microsoft.Network"
    VAULT_SUBNET_ID = SUBNET_ID.replace("/quovy-bridge-subnet", "/quovy-bridge-vault-subnet")

    def redeploy_with_subnets(self, attachments, last_parameters=None):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.deployments = [deployment("only", "2026-10-20T00:00:00Z", last_parameters or {})]
        fake.subnet_attachments = attachments
        with fake_azure(fake), mock.patch("builtins.input", return_value="yes"):
            run_main(["redeploy"])
        return fake, fake.parameters_seen["parameters"]

    def test_keeps_the_network_security_group_on_the_bridge_subnet_now(self):
        # The subnet PUT detaches any group it does not name. One attached by hand after the
        # deployment is in no deployment record, so the subnet itself is the source.
        nsg = f"{self.NETWORK}/networkSecurityGroups/subnet-policy"
        fake, parameters = self.redeploy_with_subnets(
            {"quovy-bridge-subnet": {"networkSecurityGroup": nsg}}, {"networkSecurityGroupId": ""}
        )
        self.assertEqual(parameters["networkSecurityGroupId"], {"value": nsg})
        self.assertEqual(arg_after(az_call(fake, "network", "vnet", "subnet", "show"), "--ids"), SUBNET_ID)

    def test_keeps_the_route_table_and_service_endpoints_on_the_bridge_subnet_now(self):
        # A route table sending egress through the customer's firewall, attached by hand: a redeploy
        # that dropped it would send the bridge straight out.
        route_table = f"{self.NETWORK}/routeTables/to-firewall"
        endpoints = [
            {"service": "Microsoft.Storage", "locations": ["eastus2", "centralus"], "provisioningState": "Succeeded"},
            {"service": "Microsoft.KeyVault", "locations": ["*"], "provisioningState": "Succeeded"},
        ]
        _, parameters = self.redeploy_with_subnets(
            {"quovy-bridge-subnet": {"routeTable": route_table, "serviceEndpoints": endpoints}}
        )
        self.assertEqual(parameters["routeTableId"], {"value": route_table})
        # provisioningState is read-only, so it is not sent back.
        self.assertEqual(
            parameters["serviceEndpoints"],
            {"value": [
                {"service": "Microsoft.Storage", "locations": ["eastus2", "centralus"]},
                {"service": "Microsoft.KeyVault", "locations": ["*"]},
            ]},
        )

    def test_keeps_the_network_security_group_on_the_vault_subnet_now(self):
        nsg = f"{self.NETWORK}/networkSecurityGroups/endpoint-policy"
        fake, parameters = self.redeploy_with_subnets(
            {"quovy-bridge-vault-subnet": {"networkSecurityGroup": nsg}}, {"keyVaultPrivateEndpoint": True}
        )
        self.assertEqual(parameters["keyVaultSubnetNetworkSecurityGroupId"], {"value": nsg})
        shown = [arg_after(c, "--ids") for c in fake.az_calls if c[:4] == ["network", "vnet", "subnet", "show"]]
        self.assertEqual(shown, [SUBNET_ID, self.VAULT_SUBNET_ID])

    def test_keeps_the_route_table_and_service_endpoints_on_the_vault_subnet_now(self):
        route_table = f"{self.NETWORK}/routeTables/endpoint-policy"
        endpoints = [{"service": "Microsoft.KeyVault", "locations": ["*"], "provisioningState": "Succeeded"}]
        _, parameters = self.redeploy_with_subnets(
            {"quovy-bridge-vault-subnet": {"routeTable": route_table, "serviceEndpoints": endpoints}}, {"keyVaultPrivateEndpoint": True}
        )
        self.assertEqual(parameters["keyVaultSubnetRouteTableId"], {"value": route_table})
        self.assertEqual(parameters["keyVaultSubnetServiceEndpoints"], {"value": [{"service": "Microsoft.KeyVault", "locations": ["*"]}]})

    def test_keeps_a_customer_nat_gateway_on_the_bridge_subnet_now(self):
        # Their egress path: a redeploy that sent natGateway null would detach it.
        gateway = f"{self.NETWORK}/natGateways/hub-egress"
        _, parameters = self.redeploy_with_subnets({"quovy-bridge-subnet": {"natGateway": gateway}}, {"staticEgressIp": False})
        self.assertEqual(parameters["natGatewayId"], {"value": gateway})

    def test_the_template_nat_gateway_is_not_passed_back(self):
        # With staticEgressIp the gateway on the subnet is the template's own; passing it too is a fail().
        gateway = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-bridge/providers/Microsoft.Network/natGateways/quovy-bridge-nat"
        _, parameters = self.redeploy_with_subnets({"quovy-bridge-subnet": {"natGateway": gateway}}, {"staticEgressIp": True})
        self.assertEqual(parameters["natGatewayId"], {"value": ""})
        self.assertEqual(parameters["staticEgressIp"], {"value": True})

    def test_a_customer_gateway_beside_static_egress_stops_the_redeploy(self):
        # Attached by hand after a staticEgressIp install: the template would swap it back to its own.
        # Same name in another group is still not the template's.
        for gateway in (f"{self.NETWORK}/natGateways/hub-egress", f"{self.NETWORK}/natGateways/quovy-bridge-nat"):
            with self.subTest(gateway=gateway):
                fake = FakeAzure([container_app(key_stored=True)])
                fake.deployments = [deployment("only", "2026-10-20T00:00:00Z", {"staticEgressIp": True})]
                fake.subnet_attachments = {"quovy-bridge-subnet": {"natGateway": gateway}}
                with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
                    run_main(["redeploy"])
                self.assertIn(f"natGatewayId {gateway}", str(caught.exception))
                self.assertFalse([c for c in fake.az_calls if c[:3] == ["deployment", "group", "what-if"]])

    def test_bare_subnets_pass_nothing_attached(self):
        # Removed by hand since the last deployment stays removed; without the private endpoint
        # there is no vault subnet to read.
        old = f"{self.NETWORK}/networkSecurityGroups/old"
        fake, parameters = self.redeploy_with_subnets(
            {},
            {
                "networkSecurityGroupId": old,
                "routeTableId": f"{self.NETWORK}/routeTables/old",
                "serviceEndpoints": [{"service": "Microsoft.Storage"}],
                "keyVaultSubnetNetworkSecurityGroupId": old,
                "natGatewayId": f"{self.NETWORK}/natGateways/old",
            },
        )
        for name, empty in (
            ("networkSecurityGroupId", ""), ("routeTableId", ""), ("serviceEndpoints", []), ("natGatewayId", ""),
            ("keyVaultSubnetNetworkSecurityGroupId", ""), ("keyVaultSubnetRouteTableId", ""), ("keyVaultSubnetServiceEndpoints", []),
        ):
            with self.subTest(parameter=name):
                self.assertEqual(parameters[name], {"value": empty})
        self.assertEqual(len([c for c in fake.az_calls if c[:4] == ["network", "vnet", "subnet", "show"]]), 1)

    def test_an_empty_or_missing_vault_subnet_passes_no_group(self):
        # Missing: deleted by hand, and this deployment recreates it; nothing on it to keep.
        for attachments in ({"quovy-bridge-vault-subnet": {}}, {}):
            with self.subTest(vault_subnet=attachments):
                fake, parameters = self.redeploy_with_subnets(attachments, {"keyVaultPrivateEndpoint": True})
                self.assertEqual(parameters["keyVaultSubnetNetworkSecurityGroupId"], {"value": ""})
                self.assertIn(self.VAULT_SUBNET_ID, [arg_after(c, "--ids") for c in fake.az_calls if c[:4] == ["network", "vnet", "subnet", "show"]])

    def test_an_unreadable_vault_subnet_stops_the_redeploy(self):
        # A failed read must not pass as nothing attached: the redeploy would detach the group.
        fake = FakeAzure([container_app(key_stored=True)])
        fake.deployments = [deployment("only", "2026-10-20T00:00:00Z", {"keyVaultPrivateEndpoint": True})]
        fake.subnet_read_failures = {"quovy-bridge-vault-subnet": "ERROR: (AuthorizationFailed) The client does not have authorization"}
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["redeploy"])
        self.assertIn("AuthorizationFailed", str(caught.exception))
        self.assertFalse([c for c in fake.az_calls if c[:3] == ["deployment", "group", "what-if"]])

    def test_resource_tags_default_empty_without_customer_tags(self):
        record = bridgectl.install_record(container_app(key_stored=True))
        parameters = bridgectl.redeploy_parameters({"parameters": {}}, record)["parameters"]
        self.assertEqual(parameters["resourceTags"], {"value": {}})

    def test_never_replays_the_bridge_key(self):
        # History keeps a secure parameter as its type alone; the key stays in the
        # vault and keyStored, read from the tag, keeps it attached.
        record = bridgectl.install_record(container_app(key_stored=True))
        history = {
            "parameters": {
                "bridgeKey": {"type": "SecureString"},
                "keyStored": {"type": "Bool", "value": False},
                "containerImage": {"type": "String", "value": "x"},
            }
        }
        parameters = bridgectl.redeploy_parameters(history, record)["parameters"]
        self.assertNotIn("bridgeKey", parameters)
        self.assertEqual(parameters["keyStored"], {"value": True})

    def test_declining_runs_what_if_but_not_create(self):
        fake = FakeAzure([container_app()])
        fake.deployments = [deployment("only", "2026-10-20T00:00:00Z", {"containerImage": "x"})]
        with fake_azure(fake), mock.patch("builtins.input", return_value="no"), self.assertRaises(bridgectl.BridgectlError):
            run_main(["redeploy"])
        heads = [tuple(c[:3]) for c in fake.az_calls if c[:2] == ["deployment", "group"]]
        self.assertEqual(heads, [("deployment", "group", "list"), ("deployment", "group", "what-if")])

    def test_no_bridge_deployment_is_explained(self):
        fake = FakeAzure([container_app()])
        fake.deployments = []
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["redeploy"])
        self.assertIn("no successful deployment", str(caught.exception))

    def test_missing_template_is_explained_before_any_azure_call(self):
        fake = FakeAzure([container_app()])
        with mock.patch.object(constants, "TEMPLATE_PATH", Path(self.directory.name) / "missing.json"), fake_azure(fake), self.assertRaises(
            bridgectl.BridgectlError
        ) as caught:
            run_main(["redeploy"])
        self.assertIn("release zip", str(caught.exception))
        self.assertEqual(fake.az_calls, [])

    def test_health_port_comes_from_the_installation_not_the_template_default(self):
        # A deployment made before healthPort existed must not switch the probe on
        # against an image that may predate /healthz.
        fake = FakeAzure([container_app(key_stored=True)])
        fake.deployments = [deployment("only", "2026-10-20T00:00:00Z", {"containerImage": "x"})]
        with fake_azure(fake), mock.patch("builtins.input", return_value="yes"):
            output = run_main(["redeploy"])
        self.assertIn("healthPort                   0", output)
        self.assertNotIn("liveness probe is on", output)

    def test_without_a_terminal_yes_is_read_from_stdin(self):
        for stdin, deploys in (("yes\n", True), ("", False)):
            fake = FakeAzure([container_app(key_stored=True)])
            fake.deployments = [deployment("only", "2026-10-20T00:00:00Z", {"containerImage": "x"})]
            with self.subTest(stdin=stdin), fake_azure(fake), mock.patch.object(prompts, "stdin_is_terminal", return_value=False
            ), mock.patch.object(sys, "stdin", io.StringIO(stdin)), mock.patch.object(
                sys, "argv", ["bridgectl.py", "redeploy"]
            ), mock.patch("builtins.input", side_effect=AssertionError("input() raises EOFError without a terminal")):
                if deploys:
                    run_main(["redeploy"])
                else:
                    with self.assertRaises(bridgectl.BridgectlError) as caught:
                        run_main(["redeploy"])
                    self.assertIn("echo yes | python3 bridgectl.py redeploy", str(caught.exception))
            created = [c for c in fake.az_calls if c[:3] == ["deployment", "group", "create"]]
            self.assertEqual(bool(created), deploys)

    def test_health_port_is_carried_from_the_running_app(self):
        fake = FakeAzure([container_app(key_stored=True, health_port=9090)])
        fake.deployments = [deployment("only", "2026-10-20T00:00:00Z", {"containerImage": "x", "healthPort": 8080})]
        with fake_azure(fake), mock.patch("builtins.input", return_value="yes"):
            output = run_main(["redeploy"])
        self.assertIn("healthPort                   9090", output)

    def test_health_port_flag_turns_the_probe_on_and_warns_about_old_images(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.deployments = [deployment("only", "2026-10-20T00:00:00Z", {"containerImage": "x"})]
        with fake_azure(fake), mock.patch("builtins.input", return_value="yes"):
            output = run_main(["redeploy", "--health-port", "8080"])
        self.assertIn("healthPort                   8080", output)
        self.assertIn("older than 0.7.0", output)

    def test_health_port_flag_rejects_a_non_port(self):
        for value in ("70000", "-1", "http"):
            with self.subTest(value=value), self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                bridgectl.build_parser().parse_args(["redeploy", "--health-port", value])

    def test_parked_install_is_told_to_set_the_key(self):
        fake = FakeAzure([container_app()])
        fake.deployments = [deployment("only", "2026-10-20T00:00:00Z", {"containerImage": "x", "keyStored": True})]
        with fake_azure(fake), mock.patch("builtins.input", return_value="yes"):
            output = run_main(["redeploy"])
        self.assertIn("keyStored                    false", output)
        self.assertIn("still parked", output)

    def test_allowlist_and_image_come_from_the_installation(self):
        # allow and upgrade (or the import job) change the app after the deployment; replaying
        # the deployment's values would silently drop addresses and roll the image back.
        installed = "contosoacr.azurecr.io/quovy-bridge@" + DIGEST
        record = bridgectl.install_record(
            container_app(key_stored=True, image=installed, allowed="https://ims.internal.example.com,kv://kv-contoso/desk-1")
        )
        history = {
            "parameters": {
                "allowedAddresses": {"type": "Array", "value": ["https://ims.internal.example.com"]},
                "containerImage": {"type": "String", "value": IMAGE_A},
            }
        }
        parameters = bridgectl.redeploy_parameters(history, record)["parameters"]
        self.assertEqual(parameters["allowedAddresses"], {"value": ["https://ims.internal.example.com", "kv://kv-contoso/desk-1"]})
        self.assertEqual(parameters["containerImage"], {"value": installed})

    def test_identity_scopes_set_by_the_command_survive_a_redeploy(self):
        # The wizard's value sits in the deployment; replaying it would drop the API the customer added since.
        api, scope = "https://ims.internal.example.com", "api://ims/.default"
        app = container_app(key_stored=True)
        fake = FakeAzure([app])
        with fake_azure(fake):
            run_main(["identity-scope", "add", api, "--scope", scope])
        patch = next(r for r in fake.requests if r[0] == "PATCH")[2]
        app["properties"]["template"]["containers"] = patch["properties"]["template"]["containers"]
        history = {"parameters": {"azureIdentityScopes": {"type": "String", "value": ""}}}
        parameters = bridgectl.redeploy_parameters(history, bridgectl.install_record(app))["parameters"]
        self.assertEqual(json.loads(parameters["azureIdentityScopes"]["value"]), {api: scope})

    def test_identity_scopes_removed_by_the_command_stay_removed_after_a_redeploy(self):
        record = bridgectl.install_record(container_app(key_stored=True))
        history = {"parameters": {"azureIdentityScopes": {"type": "String", "value": '{"https://old.example.com":"api://old/.default"}'}}}
        self.assertEqual(bridgectl.redeploy_parameters(history, record)["parameters"]["azureIdentityScopes"], {"value": ""})

    def test_an_empty_allowlist_is_replayed_as_empty_list(self):
        # Bridge 0.11.6+ connects idle with an empty allowlist; redeploy must keep [] rather than
        # replaying the previous deployment's addresses.
        fake = FakeAzure([container_app(key_stored=True, allowed="")])
        fake.deployments = [deployment("only", "2026-10-20T00:00:00Z", {"containerImage": "x", "allowedAddresses": ["https://a"]})]
        with fake_azure(fake), mock.patch("builtins.input", return_value="yes"):
            output = run_main(["redeploy"])
        self.assertIn("allowedAddresses             []", output)
        self.assertNotIn('"https://a"', output)
        self.assertTrue([c for c in fake.az_calls if c[:3] == ["deployment", "group", "create"]])

    # Template parameters a redeploy replays from the last deployment: nothing in bridgectl changes them
    # afterwards. One that a command does change belongs in redeploy_parameters, or a redeploy undoes it.
    FROM_DEPLOYMENT = frozenset({
        "allowUnpinnedImage", "baseName", "bridgeSubnetPrefix", "containerRegistryResourceId",
        "customCaCertificate", "enablePurgeProtection", "httpsProxy", "keyVaultPrivateEndpoint", "keyVaultSubnetPrefix",
        "location", "logAnalyticsWorkspaceResourceId", "logRetentionDays", "networkMode", "noProxy", "pullTokenExpiry",
        "quovyApiUrl", "releaseRepository", "releaseTag", "replicas", "staticEgressIp", "virtualNetworkResourceId",
        "vnetAddressPrefix",
    })
    # Secure, so deployment history holds no value to replay; given only with a new key or token.
    NEVER_REPLAYED = frozenset({"bridgeKey", "pullToken"})

    def test_every_template_parameter_has_a_redeploy_source(self):
        template = json.loads((Path(__file__).resolve().parents[1] / "infra" / "main.json").read_text())
        from_installation = set()
        for app in (with_agent(container_app(key_stored=True)), with_quovy_agent(container_app(key_stored=True))):
            record = bridgectl.install_record(app)
            from_installation |= set(bridgectl.redeploy_parameters({"parameters": {}}, record, job=import_job())["parameters"])
        self.assertEqual(from_installation & self.FROM_DEPLOYMENT, set())
        unclassified = set(template["parameters"]) - from_installation - self.FROM_DEPLOYMENT - self.NEVER_REPLAYED
        self.assertEqual(sorted(unclassified), [], "decide where a redeploy takes each new parameter from")
        self.assertEqual(sorted((from_installation | self.FROM_DEPLOYMENT | self.NEVER_REPLAYED) - set(template["parameters"])), [])

    def test_replays_log_analytics_workspace_id_from_deployment_history(self):
        sentinel_ws = "/subscriptions/sec-sub/resourceGroups/rg-sec/providers/Microsoft.OperationalInsights/workspaces/sentinel-ws"
        fake = FakeAzure([container_app(key_stored=True)])
        fake.deployments = [deployment("only", "2026-10-20T00:00:00Z", {"logAnalyticsWorkspaceResourceId": sentinel_ws})]
        with fake_azure(fake), mock.patch("builtins.input", return_value="yes"):
            run_main(["redeploy"])
        self.assertEqual(fake.parameters_seen["parameters"]["logAnalyticsWorkspaceResourceId"], {"value": sentinel_ws})

    def test_discovers_external_diagnostic_workspace_when_deployment_predates_the_parameter(self):
        sentinel_ws = "/subscriptions/sec-sub/resourceGroups/rg-sec/providers/Microsoft.OperationalInsights/workspaces/sentinel-ws"
        fake = FakeAzure([container_app(key_stored=True)])
        fake.deployments = [deployment("only", "2026-10-20T00:00:00Z", {"replicas": 2})]
        fake.diagnostic_workspace = sentinel_ws
        with fake_azure(fake), mock.patch("builtins.input", return_value="yes"):
            run_main(["redeploy"])
        self.assertEqual(fake.parameters_seen["parameters"]["logAnalyticsWorkspaceResourceId"], {"value": sentinel_ws})

    def test_does_not_pass_the_templates_own_workspace_as_external_on_redeploy(self):
        own_ws = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-bridge/providers/Microsoft.OperationalInsights/workspaces/quovy-bridge-logs"
        fake = FakeAzure([container_app(key_stored=True)])
        fake.deployments = [deployment("only", "2026-10-20T00:00:00Z", {"replicas": 2})]
        fake.diagnostic_workspace = own_ws
        with fake_azure(fake), mock.patch("builtins.input", return_value="yes"):
            run_main(["redeploy"])
        self.assertNotIn("logAnalyticsWorkspaceResourceId", fake.parameters_seen["parameters"])

    def test_sentinel_settings_on_the_running_app_survive_redeploy(self):
        endpoint = "https://dce-quovy-1234.eastus2-1.ingest.monitor.azure.com"
        dcr_id = "dcr-" + "a" * 32
        dcr_res_id = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-sec/providers/Microsoft.Insights/dataCollectionRules/dcr-quovy"
        app = container_app(key_stored=True)
        app["properties"]["template"]["containers"][0]["env"].extend([
            {"name": "BRIDGE_SENTINEL_ENDPOINT", "value": endpoint},
            {"name": "BRIDGE_SENTINEL_DCR_ID", "value": dcr_id},
            {"name": "BRIDGE_SENTINEL_STREAM", "value": "Custom-CustomAudit_CL"},
        ])
        history = {
            "parameters": {
                "sentinelDcrImmutableId": {"type": "String", "value": dcr_id},
                "sentinelDcrResourceId": {"type": "String", "value": dcr_res_id},
            }
        }
        parameters = bridgectl.redeploy_parameters(history, bridgectl.install_record(app))["parameters"]
        self.assertEqual(parameters["sentinelLogsEndpoint"], {"value": endpoint})
        self.assertEqual(parameters["sentinelDcrImmutableId"], {"value": dcr_id})
        self.assertEqual(parameters["sentinelStreamName"], {"value": "Custom-CustomAudit_CL"})
        self.assertEqual(parameters["sentinelDcrResourceId"], {"value": dcr_res_id})

    def test_rotated_sentinel_dcr_clears_stale_dcr_resource_id_on_redeploy(self):
        endpoint = "https://dce-new.eastus2-1.ingest.monitor.azure.com"
        new_dcr_id = "dcr-" + "b" * 32
        old_dcr_res_id = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-sec/providers/Microsoft.Insights/dataCollectionRules/dcr-old"
        app = container_app(key_stored=True)
        app["properties"]["template"]["containers"][0]["env"].extend([
            {"name": "BRIDGE_SENTINEL_ENDPOINT", "value": endpoint},
            {"name": "BRIDGE_SENTINEL_DCR_ID", "value": new_dcr_id},
            {"name": "BRIDGE_SENTINEL_STREAM", "value": "Custom-QuovyBridgeAudit_CL"},
        ])
        history = {
            "parameters": {
                "sentinelDcrImmutableId": {"type": "String", "value": "dcr-" + "a" * 32},
                "sentinelDcrResourceId": {"type": "String", "value": old_dcr_res_id},
            }
        }
        parameters = bridgectl.redeploy_parameters(history, bridgectl.install_record(app))["parameters"]
        self.assertEqual(parameters["sentinelLogsEndpoint"], {"value": endpoint})
        self.assertEqual(parameters["sentinelDcrImmutableId"], {"value": new_dcr_id})
        self.assertEqual(parameters["sentinelDcrResourceId"], {"value": ""})

    def test_cleared_sentinel_settings_also_clear_dcr_resource_id_on_redeploy(self):
        dcr_res_id = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-sec/providers/Microsoft.Insights/dataCollectionRules/dcr-quovy"
        history = {
            "parameters": {
                "sentinelLogsEndpoint": {"type": "String", "value": "https://dce-old.eastus2-1.ingest.monitor.azure.com"},
                "sentinelDcrImmutableId": {"type": "String", "value": "dcr-" + "a" * 32},
                "sentinelStreamName": {"type": "String", "value": "Custom-Old_CL"},
                "sentinelDcrResourceId": {"type": "String", "value": dcr_res_id},
            }
        }
        parameters = bridgectl.redeploy_parameters(history, bridgectl.install_record(container_app(key_stored=True)))["parameters"]
        self.assertEqual(parameters["sentinelLogsEndpoint"], {"value": ""})
        self.assertEqual(parameters["sentinelDcrImmutableId"], {"value": ""})
        self.assertEqual(parameters["sentinelStreamName"], {"value": "Custom-QuovyBridgeAudit_CL"})
        self.assertEqual(parameters["sentinelDcrResourceId"], {"value": ""})


class DatabaseRedeployTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        template = Path(directory.name) / "main.json"
        template.write_text("{}")
        patcher = mock.patch.object(constants, "TEMPLATE_PATH", template)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_redeploy_takes_the_flag_from_the_installation(self):
        # The old deployment predates the parameter, or said false: the tag wins.
        for stored, expected in ((True, "true"), (False, "false")):
            fake = FakeAzure([container_app(key_stored=True, database_stored=stored)])
            fake.deployments = [deployment("only", "2026-10-20T00:00:00Z", {"containerImage": "x", "databaseCredentialsStored": not stored})]
            with self.subTest(stored=stored), fake_azure(fake), mock.patch("builtins.input", return_value="yes"):
                output = run_main(["redeploy"])
                self.assertIn(f"databaseCredentialsStored    {expected}", output)

    def test_redeploy_refuses_to_drop_hand_set_credentials(self):
        app = container_app(key_stored=True)
        app["properties"]["template"]["containers"][0]["env"].append({"name": "BRIDGE_DATABASE_CREDENTIALS", "secretRef": "db-credentials"})
        fake = FakeAzure([app])
        fake.deployments = [deployment("only", "2026-10-20T00:00:00Z", {"containerImage": "x"})]
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["redeploy"])
        self.assertIn("set-database-credentials", str(caught.exception))
        self.assertFalse(any(c[:2] == ["deployment", "group"] for c in fake.az_calls))


class RedeployReleaseImportTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        template = Path(self.directory.name) / "main.json"
        template.write_text("{}")
        patcher = mock.patch.object(constants, "TEMPLATE_PATH", template)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake(self):
        fake = FakeAzure([container_app(key_stored=True, image="contosoacr.azurecr.io/quovy-bridge@" + DIGEST)])
        fake.deployments = [deployment(
            "d", "2026-10-20T00:00:00Z", {"containerImage": "x", "pullTokenName": "old", "containerRegistryResourceId": REGISTRY_ID}
        )]
        return fake

    def test_import_job_flags_are_refused_for_a_bridge_that_pulls_from_quovy(self):
        # The import job copies into your registry; without one it would fail on its first run.
        fake = self.fake()
        fake.deployments[0]["parameters"]["containerRegistryResourceId"]["value"] = ""
        for argv in (["redeploy", "--pull-token"], ["redeploy", "--auto-upgrade", "on"]):
            with self.subTest(argv=argv), fake_azure(fake) as prompt, self.assertRaises(bridgectl.BridgectlError) as caught:
                run_main(argv)
            self.assertIn("pulls from Quovy's registry", str(caught.exception))
            prompt.assert_not_called()
            self.assertIsNone(fake.parameters_seen)

    def test_keeps_the_installed_job_from_the_installation(self):
        record = bridgectl.install_record(container_app(key_stored=True))
        parameters = bridgectl.redeploy_parameters({"parameters": {}}, record, job=import_job(auto_upgrade="true"))["parameters"]
        self.assertEqual(parameters["pullTokenStored"], {"value": True})
        self.assertEqual(parameters["importJobImage"], {"value": JOB_IMAGE})
        self.assertEqual(parameters["pullTokenName"], {"value": "contoso"})
        self.assertEqual(parameters["autoUpgrade"], {"value": True})
        self.assertNotIn("pullToken", parameters)

    def test_without_a_job_the_token_is_not_claimed_stored(self):
        record = bridgectl.install_record(container_app(key_stored=True))
        parameters = bridgectl.redeploy_parameters({"parameters": {}}, record)["parameters"]
        self.assertEqual(parameters["pullTokenStored"], {"value": False})

    def test_pull_token_adds_the_job_and_never_prints_the_password(self):
        fake = self.fake()
        releases_path = Path(self.directory.name) / "releases.json"
        releases_path.write_text(json.dumps(
            [{"version": "0.4.0", "importImage": "quovybridge.azurecr.io/quovy-bridge-import@sha256:" + "d" * 64}]
        ))
        version_path = Path(self.directory.name) / "VERSION"
        version_path.write_text("0.4.0\n")
        answers = iter(["contoso", "2027-10-28", "yes"])
        password = "secret-" + "p" * 30
        with fake_azure(fake, key=password), mock.patch.object(constants, "RELEASES_PATH", releases_path), \
                mock.patch.object(constants, "VERSION_PATH", version_path), \
                mock.patch("builtins.input", side_effect=lambda _prompt: next(answers)):
            output = run_main(["redeploy", "--pull-token"])
        parameters = fake.parameters_seen["parameters"]
        self.assertEqual(parameters["pullToken"], {"value": password})
        self.assertEqual(parameters["pullTokenName"], {"value": "contoso"})
        self.assertEqual(parameters["pullTokenExpiry"], {"value": "2027-10-28"})
        self.assertEqual(parameters["importJobImage"], {"value": "contosoacr.azurecr.io/quovy-bridge-import@sha256:" + "d" * 64})
        self.assertEqual(parameters["pullTokenStored"], {"value": False})
        self.assertNotIn(password, output)
        self.assertIn("pullToken                    (hidden)", output)

    def test_what_if_guidance_names_the_one_delete_that_is_not_a_stop(self):
        # On networkMode=new what-if lists a subnet the customer added as a Delete inside the
        # vnet's properties.subnets, but the deploy keeps it (measured 2026-11-03).
        # Without this line the warning tells them to abort a safe redeploy.
        with fake_azure(self.fake()), mock.patch("builtins.input", return_value="yes"):
            output = " ".join(run_main(["redeploy"]).split())
        self.assertIn("Anything marked Delete", output)
        self.assertIn("A subnet listed inside the virtual network's properties.subnets on a networkMode=new "
                      "install is not a stop; a Delete of a .../subnets/<name> resource still is.", output)

    def test_auto_upgrade_needs_the_job(self):
        with fake_azure(self.fake()), self.assertRaisesRegex(bridgectl.BridgectlError, "--pull-token"):
            run_main(["redeploy", "--auto-upgrade", "on"])

    def test_auto_upgrade_switches_an_installed_job(self):
        fake = self.fake()
        fake.import_job = import_job()
        with fake_azure(fake), mock.patch("builtins.input", return_value="yes"):
            run_main(["redeploy", "--auto-upgrade", "on"])
        self.assertEqual(fake.parameters_seen["parameters"]["autoUpgrade"], {"value": True})
        self.assertEqual(fake.parameters_seen["parameters"]["pullTokenStored"], {"value": True})


if __name__ == "__main__":
    unittest.main()
