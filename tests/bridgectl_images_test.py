"""Unit tests for bridgectl_lib/images.py with every Azure call stubbed."""

import base64
import contextlib
import hashlib
import http.client
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from bridgectl_fakes import (
    AZ_DENIED,
    DIGEST,
    IMPORT_ARGV,
    REGISTRY_ID,
    FakeAzure,
    arg_after,
    az_call,
    fake_azure,
    github_releases,
    run_main,
    with_releases,
)
from bridgectl_names import bridgectl

from bridgectl_lib import azure, constants, prompts, release_catalog, signatures

IMPORT_ARGV_NO_TOKEN = [a for a in IMPORT_ARGV if a not in ("--token-name", "cust-token")]
SIGNED_ARGV = [*IMPORT_ARGV, "--signing-identity", "https://github.com/example/"]
LISTED_RELEASES = [{"version": "0.4.0", "image": f"quovybridge.azurecr.io/quovy-bridge@{DIGEST}", "signingIdentity": "https://github.com/listed/"}]


class ImportImageTest(unittest.TestCase):
    def run_import(self, fake, argv=None, password="tok-secret", **fakes):
        with fake_azure(fake, key=password, **fakes):
            return run_main(argv or IMPORT_ARGV)

    def import_calls(self, fake):
        return [(arg_after(c, "--source"), arg_after(c, "--image")) for c in fake.az_calls if c[:2] == ["acr", "import"]]

    def test_imports_digest_under_its_tag_with_signature_and_attestation(self):
        fake = FakeAzure()
        output = self.run_import(fake, which=None)
        heads = [tuple(c[:2]) for c in fake.az_calls]
        self.assertEqual(
            heads,
            [("acr", "show"), ("acr", "manifest"), ("acr", "manifest"), ("acr", "import"), ("acr", "import"), ("acr", "import"),
             ("acr", "manifest")],
        )
        hex_digest = "b" * 64
        self.assertEqual(
            self.import_calls(fake),
            [
                (f"quovybridge.azurecr.io/quovy-bridge@{DIGEST}", "quovy-bridge:0.6.1"),
                (f"quovybridge.azurecr.io/quovy-bridge:sha256-{hex_digest}.sig", f"quovy-bridge:sha256-{hex_digest}.sig"),
                (f"quovybridge.azurecr.io/quovy-bridge:sha256-{hex_digest}.att", f"quovy-bridge:sha256-{hex_digest}.att"),
            ],
        )
        self.assertEqual(arg_after(fake.az_calls[3], "--username"), "cust-token")
        self.assertEqual(arg_after(fake.az_calls[3], "--password"), "tok-secret")
        self.assertEqual(arg_after(fake.az_calls[6], "--name"), f"quovy-bridge@{DIGEST}")
        self.assertIn(f'"containerImage": {{ "value": "contosoacr.azurecr.io/quovy-bridge@{DIGEST}" }}', output)
        self.assertIn(f'"containerRegistryResourceId": {{ "value": "{REGISTRY_ID}" }}', output)
        self.assertIn("UNVERIFIED", output)

    def test_rerun_over_tags_already_imported_is_not_read_as_missing(self):
        # Rehearsal 3: az names the digest in its conflict message, and that digest's
        # hex contained "404", which was taken for "not found".
        fake = FakeAzure()
        fake.import_failure = (f"ERROR: (Conflict) Tag quovy-bridge:sha256-{'404' * 21}a.sig already exists", False)
        output = self.run_import(fake)
        self.assertIn("with its signature", output)

    def test_missing_attestation_is_tolerated_but_missing_signature_is_not(self):
        fake = FakeAzure()
        fake.missing_sources = {".att"}
        output = self.run_import(fake)
        self.assertIn("no attestation tag", output)
        fake = FakeAzure()
        fake.missing_sources = {".sig"}
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_import(fake)
        self.assertIn("signature tag is missing", str(caught.exception))

    def test_cosign_verifies_the_copy_when_installed_and_an_identity_is_given(self):
        fake = FakeAzure()
        output = self.run_import(fake, SIGNED_ARGV)
        args = fake.cosign.call_args.args[0]
        self.assertEqual(args[:2], ["verify", f"contosoacr.azurecr.io/quovy-bridge@{DIGEST}"])
        self.assertEqual(arg_after(args, "--certificate-identity"), "https://github.com/example/")
        self.assertIn("cosign verified", output)

    def test_cosign_failure_stops_with_the_reason(self):
        fake = FakeAzure()
        fake.cosign.return_value = ("Error: no matching signatures", False)
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_import(fake, SIGNED_ARGV)
        self.assertIn("no matching signatures", str(caught.exception))
        self.assertIn("do not deploy it", str(caught.exception))

    def test_known_identity_without_cosign_fails_instead_of_importing_unverified(self):
        for flags in ([], ["--require-signature"]):
            with self.subTest(flags=flags):
                fake = FakeAzure()
                with self.assertRaises(bridgectl.BridgectlError) as caught:
                    self.run_import(fake, [*SIGNED_ARGV, *flags], which=None)
                self.assertEqual([tuple(c[:2]) for c in fake.az_calls], [("acr", "show")])
                message = str(caught.exception)
                self.assertIn("cosign is not on PATH", message)
                self.assertIn(f"downloading {constants.COSIGN_RELEASE_URL}", message)
                self.assertIn("--skip-signature", message)
                self.assertIn("cosign verify contosoacr.azurecr.io/quovy-bridge@", message)
                self.assertIn("'https://github.com/example/'", message)

    def test_identity_listed_in_releases_json_also_requires_cosign(self):
        fake = FakeAzure()
        with self.with_releases(LISTED_RELEASES), self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_import(fake, which=None)
        self.assertIn("cosign is not on PATH", str(caught.exception))
        self.assertIn("'https://github.com/listed/'", str(caught.exception))

    def test_skip_signature_goes_ahead_with_a_loud_warning_and_never_runs_cosign(self):
        for which in (None, "/usr/bin/cosign"):
            with self.subTest(which=which):
                fake = FakeAzure()
                output = self.run_import(
                    fake, [*SIGNED_ARGV, "--skip-signature"], which=which
                )
                fake.cosign.assert_not_called()
                self.assertIn(f"WARNING: --skip-signature was passed, so the signature of contosoacr.azurecr.io/quovy-bridge@{DIGEST} was NOT checked", output)
                self.assertIn("cosign verify contosoacr.azurecr.io/quovy-bridge@", output)
                self.assertIn('"containerImage"', output)

    def test_skip_and_require_signature_cannot_be_combined(self):
        with self.assertRaises(SystemExit), mock.patch.object(sys, "stderr", io.StringIO()):
            self.run_import(FakeAzure(), [*IMPORT_ARGV, "--skip-signature", "--require-signature"])

    def test_unknown_identity_without_cosign_says_the_copy_is_unverified_and_goes_ahead(self):
        fake = FakeAzure()
        output = self.run_import(fake, which=None)
        self.assertIn(f"UNVERIFIED: no signing identity is known for contosoacr.azurecr.io/quovy-bridge@{DIGEST}", output)
        self.assertIn("cosign verify contosoacr.azurecr.io/quovy-bridge@", output)
        self.assertIn('"containerImage"', output)

    def test_require_signature_fails_without_an_identity(self):
        fake = FakeAzure()
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_import(fake, [*IMPORT_ARGV, "--require-signature"])
        fake.cosign.assert_not_called()
        self.assertIn("--signing-identity", str(caught.exception))

    def test_require_signature_passes_when_cosign_verifies(self):
        fake = FakeAzure()
        output = self.run_import(
            fake, [*SIGNED_ARGV, "--require-signature"]
        )
        self.assertIn("cosign verified", output)

    def test_cosign_without_identity_prints_the_command(self):
        fake = FakeAzure()
        output = self.run_import(fake)
        fake.cosign.assert_not_called()
        self.assertIn("UNVERIFIED", output)
        self.assertIn("--signing-identity", output)
        self.assertIn("cosign verify contosoacr.azurecr.io/quovy-bridge@", output)

    def with_releases(self, entries):
        return with_releases(self, entries)

    def test_plain_import_verifies_against_the_identity_releases_json_lists_for_the_digest(self):
        fake = FakeAzure()
        with self.with_releases(LISTED_RELEASES):
            output = self.run_import(fake)
        self.assertEqual(arg_after(fake.cosign.call_args.args[0], "--certificate-identity"), "https://github.com/listed/")
        self.assertIn("cosign verified", output)

    def test_explicit_signing_identity_wins_over_releases_json(self):
        fake = FakeAzure()
        with self.with_releases(LISTED_RELEASES):
            self.run_import(fake, SIGNED_ARGV)
        self.assertEqual(arg_after(fake.cosign.call_args.args[0], "--certificate-identity"), "https://github.com/example/")

    def test_digest_releases_json_does_not_list_still_needs_the_flag(self):
        other = [dict(LISTED_RELEASES[0], image="quovybridge.azurecr.io/quovy-bridge@sha256:" + "c" * 64)]
        cases = (
            ("unlisted digest", self.with_releases(other)),
            ("no releases.json", mock.patch.object(constants, "RELEASES_PATH", Path("/nonexistent/releases.json"))),
        )
        for name, releases in cases:
            with self.subTest(name):
                fake = FakeAzure()
                with releases:
                    output = self.run_import(fake)
                fake.cosign.assert_not_called()
                self.assertIn("Pass --signing-identity", output)

    def test_rejects_malformed_digest_or_tag_before_any_az_call(self):
        fake = FakeAzure()
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_import(fake, [a if a != DIGEST else "0.6.1" for a in IMPORT_ARGV_NO_TOKEN])
        self.assertIn("sha256:<64 hex", str(caught.exception))
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_import(fake, [a if a != "0.6.1" else "latest" for a in IMPORT_ARGV_NO_TOKEN])
        self.assertIn("X.Y.Z", str(caught.exception))
        self.assertEqual(fake.az_calls, [])

    def test_unknown_registry_explains_before_prompting(self):
        fake = FakeAzure()
        fake.registry = None
        with fake_azure(fake) as prompt, self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main([a if a != "contosoacr" else "nosuch" for a in IMPORT_ARGV])
        self.assertIn("No container registry named 'nosuch'", str(caught.exception))
        prompt.assert_not_called()

    def test_a_registry_az_cannot_read_shows_why_instead_of_calling_it_missing(self):
        fake = FakeAzure()
        fake.registry = (AZ_DENIED, False)
        with fake_azure(fake) as prompt, self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(IMPORT_ARGV)
        self.assertIn("AuthorizationFailed", str(caught.exception))
        self.assertNotIn("No container registry named", str(caught.exception))
        prompt.assert_not_called()

    def test_empty_password_is_refused(self):
        fake = FakeAzure()
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_import(fake, password="")
        self.assertIn("No token password", str(caught.exception))
        self.assertEqual([tuple(c[:2]) for c in fake.az_calls], [("acr", "show"), ("acr", "manifest"), ("acr", "manifest")])

    def test_expired_token_is_explained(self):
        fake = FakeAzure()
        fake.import_failure = ("ERROR: unauthorized: authentication required", False)
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_import(fake)
        self.assertIn("refused the pull token 'cust-token'", str(caught.exception))
        self.assertIn("ask Quovy for a new token", str(caught.exception))

    def test_conflict_naming_a_digest_with_401_is_not_a_refused_token(self):
        fake = FakeAzure()
        fake.import_failure = (f"ERROR: (Conflict) Tag quovy-bridge:sha256-{'401' * 21}a.sig already exists", False)
        output = self.run_import(fake)
        self.assertIn("with its signature", output)

    def test_unknown_error_naming_a_digest_with_401_or_404_is_reported_as_is(self):
        fake = FakeAzure()
        fake.import_failure = (f"ERROR: (InternalServerError) importing sha256-{'401404' * 10}abcd failed", False)
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_import(fake)
        self.assertIn("'az acr import' into contosoacr failed", str(caught.exception))

    def test_status_401_is_a_refused_token(self):
        fake = FakeAzure()
        fake.import_failure = ("ERROR: (401) The request is not authorized", False)
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_import(fake)
        self.assertIn("refused the pull token", str(caught.exception))

    def test_without_a_terminal_the_password_is_read_from_stdin(self):
        fake = FakeAzure()
        with fake_azure(fake) as prompt, mock.patch.object(prompts, "stdin_is_terminal", return_value=False), mock.patch.object(
            sys, "stdin", io.StringIO("piped-secret\n")
        ):
            run_main(IMPORT_ARGV)
        prompt.assert_not_called()
        self.assertEqual(arg_after(az_call(fake, "acr", "import"), "--password"), "piped-secret")

    def test_without_a_terminal_or_stdin_it_names_the_pipe_form(self):
        fake = FakeAzure()
        with fake_azure(fake), mock.patch.object(prompts, "stdin_is_terminal", return_value=False), mock.patch.object(
            sys, "stdin", io.StringIO("")
        ), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(IMPORT_ARGV)
        self.assertIn("Pipe it in", str(caught.exception))
        self.assertFalse([c for c in fake.az_calls if c[:2] == ["acr", "import"]])

    def test_without_a_terminal_the_token_name_must_be_a_flag(self):
        # input() would read the piped password as the name and echo it back in the error.
        fake = FakeAzure()
        with fake_azure(fake), mock.patch.object(prompts, "stdin_is_terminal", return_value=False), mock.patch.object(
            sys, "stdin", io.StringIO("piped-secret\n")
        ), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(IMPORT_ARGV_NO_TOKEN)
        self.assertIn("pass --token-name", str(caught.exception))
        self.assertNotIn("piped-secret", str(caught.exception))

    def test_missing_source_digest_is_explained(self):
        fake = FakeAzure()
        fake.missing_sources = {f"@{DIGEST}"}
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_import(fake)
        self.assertIn("does not exist", str(caught.exception))

    def test_missing_manifest_after_import_fails(self):
        fake = FakeAzure()
        fake.manifest_present = False
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_import(fake)
        self.assertIn("az acr manifest list-metadata --registry contosoacr", str(caught.exception))

    def test_token_name_is_asked_for_when_omitted(self):
        fake = FakeAzure()
        with mock.patch("builtins.input", return_value="asked-token"):
            self.run_import(fake, IMPORT_ARGV_NO_TOKEN)
        self.assertEqual(arg_after(fake.az_calls[3], "--username"), "asked-token")

    def test_a_token_name_that_cannot_be_one_stops_before_the_import(self):
        # Checked as set-pull-token checks it: a password pasted at the name prompt never becomes az's --username.
        fake = FakeAzure()
        with mock.patch("builtins.input", return_value="p@ss/word+pasted"), self.assertRaises(bridgectl.BridgectlError) as caught:
            self.run_import(fake, IMPORT_ARGV_NO_TOKEN)
        self.assertIn("is not a pull token name", str(caught.exception))
        self.assertFalse([c for c in fake.az_calls if c[:2] == ["acr", "import"]])

    def test_digest_this_copy_does_not_list_takes_the_identity_from_github(self):
        # An admin importing a release newer than their zip still gets the signature checked.
        fake = FakeAzure()
        newest = [dict(LISTED_RELEASES[0], signingIdentity="https://github.com/newest/")]
        unlisted = [dict(LISTED_RELEASES[0], image="quovybridge.azurecr.io/quovy-bridge@sha256:" + "c" * 64)]
        with self.with_releases(unlisted), mock.patch.object(release_catalog, "fetch_text", side_effect=github_releases("0.4.0", newest)):
            self.run_import(fake, which="/usr/bin/cosign")
        self.assertEqual(arg_after(fake.cosign.call_args.args[0], "--certificate-identity"), "https://github.com/newest/")

    def test_digest_this_copy_lists_needs_no_network(self):
        fake = FakeAzure()
        with self.with_releases(LISTED_RELEASES), mock.patch.object(release_catalog, "fetch_text") as fetched:
            self.run_import(fake, which="/usr/bin/cosign")
        fetched.assert_not_called()


