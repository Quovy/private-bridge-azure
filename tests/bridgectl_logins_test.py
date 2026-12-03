"""Unit tests for bridgectl_lib/logins.py with every Azure call stubbed."""

import json
import unittest

from bridgectl_fakes import (
    AZ_DENIED,
    CUSTOMER_VAULT_ID,
    SUBSCRIPTION,
    FakeAzure,
    arg_after,
    container_app,
    fake_azure,
    patched_env,
    patches,
    run_main,
)
from bridgectl_names import bridgectl

SMB_LOGINS = '{"smb://fs01.corp.example:445":{"user":"CORP\\\\svc-quovy","passwordSecret":"kv://kv-contoso/fs01-password"}}'


def with_smb_logins(app, value=SMB_LOGINS):
    app["properties"]["template"]["containers"][0]["env"].append({"name": "BRIDGE_SMB_CREDENTIALS", "value": value})
    return app


class SmbLoginTest(unittest.TestCase):
    def test_writes_the_user_and_the_password_secret_never_a_password(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake):
            output = run_main(["smb-login", "SMB://FS01.corp.example/", "--user", "CORP\\svc-quovy", "--secret", "KV://kv-contoso/FS01-password"])
        logins = json.loads(patched_env(fake)["BRIDGE_SMB_CREDENTIALS"])
        self.assertEqual(logins, {"smb://fs01.corp.example:445": {"user": "CORP\\svc-quovy", "passwordSecret": "kv://kv-contoso/fs01-password"}})
        self.assertEqual(patched_env(fake)["BRIDGE_ALLOWED_ORIGINS"], "https://ims.internal.example.com,rdp://desk-1.corp.internal")
        self.assertIn("store-login --vault kv-contoso --secret fs01-password", output)
        self.assertIn("allow add smb://fs01.corp.example:445/<share>", output)

    def test_keeps_other_servers_and_replaces_this_one(self):
        fake = FakeAzure([with_smb_logins(container_app(key_stored=True))])
        with fake_azure(fake):
            run_main(["smb-login", "smb://fs02:1445", "--user", "svc", "--secret", "kv://kv-contoso/fs02"])
        self.assertEqual(set(json.loads(patched_env(fake)["BRIDGE_SMB_CREDENTIALS"])), {"smb://fs01.corp.example:445", "smb://fs02:1445"})
        fake = FakeAzure([with_smb_logins(container_app(key_stored=True))])
        with fake_azure(fake):
            run_main(["smb-login", "smb://fs01.corp.example", "--user", "other", "--secret", "kv://kv-contoso/fs01-new"])
        self.assertEqual(json.loads(patched_env(fake)["BRIDGE_SMB_CREDENTIALS"])["smb://fs01.corp.example:445"]["user"], "other")

    def test_an_unchanged_login_is_not_patched(self):
        # A PATCH starts a new revision, which restarts the bridge for nothing.
        fake = FakeAzure([with_smb_logins(container_app(key_stored=True))])
        with fake_azure(fake):
            output = run_main(["smb-login", "smb://FS01.corp.example", "--user", "CORP\\svc-quovy", "--secret", "kv://kv-contoso/fs01-password"])
        self.assertEqual(patches(fake), [])
        self.assertIn("already signs in to smb://fs01.corp.example:445 as CORP\\svc-quovy", output)
        self.assertIn("Nothing changed.", output)
        self.assertNotIn("restart", output.lower())

    def test_remove_drops_the_env_var_with_the_last_login(self):
        fake = FakeAzure([with_smb_logins(container_app(key_stored=True))])
        with fake_azure(fake):
            run_main(["smb-login", "smb://fs01.corp.example", "--remove"])
        self.assertNotIn("BRIDGE_SMB_CREDENTIALS", patched_env(fake))

    def test_refuses_a_share_or_a_secret_on_the_allowlist(self):
        # The bridge refuses to start when Quovy could read the file server password as a login.
        for argv, why in [
            (["smb-login", "smb://fs01/claims", "--user", "u", "--secret", "kv://kv-contoso/x"], "is not a file server"),
            (["smb-login", "smb://fs01", "--user", "u", "--secret", "https://x"], "must be kv://"),
            (["smb-login", "smb://fs01", "--user", "u"], "needs --user"),
            (["smb-login", "smb://fs01", "--user", "u", "--secret", "kv://kv-contoso/desk"], "is on the allowlist"),
        ]:
            fake = FakeAzure([container_app(key_stored=True, allowed="https://a.internal,kv://kv-contoso/desk")])
            with self.subTest(argv=argv), fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
                run_main(argv)
            self.assertIn(why, str(caught.exception))
            self.assertEqual(patches(fake), [])

    def test_allow_refuses_a_password_secret_as_a_login(self):
        fake = FakeAzure([with_smb_logins(container_app(key_stored=True))])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["allow", "add", "kv://kv-contoso/fs01-password", "--yes"])
        self.assertIn("holds a file server password", str(caught.exception))
        self.assertEqual(patches(fake), [])

    def test_redeploy_keeps_the_logins(self):
        fake = FakeAzure([with_smb_logins(container_app(key_stored=True))])
        with fake_azure(fake):
            record = bridgectl.installation(None, None)
        parameters = bridgectl.redeploy_parameters({"parameters": {}}, record)["parameters"]
        self.assertEqual(parameters["smbCredentials"], {"value": SMB_LOGINS})
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake):
            record = bridgectl.installation(None, None)
        self.assertEqual(bridgectl.redeploy_parameters({"parameters": {}}, record)["parameters"]["smbCredentials"], {"value": ""})


