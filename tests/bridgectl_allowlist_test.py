"""Unit tests for bridgectl_lib/allowlist.py with every Azure call stubbed."""

import json
import tempfile
import time
import unittest
from unittest import mock

from bridgectl_fakes import (
    IMAGE_A,
    RELEASES,
    FakeAzure,
    container_app,
    fake_azure,
    github_releases,
    patched_env,
    patches,
    releases_file,
    run_main,
    with_agent,
    with_releases,
)
from bridgectl_names import bridgectl
from uidefinition_test import INVALID_ADDRESSES, VALID_ADDRESSES

from bridgectl_lib import addresses, discovery, errors, release_catalog

READS_KV = ".".join(str(n) for n in bridgectl.KV_MIN_BRIDGE_VERSION)


def run_with_releases(test, fake, releases, *argv):
    directory = tempfile.TemporaryDirectory()
    test.addCleanup(directory.cleanup)
    with fake_azure(fake):
        return run_main([*argv, "--releases-file", releases_file(directory.name, releases)])


class AddressGrammarTest(unittest.TestCase):
    def test_accepts_every_address_the_form_accepts(self):
        for address in VALID_ADDRESSES:
            with self.subTest(address=address):
                bridgectl.canonical_address(address)

    def test_refuses_every_address_the_form_refuses(self):
        for address in INVALID_ADDRESSES:
            with self.subTest(address=address), self.assertRaises(bridgectl.BridgectlError) as caught:
                bridgectl.canonical_address(address)
            self.assertIn("rdp://host[:port]", str(caught.exception))

    def test_canonical_forms_match_env_ts(self):
        cases = {
            "HTTPS://API.internal/": "https://api.internal",
            "https://api.internal:443": "https://api.internal",
            "http://tools.internal:8931/": "http://tools.internal:8931",
            "https://acct.file.core.windows.net/claims-inbox/": "https://acct.file.core.windows.net/claims-inbox",
            "mysql://DB.internal": "mysql://db.internal:3306",
            "mysql://db2.internal:3307/policies": "mysql://db2.internal:3307/policies",
            "rdp://Desk-1.corp.internal": "rdp://desk-1.corp.internal:3389",
            "rdp://10.0.0.5:3389/": "rdp://10.0.0.5:3389",
            "  rdp://desk.internal:3390 ": "rdp://desk.internal:3390",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(bridgectl.canonical_address(raw), expected)


class AllowTest(unittest.TestCase):
    def test_list_prints_each_address(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake):
            output = run_main(["allow", "list"])
        self.assertEqual(output.splitlines(), ["https://ims.internal.example.com", "rdp://desk-1.corp.internal"])
        self.assertEqual(fake.requests, [])

    def test_add_rewrites_the_variable_in_one_patch_and_keeps_the_parked_command(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake):
            output = run_main(["allow", "add", "mysql://DB.internal/policies"])
        self.assertEqual(len(patches(fake)), 1)
        body = patches(fake)[0][2]
        self.assertEqual(set(body), {"properties"})
        self.assertEqual(set(body["properties"]), {"template"})
        self.assertEqual(set(body["properties"]["template"]), {"containers"})
        container = body["properties"]["template"]["containers"][0]
        env = {item["name"]: item["value"] for item in container["env"]}
        self.assertEqual(
            env["BRIDGE_ALLOWED_ORIGINS"],
            "https://ims.internal.example.com,rdp://desk-1.corp.internal,mysql://db.internal:3306/policies",
        )
        self.assertEqual(env["QUOVY_API_URL"], "https://api.quovy.com")
        self.assertIn("command", container)
        self.assertIn("parked, so nothing restarts", output)

    def test_add_on_a_running_bridge_warns_about_remote_desktop_sessions(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake):
            output = run_main(["allow", "add", "https://api.internal"])
        self.assertIn("remote desktop session", output)
        body = patches(fake)[0][2]
        self.assertNotIn("configuration", body["properties"])
        self.assertNotIn("scale", body["properties"]["template"])

    def test_add_returns_only_once_the_patch_has_provisioned(self):
        # A second write while the first provisions is refused with a 409.
        fake = FakeAzure([container_app()])
        fake.provisioning = ["InProgress", "InProgress", "Succeeded"]
        with fake_azure(fake), mock.patch.object(time, "sleep") as slept:
            run_main(["allow", "add", "https://claims.internal.example.com"])
        self.assertEqual(slept.call_count, 2)
        self.assertEqual(fake.provisioning, [])

    def test_add_stops_when_the_patch_never_finishes(self):
        fake = FakeAzure([container_app()])
        fake.provisioning = ["InProgress"] * 60
        with fake_azure(fake), mock.patch.object(time, "sleep"), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["allow", "add", "https://claims.internal.example.com"])
        self.assertIn("still provisioning after five minutes", str(caught.exception))

    def test_add_waits_for_another_writers_update_before_patching(self):
        # The import job rolls the image at :17 past the hour; a PATCH during that rollout is refused with a 409.
        fake = FakeAzure([container_app()])
        fake.provisioning_before = ["InProgress", "InProgress", "Succeeded"]
        with fake_azure(fake), mock.patch.object(time, "sleep") as slept:
            run_main(["allow", "add", "https://claims.internal.example.com"])
        self.assertEqual(slept.call_count, 2)
        self.assertEqual([r[0] for r in fake.requests], ["GET", "GET", "GET", "PATCH", "GET"])

    def test_add_sends_nothing_while_another_update_never_finishes(self):
        fake = FakeAzure([container_app()])
        fake.provisioning_before = ["InProgress"] * 60
        with fake_azure(fake), mock.patch.object(time, "sleep"), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["allow", "add", "https://claims.internal.example.com"])
        self.assertIn("still provisioning after five minutes, so this change was not sent", str(caught.exception))
        self.assertEqual(patches(fake), [])

    def test_add_is_idempotent_on_the_canonical_form(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake):
            output = run_main(["allow", "add", "rdp://DESK-1.corp.internal:3389/"])
        self.assertIn("already allowed", output)
        self.assertEqual(fake.requests, [])

    def test_add_without_an_address_explains(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["allow", "add"])
        self.assertIn("needs an address", str(caught.exception))
        self.assertEqual(fake.requests, [])

    def test_add_refuses_a_bad_address_before_any_write(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["allow", "add", "ftp://files.internal"])
        self.assertIn("not a scheme the bridge supports", str(caught.exception))
        self.assertEqual(fake.requests, [])

    def test_remove_matches_canonically(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake):
            output = run_main(["allow", "remove", "rdp://desk-1.corp.internal:3389"])
        env = patched_env(fake)
        self.assertEqual(env["BRIDGE_ALLOWED_ORIGINS"], "https://ims.internal.example.com")
        self.assertIn("1 address(es) remain", output)

    def test_remove_unknown_address_lists_what_is_allowed(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["allow", "remove", "https://other.internal"])
        self.assertIn("https://ims.internal.example.com", str(caught.exception))
        self.assertEqual(fake.requests, [])

    def test_list_on_empty_allowlist_explains(self):
        fake = FakeAzure([container_app(allowed="")])
        with fake_azure(fake):
            output = run_main(["allow", "list"])
        self.assertIn("No addresses are allowed", output)
        self.assertIn("allows no targets", output)
        self.assertEqual(fake.requests, [])

    def remove_last(self, fake, releases, *flags):
        return run_with_releases(self, fake, releases, "allow", "remove", "https://ims.internal.example.com", *flags)

    def test_remove_last_address_needs_yes_on_older_bridge(self):
        fake = FakeAzure([container_app(allowed="https://ims.internal.example.com")])
        old = [{"version": "0.8.1", "bridge": "0.11.3", "image": IMAGE_A}]
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.remove_last(fake, old)
        self.assertIn("--yes", str(caught.exception))
        self.assertIn("refuses to start with an empty allowlist", str(caught.exception))
        self.assertEqual(fake.requests, [])
        output = self.remove_last(fake, old, "--yes")
        env = patched_env(fake)
        self.assertEqual(env["BRIDGE_ALLOWED_ORIGINS"], "")
        self.assertIn("allows no targets", output)

    def test_remove_last_address_needs_yes_on_unknown_digest(self):
        fake = FakeAzure([container_app(allowed="https://ims.internal.example.com")])
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.remove_last(fake, RELEASES)
        self.assertIn("--yes", str(caught.exception))
        self.assertIn("is not a release in releases.json", str(caught.exception))
        self.assertEqual(fake.requests, [])
        self.remove_last(fake, RELEASES, "--yes")
        self.assertEqual(patched_env(fake)["BRIDGE_ALLOWED_ORIGINS"], "")

    def test_remove_last_address_succeeds_without_yes_on_bridge_0_11_6(self):
        fake = FakeAzure([container_app(allowed="https://ims.internal.example.com")])
        supported = ".".join(str(n) for n in bridgectl.EMPTY_ALLOWLIST_MIN_BRIDGE_VERSION)
        output = self.remove_last(fake, [{"version": "0.9.0", "bridge": supported, "image": IMAGE_A}])
        self.assertEqual(patched_env(fake)["BRIDGE_ALLOWED_ORIGINS"], "")
        self.assertIn("allows no targets", output)