class RunCosignTest(unittest.TestCase):
    def run_cosign(self, **run):
        with mock.patch.object(signatures, "cosign_path", return_value="/usr/bin/cosign"), \
                mock.patch.object(azure, "run_process", **run) as called:
            return signatures.run_cosign(["verify", "x"]), called

    def test_cosign_has_a_time_limit(self):
        _, called = self.run_cosign(return_value=subprocess.CompletedProcess([], 0, "ok", ""))
        self.assertEqual(called.call_args.args[1], constants.COSIGN_TIMEOUT_SECONDS)

    def test_a_cosign_that_hangs_is_a_failed_check_naming_what_it_reaches(self):
        (output, ok), _ = self.run_cosign(side_effect=subprocess.TimeoutExpired("cosign", 300))
        self.assertFalse(ok)
        self.assertIn("did not finish within 5 minutes", output)
        self.assertIn("rekor.sigstore.dev", output)

    def test_the_identity_is_matched_exactly_not_as_a_pattern(self):
        # A regexp identity accepts any workflow whose URL merely contains the release one.
        args = signatures.cosign_verify_args("x.azurecr.io/quovy-bridge@sha256:" + "b" * 64, "https://github.com/example/")
        self.assertIn("--certificate-identity", args)
        self.assertNotIn("--certificate-identity-regexp", args)


