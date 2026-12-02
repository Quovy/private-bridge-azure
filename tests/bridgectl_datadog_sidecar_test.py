"""Unit tests for bridgectl_lib/datadog_sidecar.py with every Azure call stubbed."""

import contextlib
import io
import tempfile
import unittest
from unittest import mock

from bridgectl_fakes import (
    AGENT_DIGEST,
    DIGEST,
    IMPORT_ARGV,
    KEY_VAULT_REF,
    RELEASES,
    FakeAzure,
    arg_after,
    az_call,
    container_app,
    fake_azure,
    github_releases,
    patches,
    releases_file,
    run_main,
    with_agent,
    with_quovy_agent,
    with_releases,
)
from bridgectl_names import bridgectl

from bridgectl_lib import release_catalog

ACR_BRIDGE = "contosoacr.azurecr.io/quovy-bridge@sha256:" + "a" * 64
AGENT_RELEASES = [{**RELEASES[0], "agent": "7.84.6", "agentImage": f"quovybridge.azurecr.io/datadog-agent@{AGENT_DIGEST}"}]
DATADOG_KEY = "0123456789abcdef0123456789abcdef"
BRIDGE_KEY_VALUE = "qbr_wsp_1.brg_2.secret"


class QuovyKeyAgentTest(unittest.TestCase):
    def keyed_fake(self):
        fake = FakeAzure([with_quovy_agent(container_app(key_stored=True, health_port=8080, image=ACR_BRIDGE))])
        fake.secret_values = [dict(KEY_VAULT_REF, value=BRIDGE_KEY_VALUE)]
        return fake

    def agent_in(self, patch):
        return next(c for c in patch[2]["properties"]["template"]["containers"] if c["name"] == "datadog-agent")

    def test_set_key_leaves_the_tags_the_bridge_writes(self):
        # Rewriting DD_TAGS from the key would replace the ENC[] handles with literal ids.
        fake = self.keyed_fake()
        with fake_azure(fake, key="qbr_" + "k" * 40):
            run_main(["set-key"])
        agent = self.agent_in(patches(fake)[0])
        tags = next(e["value"] for e in agent["env"] if e["name"] == "DD_TAGS")
        self.assertIn(bridgectl.DATADOG_QUOVY_TAG_HANDLES, tags)
        self.assertEqual(agent["command"][:2], ["/bin/sh", "-c"])

    def test_allow_add_keeps_the_wait_and_the_shared_directory(self):
        fake = self.keyed_fake()
        with fake_azure(fake):
            run_main(["allow", "add", "https://crm.internal.example.com"])
        patch = patches(fake)[0]
        agent = self.agent_in(patch)
        self.assertIn("until [ -s", agent["command"][2])
        bridge = patch[2]["properties"]["template"]["containers"][0]
        self.assertIn({"name": "BRIDGE_DATADOG_DIR", "value": bridgectl.DATADOG_KEYS_PATH}, bridge["env"])
        self.assertIn(bridgectl.DATADOG_KEYS_MOUNT, [m["mountPath"] for m in bridge["volumeMounts"]])

    def test_redeploy_keeps_the_agent_on_quovys_key(self):
        record = bridgectl.install_record(with_quovy_agent(container_app(key_stored=True, health_port=8080)))
        parameters = bridgectl.redeploy_parameters({"parameters": {}}, record)["parameters"]
        self.assertEqual(parameters["datadogAgent"], {"value": True})
        self.assertEqual(parameters["datadogApiKeyStored"], {"value": False})
        self.assertEqual(parameters["datadogAgentImage"], {"value": f"contosoacr.azurecr.io/datadog-agent@{AGENT_DIGEST}"})
        self.assertEqual(parameters["datadogTags"], {"value": ""})
        self.assertNotIn("datadogSite", parameters)

    def test_redeploy_turns_the_agent_on_or_off(self):
        bare = bridgectl.install_record(container_app(key_stored=True, health_port=8080))
        image = f"contosoacr.azurecr.io/datadog-agent@{AGENT_DIGEST}"
        on = bridgectl.redeploy_parameters({"parameters": {}}, bare, None, True, image)["parameters"]
        self.assertEqual(on["datadogAgent"], {"value": True})
        self.assertEqual(on["datadogAgentImage"], {"value": image})
        kept = bridgectl.redeploy_parameters({"parameters": {}}, bare)["parameters"]
        self.assertEqual(kept["datadogAgent"], {"value": False})
        running = bridgectl.install_record(with_quovy_agent(container_app(key_stored=True, health_port=8080)))
        off = bridgectl.redeploy_parameters({"parameters": {}}, running, None, False)["parameters"]
        self.assertEqual(off["datadogAgent"], {"value": False})

    def test_status_says_the_agent_waits_for_quovys_key(self):
        record = bridgectl.install_record(with_quovy_agent(container_app(key_stored=True, health_port=8080)))
        self.assertIn("reporting with the key Quovy sends", bridgectl.datadog_state(record))
        bare = bridgectl.install_record(container_app(key_stored=True))
        self.assertIn("redeploy --datadog-agent on", bridgectl.datadog_state(bare))


class SetDatadogKeyTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.releases = releases_file(self.directory.name, AGENT_RELEASES)

    def keyed_fake(self, **kwargs):
        fake = FakeAzure([container_app(key_stored=True, health_port=8080, image=ACR_BRIDGE, **kwargs)])
        fake.secret_values = [dict(KEY_VAULT_REF, value=BRIDGE_KEY_VALUE)]
        return fake

    def run_set(self, fake, *extra, key=DATADOG_KEY):
        with fake_azure(fake, key=key):
            return run_main(["set-datadog-key", "--releases-file", self.releases, *extra])

    def test_a_failed_patch_says_the_key_is_stored_and_to_finish_with_reuse(self):
        fake = self.keyed_fake()
        fake.patch_status = 409
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_set(fake)
        self.assertIn("is stored in Key Vault quovy-bridge-abc123", str(caught.exception))
        # The release the agent was chosen from goes into the retry, or it could start a different agent.
        self.assertIn(
            f"Finish with: bridgectl.py set-datadog-key --reuse --site datadoghq.com --releases-file {self.releases} -g rg-bridge",
            str(caught.exception),
        )

    def test_stores_the_key_and_adds_the_agent_in_one_patch(self):
        fake = self.keyed_fake()
        output = self.run_set(fake)
        (put,) = [r for r in fake.requests if r[0] == "PUT"]
        self.assertIn("/vaults/quovy-bridge-abc123/secrets/quovy-bridge-datadog-api-key?", put[1])
        self.assertEqual(put[2]["properties"]["value"], DATADOG_KEY)
        self.assertNotIn(DATADOG_KEY, output)
        manifest_call = az_call(fake, "acr", "manifest", "show")
        self.assertEqual(arg_after(manifest_call, "--name"), f"datadog-agent@{AGENT_DIGEST}")
        (patch,) = patches(fake)
        body = patch[2]
        bridge, agent = body["properties"]["template"]["containers"]
        unchanged = {k: v for k, v in fake.apps[0]["properties"]["template"]["containers"][0].items() if k != "imageType"}
        self.assertEqual(bridge, unchanged)
        expected = bridgectl.datadog_agent_container(
            f"contosoacr.azurecr.io/datadog-agent@{AGENT_DIGEST}",
            "datadoghq.com",
            "quovy-bridge-abc123",
            "env:prod deployment-model:bridge component:bridge workspace:wsp_1 bridge:brg_2",
        )
        expected["env"].append({"name": "DATADOG_API_KEY_VERSION", "value": "v2"})
        self.assertEqual(agent, expected)
        secrets = {s["name"]: s for s in body["properties"]["configuration"]["secrets"]}
        self.assertEqual(set(secrets), {"bridge-key", "datadog-api-key", "datadog-checks"})
        self.assertEqual(secrets["bridge-key"]["value"], BRIDGE_KEY_VALUE)
        self.assertEqual(
            secrets["datadog-api-key"]["keyVaultUrl"],
            "https://quovy-bridge-abc123.vault.azure.net/secrets/quovy-bridge-datadog-api-key",
        )
        self.assertIn("url: http://localhost:8080/healthz", secrets["datadog-checks"]["value"])
        self.assertEqual(body["properties"]["template"]["volumes"], [bridgectl.datadog_volume()])
        self.assertEqual(body["tags"]["datadogApiKeyStored"], "true")
        self.assertEqual(body["tags"]["keyStored"], "true")
        self.assertIn("as host quovy-bridge-abc123", output)

    def test_rejects_a_value_that_is_not_an_api_key(self):
        fake = self.keyed_fake()
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_set(fake, key="qbr_" + "k" * 40)
        self.assertIn("32 lowercase hexadecimal", str(caught.exception))
        self.assertEqual([r for r in fake.requests if r[0] in ("PUT", "PATCH")], [])

    def test_refuses_without_healthz(self):
        fake = FakeAzure([container_app(key_stored=True, image=ACR_BRIDGE)])
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_set(fake)
        self.assertIn("redeploy --health-port 8080", str(caught.exception))
        self.assertEqual(fake.requests, [])

    def test_refuses_an_agent_image_that_was_not_imported(self):
        fake = self.keyed_fake()
        fake.manifest_present = False
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_set(fake)
        self.assertIn(f"contosoacr.azurecr.io/datadog-agent@{AGENT_DIGEST} is not in your registry", str(caught.exception))
        self.assertIn(f"--agent-digest {AGENT_DIGEST}", str(caught.exception))
        self.assertEqual([r for r in fake.requests if r[0] in ("PUT", "PATCH")], [])

    def test_refuses_a_bridge_pulled_from_ghcr(self):
        fake = FakeAzure([container_app(key_stored=True, health_port=8080)])
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_set(fake)
        self.assertIn("carries no Datadog agent image", str(caught.exception))

    def test_parked_bridge_reports_without_bridge_ids(self):
        fake = FakeAzure([container_app(health_port=8080, image=ACR_BRIDGE)])
        output = self.run_set(fake)
        _, agent = patched_containers = patches(fake)[0][2]["properties"]["template"]["containers"]
        self.assertEqual(len(patched_containers), 2)
        env = {e["name"]: e.get("value") for e in agent["env"]}
        self.assertEqual(env["DD_TAGS"], bridgectl.DATADOG_BASE_TAGS)
        self.assertIn("--reuse after set-key", output)
        self.assertEqual(patches(fake)[0][2]["tags"]["keyStored"], "false")

    def test_reuse_reattaches_and_keeps_the_running_image_and_site(self):
        fake = self.keyed_fake()
        with_agent(fake.apps[0])
        fake.secret_values = [dict(s, value="v") for s in fake.apps[0]["properties"]["configuration"]["secrets"]]
        fake.secret_values[0]["value"] = BRIDGE_KEY_VALUE
        with fake_azure(fake, key="unused") as prompt:
            run_main(["set-datadog-key", "--reuse"])
        prompt.assert_not_called()
        self.assertEqual([r[0] for r in fake.requests if "Microsoft.KeyVault" in r[1]], ["GET"])
        containers = patches(fake)[0][2]["properties"]["template"]["containers"]
        self.assertEqual([c["name"] for c in containers], ["quovy-bridge", "datadog-agent"])
        env = {e["name"]: e.get("value") for e in containers[1]["env"]}
        self.assertEqual(env["DD_SITE"], "datadoghq.eu")
        self.assertEqual(env["DATADOG_API_KEY_VERSION"], "v2")
        self.assertEqual(containers[1]["image"], f"contosoacr.azurecr.io/datadog-agent@{AGENT_DIGEST}")
        self.assertEqual(len([s for s in patches(fake)[0][2]["properties"]["configuration"]["secrets"] if s["name"] == "datadog-api-key"]), 1)

    def test_remove_drops_the_agent_its_secrets_and_volume(self):
        fake = self.keyed_fake()
        with_agent(fake.apps[0])
        fake.secret_values = None
        with fake_azure(fake):
            output = run_main(["set-datadog-key", "--remove"])
        body = patches(fake)[0][2]
        self.assertEqual([c["name"] for c in body["properties"]["template"]["containers"]], ["quovy-bridge"])
        self.assertEqual(body["properties"]["template"]["volumes"], [])
        self.assertEqual([s["name"] for s in body["properties"]["configuration"]["secrets"]], ["bridge-key"])
        self.assertEqual(body["tags"]["datadogApiKeyStored"], "false")
        self.assertEqual([r for r in fake.requests if r[0] == "PUT"], [])
        self.assertIn("revoke it in Datadog", output)

    def test_other_commands_keep_the_agent_and_its_tag(self):
        fake = self.keyed_fake(database_stored=True)
        with_agent(fake.apps[0])
        fake.secret_values = None
        with fake_azure(fake):
            run_main(["set-key", "--reuse"])
            run_main(["allow", "add", "https://new.internal.example.com"])
        set_key, allow = patches(fake)
        for body in (set_key[2], allow[2]):
            self.assertEqual([c["name"] for c in body["properties"]["template"]["containers"]], ["quovy-bridge", "datadog-agent"])
        self.assertEqual(set_key[2]["tags"]["datadogApiKeyStored"], "true")

    def test_status_names_the_agent(self):
        fake = self.keyed_fake()
        with_agent(fake.apps[0])
        record = bridgectl.install_record(fake.apps[0])
        self.assertEqual(
            bridgectl.datadog_state(record),
            "agent reporting to datadoghq.eu as host quovy-bridge-abc123, key version dd-old",
        )
        self.assertTrue(bridgectl.datadog_state(bridgectl.install_record(container_app())).startswith("off:"))


