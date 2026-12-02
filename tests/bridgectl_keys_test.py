"""Unit tests for bridgectl_lib/keys.py with every Azure call stubbed."""

import unittest

from bridgectl_fakes import (
    DIGEST,
    IMAGE_A,
    KEY_VAULT_REF,
    SUBSCRIPTION,
    FakeAzure,
    arg_after,
    az_call,
    container_app,
    fake_azure,
    patched_container,
    patched_env,
    patches,
    run_main,
    with_agent,
    with_quovy_agent,
)
from bridgectl_names import bridgectl


class KeyPrefixTest(unittest.TestCase):
    def test_rejects_key_without_prefix(self):
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            bridgectl.read_key(lambda _prompt: "sk_not_a_bridge_key")
        self.assertIn("qbr_", str(caught.exception))

    def test_rejects_empty_key(self):
        with self.assertRaises(bridgectl.BridgectlError):
            bridgectl.read_key(lambda _prompt: "   ")

    def test_accepts_and_trims_prefixed_key(self):
        self.assertEqual(bridgectl.read_key(lambda _prompt: " qbr_abc \n"), "qbr_abc")


class SecretPutTest(unittest.TestCase):
    def test_put_body_and_url(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake):
            run_main(["set-key"])
        method, url, body = fake.requests[0]
        self.assertEqual(method, "PUT")
        self.assertEqual(
            url,
            f"https://management.azure.com/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-bridge"
            "/providers/Microsoft.KeyVault/vaults/quovy-bridge-abc123/secrets/quovy-bridge-key"
            "?api-version=2023-07-01",
        )
        self.assertEqual(body["properties"]["value"], "qbr_" + "k" * 40)
        self.assertEqual(body["tags"], {"workload": "quovy-private-bridge"})
        self.assertEqual(set(body), {"properties", "tags"})


class AttachUpdateTest(unittest.TestCase):
    def patch_body(self, fake):
        found = patches(fake)
        self.assertEqual(len(found), 1, "the key must be attached in exactly one update")
        _method, url, body = found[0]
        self.assertEqual(
            url,
            f"https://management.azure.com/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-bridge"
            "/providers/Microsoft.App/containerApps/quovy-bridge?api-version=2024-03-01",
        )
        return body

    def test_the_app_is_read_again_after_the_key_prompt(self):
        # The prompt can stay open for minutes: an image the import job rolled meanwhile must survive the PATCH.
        fake = FakeAzure([container_app()])
        rolled = "contosoacr.azurecr.io/quovy-bridge@" + DIGEST

        def paste(_question):
            fake.apps = [container_app(image=rolled)]
            return "qbr_" + "k" * 40

        with fake_azure(fake) as prompt:
            prompt.side_effect = paste
            run_main(["set-key"])
        self.assertEqual(patched_container(fake)["image"], rolled)

    def test_single_update_sets_secret_env_scale_and_tags(self):
        fake = FakeAzure([container_app(replicas="3")], stored_version="v7")
        with fake_azure(fake):
            output = run_main(["set-key"])
        body = self.patch_body(fake)
        self.assertEqual(body["properties"]["configuration"]["secrets"], [KEY_VAULT_REF])
        container = body["properties"]["template"]["containers"][0]
        env = {item["name"]: item for item in container["env"]}
        self.assertEqual(env["QUOVY_BRIDGE_KEY"], {"name": "QUOVY_BRIDGE_KEY", "secretRef": "bridge-key"})
        self.assertEqual(env["BRIDGE_KEY_VERSION"], {"name": "BRIDGE_KEY_VERSION", "value": "v7"})
        self.assertEqual(env["QUOVY_API_URL"]["value"], "https://api.quovy.com")
        self.assertEqual(container["image"], IMAGE_A)
        self.assertEqual(body["properties"]["template"]["scale"], {"minReplicas": 3, "maxReplicas": 3, "rules": []})
        self.assertEqual(
            body["tags"],
            {
                "workload": "quovy-private-bridge",
                "replicas": "3",
                "keyStored": "true",
                "databaseCredentialsStored": "false",
                "datadogApiKeyStored": "false",
            },
        )
        self.assertIn("v7", output)
        self.assertIn("3 replica", output)

    def test_secrets_come_from_list_secrets_with_their_values(self):
        # The list output carries no secret values, so restating it would blank
        # any plain secret the customer added beside the key reference.
        fake = FakeAzure([container_app(key_stored=True)])
        fake.secret_values = [
            dict(KEY_VAULT_REF),
            {"name": "database-credentials", "value": '{"mysql://db.internal:3306":{"user":"u","password":"p"}}'},
        ]
        with fake_azure(fake):
            run_main(["set-key"])
        self.assertEqual([r[0] for r in fake.requests], ["PUT", "GET", "POST", "PATCH", "GET"])
        self.assertTrue(fake.requests[2][1].endswith("/containerApps/quovy-bridge/listSecrets?api-version=2024-03-01"))
        secrets = self.patch_body(fake)["properties"]["configuration"]["secrets"]
        self.assertEqual([s["name"] for s in secrets], ["database-credentials", "bridge-key"])
        self.assertIn('"password":"p"', secrets[0]["value"])

    def test_tags_are_read_back_and_a_mismatch_fails(self):
        fake = FakeAzure([container_app()])
        fake.tags_after_patch = {"workload": "quovy-private-bridge", "replicas": "2"}
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["set-key"])
        self.assertIn("keyStored", str(caught.exception))
        self.assertIn("az tag update --resource-id /subscriptions/", str(caught.exception))
        self.assertEqual([r[0] for r in fake.requests], ["PUT", "GET", "POST", "PATCH", "GET"])

    def test_replacing_key_keeps_one_secret_and_bumps_version(self):
        fake = FakeAzure([container_app(key_stored=True)], stored_version="v9")
        with fake_azure(fake):
            run_main(["set-key"])
        body = self.patch_body(fake)
        secrets = body["properties"]["configuration"]["secrets"]
        self.assertEqual([s["name"] for s in secrets], ["bridge-key"])
        self.assertEqual(patched_env(fake)["BRIDGE_KEY_VERSION"], "v9")

    def test_missing_replicas_tag_fails_before_any_write(self):
        fake = FakeAzure([container_app(replicas="")])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["set-key"])
        self.assertIn("replicas", str(caught.exception))
        self.assertEqual(fake.requests, [])


