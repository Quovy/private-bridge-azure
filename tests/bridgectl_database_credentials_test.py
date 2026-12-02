"""Unit tests for bridgectl_lib/database_credentials.py with every Azure call stubbed."""

import json
import tempfile
import unittest

from bridgectl_fakes import (
    DATABASE_REF,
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


def held_secret(held):
    """What listSecrets returns for the Key Vault reference: its resolved value."""
    return {**DATABASE_REF, "value": json.dumps(held)}


def stored_credentials(fake):
    put = next(r for r in fake.requests if r[0] == "PUT")
    return put[1], json.loads(put[2]["properties"]["value"])


class DatabaseCredentialsTest(unittest.TestCase):
    def run_store(self, fake, argv, login=("quovy_reader", "s3cret")):
        with fake_azure(fake) as prompt:
            prompt.side_effect = list(login)
            output = run_main(["set-database-credentials", *argv])
        return output, prompt

    def test_first_store_writes_key_vault_and_attaches_one_reference(self):
        fake = FakeAzure([container_app(key_stored=True)], stored_version="d1")
        fake.secret_values = [dict(KEY_VAULT_REF)]
        output, prompt = self.run_store(fake, ["mysql://DB.internal.example.com"])
        url, held = stored_credentials(fake)
        self.assertIn("/vaults/quovy-bridge-abc123/secrets/quovy-bridge-database-credentials?", url)
        # The bridge keys credentials by mysql://host:port, lowercased, default port filled in.
        self.assertEqual(held, {"mysql://db.internal.example.com:3306": {"user": "quovy_reader", "password": "s3cret"}})
        self.assertEqual(prompt.call_count, 2, "user and password are both read hidden")
        body = patches(fake)[0][2]
        self.assertEqual(body["properties"]["configuration"]["secrets"], [KEY_VAULT_REF, DATABASE_REF])
        env = {item["name"]: item for item in patched_container(fake)["env"]}
        self.assertEqual(env["BRIDGE_DATABASE_CREDENTIALS"], {"name": "BRIDGE_DATABASE_CREDENTIALS", "secretRef": "database-credentials"})
        self.assertEqual(env["BRIDGE_DATABASE_CREDENTIALS_VERSION"]["value"], "d1")
        self.assertEqual(env["QUOVY_BRIDGE_KEY"]["secretRef"], "bridge-key")
        self.assertEqual(body["tags"]["databaseCredentialsStored"], "true")
        self.assertEqual(body["tags"]["keyStored"], "true")
        self.assertNotIn("scale", body["properties"]["template"])
        # The GET first: credentials stored by a run whose PATCH failed would be overwritten.
        self.assertEqual([r[0] for r in fake.requests], ["GET", "POST", "PUT", "GET", "POST", "PATCH", "GET"])
        self.assertNotIn("s3cret", output)
        self.assertIn("not on the allowlist", output)

    def test_parked_install_stays_parked(self):
        fake = FakeAzure([container_app()])
        self.run_store(fake, ["mysql://db.internal.example.com:3306"])
        container = patched_container(fake)
        self.assertIn("command", container)
        self.assertEqual(patches(fake)[0][2]["tags"]["keyStored"], "false")

    def test_second_address_merges_and_an_existing_one_is_replaced(self):
        first = {"mysql://a.internal.example.com:3306": {"user": "a", "password": "pa", "tls": False}}
        fake = FakeAzure([container_app(key_stored=True, database_stored=True)])
        fake.secret_values = [dict(KEY_VAULT_REF), held_secret(first)]
        self.run_store(fake, ["mysql://b.internal.example.com:3307"], login=("b", "pb"))
        _url, held = stored_credentials(fake)
        self.assertEqual(
            held,
            {**first, "mysql://b.internal.example.com:3307": {"user": "b", "password": "pb"}},
        )
        fake = FakeAzure([container_app(key_stored=True, database_stored=True)])
        fake.secret_values = [dict(KEY_VAULT_REF), held_secret(first)]
        self.run_store(fake, ["mysql://A.internal.example.com"], login=("a2", "pa2"))
        _url, held = stored_credentials(fake)
        # A hand-made tls setting survives a password change.
        self.assertEqual(held, {"mysql://a.internal.example.com:3306": {"user": "a2", "password": "pa2", "tls": False}})
        self.assertEqual([s["name"] for s in patches(fake)[0][2]["properties"]["configuration"]["secrets"]], ["bridge-key", "database-credentials"])

    def test_remove_drops_one_address_and_keeps_the_rest(self):
        held = {
            "mysql://a.internal.example.com:3306": {"user": "a", "password": "pa"},
            "mysql://b.internal.example.com:3306": {"user": "b", "password": "pb"},
        }
        fake = FakeAzure([container_app(key_stored=True, database_stored=True)])
        fake.secret_values = [dict(KEY_VAULT_REF), held_secret(held)]
        output, prompt = self.run_store(fake, ["mysql://a.internal.example.com", "--remove"])
        _url, stored = stored_credentials(fake)
        self.assertEqual(stored, {"mysql://b.internal.example.com:3306": {"user": "b", "password": "pb"}})
        prompt.assert_not_called()
        self.assertIn("Removed the credentials for mysql://a.internal.example.com:3306", output)

    def test_remove_of_an_unknown_address_fails_before_any_write(self):
        fake = FakeAzure([container_app(key_stored=True, database_stored=True)])
        fake.secret_values = [dict(KEY_VAULT_REF), held_secret({"mysql://a.internal.example.com:3306": {"user": "a", "password": "p"}})]
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["set-database-credentials", "mysql://c.internal.example.com", "--remove"])
        self.assertIn("Held now: mysql://a.internal.example.com:3306", str(caught.exception))
        self.assertEqual([r[0] for r in fake.requests], ["GET", "POST"])

    def test_hand_set_secret_is_merged_into_key_vault_and_dropped(self):
        # The rehearsal workaround: a plain app secret referenced from the variable.
        app = container_app(key_stored=True)
        app["properties"]["template"]["containers"][0]["env"].append({"name": "BRIDGE_DATABASE_CREDENTIALS", "secretRef": "db-credentials"})
        fake = FakeAzure([app])
        old = {"mysql://a.internal.example.com:3306": {"user": "a", "password": "pa"}}
        fake.secret_values = [dict(KEY_VAULT_REF), {"name": "db-credentials", "value": json.dumps(old)}]
        self.run_store(fake, ["mysql://b.internal.example.com"], login=("b", "pb"))
        _url, held = stored_credentials(fake)
        self.assertEqual(set(held), {"mysql://a.internal.example.com:3306", "mysql://b.internal.example.com:3306"})
        secrets = patches(fake)[0][2]["properties"]["configuration"]["secrets"]
        self.assertEqual([s["name"] for s in secrets], ["bridge-key", "database-credentials"])

    def test_refuses_addresses_the_bridge_does_not_key_credentials_by(self):
        for address in ("mysql://db.internal.example.com:3306/sales", "https://db.internal.example.com", "mysql://user:pw@db.internal.example.com"):
            fake = FakeAzure([container_app()])
            with self.subTest(address=address), fake_azure(fake), self.assertRaises(bridgectl.BridgectlError):
                run_main(["set-database-credentials", address])
            self.assertEqual(fake.az_calls, [])

    def test_empty_password_changes_nothing(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake) as prompt, self.assertRaises(bridgectl.BridgectlError):
            prompt.side_effect = ["quovy_reader", ""]
            run_main(["set-database-credentials", "mysql://db.internal.example.com"])
        self.assertEqual([r[0] for r in fake.requests], ["GET", "POST"])

    def test_a_failed_attach_says_the_credentials_are_stored_and_how_to_finish(self):
        fake = FakeAzure([container_app(key_stored=True)], stored_version="d1")
        fake.secret_values = [dict(KEY_VAULT_REF)]
        fake.patch_status = 409
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_store(fake, ["mysql://db.internal.example.com"])
        message = str(caught.exception)
        self.assertIn("(409)", message)
        self.assertIn("stored in Key Vault quovy-bridge-abc123 (secret version d1)", message)
        self.assertIn("Finish with: bridgectl.py set-database-credentials --reuse -g rg-bridge", message)

    def test_a_second_server_after_a_failed_attach_refuses_instead_of_dropping_the_first(self):
        # The first run stored credentials but its PATCH failed, so the app still holds none: merging from the
        # app would overwrite the stored server with only the second.
        fake = FakeAzure([container_app(key_stored=True)], stored_version="d2")
        fake.secret_values = [dict(KEY_VAULT_REF)]
        fake.vault_secrets[bridgectl.DATABASE_VAULT_SECRET_NAME] = {
            "properties": {"secretUriWithVersion": "https://v.vault.azure.net/secrets/quovy-bridge-database-credentials/d1"}
        }
        for argv in (["mysql://b.internal.example.com"], ["mysql://a.internal.example.com", "--remove"]):
            fake.requests.clear()
            with self.subTest(argv=argv), self.assertRaises(bridgectl.BridgectlError) as caught:
                self.run_store(fake, argv)
            self.assertIn("(secret version d1) that the bridge does not run on yet", str(caught.exception))
            self.assertIn("set-database-credentials --reuse -g rg-bridge", str(caught.exception))
            self.assertEqual([r[0] for r in fake.requests], ["GET"], "nothing is stored or patched")

    def test_a_newer_stored_version_than_the_app_runs_also_refuses(self):
        # A later run's PATCH failed: the app references the secret but runs db-old, and listSecrets may still
        # resolve db-old, so merging from it would drop the server that run added.
        fake = FakeAzure([container_app(key_stored=True, database_stored=True)])
        fake.secret_values = [dict(KEY_VAULT_REF), held_secret({"mysql://a.internal.example.com:3306": {"user": "a", "password": "p"}})]
        fake.vault_secrets[bridgectl.DATABASE_VAULT_SECRET_NAME] = {
            "properties": {"secretUriWithVersion": "https://v.vault.azure.net/secrets/quovy-bridge-database-credentials/db-new"}
        }
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_store(fake, ["mysql://c.internal.example.com"])
        self.assertIn("(secret version db-new) that the bridge does not run on yet", str(caught.exception))
        self.assertNotIn("PUT", [r[0] for r in fake.requests])
        # The version the app runs is the latest: the store merges and goes ahead.
        fake.vault_secrets[bridgectl.DATABASE_VAULT_SECRET_NAME]["properties"]["secretUriWithVersion"] = (
            "https://v.vault.azure.net/secrets/quovy-bridge-database-credentials/db-old"
        )
        self.run_store(fake, ["mysql://c.internal.example.com"])
        _url, held = stored_credentials(fake)
        self.assertEqual(set(held), {"mysql://a.internal.example.com:3306", "mysql://c.internal.example.com:3306"})

    def test_reuse_attaches_the_stored_credentials_without_prompting(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.secret_values = [dict(KEY_VAULT_REF)]
        fake.vault_secrets[bridgectl.DATABASE_VAULT_SECRET_NAME] = {
            "properties": {"secretUriWithVersion": "https://v.vault.azure.net/secrets/quovy-bridge-database-credentials/d1"}
        }
        output, prompt = self.run_store(fake, ["--reuse"])
        prompt.assert_not_called()
        self.assertNotIn("PUT", [r[0] for r in fake.requests])
        env = {item["name"]: item for item in patched_container(fake)["env"]}
        self.assertEqual(env["BRIDGE_DATABASE_CREDENTIALS"]["secretRef"], "database-credentials")
        self.assertEqual(env["BRIDGE_DATABASE_CREDENTIALS_VERSION"]["value"], "d1")
        self.assertIn(DATABASE_REF, patches(fake)[0][2]["properties"]["configuration"]["secrets"])
        self.assertIn("Attached the credentials stored in Key Vault quovy-bridge-abc123 (secret version d1)", output)

    def test_reuse_with_nothing_stored_or_with_an_address_changes_nothing(self):
        for argv, expected in (
            (["--reuse"], "nothing to reuse"),
            (["--reuse", "mysql://a.internal.example.com"], "without an address"),
            ([], "Name the database server"),
        ):
            fake = FakeAzure([container_app(key_stored=True)])
            with self.subTest(argv=argv), self.assertRaises(bridgectl.BridgectlError) as caught:
                self.run_store(fake, argv)
            self.assertIn(expected, str(caught.exception))
            self.assertEqual(patches(fake), [])

    def test_status_lists_addresses_never_values(self):
        held = {"mysql://a.internal.example.com:3306": {"user": "quovy_reader", "password": "s3cret"}}
        fake = FakeAzure([container_app(key_stored=True, database_stored=True)])
        fake.secret_values = [dict(KEY_VAULT_REF), held_secret(held)]
        with fake_azure(fake):
            output = run_main(["status"])
        self.assertIn("Databases        credentials in Key Vault for mysql://a.internal.example.com:3306", output)
        self.assertNotIn("s3cret", output)
        self.assertNotIn("quovy_reader", output)

    def test_status_without_credentials_reads_no_secrets(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake):
            output = run_main(["status"])
        self.assertIn("Databases        no database credentials", output)
        self.assertFalse(any("listSecrets" in r[1] for r in fake.requests))

    def test_set_key_keeps_the_credentials_and_their_tag(self):
        fake = FakeAzure([container_app(key_stored=True, database_stored=True)])
        fake.secret_values = [dict(KEY_VAULT_REF), held_secret({})]
        with fake_azure(fake):
            run_main(["set-key"])
        body = patches(fake)[0][2]
        self.assertIn("database-credentials", [s["name"] for s in body["properties"]["configuration"]["secrets"]])
        self.assertEqual(body["tags"]["databaseCredentialsStored"], "true")
        self.assertIn("BRIDGE_DATABASE_CREDENTIALS", patched_env(fake))

    def test_upgrade_keeps_the_reference(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        fake = FakeAzure([container_app(key_stored=True, database_stored=True)])
        with fake_azure(fake):
            run_main(["upgrade", "--releases-file", releases_file(directory.name, RELEASES)])
        env = {item["name"]: item for item in patched_container(fake)["env"]}
        self.assertEqual(env["BRIDGE_DATABASE_CREDENTIALS"]["secretRef"], "database-credentials")
        self.assertNotIn("configuration", patches(fake)[0][2]["properties"])


if __name__ == "__main__":
    unittest.main()
