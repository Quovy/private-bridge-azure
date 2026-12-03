"""Unit tests for bridgectl_lib/template_spec.py with every Azure call stubbed."""

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bridgectl_fakes import (
    AGENT_DIGEST,
    DIGEST,
    JOB_IMAGE,
    REGISTRY_ID,
    SUBSCRIPTION,
    VNET_ID,
    FakeAzure,
    arg_after,
    az_call,
    container_app,
    fake_azure,
    run_main,
)
from bridgectl_names import bridgectl
from uidefinition_test import FORM_OMITS

from bridgectl_lib import azure, constants, prompts

INSTALL_ARGV = [
    "install", "-g", "rg-bridge", "--vnet", VNET_ID, "--subnet", "10.0.250.0/27", "--registry", "contosoacr",
    "--token-name", "cust-token",
]
RELEASE_ENTRY = {
    "version": "0.1.0",
    "bridge": "0.7.0",
    "image": f"ghcr.io/quovy/quovy-bridge@{DIGEST}",
    "signingIdentity": "https://github.com/example/quovy/.github/workflows/bridge-image.yml@refs/heads/main",
}


class InstallTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        (root / "VERSION").write_text("0.1.0\n")
        self.releases = root / "releases.json"
        self.releases.write_text(json.dumps([RELEASE_ENTRY]))
        preflight = root / "scripts" / "preflight.sh"
        preflight.parent.mkdir()
        preflight.write_text("#!/bin/sh\n")
        for name, path in (("VERSION_PATH", root / "VERSION"), ("RELEASES_PATH", self.releases), ("PREFLIGHT_PATH", preflight)):
            patcher = mock.patch.object(constants, name, path)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.template = json.loads(bridgectl.TEMPLATE_PATH.read_text())
        self.form = json.loads(bridgectl.FORM_PATH.read_text())
        self.preflight = mock.Mock(return_value=mock.Mock(returncode=0))
        patcher = mock.patch.object(azure, "run_process", self.preflight)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_install(self, fake, argv=INSTALL_ARGV, stdin=None, **fakes):
        with fake_azure(fake, key="tok-secret", **fakes) as prompt, mock.patch("builtins.input", side_effect=stdin or []):
            return run_main(argv), prompt

    def test_without_cosign_install_stops_before_the_token_prompt_or_any_import(self):
        fake = FakeAzure()
        fake.manifest_answers = [False]
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_install(fake, which=None)
        self.assertIn("cosign is not on PATH", str(caught.exception))
        self.assertIn("re-run 'bridgectl.py install'", str(caught.exception))
        self.assertFalse(any(c[:2] in (["acr", "import"], ["ts", "create"]) for c in fake.az_calls))

    def test_skip_signature_stores_the_wizard_with_a_warning(self):
        fake = FakeAzure()
        output, _ = self.run_install(fake, [*INSTALL_ARGV, "--skip-signature"], which=None)
        fake.cosign.assert_not_called()
        self.assertIn("was NOT checked", output)
        self.assertIn("All checks passed. Continuing: importing the release, then storing the wizard.", output)
        self.assertNotIn("Next: ./bridgectl.py install", output)
        self.assertTrue(any(c[:2] == ["ts", "create"] for c in fake.az_calls))

    def test_imports_the_release_then_stores_a_wizard_that_needs_no_image_answer(self):
        fake = FakeAzure()
        fake.manifest_answers = [False]
        output, prompt = self.run_install(fake)
        heads = [tuple(c[:2]) for c in fake.az_calls]
        self.assertEqual(
            heads,
            [("group", "show"), ("containerapp", "list"), ("network", "vnet"), ("acr", "show"), ("acr", "manifest"), ("acr", "import"),
             ("acr", "import"), ("acr", "import"), ("acr", "manifest"), ("acr", "login"), ("ts", "create"),
             ("ts", "list")],
        )
        # Preflight ran on the chosen group and subnet before anything was imported or stored.
        self.preflight.assert_called_once()
        self.assertEqual(
            self.preflight.call_args.args[0],
            [str(constants.PREFLIGHT_PATH), "-g", "rg-bridge", "--vnet", VNET_ID, "--subnet", "10.0.250.0/27", "--from-install"],
        )
        # The token is the only thing typed: the bridge key goes into the wizard, never this shell.
        prompt.assert_called_once()
        self.assertIn("pull token", prompt.call_args.args[0])
        self.assertIn(
            "All checks passed. Continuing: importing the release, verifying the image signature, then storing the wizard.",
            output,
        )
        self.assertEqual(arg_after(az_call(fake, "acr", "import"), "--image"), "quovy-bridge:0.7.0")
        image = f"contosoacr.azurecr.io/quovy-bridge@{DIGEST}"
        parameters = fake.spec_files["--template-file"]["parameters"]
        self.assertEqual(parameters["containerImage"]["defaultValue"], image)
        self.assertEqual(parameters["containerRegistryResourceId"]["defaultValue"], REGISTRY_ID)
        self.assertEqual(parameters["networkMode"]["defaultValue"], "existing")
        self.assertEqual(parameters["virtualNetworkResourceId"]["defaultValue"], VNET_ID)
        self.assertEqual(parameters["bridgeSubnetPrefix"]["defaultValue"], "10.0.250.0/27")
        self.assertEqual(parameters["keyVaultSubnetPrefix"]["defaultValue"], "10.0.1.0/28")
        self.assertIn("Bridge subnet 10.0.250.0/27 (given); Key Vault subnet 10.0.1.0/28", output)
        form_text = json.dumps(fake.spec_files["--ui-form-definition"])
        for name in bridgectl.PRESET_PARAMETERS + bridgectl.PRESET_ELEMENTS:
            self.assertNotIn(f'"{name}"', form_text)
        create = az_call(fake, "ts", "create")
        self.assertEqual(arg_after(create, "--resource-group"), "rg-bridge")
        self.assertEqual(arg_after(create, "--location"), "westeurope")
        self.assertEqual(arg_after(create, "--name"), "quovy-private-bridge")
        self.assertEqual(arg_after(create, "--version"), "0.1.0")
        self.assertIn("--yes", create)
        self.assertIn(
            "https://portal.azure.com/#create/Microsoft.Template/templateSpecVersionId/%2Fsubscriptions%2F"
            f"{SUBSCRIPTION}%2FresourceGroups%2Frg-bridge%2Fproviders%2FMicrosoft.Resources%2FtemplateSpecs"
            "%2Fquovy-private-bridge%2Fversions%2F0.1.0",
            output,
        )

    def test_rerun_with_the_image_already_imported_needs_no_token(self):
        fake = FakeAzure()
        output, prompt = self.run_install(fake, [a for a in INSTALL_ARGV if a not in ("--token-name", "cust-token")])
        prompt.assert_not_called()
        self.assertFalse([c for c in fake.az_calls if c[:2] == ["acr", "import"]])
        self.assertIn("no pull token needed", output)
        self.assertIsNotNone(fake.spec_files)

    def test_a_token_name_that_cannot_be_one_stops_before_the_import(self):
        # Same check as import-image: a password pasted as the name never becomes az's --username.
        fake = FakeAzure()
        fake.manifest_answers = [False]
        argv = [a if a != "cust-token" else "p@ss/word+pasted" for a in INSTALL_ARGV]
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_install(fake, argv)
        self.assertIn("is not a pull token name", str(caught.exception))
        self.assertIn("--token-name", str(caught.exception))
        self.assertFalse([c for c in fake.az_calls if c[:2] == ["acr", "import"]])

    def test_rerun_with_the_signature_tag_missing_imports_again_and_says_which_piece(self):
        fake = FakeAzure()
        fake.manifest_answers = [True, False]
        output, prompt = self.run_install(fake)
        prompt.assert_called_once()
        self.assertEqual(len([c for c in fake.az_calls if c[:2] == ["acr", "import"]]), 3)
        self.assertIn(f"contosoacr lacks the signature tag quovy-bridge:sha256-{'b' * 64}.sig; importing the release.", output)
        self.assertNotIn("no pull token needed", output)

    def test_older_wizard_versions_are_named_with_their_delete_command(self):
        # The portal offers every version of a spec, and an old one deploys an old image.
        fake = FakeAzure()
        fake.spec_versions = ["0.0.9", "0.1.0"]
        output, _ = self.run_install(fake)
        self.assertIn("older wizard version(s) 0.0.9", output)
        self.assertIn("az ts delete --resource-group rg-bridge --name quovy-private-bridge --version 0.0.9 --yes", output)
        self.assertNotIn("--version 0.1.0 --yes", output)

    def test_no_notice_when_only_this_version_exists(self):
        output, _ = self.run_install(FakeAzure())
        self.assertNotIn("older wizard version", output)

    def test_cosign_checks_the_copy_against_the_release_identity(self):
        fake = FakeAzure()
        self.run_install(fake)
        args = fake.cosign.call_args.args[0]
        self.assertEqual(args[:2], ["verify", f"contosoacr.azurecr.io/quovy-bridge@{DIGEST}"])
        self.assertEqual(arg_after(args, "--certificate-identity"), RELEASE_ENTRY["signingIdentity"])

    def test_imports_the_agent_beside_the_bridge_with_one_token(self):
        self.releases.write_text(json.dumps([{**RELEASE_ENTRY, "agent": "7.84.6", "agentImage": f"quovybridge.azurecr.io/datadog-agent@{AGENT_DIGEST}"}]))
        fake = FakeAzure()
        fake.manifest_answers = [False, False]
        output, prompt = self.run_install(fake)
        prompt.assert_called_once()
        images = [arg_after(c, "--image") for c in fake.az_calls if c[:2] == ["acr", "import"]]
        self.assertEqual(images[-1], "datadog-agent:7.84.6")
        parameters = fake.spec_files["--template-file"]["parameters"]
        self.assertEqual(parameters["datadogAgentImage"]["defaultValue"], f"contosoacr.azurecr.io/datadog-agent@{AGENT_DIGEST}")
        self.assertTrue(parameters["datadogAgent"]["defaultValue"])
        self.assertIn("Imported the Datadog agent 7.84.6", output)

    def test_a_release_without_an_agent_leaves_it_off_in_the_wizard(self):
        # The template fails a deployment that runs the agent with no image.
        fake = FakeAzure()
        output, _ = self.run_install(fake)
        self.assertFalse(fake.spec_files["--template-file"]["parameters"]["datadogAgent"]["defaultValue"])
        self.assertIn("without the agent", output)

    def test_without_a_release_entry_it_asks_for_the_digest(self):
        self.releases.write_text('[{"version": "9.9.9", "image": "quovybridge.azurecr.io/quovy-bridge@sha256:' + "c" * 64 + '"}]')
        fake = FakeAzure()
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_install(fake)
        self.assertIn("--digest and --tag", str(caught.exception))
        self.assertEqual(fake.az_calls, [])
        output, _ = self.run_install(fake, [*INSTALL_ARGV, "--digest", DIGEST, "--tag", "0.7.0"])
        self.assertIn("Created Template Spec", output)

    def test_digest_needs_its_bridge_version(self):
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_install(FakeAzure(), [*INSTALL_ARGV, "--digest", DIGEST])
        self.assertIn("--digest needs --tag", str(caught.exception))

    def test_missing_resource_group_stops_before_the_token_prompt(self):
        fake = FakeAzure()
        fake.group_location = None
        with fake_azure(fake) as prompt, self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(INSTALL_ARGV)
        self.assertIn("az group create --name rg-bridge", str(caught.exception))
        prompt.assert_not_called()

    def test_refused_template_spec_names_the_permission(self):
        fake = FakeAzure()
        fake.ts_result = ("ERROR: (AuthorizationFailed) does not have authorization", False)
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_install(fake)
        self.assertIn("Microsoft.Resources/templateSpecs/write", str(caught.exception))
        self.assertIn("AuthorizationFailed", str(caught.exception))

    def test_without_a_registry_the_bridge_pulls_from_quovy_with_no_token_or_import(self):
        # Direct pull is the default: a customer needs no registry, so nothing to import and no token to type.
        self.releases.write_text(json.dumps([{**RELEASE_ENTRY, "agent": "7.84.6", "agentImage": f"quovybridge.azurecr.io/datadog-agent@{AGENT_DIGEST}"}]))
        fake = FakeAzure()
        output, prompt = self.run_install(fake, ["install"])
        prompt.assert_not_called()
        self.assertFalse([c for c in fake.az_calls if c[0] == "acr"])
        self.assertIn("straight from Quovy's registry; nothing is imported and no pull token is needed", output)
        self.assertIn("All checks passed. Continuing: verifying the image signature, then storing the wizard.", output)
        image = f"quovybridge.azurecr.io/quovy-bridge@{DIGEST}"
        # cosign reads Quovy's registry anonymously: the customer's identity holds no AcrPull there.
        self.assertEqual(fake.cosign.call_args.args[0][:2], ["verify", image])
        parameters = fake.spec_files["--template-file"]["parameters"]
        self.assertEqual(parameters["containerImage"]["defaultValue"], image)
        self.assertEqual(parameters["containerRegistryResourceId"]["defaultValue"], "")
        self.assertEqual(parameters["datadogAgentImage"]["defaultValue"], f"quovybridge.azurecr.io/datadog-agent@{AGENT_DIGEST}")
        self.assertEqual(parameters["importJobImage"]["defaultValue"], "")
        form_text = json.dumps(fake.spec_files["--ui-form-definition"])
        for name in constants.PULL_TOKEN_ELEMENTS:
            self.assertNotIn(f'"{name}"', form_text)

    def test_with_a_registry_the_form_keeps_the_pull_token_questions(self):
        fake = FakeAzure()
        self.run_install(fake)
        outputs = fake.spec_files["--ui-form-definition"]["view"]["outputs"]["parameters"]
        self.assertTrue(set(constants.PULL_TOKEN_PARAMETERS) <= set(outputs))

    def test_without_flags_the_only_candidates_are_used_and_named(self):
        fake = FakeAzure()
        output, _ = self.run_install(fake, ["install"])
        self.assertIn("Using the only resource group: rg-bridge", output)
        self.assertIn("Using the only virtual network in westeurope: hub-vnet (resource group rg-network)", output)
        self.assertIn("Bridge subnet 10.0.1.0/27 (the first free /27); Key Vault subnet 10.0.1.32/28", output)
        self.assertEqual(arg_after(az_call(fake, "group", "show"), "--name"), "rg-bridge")
        self.assertEqual(self.preflight.call_args.args[0][1:], ["-g", "rg-bridge", "--vnet", VNET_ID, "--subnet", "10.0.1.0/27", "--from-install"])
        parameters = fake.spec_files["--template-file"]["parameters"]
        self.assertEqual(parameters["virtualNetworkResourceId"]["defaultValue"], VNET_ID)
        self.assertEqual(parameters["bridgeSubnetPrefix"]["defaultValue"], "10.0.1.0/27")
        self.assertEqual(parameters["keyVaultSubnetPrefix"]["defaultValue"], "10.0.1.32/28")
        network_step = fake.spec_files["--ui-form-definition"]["view"]["properties"]["steps"][1]
        subnet = next(e for e in network_step["elements"] if e["name"] == "bridgeSubnetPrefix")
        self.assertEqual(subnet["defaultValue"], "10.0.1.0/27")
        self.assertNotIn("networkMode", json.dumps(network_step))

    def test_several_candidates_are_a_numbered_choice(self):
        fake = FakeAzure()
        fake.groups = ["rg-other", "rg-bridge"]
        fake.vnets.append({"id": VNET_ID + "2", "name": "spoke-vnet", "resourceGroup": "rg-network", "location": "westeurope"})
        output, _ = self.run_install(fake, ["install"], stdin=["2", "x", "1"])
        self.assertIn("More than one resource group was found:\n  1. rg-bridge\n  2. rg-other", output)
        self.assertIn("  1. hub-vnet (resource group rg-network)\n  2. spoke-vnet (resource group rg-network)", output)
        self.assertIn("Enter a number between 1 and 2.", output)
        self.assertEqual(arg_after(az_call(fake, "group", "show"), "--name"), "rg-other")
        self.assertEqual(fake.spec_files["--template-file"]["parameters"]["virtualNetworkResourceId"]["defaultValue"], VNET_ID)

    def test_networks_are_offered_only_in_the_groups_region(self):
        fake = FakeAzure()
        fake.vnets.append({"id": VNET_ID + "2", "name": "far-vnet", "resourceGroup": "rg-network", "location": "eastus2"})
        output, _ = self.run_install(fake, ["install"])
        self.assertIn("Using the only virtual network in westeurope: hub-vnet", output)

    def test_no_candidate_fails_naming_the_flag_before_any_prompt(self):
        for attribute, flag in (("groups", "--resource-group"), ("vnets", "--vnet")):
            with self.subTest(flag=flag):
                fake = FakeAzure()
                setattr(fake, attribute, [])
                with self.assertRaises(bridgectl.BridgectlError) as caught:
                    self.run_install(fake, ["install"])
                self.assertIn(f"Then pass it with {flag}.", str(caught.exception))
                self.assertFalse(any(c[:2] in (["acr", "import"], ["ts", "create"]) for c in fake.az_calls))

    def test_several_candidates_without_a_terminal_fail_naming_the_flag(self):
        fake = FakeAzure()
        fake.vnets.append({"id": VNET_ID + "2", "name": "spoke-vnet", "resourceGroup": "rg-network", "location": "westeurope"})
        with fake_azure(fake), mock.patch.object(prompts, "stdin_is_terminal", return_value=False), self.assertRaises(
            bridgectl.BridgectlError
        ) as caught:
            run_main(["install"])
        self.assertIn("no terminal to choose virtual network in westeurope", str(caught.exception))
        self.assertIn("pass --vnet", str(caught.exception))
        self.preflight.assert_not_called()

    def test_flags_win_over_the_candidates(self):
        fake = FakeAzure()
        fake.groups = ["rg-other"]
        fake.vnets = []
        output, _ = self.run_install(fake)
        self.assertNotIn("Using the only", output)
        self.assertFalse(any(c[:2] == ["group", "list"] for c in fake.az_calls))
        self.assertFalse(any(c[:3] == ["network", "vnet", "list"] for c in fake.az_calls))

    def test_an_installed_group_is_refused_before_a_new_subnet_or_wizard(self):
        # A second wizard would pick another free /27 and replace this version's, while the bridge runs on its own.
        for argv in (["install", "-g", "RG-Bridge", "--vnet", VNET_ID], ["install"]):
            with self.subTest(argv=argv):
                fake = FakeAzure([container_app(resource_group="rg-bridge")])
                with fake_azure(fake) as prompt, self.assertRaises(bridgectl.BridgectlError) as caught:
                    run_main(argv)
                message = str(caught.exception)
                self.assertIn("Resource group rg-bridge already runs the bridge quovy-bridge", message)
                self.assertIn("'bridgectl.py upgrade -g rg-bridge'", message)
                self.assertIn("'bridgectl.py redeploy -g rg-bridge'", message)
                self.assertIn("Nothing was changed.", message)
                self.assertFalse(any(c[:2] in (["network", "vnet"], ["acr", "import"], ["ts", "create"]) for c in fake.az_calls))
                self.preflight.assert_not_called()
                prompt.assert_not_called()

    def test_a_bridge_in_another_group_does_not_stop_install(self):
        fake = FakeAzure([container_app(resource_group="rg-elsewhere")])
        output, _ = self.run_install(fake)
        self.assertIn("Created Template Spec", output)

    def test_a_full_network_stops_install_before_preflight(self):
        fake = FakeAzure()
        fake.vnet = {"addressSpace": {"addressPrefixes": ["10.0.0.0/24"]}, "subnets": [{"addressPrefix": "10.0.0.0/24"}]}
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_install(fake, [a for a in INSTALL_ARGV if a not in ("--subnet", "10.0.250.0/27")])
        self.assertIn("No free /27 and /28 are left in", str(caught.exception))
        self.preflight.assert_not_called()

    def test_a_failed_preflight_stops_install_before_the_token_prompt(self):
        fake = FakeAzure()
        fake.manifest_answers = [False]
        self.preflight.return_value = mock.Mock(returncode=1)
        with fake_azure(fake, key="tok-secret") as prompt, self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(INSTALL_ARGV)
        self.assertIn("nothing was created", str(caught.exception))
        prompt.assert_not_called()
        self.assertFalse(any(c[:2] in (["acr", "show"], ["acr", "import"], ["ts", "create"]) for c in fake.az_calls))

    def test_spec_template_leaves_the_release_template_alone(self):
        bridgectl.spec_template(self.template, "x.azurecr.io/quovy-bridge@" + DIGEST, REGISTRY_ID, network=(VNET_ID, "10.0.1.0/27", "10.0.1.32/28"))
        self.assertNotIn("defaultValue", self.template["parameters"]["containerImage"])
        self.assertEqual(self.template["parameters"]["virtualNetworkResourceId"]["defaultValue"], "")