class MissingPieceTest(unittest.TestCase):
    """A registry can hold the digest but not its signature tag: the import is re-run and says why."""


    def run_import(self, fake):
        with fake_azure(fake, key="tok-secret") as prompt:
            return run_main(SIGNED_ARGV), prompt

    def test_digest_present_but_signature_tag_missing_reimports_and_names_the_tag(self):
        fake = FakeAzure()
        fake.manifest_answers = [True, False]
        output, prompt = self.run_import(fake)
        self.assertIn(f"contosoacr lacks the signature tag quovy-bridge:sha256-{'b' * 64}.sig; importing the release.", output)
        self.assertEqual(len([c for c in fake.az_calls if c[:2] == ["acr", "import"]]), 3)
        prompt.assert_called_once()

    def test_a_manifest_check_az_cannot_run_stops_before_the_token_prompt(self):
        # Read as "missing", it re-imported the release and asked for a token the admin may not have to hand.
        fake = FakeAzure()
        fake.manifest_answers = [AZ_DENIED]
        with fake_azure(fake, key="tok-secret") as prompt, self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(SIGNED_ARGV)
        self.assertIn("Command failed: az acr manifest show\nERROR: (AuthorizationFailed)", str(caught.exception))
        prompt.assert_not_called()
        self.assertFalse(any(c[:2] == ["acr", "import"] for c in fake.az_calls))

    def test_missing_digest_is_named_without_looking_for_its_signature(self):
        fake = FakeAzure()
        fake.manifest_answers = [False]
        output, _ = self.run_import(fake)
        self.assertIn(f"contosoacr lacks quovy-bridge@{DIGEST}; importing the release.", output)
        checked = [arg_after(c, "--name") for c in fake.az_calls if c[:2] == ["acr", "manifest"]]
        self.assertEqual(checked[0], f"quovy-bridge@{DIGEST}")
        self.assertEqual([name for name in checked if ".sig" in name], [])

    def test_nothing_missing_says_nothing(self):
        fake = FakeAzure()
        output, _ = self.run_import(fake)
        self.assertNotIn("lacks", output)


