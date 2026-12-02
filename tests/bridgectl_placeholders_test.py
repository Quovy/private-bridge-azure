"""A value left as a placeholder from the instructions stops before any az call or prompt, naming the option."""

import contextlib
import io
import unittest
from unittest import mock

from bridgectl_fakes import IMPORT_ARGV, FakeAzure, fake_azure, run_main
from bridgectl_names import bridgectl

from bridgectl_lib import cli, errors, placeholders

IMPORT_ARGV_NO_TOKEN = [a for a in IMPORT_ARGV if a not in ("--token-name", "cust-token")]
REFUSED = ["<VNET_RESOURCE_ID>", "<resource group>", " <your registry name> ", "VNET_RESOURCE_ID", "SUBNET_CIDR",
           "REGISTRY_NAME", "RESOURCE_GROUP", "REGION"]
# Real values that only resemble one: kept working.
ACCEPTED = ["mysql://db<1>.internal.example.com", "kv://vault/REGION-secret", "kv://<vault>/<secret>", "REGION2",
            "region", "rg-REGION", "10.0.250.0/27", "<>", "a<b>", "<partial", "https://ims.internal.example.com/<x>"]


def subcommands():
    return cli.build_parser()._subparsers._group_actions[0].choices


def takes_a_value(action):
    return action.nargs != 0


def valid_value(action):
    return action.choices[0] if action.choices else "x"


def argv_with(command, subparser, target, value):
    """A command line with target set to value and every other required argument filled with a usable one."""
    options, positionals = [], []
    # One member of each required either-or group that does not hold the target.
    fillers = {g._group_actions[0] for g in subparser._mutually_exclusive_groups
               if g.required and target not in g._group_actions}
    for action in subparser._actions:
        if not takes_a_value(action):
            continue
        chosen = action is target
        if not action.option_strings:
            positionals.append(value if chosen else valid_value(action))
            continue
        if chosen or action.required or action in fillers:
            options += [action.option_strings[0], value if chosen else valid_value(action)]
    return [command, *options, *positionals]


class ArgumentTest(unittest.TestCase):
    def test_every_option_and_positional_of_every_command_refuses_a_placeholder_before_azure(self):
        # The guard: an option added to any command is walked here, so it cannot skip the check.
        checked = 0
        for command, subparser in subcommands().items():
            for action in subparser._actions:
                if not takes_a_value(action):
                    continue
                name = placeholders.option_name(action)
                with self.subTest(command=command, option=name):
                    fake = FakeAzure()
                    asked = mock.Mock(side_effect=AssertionError("prompted"))
                    stderr = io.StringIO()
                    with fake_azure(fake) as hidden, mock.patch("builtins.input", asked), \
                            contextlib.redirect_stderr(stderr):
                        try:
                            run_main(argv_with(command, subparser, action, "<VALUE>"))
                        except errors.UsageError as error:
                            self.assertIn(f"{name}: '<VALUE>' is a placeholder", str(error))
                        except SystemExit as stop:
                            # argparse refuses it first (choices, a typed value): also usage error 2.
                            self.assertEqual(stop.code, 2)
                            self.assertTrue(action.choices or action.type)
                        else:
                            self.fail("ran with a placeholder")
                    self.assertEqual(fake.az_calls, [])
                    self.assertEqual(fake.requests, [])
                    asked.assert_not_called()
                    hidden.assert_not_called()
                    checked += 1
        self.assertGreater(checked, 50)

    def test_the_message_names_the_option_and_value_and_says_to_replace_it(self):
        fake = FakeAzure()
        with fake_azure(fake), self.assertRaises(errors.UsageError) as caught:
            run_main(["install", "-g", "rg", "--vnet", "<VNET_RESOURCE_ID>"])
        self.assertEqual(
            str(caught.exception),
            "--vnet: '<VNET_RESOURCE_ID>' is a placeholder from the instructions; replace it with your value.",
        )

    def test_every_placeholder_in_one_command_is_named_at_once(self):
        with fake_azure(FakeAzure()), self.assertRaises(errors.UsageError) as caught:
            run_main(["preflight", "-g", "rg", "--vnet", "VNET_RESOURCE_ID", "--subnet", "SUBNET_CIDR"])
        self.assertEqual(
            str(caught.exception).splitlines(),
            [
                "--vnet: 'VNET_RESOURCE_ID' is a placeholder from the instructions; replace it with your value.",
                "--subnet: 'SUBNET_CIDR' is a placeholder from the instructions; replace it with your value.",
            ],
        )

    def test_the_entry_point_exits_with_the_usage_error_code(self):
        stderr = io.StringIO()
        with fake_azure(FakeAzure()), contextlib.redirect_stderr(stderr):
            code = bridgectl.run(bridgectl.main, ["install", "-g", "<RESOURCE_GROUP>"])
        self.assertEqual(code, 2)
        self.assertEqual(
            stderr.getvalue(),
            "\nStopped: --resource-group: '<RESOURCE_GROUP>' is a placeholder from the instructions; replace it "
            "with your value.\n",
        )


class ValueTest(unittest.TestCase):
    def test_whole_placeholders_and_the_five_legacy_names_are_refused(self):
        for value in REFUSED:
            with self.subTest(value=value):
                self.assertTrue(placeholders.is_placeholder(value))

    def test_a_real_value_that_only_contains_brackets_or_capitals_is_kept(self):
        for value in ACCEPTED:
            with self.subTest(value=value):
                self.assertFalse(placeholders.is_placeholder(value))

    def test_a_real_value_reaches_the_command(self):
        fake = FakeAzure()
        with fake_azure(fake), self.assertRaises(errors.BridgectlError) as caught:
            run_main(["status", "-g", "rg-REGION"])
        self.assertNotIsInstance(caught.exception, errors.UsageError)
        self.assertTrue(fake.az_calls)


class PromptTest(unittest.TestCase):
    def test_a_placeholder_typed_at_a_prompt_stops_before_the_next_prompt_and_any_import(self):
        fake = FakeAzure()
        with fake_azure(fake, key="tok-secret") as hidden, mock.patch("builtins.input", return_value="<TOKEN_NAME>"), \
                self.assertRaises(errors.UsageError) as caught:
            run_main(IMPORT_ARGV_NO_TOKEN)
        self.assertEqual(
            str(caught.exception),
            "--token-name: '<TOKEN_NAME>' is a placeholder from the instructions; replace it with your value.",
        )
        hidden.assert_not_called()
        self.assertFalse([c for c in fake.az_calls if c[:2] == ["acr", "import"]])


if __name__ == "__main__":
    unittest.main()
