"""Unit tests for bridgectl_lib/containerapp.py with every Azure call stubbed."""

import ast
import getpass
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bridgectl_fakes import (
    DATABASE_REF,
    DIGEST,
    IDENTITY_ID,
    KEY_VAULT_REF,
    RELEASES,
    FakeAzure,
    container_app,
    fake_azure,
    patched_container,
    patched_env,
    patches,
    releases_file,
    run_main,
)
from bridgectl_names import bridgectl


class ContainerFieldsTest(unittest.TestCase):
    def test_patches_never_restate_fields_the_api_version_rejects(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake):
            run_main(["allow", "add", "https://new.internal.example.com"])
        (container,) = patches(fake)[0][2]["properties"]["template"]["containers"]
        self.assertNotIn("imageType", container)
        self.assertLessEqual(set(container), set(bridgectl.CONTAINER_FIELDS))


def changed_after_discovery(fake, **app):
    """Replace the app once bridgectl has read it, as the import job or a second admin would."""
    run_az = fake.run_az

    def answer(args, allow_failure=False):
        result = run_az(args, allow_failure)
        if args[:2] == ["containerapp", "list"] and "--environment" not in args:
            fake.apps = [container_app(**app)]
        return result

    fake.run_az = answer


class PatchContainerAppTest(unittest.TestCase):
    ROLLED = "contosoacr.azurecr.io/quovy-bridge@" + DIGEST
    LATE = "https://ims.internal.example.com,rdp://desk-1.corp.internal,https://late.internal"

    def test_an_image_rolled_after_the_read_is_not_reverted(self):
        # The import job rolls the image at :17; an allow add read before it must not put the old digest back.
        fake = FakeAzure([container_app(key_stored=True)])
        changed_after_discovery(fake, key_stored=True, image=self.ROLLED)
        with fake_azure(fake):
            run_main(["allow", "add", "https://claims.internal.example.com"])
        self.assertEqual(patched_container(fake)["image"], self.ROLLED)
        self.assertIn("https://claims.internal.example.com", patched_env(fake)["BRIDGE_ALLOWED_ORIGINS"])

    def test_an_address_allowed_after_the_read_is_not_dropped(self):
        fake = FakeAzure([container_app(key_stored=True)])
        changed_after_discovery(fake, key_stored=True, allowed="https://ims.internal.example.com,https://late.internal")
        with fake_azure(fake):
            run_main(["allow", "add", "https://claims.internal.example.com"])
        self.assertEqual(
            patched_env(fake)["BRIDGE_ALLOWED_ORIGINS"],
            "https://ims.internal.example.com,https://late.internal,https://claims.internal.example.com",
        )

    def test_every_command_that_patches_the_app_reads_it_again_first(self):
        commands = [
            ["set-key"],
            ["allow", "remove", "rdp://desk-1.corp.internal"],
            ["smb-login", "smb://fs01", "--user", "u", "--secret", "kv://kv-contoso/fs01"],
            ["upgrade", "--releases-file", None, "--version", "0.0.9"],
            ["set-database-credentials", "mysql://db.internal"],
            ["set-datadog-key", "--remove"],
        ]
        with tempfile.TemporaryDirectory() as directory:
            releases = releases_file(directory, RELEASES)
            for argv in commands:
                argv = [releases if a is None else a for a in argv]
                fake = FakeAzure([container_app(key_stored=True)])
                fake.apps[0]["tags"]["datadogApiKeyStored"] = "true"
                changed_after_discovery(fake, key_stored=True, image=self.ROLLED, allowed=self.LATE)
                with self.subTest(argv=argv), fake_azure(fake), mock.patch("builtins.input", side_effect=["u", "p"]), \
                        mock.patch.object(getpass, "getpass", return_value="p" if "mysql" in argv[-1] else "qbr_" + "k" * 40):
                    run_main(argv)
                    expected = RELEASES[1]["image"] if argv[0] == "upgrade" else self.ROLLED
                    self.assertEqual(patched_container(fake)["image"], expected)
                    self.assertIn("https://late.internal", patched_env(fake)["BRIDGE_ALLOWED_ORIGINS"])

    def test_a_write_landing_during_the_patch_is_reported(self):
        # Container Apps returns no ETag and ignores If-Match, so the read-back is the only place a clash shows.
        fake = FakeAzure([container_app(key_stored=True)])
        arm_request = fake.arm_request

        def job_rolls_the_image(token, method, url, body=None):
            answer = arm_request(token, method, url, body)
            if method == "GET" and patches(fake) and "/containerApps/" in url:
                answer["properties"]["template"]["containers"][0]["image"] = self.ROLLED
            return answer

        fake.arm_request = job_rolls_the_image
        with fake_azure(fake):
            output = run_main(["allow", "add", "https://claims.internal.example.com"])
        self.assertIn(f"Another update changed quovy-bridge while this one applied: quovy-bridge runs {self.ROLLED}", output)
        self.assertIn("bridgectl.py status", output)

    def test_customer_tags_survive_a_tagged_patch(self):
        # A tags PATCH replaces the set: a cost-center or policy tag missing from it is erased.
        fake = FakeAzure([container_app()])
        fake.apps[0]["tags"].update(costCenter="cc-123", owner="it-ops")
        with fake_azure(fake):
            run_main(["set-key"])
        tags = patches(fake)[0][2]["tags"]
        self.assertEqual((tags["costCenter"], tags["owner"]), ("cc-123", "it-ops"))
        self.assertEqual((tags["keyStored"], tags["workload"]), ("true", "quovy-private-bridge"))

    def test_no_other_code_patches_the_container_app(self):
        # A raw PATCH elsewhere would restate a stale snapshot and drop customer tags again.
        root = Path(__file__).resolve().parents[1]
        trees = [ast.parse(path.read_text()) for path in [root / "bridgectl.py", *sorted((root / "bridgectl_lib").glob("*.py"))]]
        owners = {
            function.name
            for tree in trees
            for function in ast.walk(tree)
            if isinstance(function, ast.FunctionDef)
            for node in ast.walk(function)
            if isinstance(node, ast.Constant) and node.value == "PATCH"
        }
        # cmd_set_pull_token PATCHes the import job, a separate resource.
        self.assertEqual(owners, {"patch_container_app", "cmd_set_pull_token"})


