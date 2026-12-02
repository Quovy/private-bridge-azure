#!/usr/bin/env python3
"""infra/scripts/import-release.sh, the template's deployment script, against a stubbed az.

The stub answers each `az acr import` from a table keyed by the source reference and logs
the arguments, so the tests read which references were copied and what the deployment
reports when a token, a digest or a signature is wrong.
"""

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "infra" / "scripts" / "import-release.sh"
BRIDGE = "sha256:" + "a" * 64
JOB = "sha256:" + "b" * 64
AGENT = "sha256:" + "c" * 64
PASSWORD = "token-password-never-printed"

# Reads $STUB_DIR/<source with / and : and @ replaced by _>: first line exit code, rest output.
STUB = """#!/bin/sh
printf '%s\\n' "$*" >> "$STUB_DIR/calls"
source=""
while [ $# -gt 0 ]; do
  if [ "$1" = "--source" ]; then source="$2"; fi
  shift
done
key=$(printf '%s' "$source" | tr '/:@' '___')
count_file="$STUB_DIR/count_$key"
count=$(cat "$count_file" 2>/dev/null || echo 0)
count=$((count + 1))
echo "$count" > "$count_file"
answer="$STUB_DIR/answer_${key}_$count"
[ -f "$answer" ] || answer="$STUB_DIR/answer_$key"
[ -f "$answer" ] || exit 0
code=$(head -n 1 "$answer")
tail -n +2 "$answer" >&2
exit "$code"
"""


def key(source):
    return source.replace("/", "_").replace(":", "_").replace("@", "_")


class ImportReleaseTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.stub_dir = Path(self.directory.name)
        az = self.stub_dir / "az"
        az.write_text(STUB)
        az.chmod(az.stat().st_mode | stat.S_IXUSR)

    def tearDown(self):
        self.directory.cleanup()

    def answer(self, source, code, output, attempt=None):
        suffix = f"_{attempt}" if attempt else ""
        (self.stub_dir / f"answer_{key(source)}{suffix}").write_text(f"{code}\n{output}\n")

    def run_script(self, imports=None):
        env = {
            "PATH": f"{self.stub_dir}:{os.environ['PATH']}",
            "STUB_DIR": str(self.stub_dir),
            "PULL_TOKEN": PASSWORD,
            "PULL_TOKEN_NAME": "contoso",
            "SOURCE_REGISTRY": "quovybridge.azurecr.io",
            "TARGET_REGISTRY": "contosoacr",
            "TARGET_SUBSCRIPTION": "00000000-0000-0000-0000-000000000000",
            "IMPORTS": imports
            if imports is not None
            else f"quovy-bridge {BRIDGE} signed\nquovy-bridge-import {JOB} signed\ndatadog-agent {AGENT} unsigned",
            "ATTEMPTS": "3",
            "RETRY_SECONDS": "0",
        }
        result = subprocess.run(["bash", str(SCRIPT)], env=env, text=True, capture_output=True, check=False)
        calls = (self.stub_dir / "calls").read_text().splitlines() if (self.stub_dir / "calls").exists() else []
        return result, calls

    def sources(self, calls):
        return [c.split("--source ", 1)[1].split(" ", 1)[0] for c in calls]

    def test_copies_each_digest_with_its_signature_tags(self):
        result, calls = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.sources(calls),
            [
                f"quovybridge.azurecr.io/quovy-bridge@{BRIDGE}",
                f"quovybridge.azurecr.io/quovy-bridge:sha256-{'a' * 64}.sig",
                f"quovybridge.azurecr.io/quovy-bridge:sha256-{'a' * 64}.att",
                f"quovybridge.azurecr.io/quovy-bridge-import@{JOB}",
                f"quovybridge.azurecr.io/quovy-bridge-import:sha256-{'b' * 64}.sig",
                f"quovybridge.azurecr.io/quovy-bridge-import:sha256-{'b' * 64}.att",
                f"quovybridge.azurecr.io/datadog-agent@{AGENT}",
            ],
        )
        self.assertIn("--repository quovy-bridge ", calls[0])
        self.assertIn(f"--image quovy-bridge:sha256-{'a' * 64}.sig ", calls[1])
        self.assertTrue(all("--name contosoacr --subscription 00000000-0000-0000-0000-000000000000" in c for c in calls))
        self.assertIn("release images are in contosoacr", result.stdout)

    def test_password_never_reaches_the_deployment_output(self):
        self.answer(f"quovybridge.azurecr.io/quovy-bridge@{BRIDGE}", 1, f"ERROR: unauthorized for user contoso password {PASSWORD}")
        result, _ = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(PASSWORD, result.stdout + result.stderr)

    def test_password_is_redacted_from_an_unexpected_error(self):
        self.answer(f"quovybridge.azurecr.io/quovy-bridge@{BRIDGE}", 1, f"ERROR: bad request for --password {PASSWORD}")
        result, _ = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("<redacted>", result.stderr)
        self.assertNotIn(PASSWORD, result.stdout + result.stderr)

    def test_401_says_the_token_was_refused(self):
        self.answer(f"quovybridge.azurecr.io/quovy-bridge@{BRIDGE}", 1, "ERROR: (401) authentication required")
        result, calls = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("refused the pull token contoso", result.stderr)
        self.assertEqual(len(calls), 1)

    def test_missing_signature_fails_the_deployment(self):
        self.answer(f"quovybridge.azurecr.io/quovy-bridge:sha256-{'a' * 64}.sig", 1, "ERROR: (MANIFEST_UNKNOWN) manifest not found")
        result, _ = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("has no signature tag", result.stderr)
        self.assertIn("Do not deploy it", result.stderr)

    def test_missing_digest_fails_the_deployment(self):
        self.answer(f"quovybridge.azurecr.io/quovy-bridge@{BRIDGE}", 1, "ERROR: manifest not found")
        result, _ = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"quovy-bridge@{BRIDGE} does not exist", result.stderr)

    def test_missing_attestation_is_not_fatal(self):
        self.answer(f"quovybridge.azurecr.io/quovy-bridge:sha256-{'a' * 64}.att", 1, "ERROR: manifest not found")
        result, _ = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"quovy-bridge:sha256-{'a' * 64}.att: missing", result.stdout)

    def test_already_present_is_success(self):
        # The digest is in the message, and its hex may hold 401 or 404.
        self.answer(f"quovybridge.azurecr.io/quovy-bridge@{BRIDGE}", 1, f"ERROR: Tag quovy-bridge@{BRIDGE} 401 already exists in target registry")
        result, _ = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"quovy-bridge@{BRIDGE}: present", result.stdout)

    def test_waits_for_the_new_role_assignment(self):
        source = f"quovybridge.azurecr.io/quovy-bridge@{BRIDGE}"
        self.answer(source, 1, "ERROR: (AuthorizationFailed) does not have authorization", attempt=1)
        self.answer(source, 1, "ERROR: (AuthorizationFailed) does not have authorization", attempt=2)
        result, calls = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.sources(calls).count(source), 3)
        self.assertIn("not active yet", result.stderr)

    def test_gives_up_on_a_role_that_never_arrives(self):
        self.answer(f"quovybridge.azurecr.io/quovy-bridge@{BRIDGE}", 1, "ERROR: (AuthorizationFailed) does not have authorization")
        result, calls = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(calls), 3)
        self.assertIn("failed", result.stderr)

    def test_refuses_an_unpinned_image(self):
        result, calls = self.run_script(imports="quovy-bridge latest signed")
        self.assertEqual(result.returncode, 1)
        self.assertIn("is not a sha256 digest", result.stderr)
        self.assertEqual(calls, [])

    def test_refuses_missing_settings(self):
        result, calls = self.run_script(imports="")
        self.assertEqual(result.returncode, 1)
        self.assertIn("IMPORTS is empty", result.stderr)
        self.assertEqual(calls, [])

    def test_runs_on_macos_bash(self):
        result = subprocess.run(["/bin/bash", "-n", str(SCRIPT)], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