class SmbAddressTest(unittest.TestCase):
    # Cases from packages/types/src/bridge.test.ts (bridgeSmbAddress), so both sides agree.
    def test_canonical_form_matches_the_bridge_parser(self):
        cases = {
            "smb://FS01.corp.example/Claims/2026 Notices/": "smb://fs01.corp.example:445/claims/2026%20notices",
            "smb://fs01:1445/claims": "smb://fs01:1445/claims",
            "smb://fs01/claims/a%20b": "smb://fs01:445/claims/a%20b",
            "SMB://fs01/Claims/Été": "smb://fs01:445/claims/%C3%A9t%C3%A9",
            # A comma would split BRIDGE_ALLOWED_ORIGINS; the canonical form encodes it.
            "smb://fs01/claims/a,b": "smb://fs01:445/claims/a%2Cb",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(bridgectl.canonical_address(raw), expected)

    def test_refuses_what_the_bridge_refuses(self):
        for raw in [
            "smb://fs01/",
            "smb://fs01",
            "smb://fs01/claims/../secret",
            "smb://fs01/claims/./x",
            "smb://fs01/claims//x",
            "smb://fs01/claims/%2e%2e/secret",
            "smb://fs01/claims/a%2fb",
            "smb://fs01/claims/a%5cb",
            "smb://fs01/claims\\x",
            "smb://user:pw@fs01/claims",
            "smb://fs01/claims?x=1",
            "smb://fs01/claims#x",
            "smb://fs01/claims/a%0ab",
            "smb://fs01/claims/%zz",
            "smb://fs01/claims/%ff",
            "smb://fs01:0/claims",
            "smb://-fs01/claims",
        ]:
            with self.subTest(raw=raw), self.assertRaises(bridgectl.BridgectlError) as caught:
                bridgectl.canonical_address(raw)
            self.assertIn("smb://server[:port]/share[/folder]", str(caught.exception))

    def allow_smb(self, fake, releases, *flags):
        return run_with_releases(self, fake, releases, "allow", "add", "smb://fs01.corp.example/Claims", *flags)

    def test_add_is_refused_on_a_bridge_older_than_0_10_0(self):
        # Bridge 0.9.x reads an smb:// entry as an http origin and exits, so the PATCH would take it down.
        fake = FakeAzure([container_app(key_stored=True)])
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.allow_smb(fake, [{"version": "0.3.0", "bridge": "0.9.1", "image": IMAGE_A}])
        self.assertIn("does not read Windows file shares", str(caught.exception))
        self.assertEqual(patches(fake), [])

    def test_add_goes_ahead_on_bridge_0_10_0(self):
        fake = FakeAzure([container_app(key_stored=True)])
        self.allow_smb(fake, [{"version": "0.4.0", "bridge": "0.10.0", "image": IMAGE_A}])
        self.assertIn("smb://fs01.corp.example:445/claims", patched_env(fake)["BRIDGE_ALLOWED_ORIGINS"])


class KeyVaultAddressTest(unittest.TestCase):
    def test_canonical_form_is_lowercased_like_the_bridge_parser(self):
        cases = {
            "kv://kv-contoso/desk-claims-01": "kv://kv-contoso/desk-claims-01",
            "KV://KV-Contoso/Desk-Claims-01": "kv://kv-contoso/desk-claims-01",
            "  kv://kv-contoso/0-login ": "kv://kv-contoso/0-login",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(bridgectl.canonical_address(raw), expected)

    def test_refuses_what_the_bridge_refuses_and_names_the_form(self):
        refused = {
            "kv://kv-contoso": "kv://vault/secret",
            "kv://kv-contoso/": "kv://vault/secret",
            "kv://kv-contoso/desk/0123abcd": "kv://vault/secret",
            "kv://kv-contoso/desk?x=1": "kv://vault/secret",
            "kv:kv-contoso/desk": "kv://vault/secret",
            "kv://kv-contoso/*": "no wildcard",
            "kv://kv-contoso/desk_01": "no wildcard",
            "kv://kv/desk": "3 to 24",
            "kv://1contoso/desk": "start with a",
            "kv://kv-contoso-/desk": "end with a letter",
            "kv://kv--contoso/desk": "no '--'",
            "kv://" + "k" * 25 + "/desk": "3 to 24",
            "kv://kv-contoso/" + "s" * 128: "1 to 127",
        }
        for raw, why in refused.items():
            with self.subTest(raw=raw), self.assertRaises(bridgectl.BridgectlError) as caught:
                bridgectl.canonical_address(raw)
            self.assertIn(why, str(caught.exception))
            self.assertIn("kv://vault/secret for a login", str(caught.exception))

    def test_allow_add_and_remove_take_the_canonical_form(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake):
            output = run_main(["allow", "add", "KV://KV-Contoso/Desk-Claims-01", "--yes"])
        self.assertTrue(patched_env(fake)["BRIDGE_ALLOWED_ORIGINS"].endswith(",kv://kv-contoso/desk-claims-01"))
        self.assertIn("grant-secret --vault kv-contoso --secret desk-claims-01", output)
        fake = FakeAzure([container_app(allowed="https://ims.internal.example.com,kv://kv-contoso/desk-claims-01")])
        with fake_azure(fake):
            run_main(["allow", "remove", "kv://KV-CONTOSO/desk-claims-01"])
        self.assertEqual(patched_env(fake)["BRIDGE_ALLOWED_ORIGINS"], "https://ims.internal.example.com")

    def allow_kv(self, fake, releases, *flags):
        return run_with_releases(self, fake, releases, "allow", "add", "kv://kv-contoso/desk-claims-01", *flags)

    def test_add_is_refused_on_a_release_that_cannot_read_key_vault(self):
        # Bridge 0.7.0 refuses to start with a kv:// entry, so the PATCH itself would take it down.
        fake = FakeAzure([container_app(key_stored=True)])
        old = [{"version": "0.2.0", "bridge": "0.7.0", "image": IMAGE_A}]
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.allow_kv(fake, old)
        self.assertIn("release 0.2.0 runs bridge 0.7.0, which does not read Key Vault logins", str(caught.exception))
        self.assertIn("Upgrade the bridge first with 'bridgectl.py upgrade', or pass --yes", str(caught.exception))
        self.assertEqual(patches(fake), [])

    def test_add_goes_ahead_on_a_release_that_reads_key_vault(self):
        fake = FakeAzure([container_app(key_stored=True)])
        supported = ".".join(str(n) for n in bridgectl.KV_MIN_BRIDGE_VERSION)
        self.allow_kv(fake, [{"version": "0.3.0", "bridge": supported, "image": IMAGE_A}])
        self.assertIn("kv://kv-contoso/desk-claims-01", patched_env(fake)["BRIDGE_ALLOWED_ORIGINS"])

    def test_unlisted_digest_is_refused_unless_yes(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.allow_kv(fake, RELEASES)
        self.assertIn("is not a release in releases.json", str(caught.exception))
        self.assertIn("pass --yes", str(caught.exception))
        self.assertEqual(patches(fake), [])

    def test_yes_skips_the_release_check(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake), mock.patch.object(release_catalog, "fetch_text", side_effect=AssertionError("no fetch")):
            run_main(["allow", "add", "kv://kv-contoso/desk-claims-01", "--yes"])
        self.assertEqual(len(patches(fake)), 1)

    def test_unreadable_releases_list_is_refused_with_the_yes_escape(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.allow_kv(fake, [])
        self.assertIn("could not read releases.json", str(caught.exception))
        self.assertEqual(patches(fake), [])

    def test_other_addresses_need_no_release_check(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake), mock.patch.object(release_catalog, "fetch_text", side_effect=AssertionError("no fetch")):
            run_main(["allow", "add", "https://claims.internal.example.com"])
        self.assertEqual(len(patches(fake)), 1)

    def test_database_credentials_refuse_a_key_vault_address(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["set-database-credentials", "kv://kv-contoso/desk-claims-01"])
        self.assertIn("mysql://host[:port]", str(caught.exception))
        self.assertEqual(fake.az_calls, [])

    def allow_kv_from_zip(self, fake, local, fetch):
        # No --releases-file: the zip's own releases.json, then GitHub for a digest it does not list.
        with fake_azure(fake), with_releases(self, local), mock.patch.object(release_catalog, "fetch_text", side_effect=fetch) as fetched:
            run_main(["allow", "add", "kv://kv-contoso/desk-claims-01"])
        return fetched

    def test_digest_the_zip_lists_is_checked_without_the_network(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fetched = self.allow_kv_from_zip(fake, [{"version": "0.3.0", "bridge": READS_KV, "image": IMAGE_A}], bridgectl.BridgectlError("404"))
        fetched.assert_not_called()
        self.assertIn("kv://kv-contoso/desk-claims-01", patched_env(fake)["BRIDGE_ALLOWED_ORIGINS"])

    def test_digest_the_zip_does_not_list_falls_back_to_github(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fetched = self.allow_kv_from_zip(fake, RELEASES, github_releases("0.9.0", [{"version": "0.9.0", "bridge": READS_KV, "image": IMAGE_A}]))
        self.assertEqual([c.args[0].rsplit("/", 2)[-2:] for c in fetched.call_args_list], [["main", "VERSION"], ["v0.9.0", "releases.json"]])
        self.assertEqual(len(patches(fake)), 1)


ACCOUNT = "https://acct.file.core.windows.net"
SHARE = f"{ACCOUNT}/claims"


class ShadowedEntryTest(unittest.TestCase):
    """The bridge allows a request when any entry covers it, so an admin who adds a share beside the
    bare account believes the bridge is scoped to that share when it can read every share."""

    def test_covers_matches_the_bridge_on_whole_segments_encoding_and_exact_origin(self):
        self.assertTrue(addresses.http_covers(ACCOUNT, SHARE))
        self.assertTrue(addresses.http_covers(SHARE, f"{SHARE}/2026"))
        self.assertTrue(addresses.http_covers(f"{SHARE}/site photos", f"{SHARE}/site%20photos/2026"))
        for broad, narrow in [
            (SHARE, SHARE),
            (f"{SHARE}/2026", f"{SHARE}/2026-index.txt"),
            (SHARE, ACCOUNT),
            (ACCOUNT, "https://acct.file.core.windows.net.example.com/x"),
            ("https://api.internal", "https://api.internal:8443/x"),
            ("https://api.internal", "http://api.internal/x"),
            ("mysql://db.internal:3306", "mysql://db.internal:3306/policies"),
            ("smb://fs01:445/claims", "smb://fs01:445/claims/2026"),
        ]:
            with self.subTest(broad=broad, narrow=narrow):
                self.assertFalse(addresses.http_covers(broad, narrow))

    def test_add_a_share_the_account_covers_is_refused_before_any_patch(self):
        fake = FakeAzure([container_app(allowed=ACCOUNT)])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["allow", "add", f"{SHARE}/"])
        self.assertIn(f"{ACCOUNT} already allows every path under it", str(caught.exception))
        self.assertIn(f"'bridgectl.py allow remove {ACCOUNT}'", str(caught.exception))
        self.assertEqual(patches(fake), [])

    def test_add_a_covered_share_with_yes_adds_it(self):
        fake = FakeAzure([container_app(allowed=ACCOUNT)])
        with fake_azure(fake):
            run_main(["allow", "add", SHARE, "--yes"])
        self.assertEqual(len(patches(fake)), 1)

    def test_add_account_beside_a_share_warns_once_that_it_widens_the_share(self):
        fake = FakeAzure([container_app(allowed=SHARE)])
        with fake_azure(fake):
            output = run_main(["allow", "add", ACCOUNT])
        self.assertIn(f"{ACCOUNT} also allows every path outside {SHARE}", output)
        self.assertEqual(output.count("Warning"), 1)

    def test_add_a_bare_account_alone_warns_it_reads_every_share(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake):
            output = run_main(["allow", "add", ACCOUNT])
        self.assertIn("every file share in that storage account", output)
        self.assertIn(f"allow {ACCOUNT}/<share> instead", output)

    def test_add_a_share_alone_warns_nothing(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake):
            output = run_main(["allow", "add", SHARE])
        self.assertNotIn("Warning", output)

    def test_list_marks_covered_bare_and_malformed_entries(self):
        malformed = f"{ACCOUNT}/x?y=1"
        fake = FakeAzure([container_app(allowed=f"{ACCOUNT},{SHARE},{malformed}")])
        with fake_azure(fake):
            output = run_main(["allow", "list"])
        self.assertEqual(
            output.splitlines(),
            [
                f"{ACCOUNT}  (every file share in that storage account)",
                f"{SHARE}  (narrows nothing: {ACCOUNT} allows all of it)",
                f"{malformed}  (not an address the bridge understands: it refuses to start until this is removed)",
            ],
        )


API = "https://api.internal.example.com"
API_SCOPE = "api://claims-api.example.com/.default"
SCOPES = "BRIDGE_AZURE_IDENTITY_SCOPES"


def with_scopes(app, value):
    app["properties"]["template"]["containers"][0]["env"].append({"name": SCOPES, "value": value})
    return app


def scopes_app(scopes=None, allowed=f"{API}/claims,https://ims.internal.example.com,rdp://desk-1.corp.internal"):
    app = container_app(key_stored=True, allowed=allowed)
    with_agent(app)
    return with_scopes(app, json.dumps(scopes)) if scopes is not None else app


def patched_scopes(fake):
    env = patched_env(fake)
    return json.loads(env[SCOPES]) if SCOPES in env else None


class IdentityScopeTest(unittest.TestCase):
    """The bridge signs a request with its identity only for an origin BRIDGE_AZURE_IDENTITY_SCOPES names, so
    a customer who adds an Entra-protected API after install needs this, not a redeploy with the wizard."""

    def add(self, fake, origin=API, scope=API_SCOPE):
        with fake_azure(fake):
            return run_main(["identity-scope", "add", origin, "--scope", scope])

    def test_add_to_an_install_without_scopes_sets_the_variable_in_one_patch(self):
        fake = FakeAzure([scopes_app()])
        output = self.add(fake, "HTTPS://API.internal.example.com:443/")
        self.assertEqual(len(patches(fake)), 1)
        self.assertEqual(patched_scopes(fake), {API: API_SCOPE})
        self.assertIn(f"now requests {API_SCOPE} for {API}", output)
        self.assertIn("app role", output)
        self.assertIn("principal-id", output)
        self.assertIn("restarting on a new revision", output)

    def test_add_keeps_every_other_env_var_the_other_containers_and_the_tags(self):
        app = scopes_app()
        before = {item["name"]: item for item in app["properties"]["template"]["containers"][0]["env"]}
        tags = dict(app["tags"])
        fake = FakeAzure([app])
        self.add(fake)
        body = patches(fake)[0][2]
        self.assertEqual(set(body), {"properties"}, "the PATCH must not send tags it did not mean to change")
        containers = body["properties"]["template"]["containers"]
        self.assertEqual([c["name"] for c in containers], ["quovy-bridge", "datadog-agent"])
        after = {item["name"]: item for item in containers[0]["env"]}
        self.assertEqual({name: after[name] for name in before}, before)
        self.assertEqual(set(after) - set(before), {SCOPES})
        self.assertEqual(containers[0]["image"], IMAGE_A)
        fresh = fake.arm_request("token", "GET", bridgectl.ARM + app["id"] + "?api-version=2024-03-01")
        self.assertEqual(fresh["tags"], tags)

    def test_add_a_second_keeps_the_first(self):
        other = "https://claims.internal.example.com"
        fake = FakeAzure([scopes_app({API: API_SCOPE}, allowed=f"{API},{other}/v2")])
        self.add(fake, other, "api://claims/.default")
        self.assertEqual(patched_scopes(fake), {API: API_SCOPE, other: "api://claims/.default"})

    def test_add_replaces_the_scope_of_the_same_origin_written_differently(self):
        fake = FakeAzure([scopes_app({f"{API}/": API_SCOPE})])
        output = self.add(fake, API, "api://new-app/.default")
        self.assertEqual(patched_scopes(fake), {API: "api://new-app/.default"})
        self.assertIn(f"Replaced {API_SCOPE} with api://new-app/.default", output)

    def test_add_the_same_scope_again_changes_nothing(self):
        fake = FakeAzure([scopes_app({API: API_SCOPE})])
        output = self.add(fake)
        self.assertIn("Nothing changed", output)
        self.assertEqual(patches(fake), [])

    def test_remove_one_keeps_the_rest(self):
        other = "https://claims.internal.example.com"
        fake = FakeAzure([scopes_app({API: API_SCOPE, other: "api://claims/.default"})])
        with fake_azure(fake):
            output = run_main(["identity-scope", "remove", API])
        self.assertEqual(patched_scopes(fake), {other: "api://claims/.default"})
        self.assertIn(f"Removed the scope for {API}", output)

    def test_remove_the_last_drops_the_variable_as_the_template_leaves_it(self):
        fake = FakeAzure([scopes_app({API: API_SCOPE})])
        with fake_azure(fake):
            run_main(["identity-scope", "remove", API])
        self.assertIsNone(patched_scopes(fake))

    def test_remove_an_origin_without_a_scope_is_refused(self):
        fake = FakeAzure([scopes_app({API: API_SCOPE})])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["identity-scope", "remove", "https://other.internal.example.com"])
        self.assertIn(f"Scopes now: {API}", str(caught.exception))
        self.assertEqual(patches(fake), [])

    def test_list_prints_each_origin_and_scope_and_marks_one_never_used(self):
        stale = "https://gone.internal.example.com"
        fake = FakeAzure([scopes_app({API: API_SCOPE, stale: "api://gone/.default"})])
        with fake_azure(fake):
            output = run_main(["identity-scope", "list"])
        self.assertEqual(
            output.splitlines(),
            [f"{API}  {API_SCOPE}", f"{stale}  api://gone/.default  (not on the allowlist, so never used)"],
        )
        self.assertEqual(fake.requests, [])

    def test_list_with_none_names_the_built_in_audiences(self):
        fake = FakeAzure([scopes_app()])
        with fake_azure(fake):
            output = run_main(["identity-scope", "list"])
        self.assertIn("No identity scopes are set", output)

    def test_an_unreadable_variable_is_refused_rather_than_overwritten(self):
        fake = FakeAzure([with_scopes(scopes_app(), "not json")])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["identity-scope", "add", API, "--scope", API_SCOPE])
        self.assertIn("Fix it in the portal", str(caught.exception))
        self.assertEqual(patches(fake), [])

    def test_bad_input_is_refused_without_a_patch(self):
        cases = [
            (["identity-scope", "add", "https://not-allowed.example.com", "--scope", API_SCOPE], "not on the allowlist", True),
            (["identity-scope", "add", f"{API}/claims", "--scope", API_SCOPE], "is not an origin", False),
            (["identity-scope", "add", "mysql://db.internal", "--scope", API_SCOPE], "is not an origin", False),
            (["identity-scope", "add", "https://user@api.internal", "--scope", API_SCOPE], "user name", False),
            (["identity-scope", "add", API, "--scope", "api://app-id"], "<Application ID URI>/.default", False),
            (["identity-scope", "add", API, "--scope", "api://app id/.default"], "<Application ID URI>/.default", False),
            (["identity-scope", "add", API, "--scope", "api://<app-id>/.default"], "<Application ID URI>/.default", False),
            (["identity-scope", "add", API], "needs --scope", False),
            (["identity-scope", "remove"], "needs an origin", False),
        ]
        for argv, expected, reads_the_app in cases:
            fake = FakeAzure([scopes_app()])
            with self.subTest(argv=argv), fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
                run_main(argv)
            self.assertIn(expected, str(caught.exception))
            self.assertEqual(patches(fake), [])
            if not reads_the_app:
                self.assertEqual(fake.az_calls, [])

    def test_a_whole_placeholder_is_refused_before_any_az_call(self):
        fake = FakeAzure([scopes_app()])
        with fake_azure(fake), self.assertRaises(errors.UsageError) as caught:
            run_main(["identity-scope", "add", "<origin>", "--scope", "<scope>"])
        self.assertIn("origin: '<origin>' is a placeholder", str(caught.exception))
        self.assertIn("--scope: '<scope>' is a placeholder", str(caught.exception))
        self.assertEqual(fake.az_calls, [])

    def test_allow_remove_of_the_last_address_under_an_origin_drops_its_scope_in_the_same_patch(self):
        # The bridge starts either way; a scope left behind would sign requests again after a later allow add.
        fake = FakeAzure([scopes_app({API: API_SCOPE})])
        with fake_azure(fake):
            output = run_main(["allow", "remove", f"{API}/claims"])
        self.assertEqual(len(patches(fake)), 1)
        self.assertNotIn(f"{API}/claims", patched_env(fake)["BRIDGE_ALLOWED_ORIGINS"])
        self.assertIsNone(patched_scopes(fake))
        self.assertIn(f"Also removed the identity scope for {API}", output)

    def test_allow_remove_keeps_the_scope_while_another_path_on_the_origin_is_allowed(self):
        fake = FakeAzure([scopes_app({API: API_SCOPE}, allowed=f"{API}/claims,{API}/policies")])
        with fake_azure(fake):
            output = run_main(["allow", "remove", f"{API}/claims"])
        self.assertEqual(patched_scopes(fake), {API: API_SCOPE})
        self.assertNotIn("Also removed", output)

    def test_allow_remove_leaves_an_unreadable_scopes_variable_alone(self):
        fake = FakeAzure([with_scopes(scopes_app(), "not json")])
        with fake_azure(fake):
            run_main(["allow", "remove", f"{API}/claims"])
        self.assertEqual(patched_env(fake)[SCOPES], "not json")

    def test_allow_remove_keeps_a_scope_whose_origin_was_never_allowed(self):
        # Only the origin the removed address sat under loses its scope; a scope set ahead of its allow add stays.
        unused = "https://claims.example.com"
        fake = FakeAzure([scopes_app({API: API_SCOPE, unused: API_SCOPE})])
        with fake_azure(fake):
            output = run_main(["allow", "remove", "rdp://desk-1.corp.internal:3389"])
        self.assertEqual(patched_scopes(fake), {API: API_SCOPE, unused: API_SCOPE})
        self.assertNotIn("Also removed", output)

    def test_a_key_the_bridge_reads_but_the_allowlist_grammar_refuses_is_still_readable(self):
        fake = FakeAzure([scopes_app({"https://[FD00::10]:443/": API_SCOPE})])
        output = self.add(fake)
        self.assertEqual(patched_scopes(fake), {"https://[fd00::10]": API_SCOPE, API: API_SCOPE})
        self.assertIn("now requests", output)

    def test_add_rechecks_the_allowlist_on_the_read_it_patches(self):
        fake = FakeAzure([scopes_app()])
        real = discovery.installation

        def then_removed(*args):
            record = real(*args)
            env = fake.apps[0]["properties"]["template"]["containers"][0]["env"]
            for item in env:
                if item["name"] == "BRIDGE_ALLOWED_ORIGINS":
                    item["value"] = "https://ims.internal.example.com"
            return record

        with mock.patch.object(discovery, "installation", then_removed), self.assertRaises(bridgectl.BridgectlError) as caught:
            self.add(fake)
        self.assertIn("left the allowlist while this ran", str(caught.exception))
        self.assertEqual(patches(fake), [])

    def test_arguments_an_action_does_not_take_are_refused_before_any_az_call(self):
        cases = [
            (["identity-scope", "list", API], "takes no origin"),
            (["identity-scope", "remove", API, "--scope", API_SCOPE], "takes no --scope"),
        ]
        for argv, expected in cases:
            fake = FakeAzure([scopes_app({API: API_SCOPE})])
            with self.subTest(argv=argv), fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
                run_main(argv)
            self.assertIn(expected, str(caught.exception))
            self.assertEqual(fake.az_calls, [])

    def test_list_shows_an_unreadable_variable_as_stored(self):
        fake = FakeAzure([with_scopes(scopes_app(), "not json")])
        with fake_azure(fake):
            output = run_main(["identity-scope", "list"])
        self.assertIn("not json  (not a JSON object", output)


if __name__ == "__main__":
    unittest.main()