class RegistryLoginTest(unittest.TestCase):
    """cosign reads the customer registry with a token from az, through a private Docker config."""

    TOKEN_AUTH = base64.b64encode(b"00000000-0000-0000-0000-000000000000:fake-acr-token").decode()

    def recording_cosign(self, fake, result=("", True)):
        seen = {}

        def cosign(args, env=None):
            config = Path(env["DOCKER_CONFIG"]) / "config.json"
            seen.update(args=args, directory=config.parent, mode=stat.S_IMODE(config.stat().st_mode), config=json.loads(config.read_text()))
            return result

        fake.cosign.side_effect = cosign
        return seen

    def test_token_reaches_cosign_only_through_a_private_config_file_that_is_removed(self):
        fake = FakeAzure()
        seen = self.recording_cosign(fake)
        with fake_azure(fake, key="tok-secret"):
            output = run_main(SIGNED_ARGV)
        login = az_call(fake, "acr", "login")
        self.assertEqual(arg_after(login, "--name"), "contosoacr")
        self.assertIn("--expose-token", login)
        self.assertEqual(seen["mode"], 0o600)
        self.assertEqual(seen["config"], {"auths": {"contosoacr.azurecr.io": {"auth": self.TOKEN_AUTH}}})
        self.assertNotIn("fake-acr-token", " ".join(seen["args"]))
        self.assertNotIn("fake-acr-token", output)
        self.assertFalse(seen["directory"].exists())

    def test_config_is_removed_and_the_token_kept_out_of_the_message_when_cosign_fails(self):
        fake = FakeAzure()
        seen = self.recording_cosign(fake, ("Error: no matching signatures", False))
        with fake_azure(fake, key="tok-secret"), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(SIGNED_ARGV)
        message = str(caught.exception)
        self.assertIn("no matching signatures", message)
        self.assertIn("signed cosign in to contosoacr.azurecr.io", message)
        self.assertIn("AcrPull", message)
        self.assertNotIn("fake-acr-token", message)
        self.assertFalse(seen["directory"].exists())

    def test_failed_login_stops_before_cosign_and_names_the_az_command(self):
        fake = FakeAzure()
        fake.login_failure = ("ERROR: AADSTS700082: The refresh token has expired", False)
        with fake_azure(fake, key="tok-secret"), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(SIGNED_ARGV)
        fake.cosign.assert_not_called()
        self.assertIn("Command failed: az acr login", str(caught.exception))
        self.assertIn("AADSTS700082", str(caught.exception))

    def test_a_registry_outside_azure_gets_no_login(self):
        fake = FakeAzure()
        fake.cosign.side_effect = lambda args, env=None: ("", True) if env is None else ("env was set", False)
        with fake_azure(fake):
            signatures.verify_signature("ghcr.io/quovy/quovy-bridge@" + DIGEST, "https://github.com/example/")
        self.assertFalse([c for c in fake.az_calls if c[:2] == ["acr", "login"]])

    def test_quovys_registry_is_read_without_signing_in_and_without_your_docker_logins(self):
        # Quovy's registry serves pulls anonymously: a stale ~/.docker login for it gets a 401 (v0.7.0 rehearsal).
        fake = FakeAzure()
        seen = self.recording_cosign(fake)
        with fake_azure(fake), mock.patch.dict(os.environ, {"DOCKER_CONFIG": "/home/admin/.docker"}):
            signatures.verify_signature("quovybridge.azurecr.io/quovy-bridge@" + DIGEST, "https://github.com/example/")
        self.assertFalse([c for c in fake.az_calls if c[:2] == ["acr", "login"]])
        self.assertEqual(seen["config"], {"auths": {}})
        self.assertEqual(seen["mode"], 0o600)
        self.assertNotEqual(str(seen["directory"]), "/home/admin/.docker")
        self.assertFalse(seen["directory"].exists())

    def test_an_anonymous_read_refused_names_the_registry_and_the_fix_not_quovy(self):
        fake = FakeAzure()
        seen = self.recording_cosign(fake, ("UNAUTHORIZED: authentication required", False))
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            signatures.verify_signature("quovybridge.azurecr.io/quovy-bridge@" + DIGEST, "https://github.com/example/")
        message = str(caught.exception)
        self.assertIn("empty Docker config", message)
        self.assertIn("docker logout quovybridge.azurecr.io", message)
        self.assertIn("proxy", message)
        self.assertNotIn("tell Quovy", message)
        self.assertNotIn("AcrPull", message)
        self.assertFalse(seen["directory"].exists())


