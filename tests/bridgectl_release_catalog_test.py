"""Unit tests for bridgectl_lib/release_catalog.py with every Azure call stubbed."""

import argparse
import http.client
import io
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from bridgectl_fakes import (
    DIGEST,
    RELEASES,
    FakeAzure,
    arg_after,
    az_call,
    container_app,
    fake_azure,
    github_releases,
    patched_container,
    patched_env,
    patches,
    releases_file,
    run_main,
)
from bridgectl_names import bridgectl

from bridgectl_lib import constants, release_catalog

HEALTH_RELEASE = {"version": "0.2.0", "bridge": "0.7.0", "image": "ghcr.io/quovy/quovy-bridge@sha256:" + "d" * 64}


class UpgradeTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.releases = releases_file(self.directory.name, RELEASES)

    def test_updates_only_the_image_in_the_customers_registry(self):
        fake = FakeAzure([container_app(key_stored=True, image="contosoacr.azurecr.io/quovy-bridge@sha256:" + "a" * 64)])
        with fake_azure(fake):
            output = run_main(["upgrade", "--releases-file", self.releases])
        manifest_call = az_call(fake, "acr", "manifest", "show")
        self.assertEqual(arg_after(manifest_call, "--registry"), "contosoacr")
        self.assertEqual(arg_after(manifest_call, "--name"), f"quovy-bridge@{DIGEST}")
        body = patches(fake)[0][2]
        self.assertEqual(set(body), {"properties"})
        self.assertEqual(set(body["properties"]["template"]), {"containers"})
        container = patched_container(fake)
        self.assertEqual(container["image"], f"contosoacr.azurecr.io/quovy-bridge@{DIGEST}")
        self.assertEqual(len(container["env"]), 5)
        self.assertIn(f"cosign verified contosoacr.azurecr.io/quovy-bridge@{DIGEST} against https://github.com/example/", output)
        self.assertIn("bridge 0.6.1", output)

    def test_picks_the_latest_release_by_default_and_a_named_one_on_request(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake):
            output = run_main(["upgrade", "--releases-file", self.releases, "--version", "0.0.9"])
        self.assertIn("bridge 0.6.0", output)
        self.assertEqual(patched_container(fake)["image"], RELEASES[1]["image"])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["upgrade", "--releases-file", self.releases, "--version", "9.9.9"])
        self.assertIn("0.0.9, 0.1.0", str(caught.exception))

    def test_ghcr_image_needs_no_import_and_same_digest_is_a_no_op(self):
        fake = FakeAzure([container_app(key_stored=True, image=RELEASES[0]["image"])])
        with fake_azure(fake):
            output = run_main(["upgrade", "--releases-file", self.releases])
        self.assertIn("already runs this digest", output)
        self.assertEqual(fake.requests, [])
        self.assertFalse(any(c[:2] == ["acr", "manifest"] for c in fake.az_calls))

    def test_a_bridge_pulling_from_quovy_upgrades_with_no_import_check(self):
        # Quovy's registry holds every release, and the customer's identity cannot read its manifests anyway.
        fake = FakeAzure([container_app(key_stored=True, image="quovybridge.azurecr.io/quovy-bridge@sha256:" + "a" * 64)])
        fake.manifest_present = False
        with fake_azure(fake):
            run_main(["upgrade", "--releases-file", self.releases])
        self.assertFalse([c for c in fake.az_calls if c[0] == "acr"])
        self.assertEqual(patched_container(fake)["image"], f"quovybridge.azurecr.io/quovy-bridge@{DIGEST}")
        self.assertEqual(fake.cosign.call_args.args[0][1], f"quovybridge.azurecr.io/quovy-bridge@{DIGEST}")

    def test_an_install_older_than_the_shipped_catalogue_upgrades_to_its_newest_release(self):
        # Installer 0.7.2's bridge: releases.json no longer lists it, and upgrade must not need it to.
        installed = "quovybridge.azurecr.io/quovy-bridge@sha256:e4d952114df6d191573530b8209b0a82c8db6d4be004735367fea556f5dcf950"
        shipped = release_catalog.read_releases_file(constants.RELEASES_PATH)
        self.assertIsNone(release_catalog.release_for_digest(shipped, release_catalog.image_digest(installed)))
        newest = release_catalog.pick_release(shipped, None)
        fake = FakeAzure([container_app(key_stored=True, image=installed)])
        with fake_azure(fake):
            output = run_main(["upgrade", "--releases-file", str(constants.RELEASES_PATH)])
        self.assertIn(f"Release {newest['version']} runs bridge {newest['bridge']}", output)
        self.assertEqual(patched_container(fake)["image"], newest["image"])
        self.assertEqual(arg_after(fake.cosign.call_args.args[0], "--certificate-identity"), newest["signingIdentity"])

    def test_missing_import_tells_the_admin_to_import_first(self):
        fake = FakeAzure([container_app(key_stored=True, image="contosoacr.azurecr.io/quovy-bridge:0.6.0")])
        fake.manifest_present = False
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["upgrade", "--releases-file", self.releases])
        self.assertIn(f"import-image --registry contosoacr --digest {DIGEST}", str(caught.exception))
        self.assertEqual(fake.requests, [])

    def test_unrecognised_image_is_refused(self):
        fake = FakeAzure([container_app(key_stored=True, image="docker.io/someone/other:latest")])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["upgrade", "--releases-file", self.releases])
        self.assertIn("docker.io/someone/other:latest", str(caught.exception))
        self.assertEqual(fake.requests, [])

    def test_raw_url_failure_points_at_releases_file(self):
        fake = FakeAzure([container_app(key_stored=True)])
        error = urllib.error.HTTPError("https://raw.githubusercontent.com/x", 404, "Not Found", {}, None)
        with fake_azure(fake), mock.patch.object(urllib.request, "urlopen", side_effect=error), mock.patch.object(
            constants, "RELEASES_REPOSITORY_PUBLIC", False
        ), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["upgrade", "--version", "0.1.0"])
        self.assertIn("--releases-file", str(caught.exception))
        self.assertIn("GITHUB_TOKEN", str(caught.exception))

    def test_release_list_is_read_from_the_renamed_repository_at_the_tag(self):
        # Zips from before the rename rely on GitHub's redirect; new ones must not.
        with mock.patch.object(release_catalog, "fetch_text", side_effect=github_releases("0.1.0", RELEASES)) as fetch:
            bridgectl.load_releases(argparse.Namespace(releases_file=None, version=None))
        base = f"https://raw.githubusercontent.com/{constants.RELEASES_REPOSITORY}"
        self.assertEqual([c.args[0] for c in fetch.call_args_list], [f"{base}/main/VERSION", f"{base}/v0.1.0/releases.json"])

    def test_release_without_healthz_is_refused_while_the_probe_is_on(self):
        # A 0.6.x bridge serves no /healthz, so the probe would restart it forever.
        fake = FakeAzure([container_app(key_stored=True, health_port=8080)])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["upgrade", "--releases-file", self.releases, "--version", "0.1.0"])
        self.assertIn("bridge 0.6.1, which has no /healthz", str(caught.exception))
        self.assertIn("redeploy --health-port 0", str(caught.exception))
        self.assertEqual(fake.requests, [])

    def test_release_without_healthz_is_fine_with_the_probe_off(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake):
            run_main(["upgrade", "--releases-file", self.releases, "--version", "0.1.0"])
        self.assertNotIn("probes", patched_container(fake))

    def test_upgrade_keeps_the_probe_and_its_port(self):
        releases = releases_file(self.directory.name, [*RELEASES, HEALTH_RELEASE])
        fake = FakeAzure([container_app(key_stored=True, health_port=8080)])
        with fake_azure(fake):
            run_main(["upgrade", "--releases-file", releases])
        container = patched_container(fake)
        self.assertEqual(container["image"], HEALTH_RELEASE["image"])
        self.assertEqual(container["probes"], [bridgectl.liveness_probe(8080)])
        self.assertEqual(patched_env(fake)["BRIDGE_HEALTH_PORT"], "8080")

    def test_cosign_verifies_the_new_digest_before_anything_is_patched(self):
        fake = FakeAzure([container_app(key_stored=True, image="contosoacr.azurecr.io/quovy-bridge@sha256:" + "a" * 64)])
        patched_before_verify = []
        fake.cosign.side_effect = lambda args, env=None: patched_before_verify.append(bool(patches(fake))) or ("", True)
        with fake_azure(fake):
            run_main(["upgrade", "--releases-file", self.releases])
        args = fake.cosign.call_args.args[0]
        self.assertEqual(args[:2], ["verify", f"contosoacr.azurecr.io/quovy-bridge@{DIGEST}"])
        self.assertEqual(arg_after(args, "--certificate-identity"), RELEASES[0]["signingIdentity"])
        self.assertEqual(patched_before_verify, [False])
        self.assertEqual(len(patches(fake)), 1)

    def test_failed_verification_changes_nothing_and_says_how_to_retry_the_upgrade(self):
        fake = FakeAzure([container_app(key_stored=True, image="contosoacr.azurecr.io/quovy-bridge@sha256:" + "a" * 64)])
        fake.cosign.return_value = ("Error: no matching signatures", False)
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["upgrade", "--releases-file", self.releases])
        self.assertEqual(patches(fake), [])
        self.assertIn("no matching signatures", str(caught.exception))
        self.assertIn("signed cosign in to contosoacr.azurecr.io", str(caught.exception))
        self.assertIn("AcrPull", str(caught.exception))
        self.assertIn("re-run 'bridgectl.py upgrade'", str(caught.exception))
        self.assertNotIn("import-image", str(caught.exception))

    def test_without_cosign_the_upgrade_stops_and_changes_nothing(self):
        fake = FakeAzure([container_app(key_stored=True, image="contosoacr.azurecr.io/quovy-bridge@sha256:" + "a" * 64)])
        with fake_azure(fake, which=None), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["upgrade", "--releases-file", self.releases])
        self.assertEqual(patches(fake), [])
        self.assertIn("cosign is not on PATH", str(caught.exception))
        self.assertIn(f"cosign verify contosoacr.azurecr.io/quovy-bridge@{DIGEST}", str(caught.exception))
        self.assertIn(RELEASES[0]["signingIdentity"], str(caught.exception))

    def test_skip_signature_upgrades_without_cosign_and_says_so(self):
        fake = FakeAzure([container_app(key_stored=True, image="contosoacr.azurecr.io/quovy-bridge@sha256:" + "a" * 64)])
        with fake_azure(fake, which=None):
            output = run_main(["upgrade", "--releases-file", self.releases, "--skip-signature"])
        fake.cosign.assert_not_called()
        self.assertIn("was NOT checked", output)
        self.assertEqual(patched_container(fake)["image"], f"contosoacr.azurecr.io/quovy-bridge@{DIGEST}")

    def test_release_without_a_signing_identity_upgrades_as_unverified(self):
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake, which=None):
            output = run_main(["upgrade", "--releases-file", self.releases, "--version", "0.0.9"])
        self.assertIn("UNVERIFIED", output)
        self.assertEqual(patched_container(fake)["image"], RELEASES[1]["image"])

    def test_release_without_digest_is_refused(self):
        bad = releases_file(self.directory.name, [{"version": "0.1.0", "image": "ghcr.io/quovy/quovy-bridge:0.6.1"}])
        fake = FakeAzure([container_app(key_stored=True)])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["upgrade", "--releases-file", bad])
        self.assertIn("pins no digest", str(caught.exception))


class LocalReleasesTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "releases.json"
        patcher = mock.patch.object(constants, "RELEASES_PATH", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_unreadable_invalid_or_empty_copy_fails_naming_the_file(self):
        # A broken zip must say so, not look like an unlisted release.
        for name, text in (("missing", None), ("invalid", "{nope"), ("empty", "[]"), ("not a list", '{"a": 1}'), ("not objects", '["x"]')):
            with self.subTest(name):
                if text is None:
                    self.path.unlink(missing_ok=True)
                else:
                    self.path.write_text(text)
                with self.assertRaises(bridgectl.BridgectlError) as caught:
                    release_catalog.local_releases()
                self.assertIn(str(self.path), str(caught.exception))

    def test_listing_prefers_this_copy_for_a_digest_it_lists(self):
        self.path.write_text(json.dumps(RELEASES))
        with mock.patch.object(release_catalog, "fetch_text", side_effect=AssertionError("no fetch")):
            self.assertEqual(release_catalog.releases_listing(DIGEST), RELEASES)

    def test_listing_goes_to_github_for_a_digest_this_copy_does_not_list(self):
        self.path.write_text(json.dumps(RELEASES[1:]))
        with mock.patch.object(release_catalog, "fetch_text", side_effect=github_releases("0.1.0", RELEASES)) as fetched:
            self.assertEqual(release_catalog.releases_listing(DIGEST), RELEASES)
        self.assertEqual(fetched.call_count, 2)

    def test_releases_file_wins_over_both(self):
        self.path.write_text(json.dumps(RELEASES))
        given = releases_file(self.directory.name + "/..", RELEASES[1:])
        with mock.patch.object(release_catalog, "fetch_text", side_effect=AssertionError("no fetch")):
            self.assertEqual(release_catalog.releases_listing(DIGEST, given), RELEASES[1:])

    def test_upgrade_still_reads_github_when_this_copy_lists_releases(self):
        # upgrade looks for releases newer than the zip, which only GitHub knows.
        self.path.write_text(json.dumps(RELEASES))
        fake = FakeAzure([container_app(key_stored=True, image=RELEASES[0]["image"])])
        with fake_azure(fake), mock.patch.object(release_catalog, "fetch_text", side_effect=github_releases("0.1.0", RELEASES)) as fetched:
            output = run_main(["upgrade"])
        self.assertEqual(fetched.call_count, 2)
        self.assertIn("Reading releases.json of installer 0.1.0 from https://raw.githubusercontent.com/", output)


class FetchTextTest(unittest.TestCase):
    """GitHub's answer decides the next step: a token, a version that exists, or waiting out an outage."""

    URL = f"{constants.RAW_BASE}/v9.9.9/releases.json"

    def fetch(self, error, token=None, missing=None, public=False):
        environ = {"GITHUB_TOKEN": token} if token else {}
        with mock.patch.dict(os.environ, environ, clear=False), mock.patch.object(urllib.request, "urlopen", side_effect=error), \
                mock.patch.object(constants, "RELEASES_REPOSITORY_PUBLIC", public):
            if not token:
                os.environ.pop("GITHUB_TOKEN", None)
            with self.assertRaises(bridgectl.BridgectlError) as caught:
                release_catalog.fetch_text(self.URL, missing)
        return str(caught.exception)

    def refused(self, code):
        return urllib.error.HTTPError(self.URL, code, "", {}, io.BytesIO(b""))

    def test_401_and_403_ask_for_a_token(self):
        for code in (401, 403):
            with self.subTest(code=code):
                message = self.fetch(self.refused(code))
                self.assertIn("needs a token", message)
                self.assert_zip_before_token(message)

    def test_a_refused_token_is_named_as_the_problem(self):
        self.assertIn("refused the GITHUB_TOKEN set here", self.fetch(self.refused(401), token="ghp_x"))

    def test_404_with_a_token_says_the_version_does_not_exist(self):
        message = self.fetch(self.refused(404), token="ghp_x", missing=lambda: "Installer release 9.9.9 is not published (this copy knows 0.1.0).")
        self.assertIn("Installer release 9.9.9 is not published (this copy knows 0.1.0).", message)
        self.assertNotIn("answers 404 without", message)

    def test_404_without_a_token_also_names_the_private_repository(self):
        message = self.fetch(self.refused(404), missing=lambda: "Installer release 9.9.9 is not published: check --version.")
        # Private and tokenless, an existing release 404s too: the token comes first, the version second.
        self.assertLess(message.index("answers 404 without GITHUB_TOKEN"), message.index("Otherwise: Installer release 9.9.9"))
        self.assert_zip_before_token(message)

    def test_public_404_names_only_the_missing_version(self):
        # A public repository serves every release without a token, so a 404 is the version, nothing else.
        message = self.fetch(self.refused(404), missing=lambda: "Installer release 9.9.9 is not published: check --version.", public=True)
        self.assertEqual(message, f"GitHub has nothing at {self.URL}. Installer release 9.9.9 is not published: check --version.")

    def test_public_403_without_a_token_is_the_rate_limit_not_access(self):
        message = self.fetch(self.refused(403), public=True)
        self.assertIn("GitHub's hourly limit for requests without a token", message)
        self.assertNotIn("is private", message)

    def test_public_401_with_a_token_names_the_token(self):
        message = self.fetch(self.refused(401), token="ghp_x", public=True)
        self.assertIn("refused the GITHUB_TOKEN set here", message)
        self.assertNotIn("is private", message)

    def assert_zip_before_token(self, message):
        # A customer cannot read the private repository: the zip Quovy sends is the step for them, a token is not.
        self.assertIn("Run the command from the newest release zip Quovy sent, with --releases-file releases.json", message)
        self.assertLess(message.index("release zip"), message.index("set GITHUB_TOKEN instead"))

    def test_5xx_says_to_wait(self):
        self.assertIn("a fault on its side. Wait a few minutes", self.fetch(self.refused(503)))

    def test_a_dropped_or_slow_connection_is_a_message_not_a_traceback(self):
        for error in (ConnectionResetError(54, "Connection reset by peer"), TimeoutError("timed out"), http.client.IncompleteRead(b"")):
            with self.subTest(error=type(error).__name__):
                self.assertIn("Check your network reaches GitHub", self.fetch(error))

    def test_an_unknown_version_lists_the_ones_this_copy_knows(self):
        def not_found(url, missing):
            raise bridgectl.BridgectlError(missing())

        with mock.patch.object(release_catalog, "local_releases", return_value=RELEASES), \
                mock.patch.object(release_catalog, "fetch_text", side_effect=not_found), \
                self.assertRaises(bridgectl.BridgectlError) as caught:
            release_catalog.remote_releases("9.9.9")
        self.assertEqual(str(caught.exception), "Installer release 9.9.9 is not published (this copy knows 0.0.9, 0.1.0): check --version.")


if __name__ == "__main__":
    unittest.main()
