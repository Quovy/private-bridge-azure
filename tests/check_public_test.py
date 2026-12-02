"""Tests for scripts/check-public.sh, run against a throwaway git repository.

The planted strings are built by concatenation so this file never carries a
denied string itself: the guard scans every tracked file but its own.
"""

import importlib.util
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from bridgectl_names import bridgectl

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT_ROOT / "scripts" / "check-public.sh"

_spec = importlib.util.spec_from_file_location("release_notes", PROJECT_ROOT / "scripts" / "release_notes.py")
_release_notes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_release_notes)
# The release gate's accepted signer: it must pass the guard, or a release could not be published.
BRIDGE_SIGNING_IDENTITY = _release_notes.BRIDGE_SIGNING_IDENTITY

TICKET_ID = "QUO" + "-1234"
REHEARSAL_GROUP = "rg-" + "qpb-foo-01"
MONOREPO = "https://github.com/" + "Quovy/quovy"
IMPORT_SIGNING_IDENTITY = MONOREPO + "/.github/workflows/bridge-import-image.yml@refs/heads/main"


class CheckPublicTest(unittest.TestCase):
    def setUp(self):
        self.repo = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.repo)
        (self.repo / "scripts").mkdir()
        shutil.copy2(SCRIPT, self.repo / "scripts" / "check-public.sh")
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)

    def run_guard(self, content):
        (self.repo / "notes.md").write_text(content)
        subprocess.run(["git", "-C", str(self.repo), "add", "-A"], check=True)
        return subprocess.run(
            ["bash", str(self.repo / "scripts" / "check-public.sh")],
            capture_output=True,
            text=True,
            check=False,
        )

    def assert_denied(self, content, label):
        result = self.run_guard(content)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"{label}:", result.stderr)
        self.assertIn("notes.md:1:", result.stderr)

    def test_clean_tree_passes(self):
        result = self.run_guard("Measured on a rehearsal install, 2026-11-03.\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no denied strings found", result.stdout)

    def test_ticket_id_is_denied(self):
        self.assert_denied(f"Shipped in 0.4.0 ({TICKET_ID}).\n", "ticket id")

    def test_ticket_id_is_denied_in_lower_case(self):
        self.assert_denied(f"branch feat/{TICKET_ID.lower()}-wizard\n", "ticket id")

    def test_rehearsal_group_is_denied(self):
        self.assert_denied(f"measured in {REHEARSAL_GROUP}, 2026-11-03\n", "rehearsal resource group")

    def test_signing_identities_and_the_installer_url_stay_allowed(self):
        lines = [f"cosign verify --certificate-identity {i}" for i in (BRIDGE_SIGNING_IDENTITY, IMPORT_SIGNING_IDENTITY)]
        lines.append(f"git clone https://github.com/{bridgectl.RELEASES_REPOSITORY}.git")
        result = self.run_guard("\n".join(lines) + "\n")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_any_other_monorepo_url_is_denied(self):
        urls = (
            MONOREPO + "/blob/main/apps/bridge/src/env.ts",
            MONOREPO + "/.github/workflows/deploy.yml@refs/heads/main",
            BRIDGE_SIGNING_IDENTITY.replace("refs/heads/main", "refs/heads/dev"),
            MONOREPO.lower() + "/.github/workflows/bridge-image.yml@refs/heads/main",
            MONOREPO + ".git",
            MONOREPO,
        )
        result = self.run_guard("".join(f"see {url}\n" for url in urls))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("monorepo URL:", result.stderr)
        for line in range(1, len(urls) + 1):
            self.assertIn(f"notes.md:{line}:", result.stderr)

    def test_allowed_identity_does_not_hide_a_ticket_id_beside_it(self):
        self.assert_denied(f"{BRIDGE_SIGNING_IDENTITY} {TICKET_ID}\n", "ticket id")


if __name__ == "__main__":
    unittest.main()
