"""Unit tests for bridgectl_lib/connections.py with every Azure call stubbed."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bridgectl_fakes import (
    ACCOUNT_ID,
    CUSTOMER_VAULT_ID,
    DATABASE_REF,
    IMAGE_A,
    KEY_VAULT_REF,
    FakeAzure,
    arg_after,
    az_call,
    container_app,
    fake_azure,
    patches,
    releases_file,
    run_main,
)
from bridgectl_names import bridgectl

from bridgectl_lib import prompts

SMB_LOGIN = {"user": "CORP\\svc-quovy", "passwordSecret": "kv://kv-contoso/fs01-password"}


def env_of(patch):
    container = patch[2]["properties"]["template"]["containers"][0]
    return {item["name"]: item.get("value") for item in container["env"]}


def allowed_after(fake):
    return env_of(patches(fake)[-1])["BRIDGE_ALLOWED_ORIGINS"].split(",")


def with_env(app, name, value):
    app["properties"]["template"]["containers"][0]["env"].append({"name": name, "value": value})
    return app


def bridge_0_10(testcase):
    directory = tempfile.TemporaryDirectory()
    testcase.addCleanup(directory.cleanup)
    return ["--releases-file", releases_file(directory.name, [{"version": "0.4.0", "bridge": "0.10.0", "image": IMAGE_A}])]


def writes(fake):
    return patches(fake) + [c for c in fake.az_calls if c[:3] == ["role", "assignment", "create"]]


class ConnectTest(unittest.TestCase):
    def test_https_runs_allow_add_and_names_the_quovy_step(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake):
            output = run_main(["connect", "https", "--address", "https://mcp.internal.example.com/mcp"])
        self.assertEqual(len(patches(fake)), 1)
        self.assertIn("https://mcp.internal.example.com/mcp", allowed_after(fake))
        self.assertIn("1. ./bridgectl.py allow add https://mcp.internal.example.com/mcp", output)
        self.assertIn("Through a bridge in your network", output)

    def test_entra_api_allows_the_path_then_sets_the_origin_scope(self):
        # The fake's 'containerapp list' ignores earlier PATCHes, so the origin is already allowed on another path.
        fake = FakeAzure([container_app(key_stored=True, allowed="https://api.internal.example.com/status")])
        with fake_azure(fake):
            output = run_main([
                "connect", "entra-api", "--address", "https://api.internal.example.com/claims",
                "--scope", "api://claims-api.example.com/.default",
            ])
        allow_patch, scope_patch = patches(fake)
        self.assertIn("https://api.internal.example.com/claims", env_of(allow_patch)["BRIDGE_ALLOWED_ORIGINS"].split(","))
        self.assertIn("https://api.internal.example.com/claims", env_of(scope_patch)["BRIDGE_ALLOWED_ORIGINS"].split(","))
        self.assertEqual(
            json.loads(env_of(scope_patch)["BRIDGE_AZURE_IDENTITY_SCOPES"]),
            {"https://api.internal.example.com": "api://claims-api.example.com/.default"},
        )
        self.assertLess(output.index("allow add"), output.index("identity-scope add https://api.internal.example.com"))

    def test_entra_api_refuses_a_bad_scope_before_any_change(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["connect", "entra-api", "--address", "https://api.internal.example.com", "--scope", "claims-api"])
        self.assertIn("Nothing was changed", str(caught.exception))
        self.assertEqual(writes(fake), [])

    def test_rdp_takes_a_bare_host(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake):
            run_main(["connect", "rdp", "--address", "desk-2.corp.internal"])
        self.assertTrue(any(a.startswith("rdp://desk-2.corp.internal") for a in allowed_after(fake)))

    def test_azure_files_grants_the_account_then_allows_the_share_path(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake):
            output = run_main(["connect", "azure-files", "--account", "ContosoFiles", "--share", "claims/2026", "--write"])
        create = az_call(fake, "role", "assignment", "create")
        self.assertEqual(arg_after(create, "--role"), "Storage File Data Privileged Contributor")
        self.assertEqual(arg_after(create, "--scope"), ACCOUNT_ID)
        self.assertIn("https://contosofiles.file.core.windows.net/claims/2026", allowed_after(fake))
        self.assertLess(output.index("grant-storage"), output.index("allow add"))

    def test_windows_share_signs_in_before_it_allows_and_never_allows_the_password(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake):
            run_main([
                "connect", "windows-share", "--server", "smb://fs01.corp.example", "--share", "claims/2026",
                "--user", "CORP\\svc-quovy", "--vault", "kv-contoso", "--secret", "fs01-password", "--login-stored", *bridge_0_10(self),
            ])
        grant = az_call(fake, "role", "assignment", "create")
        self.assertEqual(arg_after(grant, "--scope"), f"{CUSTOMER_VAULT_ID}/secrets/fs01-password")
        login_patch, allow_patch = patches(fake)
        self.assertEqual(json.loads(env_of(login_patch)["BRIDGE_SMB_CREDENTIALS"]), {"smb://fs01.corp.example:445": SMB_LOGIN})
        allowed = env_of(allow_patch)["BRIDGE_ALLOWED_ORIGINS"].split(",")
        self.assertIn("smb://fs01.corp.example:445/claims/2026", allowed)
        self.assertNotIn("kv://kv-contoso/fs01-password", allowed)
        self.assertIn("BRIDGE_SMB_CREDENTIALS", env_of(allow_patch), "the second step keeps what the first wrote")

    def test_windows_share_with_the_same_login_skips_smb_login(self):
        app = with_env(container_app(key_stored=True), "BRIDGE_SMB_CREDENTIALS", json.dumps({"smb://fs01.corp.example:445": SMB_LOGIN}))
        fake = FakeAzure([app])
        with fake_azure(fake):
            output = run_main([
                "connect", "windows-share", "--server", "smb://fs01.corp.example", "--share", "claims",
                "--user", "CORP\\svc-quovy", "--vault", "kv-contoso", "--secret", "fs01-password", "--login-stored", *bridge_0_10(self),
            ])
        self.assertNotIn("smb-login", output)
        self.assertNotIn("hint does not apply", output, "--login-stored runs no store-login")
        self.assertEqual(len(patches(fake)), 1, "an unchanged login does not restart the bridge")

    def test_key_vault_login_stores_the_password_at_the_hidden_prompt(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake, key="desk password") as hidden:
            output = run_main(["connect", "key-vault-login", "--vault", "kv-contoso", "--secret", "desk-01", "--dry-run"])
        self.assertIn("1. ./bridgectl.py store-login --vault kv-contoso --secret desk-01", output)
        self.assertIn("2. ./bridgectl.py allow add kv://kv-contoso/desk-01", output)
        hidden.assert_not_called()

    def test_mysql_identity_prints_the_aaduser_line_with_the_client_id(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake):
            output = run_main(["connect", "mysql", "--server", "mysql://db.internal.example.com", "--database", "sales", "--sign-in", "identity"])
        self.assertIn("mysql://db.internal.example.com:3306/sales", allowed_after(fake))
        self.assertIn("CREATE AADUSER '<user>' IDENTIFIED BY 'client-id';", output)
        self.assertNotIn("set-database-credentials", output)

    def test_mysql_password_stores_credentials_first(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake):
            output = run_main(["connect", "mysql", "--server", "mysql://db.internal.example.com", "--database", "sales", "--dry-run"])
        self.assertIn("1. ./bridgectl.py set-database-credentials mysql://db.internal.example.com:3306", output)
        self.assertIn("2. ./bridgectl.py allow add mysql://db.internal.example.com:3306/sales", output)

    def test_dry_run_changes_nothing(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake):
            output = run_main(["connect", "azure-files", "--account", "contosofiles", "--share", "claims", "--dry-run"])
        self.assertIn("Dry run: nothing was changed.", output)
        self.assertEqual(writes(fake), [])

    def test_an_address_of_another_type_is_refused_before_any_change(self):
        for argv in (
            ["connect", "https", "--address", "mysql://db.internal.example.com/sales"],
            ["connect", "rdp", "--address", "https://desk"],
        ):
            fake = FakeAzure([container_app(key_stored=True)])
            with self.subTest(argv=argv), fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
                run_main(argv)
            self.assertIn("is not a", str(caught.exception))
            self.assertEqual(writes(fake), [])

    def test_a_placeholder_is_refused_before_any_az_call(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake), self.assertRaises(bridgectl.UsageError):
            run_main(["connect", "https", "--address", "<address>"])
        self.assertEqual(fake.az_calls, [])

    def test_a_missing_value_without_a_terminal_names_its_flag(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake), mock.patch.object(prompts, "stdin_is_terminal", return_value=False), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["connect", "azure-files", "--account", "contosofiles"])
        self.assertIn("pass --share", str(caught.exception))

    def test_a_failed_step_says_which_steps_finished_and_to_run_it_again(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.patch_status = 409
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["connect", "azure-files", "--account", "contosofiles", "--share", "claims"])
        self.assertIn("Steps 1 to 1 finished", caught.exception.next_step)
        self.assertIn("run the same 'connect' again, with --login-stored", caught.exception.next_step)

    def test_a_windows_share_password_is_never_stored_in_an_allowed_secret(self):
        fake = FakeAzure([container_app(key_stored=True, allowed="rdp://desk-1.corp.internal,kv://kv-contoso/fs01-password")])
        with fake_azure(fake) as hidden, self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main([
                "connect", "windows-share", "--server", "smb://fs01.corp.example", "--share", "claims",
                "--user", "CORP\\svc-quovy", "--vault", "kv-contoso", "--secret", "fs01-password",
            ])
        self.assertIn("is on the allowlist", str(caught.exception))
        hidden.assert_not_called()
        self.assertEqual(writes(fake), [])

    def test_mysql_login_stored_needs_credentials_the_bridge_holds(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["connect", "mysql", "--server", "mysql://db.internal.example.com", "--database", "sales", "--login-stored"])
        self.assertIn("set-database-credentials --reuse", str(caught.exception))
        self.assertEqual(writes(fake), [])

    def test_mysql_login_stored_allows_a_database_on_a_server_already_held(self):
        fake = FakeAzure([container_app(key_stored=True, database_stored=True)])
        held = {"mysql://db.internal.example.com:3306": {"user": "u", "password": "p"}}
        fake.secret_values = [dict(KEY_VAULT_REF), {**DATABASE_REF, "value": json.dumps(held)}]
        with fake_azure(fake):
            run_main(["connect", "mysql", "--server", "mysql://db.internal.example.com", "--database", "sales", "--login-stored"])
        self.assertEqual(len(patches(fake)), 1)
        self.assertIn("mysql://db.internal.example.com:3306/sales", allowed_after(fake))

    def test_a_file_server_password_is_never_stored_over_as_a_login(self):
        app = with_env(container_app(key_stored=True), "BRIDGE_SMB_CREDENTIALS", json.dumps({"smb://fs01.corp.example:445": SMB_LOGIN}))
        fake = FakeAzure([app])
        with fake_azure(fake) as hidden, self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["connect", "key-vault-login", "--vault", "kv-contoso", "--secret", "fs01-password"])
        self.assertIn("holds a file server password", str(caught.exception))
        hidden.assert_not_called()
        self.assertEqual(writes(fake), [])

    def test_an_empty_database_is_refused_rather_than_allowing_the_whole_server(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["connect", "mysql", "--server", "mysql://db.internal.example.com", "--database", " "])
        self.assertIn("Name the database", str(caught.exception))
        self.assertEqual(writes(fake), [])

    def test_yes_reaches_allow_add(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake):
            run_main(["connect", "https", "--address", "https://ims.internal.example.com/api", "--yes"])
        self.assertIn("https://ims.internal.example.com/api", allowed_after(fake))

    def test_every_step_is_an_existing_command(self):
        commands = set(bridgectl.build_parser()._subparsers._group_actions[0].choices)
        source = (Path(__file__).resolve().parents[1] / "bridgectl_lib" / "connections.py").read_text()
        self.assertNotIn('"PATCH"', source)
        self.assertNotIn("role\", \"assignment\", \"create", source)
        for step in ("allow", "grant-storage", "grant-secret", "store-login", "smb-login", "set-database-credentials", "identity-scope"):
            self.assertIn(step, commands)
            self.assertIn(f'"{step}"', source)


def with_grants(fake, grants):
    fake.held_assignments["principal-quovy-bridge-identity"] = grants
    return fake


class ConnectionsTest(unittest.TestCase):
    def app(self):
        app = with_env(container_app(key_stored=True), "BRIDGE_SMB_CREDENTIALS", json.dumps({"smb://fs01.corp.example:445": SMB_LOGIN}))
        return with_env(app, "BRIDGE_AZURE_IDENTITY_SCOPES", '{"https://api.internal.example.com":"api://claims/.default"}')

    def test_lists_identity_addresses_logins_scopes_and_grants(self):
        fake = with_grants(FakeAzure([self.app()]), [{"role": "Storage File Data Privileged Reader", "scope": ACCOUNT_ID}])
        with fake_azure(fake):
            output = run_main(["connections"])
        self.assertIn("client id client-id, principal id principal-id", output)
        self.assertIn("https://ims.internal.example.com", output)
        self.assertIn("rdp://desk-1.corp.internal", output)
        self.assertIn("smb://fs01.corp.example:445 as CORP\\svc-quovy, password in kv://kv-contoso/fs01-password", output)
        self.assertIn("https://api.internal.example.com signed for api://claims/.default", output)
        self.assertIn(f"Storage File Data Privileged Reader on {ACCOUNT_ID}", output)
        self.assertEqual(writes(fake), [])

    def test_malformed_file_server_logins_still_print_the_rest(self):
        fake = with_grants(FakeAzure([with_env(container_app(key_stored=True), "BRIDGE_SMB_CREDENTIALS", "[]")]), [])
        with fake_azure(fake):
            output = run_main(["connections"])
        self.assertIn("the file server logins", output.split("File servers", 1)[1].splitlines()[0])
        self.assertIn("Role grants", output)

    def test_an_unreadable_grant_list_still_prints_the_rest(self):
        fake = with_grants(FakeAzure([self.app()]), "ERROR: (AuthorizationFailed) denied")
        with fake_azure(fake):
            output = run_main(["connections"])
        self.assertIn("could not read the identity's role assignments", output)
        self.assertIn("smb://fs01.corp.example:445", output)

    def test_nothing_configured_says_so(self):
        fake = with_grants(FakeAzure([container_app(key_stored=True, allowed="")]), [])
        with fake_azure(fake):
            output = run_main(["connections"])
        self.assertIn("none: the bridge refuses to start", output)
        self.assertIn("none; smb-login adds one", output)
        self.assertIn("none (Azure Storage and Microsoft Graph need no entry)", output)
        self.assertIn("Role grants      none", output)


if __name__ == "__main__":
    unittest.main()