class ReuseTest(unittest.TestCase):
    def test_reuse_skips_prompt_and_put(self):
        fake = FakeAzure([container_app()], stored_version="v3")
        with fake_azure(fake) as prompt:
            output = run_main(["set-key", "--reuse"])
        prompt.assert_not_called()
        self.assertEqual([r[0] for r in fake.requests], ["GET", "GET", "POST", "PATCH", "GET"])
        self.assertEqual(patched_env(fake)["BRIDGE_KEY_VERSION"], "v3")
        self.assertIn("Re-attached", output)

    def test_a_failed_attach_says_the_key_is_stored_and_to_finish_with_reuse(self):
        fake = FakeAzure([container_app()], stored_version="v4")
        fake.patch_status = 409
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["set-key"])
        message = str(caught.exception)
        self.assertIn("(409)", message)
        self.assertIn("The bridge key is stored in Key Vault quovy-bridge-abc123 (secret version v4)", message)
        self.assertIn("Finish with: bridgectl.py set-key --reuse -g rg-bridge", message)
        self.assertIsNone(caught.exception.next_step, "ARM's generic 'run the command again' would contradict it")

    def test_a_permission_failure_after_the_store_says_what_to_fix_first(self):
        fake = FakeAzure([container_app()], stored_version="v4")
        fake.patch_status = 403
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["set-key"])
        message = str(caught.exception)
        self.assertLess(message.index("Contributor on the resource group"), message.index("Finish with: bridgectl.py set-key --reuse"))

    def test_reuse_without_stored_secret_explains(self):
        fake = FakeAzure([container_app()], stored_version=None)
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["set-key", "--reuse"])
        self.assertIn("without --reuse", str(caught.exception))
        self.assertEqual([r[0] for r in fake.requests], ["GET"])


class DatadogAgentHintTest(unittest.TestCase):
    # A parked deployment has no agent and set-key adds none.
    def test_set_key_without_an_agent_names_the_step_that_adds_it(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake):
            output = run_main(["set-key"])
        self.assertIn("redeploy --datadog-agent on", output)
        containers = patches(fake)[0][2]["properties"]["template"]["containers"]
        self.assertEqual([c["name"] for c in containers], ["quovy-bridge"])

    def test_set_key_with_an_agent_prints_no_agent_step(self):
        for add in (with_agent, with_quovy_agent):
            fake = FakeAzure([add(container_app())])
            with fake_azure(fake):
                output = run_main(["set-key"])
            self.assertNotIn("--datadog-agent on", output, add.__name__)


