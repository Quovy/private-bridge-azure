"""Unit tests for bridgectl_lib/azure.py with every Azure call stubbed."""

import io
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from bridgectl_fakes import (
    SUBSCRIPTION,
)
from bridgectl_names import bridgectl

from bridgectl_lib import azure, constants, vault


class ArmRequestTest(unittest.TestCase):
    def call(self, method, side_effect):
        opened = mock.MagicMock(side_effect=side_effect)
        with mock.patch.object(urllib.request, "urlopen", opened):
            result = bridgectl.arm_request("token", method, "https://management.azure.com/x")
        return result, opened.call_count

    def answer(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b'{"ok": true}'
        return response

    def test_a_get_that_times_out_is_retried_once(self):
        # Seen on wizard-02: a GET after a PATCH outlasted 120 s while a revision rolled out.
        result, calls = self.call("GET", [TimeoutError("timed out"), self.answer()])
        self.assertEqual((result, calls), ({"ok": True}, 2))

    def test_a_get_that_times_out_twice_says_to_run_again(self):
        error = urllib.error.URLError(TimeoutError("timed out"))
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.call("GET", [error, error])
        self.assertIn("Run the command again", str(caught.exception))

    def test_a_write_that_times_out_is_not_retried_and_may_have_applied(self):
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.call("PATCH", [TimeoutError("timed out"), self.answer()])
        self.assertIn("the change may have applied", str(caught.exception))
        self.assertIn("safe to repeat", str(caught.exception))

    def test_other_network_errors_are_not_retried(self):
        error = urllib.error.URLError("Name or service not known")
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.call("GET", [error, self.answer()])
        self.assertIn("Name or service not known", str(caught.exception))

    def test_a_get_whose_connection_drops_is_retried_once(self):
        result, calls = self.call("GET", [ConnectionResetError(54, "Connection reset by peer"), self.answer()])
        self.assertEqual((result, calls), ({"ok": True}, 2))

    def test_a_write_whose_connection_drops_may_have_applied(self):
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.call("PUT", [ConnectionResetError(54, "Connection reset by peer"), self.answer()])
        self.assertIn("dropped the connection on the PUT", str(caught.exception))
        self.assertIn("safe to repeat", str(caught.exception))

    def test_an_answer_that_is_not_json_stops_with_a_message(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b"<html>proxy login</html>"
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.call("GET", [response])
        self.assertIn("not JSON", str(caught.exception))
        self.assertIn("Run the command again", str(caught.exception))

    def test_a_write_is_remembered_as_the_last_change_and_a_read_is_not(self):
        with mock.patch.object(azure, "last_change", None):
            self.call("PATCH", [self.answer()])
            self.call("GET", [self.answer()])
            self.assertEqual(azure.last_change, "PATCH /x")

    def rejected(self, code, body=b"{}", retry_after=None):
        headers = {"Retry-After": retry_after} if retry_after is not None else {}
        return urllib.error.HTTPError("https://management.azure.com/x", code, "", headers, io.BytesIO(body))

    def call_sleeping(self, method, side_effect):
        with mock.patch.object(time, "sleep") as slept:
            result, _ = self.call(method, side_effect)
        return result, [c.args[0] for c in slept.call_args_list]

    def call_failing(self, method, side_effect):
        opened = mock.MagicMock(side_effect=side_effect)
        with mock.patch.object(urllib.request, "urlopen", opened), mock.patch.object(
            time, "sleep"
        ), self.assertRaises(bridgectl.BridgectlError) as caught:
            bridgectl.arm_request("token", method, "https://management.azure.com/x")
        return caught.exception, opened.call_count

    def test_a_throttled_get_waits_as_long_as_azure_asks_then_succeeds(self):
        result, slept = self.call_sleeping("GET", [self.rejected(429, retry_after="7"), self.answer()])
        self.assertEqual((result, slept), ({"ok": True}, [7]))

    def test_a_retry_after_beyond_a_minute_is_capped_so_the_command_does_not_hang(self):
        result, slept = self.call_sleeping("GET", [self.rejected(429, retry_after="3600"), self.answer()])
        self.assertEqual((result, slept), ({"ok": True}, [60]))

    def test_a_get_answered_503_is_retried_after_five_seconds(self):
        result, slept = self.call_sleeping("GET", [self.rejected(503), self.rejected(502), self.answer()])
        self.assertEqual((result, slept), ({"ok": True}, [5, 5]))

    def test_a_get_gives_up_after_three_attempts_with_the_azure_status(self):
        error, calls = self.call_failing("GET", [self.rejected(503) for _ in range(4)])
        self.assertEqual((calls, error.status), (3, 503))
        self.assertIn("Azure rejected the GET request (503)", str(error))

    def test_a_rejection_says_what_to_do_for_its_status(self):
        for method, status, expected in (
            ("GET", 401, "run 'az login'"),
            ("PUT", 403, "Contributor on the resource group"),
            ("PATCH", 409, "wait a minute"),
            ("PATCH", 503, "the change may have applied"),
            ("PUT", 400, "Fix what Azure reports above"),
        ):
            with self.subTest(method=method, status=status):
                error, _calls = self.call_failing(method, [self.rejected(status) for _ in range(4)])
                self.assertIn(f"Azure rejected the {method} request ({status})", str(error))
                # Kept apart from the message so a caller that knows the real next step can replace it.
                self.assertIn(expected, error.next_step)
                self.assertNotIn(expected, str(error))

    def test_a_conflict_with_a_deleted_secret_says_recover_or_purge(self):
        body = b'{"error":{"code":"Conflict","message":"Secret quovy-bridge-key is currently in a deleted but recoverable state"}}'
        error, _calls = self.call_failing("PUT", [self.rejected(409, body)])
        self.assertIn("az keyvault secret recover", error.next_step)

    def test_timeouts_and_transient_errors_together_stay_within_three_requests(self):
        _, calls = self.call_failing("GET", [TimeoutError("timed out"), self.rejected(503), self.rejected(503), self.answer()])
        self.assertEqual(calls, 3)

    def test_a_throttled_patch_is_retried_because_azure_did_not_process_it(self):
        result, slept = self.call_sleeping("PATCH", [self.rejected(429), self.answer()])
        self.assertEqual((result, slept), ({"ok": True}, [5]))

    def test_a_patch_answered_503_is_not_retried_because_it_may_have_applied(self):
        error, calls = self.call_failing("PATCH", [self.rejected(503), self.answer()])
        self.assertEqual((calls, error.status), (1, 503))

    def secret_metadata(self, error):
        record = {"subscriptionId": SUBSCRIPTION, "resourceGroup": "rg-bridge"}
        with mock.patch.object(urllib.request, "urlopen", side_effect=[error]):
            return vault.secret_metadata("token", record, "quovy-bridge-abc123", bridgectl.PULL_TOKEN_SECRET_NAME)

    def test_a_missing_secret_is_recognised_by_its_status(self):
        self.assertIsNone(self.secret_metadata(self.rejected(404, b'{"error":{"code":"SecretNotFound"}}')))

    def test_a_rejection_quoting_404_in_its_body_is_not_taken_for_a_missing_secret(self):
        # Treating it as missing would hide a real failure behind "no pull token stored".
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.secret_metadata(self.rejected(400, b'{"error":{"message":"upstream answered (404)"}}'))
        self.assertEqual(caught.exception.status, 400)

    def test_reuse_with_no_stored_key_is_recognised_by_its_status(self):
        record = {"subscriptionId": SUBSCRIPTION, "resourceGroup": "rg-bridge"}
        with mock.patch.object(
            urllib.request, "urlopen", side_effect=[self.rejected(404)]
        ), self.assertRaises(bridgectl.BridgectlError) as caught:
            bridgectl.stored_key_version("token", record, "quovy-bridge-abc123")
        self.assertIn("holds no secret named quovy-bridge-key", str(caught.exception))


class RunAzTest(unittest.TestCase):
    def run_az(self, result=None, error=None, args=("acr", "show", "--name", "contosoacr"), **kwargs):
        run = mock.Mock(return_value=result, side_effect=error)
        with mock.patch.object(azure, "run_process", run):
            return azure.run_az(list(args), **kwargs), run

    def completed(self, returncode=0, stdout="", stderr=""):
        return subprocess.CompletedProcess([], returncode, stdout, stderr)

    def test_a_read_and_a_change_get_their_time_limits(self):
        _, run = self.run_az(self.completed(stdout="{}"))
        self.assertEqual(run.call_args.args[1], constants.AZ_READ_TIMEOUT_SECONDS)
        _, run = self.run_az(self.completed(), args=("tag", "update", "--resource-id", "x"))
        self.assertEqual(run.call_args.args[1], constants.AZ_TIMEOUT_SECONDS)

    def test_a_five_word_read_is_a_read(self):
        _, run = self.run_az(self.completed(), args=("network", "private-dns", "link", "vnet", "show", "-g", "rg"))
        self.assertEqual(run.call_args.args[1], constants.AZ_READ_TIMEOUT_SECONDS)

    def test_a_deployment_gets_the_long_time_limit(self):
        _, run = self.run_az(self.completed(), args=("deployment", "group", "create", "-g", "rg"))
        self.assertEqual(run.call_args.args[1], constants.AZ_LONG_TIMEOUT_SECONDS)

    def test_a_command_that_hangs_is_stopped_with_what_to_check(self):
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_az(error=subprocess.TimeoutExpired("az", 900))
        message = str(caught.exception)
        self.assertIn("'az acr show' did not finish within 5 minutes", message)
        self.assertIn("az login", message)
        self.assertIn("az extension add -n containerapp", message)
        self.assertNotIn("may have applied", message)

    def test_a_change_that_hangs_may_have_applied(self):
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_az(error=subprocess.TimeoutExpired("az", 900), args=("tag", "update", "--resource-id", "x"))
        self.assertIn("may have applied", str(caught.exception))

    def test_a_failure_shows_what_az_said_and_the_next_step(self):
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_az(self.completed(1, stderr="ERROR: (AuthorizationFailed) no access"))
        self.assertIn("Command failed: az acr show\nERROR: (AuthorizationFailed) no access", str(caught.exception))
        self.assertIn("then run the command again", str(caught.exception))

    def test_a_change_is_remembered_before_it_is_sent_and_a_read_is_not(self):
        with mock.patch.object(azure, "last_change", None):
            self.run_az(self.completed(), args=("tag", "update", "--resource-id", "x"))
            self.run_az(self.completed())
            self.assertEqual(azure.last_change, "az tag update")


class RunProcessTest(unittest.TestCase):
    """Real processes, no az: the time limit and stdin apply to everything the command started."""

    def test_stdin_is_not_the_terminal(self):
        result = azure.run_process([sys.executable, "-c", "import sys; print(repr(sys.stdin.read()))"], 30)
        self.assertEqual(result.stdout.strip(), "''")

    def test_a_timeout_also_stops_what_the_command_started(self):
        # az's launcher runs python as a child; killing only the launcher left az applying the change.
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "still-running"
            script = f"(sleep 1; touch '{marker}') & wait"
            with self.assertRaises(subprocess.TimeoutExpired):
                azure.run_process(["/bin/sh", "-c", script], 0.2)
            time.sleep(1.5)
            self.assertFalse(marker.exists())


class AzLookupTest(unittest.TestCase):
    def lookup(self, answer):
        with mock.patch.object(azure, "run_az", return_value=answer):
            return azure.az_lookup(["acr", "show", "--name", "contosoacr"])

    def test_found_returns_the_output(self):
        self.assertEqual(self.lookup(("{}", True)), "{}")

    def test_a_missing_group_is_an_absence_only_for_the_group_itself(self):
        missing_group = ("ERROR: (ResourceGroupNotFound) Resource group 'rg-typo' could not be found.", False)
        with mock.patch.object(azure, "run_az", return_value=missing_group):
            self.assertIsNone(azure.az_lookup(["group", "show", "--name", "rg-typo"]))
            with self.assertRaises(bridgectl.BridgectlError):
                azure.az_lookup(["containerapp", "job", "show", "-g", "rg-typo", "-n", "x"])

    def test_only_a_real_not_found_is_an_absence(self):
        for message in (
            "ERROR: (ResourceNotFound) The Resource 'x' was not found.",
            (
                "ERROR: (ResourceNotFound) The Resource 'Microsoft.App/jobs/quovy-bridge-import' under resource group "
                "'rg-bridge' was not found. For more details please go to https://aka.ms/ARMResourceNotFoundFix"
            ),
            "ERROR: The resource with name 'x' and type 'y' could not be found",
            "ERROR: Error: manifest unknown: manifest tagged by \"0.6.0\" is not found",
            "ERROR: (ParentResourceNotFound) Failed to perform 'read' on resource(s)",
        ):
            with self.subTest(message=message):
                self.assertIsNone(self.lookup((message, False)))

    def test_any_other_failure_stops_with_az_message_instead_of_reading_as_absent(self):
        for message in (
            "ERROR: Please run 'az login' to setup account.",
            "ERROR: (AuthorizationFailed) The client does not have authorization",
            "ERROR: (SubscriptionNotFound) The subscription 'x' could not be found.",
            "ERROR: HTTPSConnectionPool: Max retries exceeded",
        ):
            with self.subTest(message=message), self.assertRaises(bridgectl.BridgectlError) as caught:
                self.lookup((message, False))
            self.assertIn(message, str(caught.exception))
            self.assertIn("az account show", str(caught.exception))

    def test_az_output_that_is_not_json_stops_with_the_fix(self):
        with mock.patch.object(azure, "run_az", return_value="WARNING: upgrade available"), self.assertRaises(bridgectl.BridgectlError) as caught:
            azure.az_json("containerapp", "show")
        self.assertIn("not JSON", str(caught.exception))
        self.assertIn("az upgrade", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