class CosignFetchTest(unittest.TestCase):
    """Without cosign on PATH, bridgectl fetches the pinned release, checks its sha256 and caches it."""

    KEY = "linux-amd64"
    BINARY = b"#!/bin/sh\necho fetched-cosign-ran \"$@\"\n"

    def setUp(self):
        self.cache = tempfile.TemporaryDirectory()
        self.addCleanup(self.cache.cleanup)
        self.downloads = []
        signatures.cosign_path.cache_clear()
        self.addCleanup(signatures.cosign_path.cache_clear)
        for patcher in (
            mock.patch.dict(os.environ, {"XDG_CACHE_HOME": self.cache.name}),
            mock.patch("shutil.which", return_value=None),
            mock.patch("platform.system", return_value="Linux"),
            mock.patch("platform.machine", return_value="x86_64"),
            mock.patch.dict(constants.COSIGN_SHA256, {self.KEY: hashlib.sha256(self.BINARY).hexdigest()}),
            mock.patch("urllib.request.urlopen", side_effect=AssertionError("urlopen was not stubbed for this case")),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def serving(self, data):
        def urlopen(url, timeout=None):
            self.downloads.append(url)
            response = mock.MagicMock()
            response.__enter__.return_value.read.return_value = data
            return response

        return mock.patch("urllib.request.urlopen", side_effect=urlopen)

    def cosign_path(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            return signatures.cosign_path(), out.getvalue()

    @property
    def expected_path(self):
        return Path(self.cache.name) / "quovy-bridge" / f"cosign-{constants.COSIGN_VERSION}-{self.KEY}"

    def test_fetches_checks_the_sha256_and_runs_the_fetched_binary(self):
        with self.serving(self.BINARY):
            path, output = self.cosign_path()
        url = f"{constants.COSIGN_RELEASE_URL}cosign-{self.KEY}"
        self.assertEqual(self.downloads, [url])
        self.assertEqual(path, str(self.expected_path))
        self.assertTrue(stat.S_IMODE(self.expected_path.stat().st_mode) & stat.S_IXUSR)
        self.assertIn(f"Fetched cosign {constants.COSIGN_VERSION} from {url} into {path}", output)
        self.assertEqual(signatures.run_cosign(["verify", "an-image"]), ("fetched-cosign-ran verify an-image", True))

    def test_sha256_mismatch_writes_nothing_and_fails_loudly(self):
        with self.serving(b"not the cosign release"), self.assertRaises(bridgectl.BridgectlError) as caught:
            self.cosign_path()
        message = str(caught.exception)
        self.assertIn(f"not the pinned {constants.COSIGN_SHA256[self.KEY]}", message)
        self.assertIn("not written", message)
        self.assertIn(constants.COSIGN_INSTALL_URL, message)
        self.assertEqual(list(Path(self.cache.name).rglob("cosign-*")), [])

    def test_cached_copy_is_reused_without_a_download(self):
        with self.serving(self.BINARY):
            first, _ = self.cosign_path()
        signatures.cosign_path.cache_clear()  # a new process finds the file in the cache directory
        again, output = self.cosign_path()
        self.assertEqual((again, output), (first, ""))

    def test_a_cached_copy_with_the_wrong_sha256_is_fetched_again(self):
        self.expected_path.parent.mkdir(parents=True)
        self.expected_path.write_bytes(b"tampered")
        with self.serving(self.BINARY):
            path, _ = self.cosign_path()
        self.assertEqual(len(self.downloads), 1)
        self.assertEqual(Path(path).read_bytes(), self.BINARY)

    def test_download_failure_names_the_url(self):
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("no route")), self.assertRaises(
            bridgectl.BridgectlError
        ) as caught:
            self.cosign_path()
        self.assertIn(f"downloading {constants.COSIGN_RELEASE_URL}cosign-{self.KEY} failed", str(caught.exception))
        self.assertIn("no route", str(caught.exception))

    def test_a_truncated_download_fails_like_a_failed_one(self):
        partial = http.client.IncompleteRead(self.BINARY[:10], 990)
        with mock.patch("urllib.request.urlopen", side_effect=partial), self.assertRaises(bridgectl.BridgectlError) as caught:
            self.cosign_path()
        self.assertIn(f"downloading {constants.COSIGN_RELEASE_URL}cosign-{self.KEY} failed", str(caught.exception))
        self.assertEqual(list(Path(self.cache.name).rglob("cosign-*")), [])

    def test_an_unwritable_cache_fails_loudly_instead_of_a_traceback(self):
        os.chmod(self.cache.name, 0o500)
        self.addCleanup(os.chmod, self.cache.name, 0o700)
        with self.serving(self.BINARY), self.assertRaises(bridgectl.BridgectlError) as caught:
            self.cosign_path()
        self.assertIn(f"cache {self.expected_path.parent} cannot be used", str(caught.exception))
        self.assertIn("Permission denied", str(caught.exception))

    def test_a_cached_copy_without_its_exec_bit_gets_it_back(self):
        self.expected_path.parent.mkdir(parents=True)
        self.expected_path.write_bytes(self.BINARY)
        self.expected_path.chmod(0o600)
        path, _ = self.cosign_path()
        self.assertEqual(self.downloads, [])
        self.assertTrue(stat.S_IMODE(Path(path).stat().st_mode) & stat.S_IXUSR)

    def test_unsupported_platform_points_at_the_install_guide(self):
        with mock.patch("platform.system", return_value="FreeBSD"), mock.patch("platform.machine", return_value="riscv64"), self.assertRaises(
            bridgectl.BridgectlError
        ) as caught:
            self.cosign_path()
        self.assertIn("no pinned build for FreeBSD riscv64", str(caught.exception))
        self.assertIn(constants.COSIGN_INSTALL_URL, str(caught.exception))
        self.assertEqual(self.downloads, [])

    def test_platform_keys_match_the_cosign_release_names(self):
        cases = {("Linux", "x86_64"): "linux-amd64", ("Linux", "aarch64"): "linux-arm64", ("Darwin", "arm64"): "darwin-arm64",
                 ("Darwin", "x86_64"): "darwin-amd64"}
        for (system, machine), expected in cases.items():
            with self.subTest(system=system, machine=machine), mock.patch("platform.system", return_value=system), mock.patch(
                "platform.machine", return_value=machine
            ):
                self.assertEqual(signatures.cosign_platform(), expected)
                self.assertIn(expected, constants.COSIGN_SHA256)


if __name__ == "__main__":
    unittest.main()