def role_creates(fake):
    return [c for c in fake.az_calls if c[:3] == ["role", "assignment", "create"]]


class GrantSecretTest(unittest.TestCase):
    def test_secret_grant_is_scoped_to_that_secret_and_hints_the_allowlist(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake):
            output = run_main(["grant-secret", "--vault", "KV-Contoso", "--secret", "Desk-Claims-01"])
        (create,) = role_creates(fake)
        self.assertEqual(arg_after(create, "--role"), "Key Vault Secrets User")
        self.assertEqual(arg_after(create, "--scope"), f"{CUSTOMER_VAULT_ID}/secrets/desk-claims-01")
        self.assertEqual(arg_after(create, "--assignee-object-id"), "principal-id")
        self.assertEqual(arg_after(create, "--assignee-principal-type"), "ServicePrincipal")
        self.assertIn("on secret desk-claims-01 in Key Vault kv-contoso only", output)
        self.assertIn("take a few minutes", output)
        self.assertIn("403", output)
        self.assertIn("run 'bridgectl.py allow add kv://kv-contoso/desk-claims-01'", output)
        self.assertNotIn("every secret", output)
        self.assertEqual(fake.requests, [], "a grant writes no secret and changes no container app")

    def test_a_file_server_password_gets_no_allow_add_hint(self):
        # allow add refuses that secret and the bridge would refuse to start with it allowed.
        fake = FakeAzure([with_smb_logins(container_app())])
        with fake_azure(fake):
            output = run_main(["grant-secret", "--vault", "kv-contoso", "--secret", "fs01-password"])
        self.assertNotIn("allow add kv://kv-contoso/fs01-password", output)
        self.assertIn("kv://kv-contoso/fs01-password holds a file server password (BRIDGE_SMB_CREDENTIALS names it): keep it off the allowlist.", output)

    def test_unreadable_file_server_logins_do_not_fail_a_finished_grant(self):
        fake = FakeAzure([with_smb_logins(container_app(), "not json")])
        with fake_azure(fake):
            output = run_main(["grant-secret", "--vault", "kv-contoso", "--secret", "desk-01"])
        self.assertEqual(len(role_creates(fake)), 1)
        self.assertIn("kv://kv-contoso/desk-01 is not on the allowlist yet", output)

    def test_all_secrets_grants_on_the_vault_and_warns(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake):
            output = run_main(["grant-secret", "--vault", "kv-contoso", "--all-secrets"])
        (create,) = role_creates(fake)
        self.assertEqual(arg_after(create, "--scope"), CUSTOMER_VAULT_ID)
        self.assertIn("can now read the value of every secret in kv-contoso", output)
        self.assertIn("allow add kv://kv-contoso/<secret>", output)

    def test_access_policy_vault_is_refused_before_any_grant(self):
        fake = FakeAzure([container_app()])
        fake.key_vaults["kv-contoso"]["rbac"] = False
        for flags in (["--secret", "desk-claims-01"], ["--all-secrets"]):
            with self.subTest(flags=flags), fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
                run_main(["grant-secret", "--vault", "kv-contoso", *flags])
            self.assertEqual(
                str(caught.exception),
                "Key Vault kv-contoso uses access policies. Switch it to Azure role-based access control, "
                "or keep the login in a vault that uses it.",
            )
        # An older vault reports null, which also means access policies.
        fake.key_vaults["kv-contoso"]["rbac"] = None
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError):
            run_main(["grant-secret", "--vault", "kv-contoso", "--all-secrets"])
        self.assertEqual(role_creates(fake), [])

    def test_existing_grant_changes_nothing(self):
        fake = FakeAzure([container_app(allowed="kv://kv-contoso/desk-claims-01")])
        fake.role_assignments = {f"{CUSTOMER_VAULT_ID}/secrets/desk-claims-01": ["/assignment/1"]}
        with fake_azure(fake):
            output = run_main(["grant-secret", "--vault", "kv-contoso", "--secret", "desk-claims-01"])
        self.assertIn("already holds 'Key Vault Secrets User' on secret desk-claims-01", output)
        self.assertEqual(role_creates(fake), [])
        self.assertNotIn("allow add", output, "the address is already allowed")

    def test_a_vault_az_cannot_read_shows_why_instead_of_calling_it_missing(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.key_vaults["kv-contoso"] = (AZ_DENIED, False)
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["grant-secret", "--vault", "kv-contoso", "--secret", "desk"])
        self.assertIn("AuthorizationFailed", str(caught.exception))
        self.assertNotIn("No Key Vault named", str(caught.exception))

    def test_unknown_vault_and_bad_names_are_explained(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["grant-secret", "--vault", "kv-nosuch", "--secret", "desk"])
        self.assertIn("No Key Vault named 'kv-nosuch'", str(caught.exception))
        fake = FakeAzure([container_app()])
        for argv in (["--vault", "kv--contoso", "--secret", "desk"], ["--vault", "kv-contoso", "--secret", "desk_01"]):
            with self.subTest(argv=argv), fake_azure(fake), self.assertRaises(bridgectl.BridgectlError):
                run_main(["grant-secret", *argv])
        self.assertEqual(fake.az_calls, [])

    def test_exactly_one_target_is_required(self):
        fake = FakeAzure([container_app()])
        for argv in (["--secret", "desk", "--all-secrets"], []):
            with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
                run_main(["grant-secret", "--vault", "kv-contoso", *argv])
            self.assertIn("exactly one of --secret", str(caught.exception))
        self.assertEqual(fake.az_calls, [])


