"""Unit tests for bridgectl_lib/release_import.py with every Azure call stubbed."""

import datetime
import unittest

from bridgectl_fakes import (
    AZ_DENIED,
    DIGEST,
    JOB_IMAGE,
    FakeAzure,
    container_app,
    fake_azure,
    import_job,
    patches,
    run_main,
)
from bridgectl_names import bridgectl

from bridgectl_lib import release_import


def days_from_now(days):
    return int((datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=days, hours=1)).timestamp())


class ReleaseImportStatusTest(unittest.TestCase):
    def status(self, fake):
        with fake_azure(fake):
            return run_main(["status"])

    def test_without_a_job_says_imports_are_by_hand(self):
        app = container_app(key_stored=True, image=f"contosoacr.azurecr.io/quovy-bridge@{DIGEST}")
        output = self.status(FakeAzure([app]))
        self.assertIn(
            "Release import   off: no pull token stored, so new releases are imported by hand (import-image, then upgrade)",
            output,
        )

    def test_direct_pull_needs_only_upgrade(self):
        app = container_app(key_stored=True, image=f"quovybridge.azurecr.io/quovy-bridge@{DIGEST}")
        output = self.status(FakeAzure([app]))
        self.assertIn(
            "Release import   not needed: the bridge pulls from Quovy's registry, "
            "so 'bridgectl.py upgrade' is all a new release takes",
            output,
        )
        self.assertNotIn("import-image", output)

    def test_shows_the_last_run_and_the_token_expiry(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.import_job = import_job()
        fake.vault_secrets = {
            "quovy-bridge-pull-token": {"properties": {"attributes": {"exp": days_from_now(200)}}},
            "quovy-bridge-import-state": {"tags": {
                "result": "imported", "version": "0.10.0", "digest": DIGEST, "at": "2026-10-28T17:17:03Z",
                "failures": "0", "message": "imported quovy-bridge:0.10.0 with its signature",
            }},
        }
        fake.job_execution = {"status": "Succeeded", "start": "2026-10-28T17:17:00Z"}
        output = self.status(fake)
        self.assertIn("job quovy-bridge-import, hourly: imports each release; 'bridgectl.py upgrade' moves the bridge", output)
        self.assertRegex(output, r"token contoso expires \d{4}-\d{2}-\d{2} \(200 days left\)")
        self.assertIn(f"last run 2026-10-28T17:17:03Z: imported 0.10.0 {DIGEST[:19]}\n", output)
        self.assertIn("imported quovy-bridge:0.10.0 with its signature", output)
        self.assertIn("latest execution Succeeded at 2026-10-28T17:17:00Z", output)

    def test_warns_a_week_before_the_token_expires(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.import_job = import_job(auto_upgrade="true")
        fake.vault_secrets = {"quovy-bridge-pull-token": {"properties": {"attributes": {"exp": days_from_now(3)}}}}
        output = self.status(fake)
        self.assertIn("imports each release and moves the bridge onto it", output)
        self.assertIn("expires in 3 days: ask Quovy for a new token", output)
        self.assertIn("no run yet", output)

    def test_says_an_expired_token_and_the_failure_count(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.import_job = import_job()
        fake.vault_secrets = {
            "quovy-bridge-pull-token": {"properties": {"attributes": {"exp": days_from_now(-3)}}},
            "quovy-bridge-import-state": {"tags": {"result": "token-expired", "at": "t", "failures": "2"}},
        }
        output = self.status(fake)
        self.assertIn("EXPIRED: ask Quovy for a new token", output)
        self.assertIn("token-expired", output)
        self.assertIn("2 failure(s)", output)

    def test_a_missing_token_secret_says_how_to_store_one(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.import_job = import_job()
        output = self.status(fake)
        self.assertIn("no quovy-bridge-pull-token in quovy-bridge-abc123: store one with 'bridgectl.py set-pull-token'", output)

    def test_a_job_az_cannot_read_is_one_line_and_the_rest_of_status_prints(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.import_job = (AZ_DENIED, False)
        output = self.status(fake)
        self.assertIn("Release import   could not read the release import job (Command failed: az containerapp job show; ERROR: (AuthorizationFailed)", output)
        self.assertIn("bridge.connected", output, "the log lines after it still print")

    def test_an_unreadable_vault_still_shows_the_job_and_its_executions(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.import_job = import_job()
        fake.vault_secrets = {"quovy-bridge-pull-token": bridgectl.BridgectlError("Azure rejected the GET request (403): Forbidden", status=403)}
        fake.job_execution = {"status": "Failed", "start": "2026-10-28T17:17:00Z"}
        output = self.status(fake)
        fake.job_execution = None
        self.assertNotIn("no run yet", self.status(fake), "the last run is unknown, not absent")
        self.assertIn("job quovy-bridge-import, hourly", output)
        self.assertIn("could not read the pull token and last run in Key Vault (Azure rejected the GET request (403): Forbidden)", output)
        self.assertIn("latest execution Failed at 2026-10-28T17:17:00Z", output)


class SetPullTokenTest(unittest.TestCase):
    def run_set(self, fake, *argv, password="p" * 40):
        with fake_azure(fake, key=password):
            return run_main(["set-pull-token", *argv])

    def test_refuses_without_a_job(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with self.assertRaisesRegex(bridgectl.BridgectlError, "redeploy --pull-token"):
            self.run_set(fake, "--token-name", "contoso", "--token-expires", "2027-10-28")
        self.assertEqual(fake.requests, [])

    def test_direct_pull_refuses_with_upgrade_not_redeploy(self):
        fake = FakeAzure([container_app(key_stored=True, image=f"quovybridge.azurecr.io/quovy-bridge@{DIGEST}")])
        with self.assertRaisesRegex(bridgectl.BridgectlError, "nothing for the job to do.*upgrade") as caught:
            self.run_set(fake, "--token-name", "contoso", "--token-expires", "2027-10-28")
        self.assertNotIn("redeploy --pull-token", str(caught.exception))
        self.assertEqual(fake.requests, [])

    def test_a_job_az_cannot_read_is_not_taken_for_no_job(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.import_job = (AZ_DENIED, False)
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_set(fake, "--token-name", "contoso", "--token-expires", "2027-10-28")
        self.assertIn("AuthorizationFailed", str(caught.exception))
        self.assertNotIn("redeploy --pull-token", str(caught.exception))
        self.assertEqual(fake.requests, [])

    def test_stores_the_token_with_its_expiry_and_resets_the_state(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.import_job = import_job()
        output = self.run_set(fake, "--token-name", "contoso", "--token-expires", "2027-10-28")
        token_put, state_put = [r for r in fake.requests if r[0] == "PUT"]
        self.assertIn("/secrets/quovy-bridge-pull-token?", token_put[1])
        self.assertEqual(token_put[2]["properties"]["value"], "p" * 40)
        self.assertEqual(token_put[2]["properties"]["attributes"], {"exp": 1824681600})
        self.assertIn("/secrets/quovy-bridge-import-state?", state_put[1])
        self.assertEqual(state_put[2]["properties"]["value"], "{}")
        self.assertEqual(patches(fake), [])
        self.assertNotIn("p" * 40, output)
        self.assertIn("expires 2027-10-28", output)

    def test_a_new_token_name_moves_the_job_onto_it(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.import_job = import_job(token_name="contoso-202610")
        self.run_set(fake, "--token-name", "contoso", "--token-expires", "2027-10-28")
        (patch,) = patches(fake)
        self.assertIn("/Microsoft.App/jobs/quovy-bridge-import?", patch[1])
        (container,) = patch[2]["properties"]["template"]["containers"]
        env = {e["name"]: e["value"] for e in container["env"]}
        self.assertEqual(env["PULL_TOKEN_NAME"], "contoso")
        self.assertEqual(env["AUTO_UPGRADE"], "false")
        self.assertEqual(container["image"], JOB_IMAGE)
        self.assertNotIn("imageType", container, "Container Apps refuses the read-only field with a 400")

    def test_the_job_is_read_again_after_the_prompts(self):
        # The job's hourly run may move itself onto a new image while the password prompt waits.
        fake = FakeAzure([container_app(key_stored=True)])
        moved = import_job(token_name="contoso-202610")
        moved["properties"]["template"]["containers"][0]["image"] = JOB_IMAGE.replace("c" * 64, "d" * 64)
        fake.import_job = [import_job(token_name="contoso-202610"), moved]
        self.run_set(fake, "--token-name", "contoso", "--token-expires", "2027-10-28")
        (container,) = patches(fake)[0][2]["properties"]["template"]["containers"]
        self.assertTrue(container["image"].endswith("d" * 64), "the PATCH restates the job as read after the prompt")

    def test_a_job_removed_during_the_prompts_is_not_patched(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.import_job = [import_job(token_name="contoso-202610"), None]
        with self.assertRaisesRegex(bridgectl.BridgectlError, "removed while this ran.*redeploy --pull-token"):
            self.run_set(fake, "--token-name", "contoso", "--token-expires", "2027-10-28")
        self.assertEqual(patches(fake), [])

    def test_a_failed_job_update_says_the_token_is_stored_and_how_to_finish(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.import_job = import_job(token_name="contoso-202610")
        fake.patch_status = 409
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_set(fake, "--token-name", "contoso", "--token-expires", "2027-10-28")
        message = str(caught.exception)
        self.assertIn("Pull token contoso is stored in Key Vault quovy-bridge-abc123", message)
        self.assertIn(
            "Finish with: bridgectl.py set-pull-token --token-name contoso --token-expires 2027-10-28 -g rg-bridge "
            "(it asks for the password again",
            message,
        )

    def test_refuses_a_malformed_expiry_before_the_password_prompt(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.import_job = import_job()
        with self.assertRaisesRegex(bridgectl.BridgectlError, "YYYY-MM-DD"):
            self.run_set(fake, "--token-name", "contoso", "--token-expires", "28/10/2027")
        self.assertEqual(fake.requests, [])


if __name__ == "__main__":
    unittest.main()


class LocalReleaseImportImageTest(unittest.TestCase):
    def image_for(self, image):
        return release_import.local_release_import_image({"image": image})

    def test_source_registry_says_there_is_nothing_to_do(self):
        with self.assertRaisesRegex(bridgectl.BridgectlError, "nothing for the job to do.*upgrade"):
            self.image_for(f"quovybridge.azurecr.io/quovy-bridge@{DIGEST}")

    def test_a_registry_that_is_not_azure_says_so_without_claiming_quovys(self):
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.image_for(f"registry.example.com/quovy-bridge@{DIGEST}")
        self.assertIn("this is not one", str(caught.exception))
        self.assertNotIn("pulls from Quovy's registry", str(caught.exception))

    def test_your_own_acr_gets_the_job_image(self):
        self.assertIn("contosoacr.azurecr.io/", self.image_for(f"contosoacr.azurecr.io/quovy-bridge@{DIGEST}"))