class HealthProbeTest(unittest.TestCase):
    def test_set_key_adds_the_liveness_probe_on_the_installed_port(self):
        # The parked revision has no probe; the revision that runs the bridge must
        # get it in the same PATCH that removes the sleep command.
        fake = FakeAzure([container_app(health_port=8080)])
        with fake_azure(fake):
            run_main(["set-key"])
        container = patched_container(fake)
        self.assertNotIn("command", container)
        self.assertEqual(container["probes"], [bridgectl.liveness_probe(8080)])
        self.assertEqual(container["probes"][0]["httpGet"], {"path": "/healthz", "port": 8080})
        self.assertEqual(patched_env(fake)["BRIDGE_HEALTH_PORT"], "8080")

    def test_set_key_without_a_health_port_adds_no_probe(self):
        # An installation from before 0.2.0, or one turned off for an old image.
        fake = FakeAzure([container_app()])
        with fake_azure(fake):
            run_main(["set-key"])
        self.assertNotIn("probes", patched_container(fake))

    def test_set_key_reuse_keeps_one_liveness_probe(self):
        fake = FakeAzure([container_app(key_stored=True, health_port=9090)])
        with fake_azure(fake):
            run_main(["set-key", "--reuse"])
        self.assertEqual(patched_container(fake)["probes"], [bridgectl.liveness_probe(9090)])

    def test_allow_keeps_the_probe_on_a_running_bridge(self):
        fake = FakeAzure([container_app(key_stored=True, health_port=8080)])
        with fake_azure(fake):
            run_main(["allow", "add", "https://new.internal.example.com"])
        self.assertEqual(patched_container(fake)["probes"], [bridgectl.liveness_probe(8080)])

    def test_status_shows_the_probe_and_restart_counts(self):
        fake = FakeAzure([container_app(key_stored=True, health_port=8080)])
        with fake_azure(fake):
            output = run_main(["status"])
        # 5 min of 200s after losing Quovy (bridge health.ts), then 3 failed probes 30 s apart.
        self.assertIn(
            "Health           liveness probe on port 8080 /healthz: the platform restarts a bridge about 6.5 minutes "
            "after it loses Quovy", output)
        self.assertIn("r1 restarts 3", output)
        query = arg_after(az_call(fake, "containerapp", "replica", "list"), "--query")
        self.assertIn("restartCount", query)

    def test_status_says_how_to_turn_health_on_when_off(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake):
            output = run_main(["status"])
        self.assertIn("Health           off", output)
        self.assertIn("redeploy --health-port 8080", output)

    def test_status_on_a_parked_install_says_set_key_adds_the_probe(self):
        fake = FakeAzure([container_app(health_port=8080)])
        with fake_azure(fake):
            output = run_main(["status"])
        self.assertIn("set-key adds the liveness probe", output)

    def test_status_flags_a_port_without_a_probe(self):
        app = container_app(key_stored=True, health_port=8080)
        del app["properties"]["template"]["containers"][0]["probes"]
        fake = FakeAzure([app])
        with fake_azure(fake):
            output = run_main(["status"])
        self.assertIn("no probe uses it; run set-key --reuse", output)


class RotateTest(unittest.TestCase):
    def test_rotate_warns_then_stores_the_key(self):
        fake = FakeAzure([container_app(key_stored=True)], stored_version="v4")
        with fake_azure(fake) as prompt:
            output = run_main(["rotate"])
        prompt.assert_called_once()
        self.assertIn("keeps accepting the old key for 24 hours", output)
        self.assertIn("the bridge stays connected if you run this within that window", output)
        self.assertIn(
            '"Keep the current key working for 24 hours" was unticked, the old key stopped at once '
            "and the bridge is offline until this command finishes",
            output,
        )
        self.assertNotIn("the moment Quovy issues the new one", output)
        self.assertEqual([r[0] for r in fake.requests], ["PUT", "GET", "POST", "PATCH", "GET"])
        self.assertIn("v4", output)


if __name__ == "__main__":
    unittest.main()