PASSWORD = "Desk-p@ss word 01"


class StoreLoginTest(unittest.TestCase):
    def run_store(self, fake, password=PASSWORD, argv=("--vault", "kv-contoso", "--secret", "desk-claims-01")):
        with fake_azure(fake, key=password) as prompt:
            output = run_main(["store-login", *argv])
        return output, prompt

    def test_writes_through_resource_manager_then_grants_the_secret(self):
        fake = FakeAzure([container_app()], stored_version="s7")
        output, prompt = self.run_store(fake)
        prompt.assert_called_once()
        ((method, url, body),) = fake.requests
        self.assertEqual(method, "PUT")
        self.assertEqual(url, f"https://management.azure.com{CUSTOMER_VAULT_ID}/secrets/desk-claims-01?api-version=2023-07-01")
        self.assertEqual(body["properties"], {"value": PASSWORD, "contentType": "Quovy private bridge desk login"})
        self.assertIn("(secret version s7)", output)
        (create,) = role_creates(fake)
        self.assertEqual(arg_after(create, "--scope"), f"{CUSTOMER_VAULT_ID}/secrets/desk-claims-01")
        self.assertIn("allow add kv://kv-contoso/desk-claims-01", output)

    def test_a_failed_grant_says_the_login_is_stored_and_names_grant_secret(self):
        fake = FakeAzure([container_app()], stored_version="s7")
        fake.role_create_failure = AZ_DENIED
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_store(fake)
        message = str(caught.exception)
        self.assertIn("AuthorizationFailed", message)
        self.assertIn("The login desk-claims-01 is stored in Key Vault kv-contoso (secret version s7)", message)
        self.assertIn("Finish with: bridgectl.py grant-secret --vault kv-contoso --secret desk-claims-01 -g rg-bridge", message)

    def test_the_password_is_only_ever_in_the_put_body(self):
        fake = FakeAzure([container_app()])
        output, _prompt = self.run_store(fake)
        self.assertFalse(any(PASSWORD in arg for call in fake.az_calls for arg in call), "never on an az command line")
        self.assertNotIn(PASSWORD, output)
        carrying = [r for r in fake.requests if PASSWORD in json.dumps(r)]
        self.assertEqual([(r[0], r[2]["properties"]["value"]) for r in carrying], [("PUT", PASSWORD)])

    def test_refuses_values_the_bridge_refuses_before_any_write(self):
        for password, why in (
            ("", "No password was entered"),
            ("line\nbreak", "control character"),
            ("tab\there", "control character"),
            ("del\x7f", "control character"),
            ("p" * 512, "longer than 511"),
            # The bridge counts UTF-16 code units: 256 emoji are 512 of them.
            ("\U0001f600" * 256, "longer than 511"),
        ):
            fake = FakeAzure([container_app()])
            with self.subTest(why=why, length=len(password)), self.assertRaises(bridgectl.BridgectlError) as caught:
                self.run_store(fake, password)
            self.assertIn(why, str(caught.exception))
            self.assertIn("Nothing was changed", str(caught.exception))
            self.assertEqual(fake.requests, [])
            self.assertEqual(role_creates(fake), [])

    def test_longest_accepted_value_is_stored(self):
        fake = FakeAzure([container_app()])
        self.run_store(fake, "p" * 511)
        self.assertEqual(len(fake.requests[0][2]["properties"]["value"]), 511)

    def test_access_policy_vault_is_refused_before_the_prompt(self):
        fake = FakeAzure([container_app()])
        fake.key_vaults["kv-contoso"]["rbac"] = False
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_store(fake)
        self.assertIn("uses access policies", str(caught.exception))
        self.assertEqual(fake.requests, [])