def tagged_record(replicas="3", key="true", database="false", datadog="true"):
    return {
        "name": "quovy-bridge",
        "replicasTag": replicas,
        "keyStoredTag": key,
        "databaseCredentialsStoredTag": database,
        "datadogApiKeyStoredTag": datadog,
    }


class AppTagsForTest(unittest.TestCase):
    def test_tags_a_command_does_not_change_keep_the_values_the_app_holds(self):
        # Writing one tag must not flip another command's flag: redeploy and status read them all.
        self.assertEqual(bridgectl.app_tags_for(tagged_record()), bridgectl.app_tags(3, True, False, True))

    def test_an_override_replaces_only_its_own_tag(self):
        tags = bridgectl.app_tags_for(tagged_record(), database_credentials_stored=True)
        self.assertEqual(tags, bridgectl.app_tags(3, True, True, True))

    def test_only_the_value_true_counts_as_stored(self):
        tags = bridgectl.app_tags_for(tagged_record(key="True", database="", datadog="yes"))
        self.assertEqual(tags, bridgectl.app_tags(3, False, False, False))

    def test_an_explicit_replicas_value_skips_the_tag_check(self):
        # set-key sizes from the record it validated first; a fresh read with a bad tag must not stop it.
        tags = bridgectl.app_tags_for(tagged_record(replicas="bogus"), replicas=2, key_stored=True)
        self.assertEqual(tags, bridgectl.app_tags(2, True, False, True))

    def test_an_unusable_replicas_tag_fails_when_it_is_read(self):
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            bridgectl.app_tags_for(tagged_record(replicas="0"))
        self.assertIn("no usable 'replicas' tag", str(caught.exception))


class VaultSecretRefTest(unittest.TestCase):
    def test_the_reference_matches_the_one_the_template_writes(self):
        record = {"identityId": IDENTITY_ID}
        self.assertEqual(
            bridgectl.vault_secret_ref(record, "quovy-bridge-abc123", "bridge-key", "quovy-bridge-key"), KEY_VAULT_REF
        )
        self.assertEqual(
            bridgectl.vault_secret_ref(record, "quovy-bridge-abc123", "database-credentials", "quovy-bridge-database-credentials"),
            DATABASE_REF,
        )


if __name__ == "__main__":
    unittest.main()