class SetKeyTagsTheAgentTest(unittest.TestCase):
    def test_set_key_gives_a_running_agent_the_new_keys_ids(self):
        # The agent started while parked reports without ids; set-key must not leave it so.
        fake = FakeAzure([container_app(health_port=8080, image=ACR_BRIDGE)])
        app = with_agent(fake.apps[0])
        tags = next(e for e in app["properties"]["template"]["containers"][1]["env"] if e["name"] == "DD_TAGS")
        tags["value"] = bridgectl.DATADOG_BASE_TAGS
        fake.secret_values = None
        with fake_azure(fake, key="qbr_wsp_9.brg_8.secret"):
            run_main(["set-key"])
        agent = patches(fake)[0][2]["properties"]["template"]["containers"][1]
        env = {e["name"]: e.get("value") for e in agent["env"]}
        self.assertEqual(env["DD_TAGS"], bridgectl.DATADOG_BASE_TAGS + " workspace:wsp_9 bridge:brg_8")
        self.assertEqual(env["DD_SITE"], "datadoghq.eu")

    def test_set_key_reuse_takes_the_ids_from_the_stored_key(self):
        fake = FakeAzure([with_agent(container_app(key_stored=True, health_port=8080, image=ACR_BRIDGE))])
        fake.secret_values = [dict(KEY_VAULT_REF, value="qbr_wsp_7.brg_6.secret")]
        with fake_azure(fake):
            run_main(["set-key", "--reuse"])
        agent = patches(fake)[0][2]["properties"]["template"]["containers"][1]
        env = {e["name"]: e.get("value") for e in agent["env"]}
        self.assertEqual(env["DD_TAGS"], bridgectl.DATADOG_BASE_TAGS + " workspace:wsp_7 bridge:brg_6")

    def test_set_key_without_an_agent_adds_none(self):
        fake = FakeAzure([container_app(health_port=8080)])
        with fake_azure(fake):
            run_main(["set-key"])
        self.assertEqual(len(patches(fake)[0][2]["properties"]["template"]["containers"]), 1)