class KeyVaultLoginStatusTest(unittest.TestCase):
    def test_status_lists_each_kv_address_with_its_grant(self):
        allowed = "rdp://desk-1.corp.internal,kv://kv-contoso/desk-claims-01,kv://kv-contoso/app-login,kv://kv-contoso/desk-other"
        fake = FakeAzure([container_app(key_stored=True, allowed=allowed)])
        # Azure ids come back in mixed case; the match ignores it.
        fake.role_scopes = [f"{CUSTOMER_VAULT_ID}/secrets/desk-claims-01".replace("resourceGroups", "resourcegroups")]
        with fake_azure(fake):
            output = run_main(["status"])
        lines = [line for line in output.splitlines() if "kv://" in line]
        self.assertEqual(lines, [
            "Key Vault logins kv://kv-contoso/desk-claims-01: 'Key Vault Secrets User' on the secret",
            "                 kv://kv-contoso/app-login: no grant, so the bridge gets a 403; run 'bridgectl.py grant-secret --vault kv-contoso --secret app-login'",
            "                 kv://kv-contoso/desk-other: no grant, so the bridge gets a 403; run 'bridgectl.py grant-secret --vault kv-contoso --secret desk-other'",
        ])
        self.assertEqual(len([c for c in fake.az_calls if c[:2] == ["keyvault", "show"]]), 1, "one lookup per vault")
        (listing,) = [c for c in fake.az_calls if c[:3] == ["role", "assignment", "list"]]
        self.assertIn("--include-inherited", listing)
        self.assertEqual(arg_after(listing, "--assignee"), "principal-id")
        fake.role_scopes.append(CUSTOMER_VAULT_ID)
        with fake_azure(fake):
            output = run_main(["status"])
        self.assertIn("kv://kv-contoso/app-login: 'Key Vault Secrets User' on the whole vault", output)

    def test_status_counts_a_grant_inherited_from_the_resource_group_or_above(self):
        fake = FakeAzure([container_app(key_stored=True, allowed="kv://kv-contoso/desk-claims-01")])
        group = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-secrets"
        for scopes, where in (
            ([group, f"/subscriptions/{SUBSCRIPTION}"], group.lower()),
            ([f"/subscriptions/{SUBSCRIPTION}/"], f"/subscriptions/{SUBSCRIPTION}"),
            (["/"], "/"),
        ):
            fake.role_scopes = scopes
            with self.subTest(where=where), fake_azure(fake):
                output = run_main(["status"])
            self.assertIn(f"kv://kv-contoso/desk-claims-01: 'Key Vault Secrets User' inherited from {where}", output)
        # A sibling group's grant is not an ancestor of the vault.
        fake.role_scopes = [f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-secrets-other"]
        with fake_azure(fake):
            output = run_main(["status"])
        self.assertIn("kv://kv-contoso/desk-claims-01: no grant", output)

    def test_status_reports_a_vault_it_cannot_check_and_carries_on(self):
        fake = FakeAzure([container_app(key_stored=True, allowed="kv://kv-gone/desk")])
        with fake_azure(fake):
            output = run_main(["status"])
        self.assertIn("Key Vault logins kv://kv-gone/desk: could not be checked: No Key Vault named 'kv-gone'", output)
        self.assertIn("Running replicas", output)

    def test_status_without_kv_addresses_makes_no_key_vault_call(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake):
            output = run_main(["status"])
        self.assertIn("Key Vault logins no kv:// addresses", output)
        self.assertFalse(any(c[:2] in (["keyvault", "show"], ["role", "assignment"]) for c in fake.az_calls))


if __name__ == "__main__":
    unittest.main()
