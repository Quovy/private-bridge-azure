"""Unit tests for bridgectl_lib/workspace_logs.py with every Azure call stubbed."""

import unittest

from bridgectl_fakes import (
    SUBSCRIPTION,
    FakeAzure,
    arg_after,
    az_call,
    container_app,
    fake_azure,
    run_main,
)

from bridgectl_lib import workspace_logs

CROSS_SUB_WORKSPACE = (
    "/subscriptions/sec-sub/resourceGroups/rg-sec/"
    "providers/Microsoft.OperationalInsights/workspaces/sentinel-ws"
)


class WorkspaceLogsTest(unittest.TestCase):
    def test_cross_subscription_diagnostic_workspace_resolves_without_bridge_subscription_flag(self):
        # The environment lives in the bridge's subscription, so diagnostic-settings show keeps
        # --subscription; the workspace may live in another subscription, so workspace show lets
        # --ids carry its own subscription.
        fake = FakeAzure([container_app(key_stored=True)])
        fake.env_workspace = None
        fake.diagnostic_workspace = CROSS_SUB_WORKSPACE
        with fake_azure(fake):
            customer_id = workspace_logs.diagnostic_workspace(SUBSCRIPTION, "/env/id")
        self.assertEqual(customer_id, "diagnostic-customer-id")
        diag_call = az_call(fake, "monitor", "diagnostic-settings", "show")
        self.assertEqual(arg_after(diag_call, "--subscription"), SUBSCRIPTION)
        show_call = az_call(fake, "monitor", "log-analytics", "workspace", "show")
        self.assertEqual(arg_after(show_call, "--ids"), CROSS_SUB_WORKSPACE)
        self.assertNotIn("--subscription", show_call)

    def test_diagnostic_workspace_returns_none_when_setting_is_absent(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.diagnostic_workspace = None
        with fake_azure(fake):
            self.assertIsNone(workspace_logs.diagnostic_workspace(SUBSCRIPTION, "/env/id"))
        self.assertFalse(any(c[:3] == ["monitor", "log-analytics", "workspace"] for c in fake.az_calls))

    def test_status_reads_logs_from_cross_subscription_sentinel_workspace(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.env_workspace = None
        fake.diagnostic_workspace = CROSS_SUB_WORKSPACE
        with fake_azure(fake):
            output = run_main(["status", "--subscription", SUBSCRIPTION])
        show_call = az_call(fake, "monitor", "log-analytics", "workspace", "show")
        self.assertNotIn("--subscription", show_call)
        self.assertEqual(arg_after(show_call, "--ids"), CROSS_SUB_WORKSPACE)
        query_call = az_call(fake, "monitor", "log-analytics", "query")
        self.assertEqual(arg_after(query_call, "--workspace"), "diagnostic-customer-id")
        self.assertIn("bridge.connected", output)


if __name__ == "__main__":
    unittest.main()