class SetDatadogKeyArgumentsTest(unittest.TestCase):
    def test_version_is_refused_once_an_agent_runs(self):
        fake = FakeAzure([with_agent(container_app(key_stored=True, health_port=8080, image=ACR_BRIDGE))])
        with fake_azure(fake, key=DATADOG_KEY), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["set-datadog-key", "--version", "0.2.0"])
        self.assertIn("upgrade --version 0.2.0", str(caught.exception))
        self.assertEqual(fake.requests, [])

    def test_unknown_site_is_refused_before_anything_runs(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit):
            bridgectl.build_parser().parse_args(["set-datadog-key", "--site", "datadoghq.con"])
        self.assertIn("invalid choice", stderr.getvalue())

    def test_release_without_an_agent_names_the_release_that_has_one(self):
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            bridgectl.release_agent_digest(RELEASES[0])
        self.assertIn("from installer 0.2.0", str(caught.exception))

    def test_volumes_are_restated_with_only_fields_the_api_accepts(self):
        app = with_agent(container_app(key_stored=True, health_port=8080, image=ACR_BRIDGE))
        app["properties"]["template"]["volumes"][0]["newerField"] = "x"
        record = bridgectl.install_record(app)
        self.assertEqual(record["volumes"], [bridgectl.datadog_volume()])


class DatadogUpgradeTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.releases = releases_file(self.directory.name, AGENT_RELEASES)

    def test_upgrade_moves_both_images_in_one_revision(self):
        fake = FakeAzure([with_agent(container_app(key_stored=True, image=ACR_BRIDGE), image="contosoacr.azurecr.io/datadog-agent@sha256:" + "f" * 64)])
        with fake_azure(fake):
            run_main(["upgrade", "--releases-file", self.releases])
        names = [arg_after(c, "--name") for c in fake.az_calls if c[:3] == ["acr", "manifest", "show"]]
        self.assertEqual(names, [f"quovy-bridge@{DIGEST}", f"datadog-agent@{AGENT_DIGEST}"])
        (patch,) = patches(fake)
        images = [c["image"] for c in patch[2]["properties"]["template"]["containers"]]
        self.assertEqual(images, [f"contosoacr.azurecr.io/quovy-bridge@{DIGEST}", f"contosoacr.azurecr.io/datadog-agent@{AGENT_DIGEST}"])

    def test_only_the_bridge_image_is_verified_since_quovy_does_not_sign_the_agent(self):
        fake = FakeAzure([with_agent(container_app(key_stored=True, image=ACR_BRIDGE), image="contosoacr.azurecr.io/datadog-agent@sha256:" + "f" * 64)])
        with fake_azure(fake):
            run_main(["upgrade", "--releases-file", self.releases])
        self.assertEqual([c.args[0][1] for c in fake.cosign.call_args_list], [f"contosoacr.azurecr.io/quovy-bridge@{DIGEST}"])

    def test_upgrade_without_an_agent_adds_none(self):
        fake = FakeAzure([container_app(key_stored=True, image=ACR_BRIDGE)])
        with fake_azure(fake):
            run_main(["upgrade", "--releases-file", self.releases])
        self.assertEqual(len(patches(fake)[0][2]["properties"]["template"]["containers"]), 1)

    def test_redeploy_parameters_come_from_the_running_agent(self):
        record = bridgectl.install_record(with_agent(container_app(key_stored=True, health_port=8080)))
        parameters = bridgectl.redeploy_parameters({"parameters": {"datadogApiKeyStored": {"value": False}}}, record)["parameters"]
        self.assertEqual(parameters["datadogApiKeyStored"], {"value": True})
        self.assertEqual(parameters["datadogAgentImage"], {"value": f"contosoacr.azurecr.io/datadog-agent@{AGENT_DIGEST}"})
        self.assertEqual(parameters["datadogSite"], {"value": "datadoghq.eu"})
        self.assertEqual(parameters["datadogTags"], {"value": "workspace:wsp_1 bridge:brg_2"})
        without = bridgectl.redeploy_parameters({"parameters": {}}, bridgectl.install_record(container_app()))["parameters"]
        self.assertEqual(without["datadogApiKeyStored"], {"value": False})
        self.assertNotIn("datadogAgentImage", without)

    def test_import_image_brings_the_agent_beside_the_bridge(self):
        fake = FakeAzure()
        with fake_azure(fake, key="tok-secret"):
            output = run_main([*IMPORT_ARGV, "--agent-digest", AGENT_DIGEST, "--agent-tag", "7.84.6"])
        imports = [(arg_after(c, "--source"), arg_after(c, "--image")) for c in fake.az_calls if c[:2] == ["acr", "import"]]
        self.assertEqual(imports[-1], (f"quovybridge.azurecr.io/datadog-agent@{AGENT_DIGEST}", "datadog-agent:7.84.6"))
        self.assertIn(f'"datadogAgentImage": {{ "value": "contosoacr.azurecr.io/datadog-agent@{AGENT_DIGEST}" }}', output)

    def test_import_image_wants_both_agent_flags(self):
        with fake_azure(FakeAzure()), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main([*IMPORT_ARGV, "--agent-digest", AGENT_DIGEST])
        self.assertIn("go together", str(caught.exception))


class SetDatadogKeyLocalFirstTest(unittest.TestCase):
    """Without --version the agent comes from this copy's releases.json when it lists the installed bridge."""

    def run_set(self, local, fetch):
        fake = FakeAzure([container_app(key_stored=True, health_port=8080, image=ACR_BRIDGE)])
        fake.secret_values = [dict(KEY_VAULT_REF, value=BRIDGE_KEY_VALUE)]
        with fake_azure(fake, key=DATADOG_KEY), with_releases(self, local), \
                mock.patch.object(release_catalog, "fetch_text", side_effect=fetch) as fetched:
            run_main(["set-datadog-key"])
        return fake, fetched

    def agent_image(self, fake):
        return patches(fake)[0][2]["properties"]["template"]["containers"][1]["image"]

    def test_listed_digest_needs_no_network(self):
        local = [dict(AGENT_RELEASES[0], image=ACR_BRIDGE)]
        fake, fetched = self.run_set(local, bridgectl.BridgectlError("404"))
        fetched.assert_not_called()
        self.assertEqual(self.agent_image(fake), f"contosoacr.azurecr.io/datadog-agent@{AGENT_DIGEST}")

    def test_unlisted_digest_falls_back_to_github(self):
        newer = "sha256:" + "e" * 64
        remote = [dict(AGENT_RELEASES[0], version="0.9.0", image=ACR_BRIDGE, agentImage=f"quovybridge.azurecr.io/datadog-agent@{newer}")]
        fake, fetched = self.run_set(AGENT_RELEASES, github_releases("0.9.0", remote))
        self.assertEqual(fetched.call_count, 2)
        self.assertEqual(self.agent_image(fake), f"contosoacr.azurecr.io/datadog-agent@{newer}")


if __name__ == "__main__":
    unittest.main()
