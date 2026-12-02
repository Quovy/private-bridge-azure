"""Unit tests for bridgectl_lib/preflight_check.py with every Azure call stubbed."""

import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bridgectl_fakes import (
    SUBNET_ID,
    SUBSCRIPTION,
    FakeAzure,
    fake_azure,
    run_main,
)
from bridgectl_names import bridgectl

from bridgectl_lib import azure, constants

PREFLIGHT_ARGV = ["preflight", "-g", "rg-bridge", "--vnet", SUBNET_ID.rsplit("/subnets/", 1)[0], "--subnet", "10.0.250.0/27"]


class PreflightTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.script = Path(self.directory.name) / "scripts" / "preflight.sh"
        self.script.parent.mkdir()
        self.script.write_text("#!/bin/sh\n")
        patcher = mock.patch.object(constants, "PREFLIGHT_PATH", self.script)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_preflight(self, argv, returncode=0):
        fake = FakeAzure([])
        with fake_azure(fake), mock.patch.object(azure, "run_process", return_value=mock.Mock(returncode=returncode)) as run:
            output = run_main(argv)
        self.assertEqual(fake.az_calls, [])
        return run, output

    def test_runs_the_script_beside_bridgectl_with_the_arguments(self):
        run, _ = self.run_preflight(PREFLIGHT_ARGV)
        run.assert_called_once()
        self.assertEqual(
            run.call_args.args[0],
            [str(self.script), "-g", "rg-bridge", "--vnet", PREFLIGHT_ARGV[4], "--subnet", "10.0.250.0/27"],
        )
        self.assertFalse(run.call_args.kwargs.get("capture_output"))

    def test_location_is_passed_through(self):
        run, _ = self.run_preflight([*PREFLIGHT_ARGV, "--location", "westeurope"])
        self.assertEqual(run.call_args.args[0][-2:], ["--location", "westeurope"])

    def test_script_failure_stops_with_a_message_not_a_bare_exit(self):
        # A SystemExit from the library skipped the entry point's 'Stopped:' line and told the admin nothing.
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_preflight(PREFLIGHT_ARGV, returncode=1)
        self.assertIn("exit 1", str(caught.exception))
        self.assertIn("FAIL", str(caught.exception))

    def test_a_script_that_hangs_is_stopped_with_what_to_check(self):
        fake = FakeAzure([])
        hung = subprocess.TimeoutExpired("preflight.sh", 1800)
        with fake_azure(fake), mock.patch.object(azure, "run_process", side_effect=hung), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(PREFLIGHT_ARGV)
        self.assertIn("did not finish within 30 minutes", str(caught.exception))
        self.assertIn("az login", str(caught.exception))

    def test_the_script_has_a_time_limit(self):
        run, _ = self.run_preflight(PREFLIGHT_ARGV)
        self.assertEqual(run.call_args.args[1], constants.PREFLIGHT_TIMEOUT_SECONDS)

    def test_missing_script_names_where_it_lives(self):
        self.script.unlink()
        with mock.patch.object(azure, "run_process") as run, self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(PREFLIGHT_ARGV)
        self.assertIn("scripts/preflight.sh", str(caught.exception))
        self.assertIn("release zip", str(caught.exception))
        run.assert_not_called()

    def test_resource_group_is_required(self):
        with mock.patch.object(azure, "run_process") as run, self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main([a for a in PREFLIGHT_ARGV if a not in ("-g", "rg-bridge")])
        self.assertIn("--resource-group", str(caught.exception))
        run.assert_not_called()

    def test_subscription_flag_naming_the_selected_subscription_runs_the_script(self):
        fake = FakeAzure([])
        with fake_azure(fake), mock.patch.object(azure, "run_process", return_value=mock.Mock(returncode=0)) as run:
            run_main([*PREFLIGHT_ARGV, "--subscription", SUBSCRIPTION])
        run.assert_called_once()

    def test_subscription_flag_naming_another_subscription_refuses_with_the_command_to_select_it(self):
        # preflight.sh checks whatever 'az account set' selected; it used to run there and pass the wrong subscription.
        fake = FakeAzure([])
        fake.selected_subscription = "contoso-other-subscription"
        with fake_azure(fake), mock.patch.object(azure, "run_process") as run, self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main([*PREFLIGHT_ARGV, "--subscription", SUBSCRIPTION])
        self.assertIn(f"az account set --subscription {SUBSCRIPTION}", str(caught.exception))
        run.assert_not_called()

    def test_new_network_passes_the_prefix_and_location(self):
        argv = ["preflight", "-g", "rg-bridge", "--vnet-prefix", "10.0.0.0/16", "--subnet", "10.0.250.0/27", "--location", "westeurope"]
        run, _ = self.run_preflight(argv)
        self.assertEqual(
            run.call_args.args[0],
            [str(self.script), "-g", "rg-bridge", "--vnet-prefix", "10.0.0.0/16", "--subnet", "10.0.250.0/27", "--location", "westeurope"],
        )

    def test_parameters_file_is_passed_through(self):
        run, _ = self.run_preflight([*PREFLIGHT_ARGV, "--parameters", "my-parameters.json"])
        self.assertEqual(run.call_args.args[0][-2:], ["--parameters", "my-parameters.json"])

    def test_new_network_needs_a_location(self):
        argv = ["preflight", "-g", "rg-bridge", "--vnet-prefix", "10.0.0.0/16", "--subnet", "10.0.250.0/27"]
        with mock.patch.object(azure, "run_process") as run, self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(argv)
        self.assertIn("--vnet-prefix needs --location", str(caught.exception))
        run.assert_not_called()

    def test_vnet_and_vnet_prefix_are_mutually_exclusive(self):
        stderr = io.StringIO()
        with mock.patch.object(azure, "run_process") as run, contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as caught:
            bridgectl.build_parser().parse_args([*PREFLIGHT_ARGV, "--vnet-prefix", "10.0.0.0/16"])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("argument --vnet-prefix: not allowed with argument --vnet", stderr.getvalue())
        run.assert_not_called()

    def test_one_network_flag_is_required(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as caught:
            bridgectl.build_parser().parse_args(["preflight", "-g", "rg-bridge", "--subnet", "10.0.250.0/27"])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("one of the arguments --vnet --vnet-prefix is required", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