NETWORK = (VNET_ID, "10.0.1.0/27", "10.0.1.32/28")
# (pull_token, network): a direct-pull install, one with --registry, and the form without install's network.
FORM_VARIANTS = ((False, NETWORK), (True, NETWORK), (True, None), (False, None))


class FormViewTest(unittest.TestCase):
    def setUp(self):
        self.form = json.loads(bridgectl.FORM_PATH.read_text())
        self.view = bridgectl.form_view(self.form)
        self.template = json.loads(bridgectl.TEMPLATE_PATH.read_text())

    def views(self):
        for pull_token, network in FORM_VARIANTS:
            with self.subTest(pull_token=pull_token, network=bool(network)):
                yield pull_token, network, bridgectl.form_view(self.form, pull_token=pull_token, network=network)

    def test_shape_is_the_template_spec_form_view(self):
        self.assertEqual(self.view["$schema"], bridgectl.FORM_VIEW_SCHEMA)
        self.assertEqual(self.view["view"]["kind"], "Form")
        steps = self.view["view"]["properties"]["steps"]
        self.assertEqual([s["name"] for s in steps], ["basics", "network", "reach", "advanced"])
        scope = steps[0]["elements"][0]
        self.assertEqual(scope["type"], "Microsoft.Common.ResourceScope")
        self.assertEqual(
            scope["location"]["resourceTypes"], self.form["parameters"]["config"]["basics"]["location"]["resourceTypes"]
        )
        outputs = self.view["view"]["outputs"]
        self.assertEqual(outputs["kind"], "ResourceGroup")
        self.assertEqual(outputs["resourceGroupId"], "[steps('basics').resourceScope.resourceGroup.id]")

    def test_basics_references_become_step_references(self):
        # Form view has no basics() or location() function; left in, the portal
        # fails the form at load.
        for _, _, view in self.views():
            text = json.dumps(view)
            self.assertNotIn("basics('", text)
            self.assertNotIn("location()", text)
            parameters = view["view"]["outputs"]["parameters"]
            self.assertEqual(parameters["bridgeKey"], "[steps('basics').bridgeKey]")
            self.assertEqual(parameters["location"], "[steps('basics').resourceScope.location.name]")

    def test_every_output_names_an_element_of_the_converted_form(self):
        for _, _, view in self.views():
            steps = view["view"]["properties"]["steps"]
            named = {s["name"]: {e["name"] for e in s["elements"]} for s in steps}
            text = json.dumps([view["view"]["outputs"]["parameters"], [s.get("visible", "") for s in steps], steps])
            for step, element in re.findall(r"steps\('([a-z]+)'\)\.([A-Za-z]+)", text):
                self.assertIn(element, named[step], f"{step}.{element}")

    def test_spec_form_feeds_every_template_parameter_but_the_presets(self):
        for pull_token, network, view in self.views():
            parameters = set(view["view"]["outputs"]["parameters"])
            # What the form leaves out deploys spec_template's preset or the template default.
            left_out = {
                *bridgectl.PRESET_PARAMETERS,
                *FORM_OMITS,
                *(() if pull_token else constants.PULL_TOKEN_PARAMETERS),
                *(constants.NETWORK_CHOICE_PARAMETERS if network else ()),
            }
            self.assertEqual(parameters | left_out, set(self.template["parameters"]))
            self.assertFalse(parameters & left_out)

    def test_advanced_step_hides_behind_the_basics_checkbox(self):
        for pull_token, _, view in self.views():
            steps = {s["name"]: s for s in view["view"]["properties"]["steps"]}
            self.assertIn("showAdvanced", [e["name"] for e in steps["basics"]["elements"]])
            self.assertFalse([n for n, s in steps.items() if "visible" in s])
            for element in steps["advanced"]["elements"]:
                with self.subTest(element=element["name"]):
                    self.assertIn("steps('basics').showAdvanced", element["visible"])
            advanced = {e["name"] for e in steps["advanced"]["elements"]}
            self.assertEqual(bool(advanced & set(constants.PULL_TOKEN_ELEMENTS)), pull_token)
            self.assertFalse(advanced & {*bridgectl.PRESET_ELEMENTS})

    def test_installs_network_is_preset_not_asked(self):
        view = bridgectl.form_view(self.form, pull_token=False, network=NETWORK)
        steps = {s["name"]: {e["name"]: e for e in s["elements"]} for s in view["view"]["properties"]["steps"]}
        self.assertEqual(list(steps["network"]), ["networkInfo", "bridgeSubnetPrefix", "subnetNote"])
        self.assertIn("virtual network hub-vnet (resource group rg-network)", steps["network"]["networkInfo"]["options"]["text"])
        self.assertIn("--vnet", steps["network"]["networkInfo"]["options"]["text"])
        self.assertEqual(steps["network"]["bridgeSubnetPrefix"]["defaultValue"], "10.0.1.0/27")
        self.assertEqual(steps["advanced"]["keyVaultSubnetPrefix"]["defaultValue"], "10.0.1.32/28")
        outputs = view["view"]["outputs"]["parameters"]
        self.assertTrue(outputs["keyVaultSubnetPrefix"].endswith(", steps('advanced').keyVaultSubnetPrefix, '10.0.1.32/28')]"))
        self.assertEqual(outputs["bridgeSubnetPrefix"], "[steps('network').bridgeSubnetPrefix]")
        spec = bridgectl.spec_template(self.template, "x.azurecr.io/quovy-bridge@" + DIGEST, "", network=NETWORK)
        for name in constants.NETWORK_CHOICE_PARAMETERS:
            with self.subTest(parameter=name):
                self.assertIn("defaultValue", spec["parameters"][name])
        self.assertEqual(spec["parameters"]["networkMode"]["defaultValue"], "existing")
        self.assertEqual(spec["parameters"]["virtualNetworkResourceId"]["defaultValue"], VNET_ID)

    def test_public_form_is_unchanged(self):
        before = json.dumps(self.form, sort_keys=True)
        for pull_token, network in FORM_VARIANTS:
            bridgectl.form_view(self.form, pull_token=pull_token, network=network)
        self.assertEqual(json.dumps(self.form, sort_keys=True), before)


class ReleaseImportInstallTest(unittest.TestCase):
    def test_spec_presets_the_job_image_in_the_customer_registry(self):
        names = ("containerImage", "containerRegistryResourceId", "datadogAgentImage", "importJobImage")
        template = {"parameters": {name: {"type": "string"} for name in names}}
        template["parameters"]["datadogAgent"] = {"type": "bool"}
        spec = bridgectl.spec_template(template, "img", REGISTRY_ID, "agent", JOB_IMAGE)
        self.assertEqual(spec["parameters"]["importJobImage"]["defaultValue"], JOB_IMAGE)
        self.assertNotIn("defaultValue", template["parameters"]["importJobImage"])

    def test_uninstall_deletes_the_job_before_its_environment(self):
        order = bridgectl.DELETE_ORDER
        self.assertLess(order.index("Microsoft.App/jobs"), order.index("Microsoft.App/managedEnvironments"))
        self.assertIn("Microsoft.Resources/deploymentScripts", order)


if __name__ == "__main__":
    unittest.main()
