"""Unit tests for bridgectl_lib/status.py with every Azure call stubbed."""

import datetime
import json
import unittest
from pathlib import Path

from bridgectl_fakes import (
    FakeAzure,
    arg_after,
    az_call,
    container_app,
    fake_azure,
    run_main,
)
from bridgectl_names import bridgectl


class StatusTest(unittest.TestCase):
    def test_status_shows_logs_oldest_first_and_reminder(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake):
            output = run_main(["status"])
        self.assertLess(output.index("bridge.fetch"), output.index("bridge.connected"))
        self.assertIn("Settings → Private bridges", output)
        self.assertIn("Key              secret version old-version", output)
        self.assertIn("State            running on the stored key with 2 replica(s)", output)
        self.assertIn("Allowed          2 address(es)", output)

    def test_status_shows_empty_allowlist_as_idle(self):
        fake = FakeAzure([container_app(key_stored=True, allowed="")])
        with fake_azure(fake):
            output = run_main(["status"])
        self.assertIn("Allowed          none (idle until", output)
        self.assertIn("Sentinel         off", output)

    def test_status_shows_enabled_sentinel_export(self):
        app = container_app(key_stored=True)
        endpoint = "https://dce-quovy-1234.eastus2-1.ingest.monitor.azure.com"
        dcr_id = "dcr-" + "0123456789abcdef" * 2
        app["properties"]["template"]["containers"][0]["env"].extend([
            {"name": "BRIDGE_SENTINEL_ENDPOINT", "value": endpoint},
            {"name": "BRIDGE_SENTINEL_DCR_ID", "value": dcr_id},
            {"name": "BRIDGE_SENTINEL_STREAM", "value": "Custom-QuovyBridgeAudit_CL"},
        ])
        fake = FakeAzure([app])
        with fake_azure(fake):
            output = run_main(["status"])
        self.assertIn(f"Sentinel         enabled ({endpoint}, {dcr_id}, stream Custom-QuovyBridgeAudit_CL)", output)

    def test_an_unreadable_replica_list_is_one_line_and_the_logs_still_print(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.replica_list_error = "ERROR: (AuthorizationFailed) no read permission"
        with fake_azure(fake):
            output = run_main(["status"])
        self.assertIn("Running replicas\n  could not read the replica list (Command failed: az containerapp replica list; ERROR: (AuthorizationFailed) no read permission)", output)
        self.assertIn("bridge.connected", output)

    def test_status_after_redeploy_reads_the_key_version_from_key_vault(self):
        app = container_app(key_stored=True)
        container = app["properties"]["template"]["containers"][0]
        container["env"] = [e for e in container["env"] if e["name"] != bridgectl.KEY_VERSION_ENV_NAME]
        fake = FakeAzure([app])
        with fake_azure(fake):
            output = run_main(["status"])
        self.assertIn("Key              secret version v2 (the latest in Key Vault", output)
        self.assertNotIn("secret version ?", output)

    def test_status_says_parked_in_words(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake):
            output = run_main(["status"])
        self.assertIn("State            parked: no key is stored", output)
        self.assertNotIn("Key    ", output)

    def test_log_query_reads_both_table_shapes(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake):
            run_main(["status"])
        query = arg_after(az_call(fake, "monitor", "log-analytics"), "--analytics-query")
        self.assertIn("union isfuzzy=true ContainerAppConsoleLogs, ContainerAppConsoleLogs_CL", query)
        self.assertIn("column_ifexists('ContainerAppName'", query)
        self.assertIn("column_ifexists('Log_s'", query)
        self.assertIn("where app == 'quovy-bridge'", query)
        self.assertIn("contains 'bridge.'", query)


    def test_template_environment_finds_its_workspace_through_the_diagnostic_setting(self):
        # Seen on a rehearsal install: azure-monitor leaves logAnalyticsConfiguration null.
        fake = FakeAzure([container_app(key_stored=True)])
        fake.env_workspace = None
        fake.diagnostic_workspace = "/subscriptions/x/resourceGroups/rg/providers/Microsoft.OperationalInsights/workspaces/quovy-bridge-logs"
        with fake_azure(fake):
            output = run_main(["status"])
        self.assertEqual(arg_after(az_call(fake, "monitor", "diagnostic-settings"), "--name"), "quovy-bridge-logs")
        self.assertEqual(arg_after(az_call(fake, "monitor", "log-analytics", "query"), "--workspace"), "diagnostic-customer-id")
        self.assertIn("bridge.connected", output)

    def test_environment_without_any_workspace_says_so(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.env_workspace = None
        with fake_azure(fake):
            output = run_main(["status"])
        self.assertIn("sends logs to no Log Analytics workspace", output)

    def test_log_setting_name_matches_the_template(self):
        template = json.loads((Path(__file__).resolve().parents[1] / "infra" / "main.json").read_text())
        settings = [r for r in template["resources"] if r["type"] == "Microsoft.Insights/diagnosticSettings"]
        self.assertIn(bridgectl.LOG_SETTING_NAME, [r["name"] for r in settings])


class LogsTest(unittest.TestCase):
    def test_live_lines_are_filtered_by_since(self):
        now = datetime.datetime.now(datetime.UTC)
        recent = (now - datetime.timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S.1234567Z")
        old = (now - datetime.timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S.1234567Z")
        fake = FakeAzure([container_app(key_stored=True)])
        fake.live_logs = (
            json.dumps({"TimeStamp": old, "Log": "bridge.started"}) + "\n" + json.dumps({"TimeStamp": recent, "Log": "bridge.connected"}),
            True,
        )
        with fake_azure(fake):
            output = run_main(["logs", "--since", "1h"])
        self.assertIn("bridge.connected", output)
        self.assertNotIn("bridge.started", output)
        logs_call = az_call(fake, "containerapp", "logs", "show")
        self.assertEqual(arg_after(logs_call, "--container"), "quovy-bridge")
        self.assertEqual(arg_after(logs_call, "--type"), "console")
        self.assertEqual(arg_after(logs_call, "--tail"), "300")
        self.assertFalse(any(c[:2] == ["monitor", "log-analytics"] for c in fake.az_calls))

    def test_falls_back_to_log_analytics_when_no_replica_runs(self):
        fake = FakeAzure([container_app()])
        fake.live_logs = ("ERROR: no replicas found", False)
        with fake_azure(fake):
            output = run_main(["logs", "--since", "2d"])
        self.assertIn("no replica is running", output)
        self.assertIn("bridge.fetch", output)
        query = arg_after(az_call(fake, "monitor", "log-analytics"), "--analytics-query")
        self.assertIn("ago(2880m)", query)
        self.assertNotIn("contains 'bridge.'", query)

    def test_bad_since_is_explained(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["logs", "--since", "yesterday"])
        self.assertIn("30m, 1h or 2d", str(caught.exception))
        self.assertEqual(fake.az_calls, [])


if __name__ == "__main__":
    unittest.main()
