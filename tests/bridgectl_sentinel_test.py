"""Unit tests for bridgectl_lib/sentinel.py with every Azure call stubbed."""

import unittest

from bridgectl_fakes import (
    IMAGE_A,
    SUBSCRIPTION,
    FakeAzure,
    arg_after,
    az_call,
    container_app,
    fake_azure,
    run_main,
    with_releases,
)
from bridgectl_names import bridgectl

ENDPOINT = "https://dce-quovy-1234.eastus2-1.ingest.monitor.azure.com"
DCR_ID = "dcr-" + "0123456789abcdef" * 2
DCR_SUB = "sub-soc"
DCR_RESOURCE_ID = (
    f"/subscriptions/{DCR_SUB}/resourceGroups/rg-soc/providers/"
    "Microsoft.Insights/dataCollectionRules/dcr-quovy-audit"
)


class SentinelTest(unittest.TestCase):
    def sentinel_env_of_patch(self, fake):
        patch = next(body for method, _, body in fake.requests if method == "PATCH")
        env = patch["properties"]["template"]["containers"][0]["env"]
        return {item["name"]: item["value"] for item in env if item["name"].startswith("BRIDGE_SENTINEL_")}

    def test_set_writes_env_vars_strips_trailing_slash_and_grants_dcr_role(self):
        fake = FakeAzure([container_app(key_stored=True, image=IMAGE_A)])
        with fake_azure(fake), with_releases(self, [{"version": "0.9.0", "bridge": "0.12.0", "image": IMAGE_A}]):
            output = run_main([
                "sentinel",
                "set",
                "--endpoint",
                ENDPOINT + "/",
                "--dcr-id",
                DCR_ID,
                "--dcr-resource-id",
                DCR_RESOURCE_ID,
            ])
        self.assertEqual(
            self.sentinel_env_of_patch(fake),
            {
                "BRIDGE_SENTINEL_ENDPOINT": ENDPOINT,
                "BRIDGE_SENTINEL_DCR_ID": DCR_ID,
                "BRIDGE_SENTINEL_STREAM": "Custom-QuovyBridgeAudit_CL",
            },
        )
        grant = az_call(fake, "role", "assignment", "create")
        self.assertEqual(arg_after(grant, "--subscription"), DCR_SUB)
        self.assertEqual(arg_after(grant, "--role"), "Monitoring Metrics Publisher")
        self.assertEqual(arg_after(grant, "--scope"), DCR_RESOURCE_ID)
        self.assertEqual(arg_after(grant, "--assignee-object-id"), "principal-id")
        self.assertEqual(arg_after(grant, "--assignee-principal-type"), "ServicePrincipal")
        self.assertIn("granted 'Monitoring Metrics Publisher' on dcr-quovy-audit", output)

    def test_set_skips_role_create_when_already_granted(self):
        fake = FakeAzure([container_app(key_stored=True, image=IMAGE_A)])
        fake.role_assignments = {DCR_RESOURCE_ID: ["/role/existing-id"]}
        with fake_azure(fake), with_releases(self, [{"version": "0.9.0", "bridge": "0.11.7", "image": IMAGE_A}]):
            output = run_main([
                "sentinel",
                "set",
                "--endpoint",
                ENDPOINT,
                "--dcr-id",
                DCR_ID,
                "--stream",
                "Custom-MyOrgAudit_CL",
                "--dcr-resource-id",
                DCR_RESOURCE_ID,
            ])
        self.assertFalse(any(c[:3] == ["role", "assignment", "create"] for c in fake.az_calls))
        self.assertIn("already holds 'Monitoring Metrics Publisher'", output)
        self.assertEqual(self.sentinel_env_of_patch(fake)["BRIDGE_SENTINEL_STREAM"], "Custom-MyOrgAudit_CL")

    def test_set_skips_patch_when_env_unchanged_and_still_grants_dcr_role(self):
        app = container_app(key_stored=True, image=IMAGE_A)
        app["properties"]["template"]["containers"][0]["env"].extend([
            {"name": "BRIDGE_SENTINEL_ENDPOINT", "value": ENDPOINT},
            {"name": "BRIDGE_SENTINEL_DCR_ID", "value": DCR_ID},
            {"name": "BRIDGE_SENTINEL_STREAM", "value": "Custom-QuovyBridgeAudit_CL"},
        ])
        fake = FakeAzure([app])
        with fake_azure(fake), with_releases(self, [{"version": "0.9.0", "bridge": "0.12.0", "image": IMAGE_A}]):
            output = run_main([
                "sentinel",
                "set",
                "--endpoint",
                ENDPOINT,
                "--dcr-id",
                DCR_ID,
                "--dcr-resource-id",
                DCR_RESOURCE_ID,
            ])
        self.assertEqual(fake.requests, [])
        self.assertIn("already configured with those values", output)
        self.assertIn("granted 'Monitoring Metrics Publisher' on dcr-quovy-audit", output)

    def test_set_without_dcr_resource_id_skips_rbac_and_prints_principal_hint(self):
        fake = FakeAzure([container_app(key_stored=True, image=IMAGE_A)])
        with fake_azure(fake), with_releases(self, [{"version": "0.9.0", "bridge": "0.12.0", "image": IMAGE_A}]):
            output = run_main(["sentinel", "set", "--endpoint", ENDPOINT, "--dcr-id", DCR_ID])
        self.assertFalse(any(c[:2] == ["role", "assignment"] for c in fake.az_calls))
        self.assertIn("principal-id", output)
        self.assertIn("Monitoring Metrics Publisher", output)

    def test_set_refuses_old_bridge_version_unless_yes(self):
        fake = FakeAzure([container_app(key_stored=True, image=IMAGE_A)])
        with fake_azure(fake), with_releases(self, [{"version": "0.8.2", "bridge": "0.11.6", "image": IMAGE_A}]):
            with self.assertRaises(bridgectl.BridgectlError) as caught:
                run_main(["sentinel", "set", "--endpoint", ENDPOINT, "--dcr-id", DCR_ID])
            self.assertIn("0.11.7", str(caught.exception))
            self.assertEqual(fake.requests, [])
            run_main(["sentinel", "set", "--endpoint", ENDPOINT, "--dcr-id", DCR_ID, "--yes"])
        self.assertEqual(self.sentinel_env_of_patch(fake)["BRIDGE_SENTINEL_ENDPOINT"], ENDPOINT)

    def test_set_rejects_invalid_inputs_before_any_azure_call(self):
        cases = [
            (["sentinel", "set", "--endpoint", "http://dce.monitor.azure.com", "--dcr-id", DCR_ID], "Logs Ingestion endpoint"),
            (["sentinel", "set", "--endpoint", "https://example.com", "--dcr-id", DCR_ID], "Logs Ingestion endpoint"),
            (["sentinel", "set", "--endpoint", ENDPOINT, "--dcr-id", "dcr-short"], "immutable ID"),
            (["sentinel", "set", "--endpoint", ENDPOINT, "--dcr-id", DCR_ID, "--stream", "BadStream"], "stream name"),
            (["sentinel", "set", "--endpoint", ENDPOINT, "--dcr-id", DCR_ID, "--dcr-resource-id", "not-an-id"], "resource ID"),
            (["sentinel", "set", "--endpoint", ENDPOINT], "requires both"),
        ]
        for argv, expected in cases:
            with self.subTest(argv=argv):
                fake = FakeAzure([container_app(key_stored=True)])
                with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
                    run_main(argv)
                self.assertIn(expected, str(caught.exception))
                self.assertEqual(fake.az_calls, [])
                self.assertEqual(fake.requests, [])

    def test_status_reports_not_configured_and_configured_with_dcr_role_check(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake):
            output = run_main(["sentinel", "status"])
        self.assertIn("Sentinel export  not configured", output)

        app = container_app(key_stored=True)
        app["properties"]["template"]["containers"][0]["env"].extend([
            {"name": "BRIDGE_SENTINEL_ENDPOINT", "value": ENDPOINT},
            {"name": "BRIDGE_SENTINEL_DCR_ID", "value": DCR_ID},
            {"name": "BRIDGE_SENTINEL_STREAM", "value": "Custom-QuovyBridgeAudit_CL"},
        ])
        fake = FakeAzure([app])
        fake.role_assignments = {DCR_RESOURCE_ID: ["/role/assigned-1"]}
        with fake_azure(fake):
            output = run_main(["sentinel", "status", "--dcr-resource-id", DCR_RESOURCE_ID])
        self.assertIn("Sentinel export  enabled", output)
        self.assertIn(ENDPOINT, output)
        self.assertIn(DCR_ID, output)
        self.assertIn("granted on dcr-quovy-audit", output)

    def test_clear_removes_env_vars_and_leaves_rbac_unless_dcr_resource_id_given(self):
        app = container_app(key_stored=True)
        app["properties"]["template"]["containers"][0]["env"].extend([
            {"name": "BRIDGE_SENTINEL_ENDPOINT", "value": ENDPOINT},
            {"name": "BRIDGE_SENTINEL_DCR_ID", "value": DCR_ID},
            {"name": "BRIDGE_SENTINEL_STREAM", "value": "Custom-QuovyBridgeAudit_CL"},
        ])
        fake = FakeAzure([app])
        with fake_azure(fake):
            output = run_main(["sentinel", "clear"])
        self.assertEqual(self.sentinel_env_of_patch(fake), {})
        self.assertFalse(any(c[:3] == ["role", "assignment", "delete"] for c in fake.az_calls))
        self.assertIn("was left in place", output)

    def test_clear_with_dcr_resource_id_deletes_role_assignment(self):
        app = container_app(key_stored=True)
        app["properties"]["template"]["containers"][0]["env"].extend([
            {"name": "BRIDGE_SENTINEL_ENDPOINT", "value": ENDPOINT},
            {"name": "BRIDGE_SENTINEL_DCR_ID", "value": DCR_ID},
            {"name": "BRIDGE_SENTINEL_STREAM", "value": "Custom-QuovyBridgeAudit_CL"},
        ])
        role_id = f"/subscriptions/{SUBSCRIPTION}/providers/Microsoft.Authorization/roleAssignments/r1"
        fake = FakeAzure([app])
        fake.role_assignments = {DCR_RESOURCE_ID: [role_id]}
        with fake_azure(fake):
            output = run_main(["sentinel", "clear", "--dcr-resource-id", DCR_RESOURCE_ID])
        delete_call = az_call(fake, "role", "assignment", "delete")
        self.assertEqual(arg_after(delete_call, "--subscription"), DCR_SUB)
        self.assertIn(role_id, delete_call)
        self.assertIn("Removed 'Monitoring Metrics Publisher' on dcr-quovy-audit", output)

    def test_clear_is_noop_when_already_not_configured(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake):
            output = run_main(["sentinel", "clear"])
        self.assertEqual(fake.requests, [])
        self.assertIn("already not configured", output)


if __name__ == "__main__":
    unittest.main()
