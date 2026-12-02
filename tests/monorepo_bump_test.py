"""scripts/monorepo_bump.py, run against throwaway copies of releases.json and bridge-image.ts.

The release workflow opens a reviewed PR from whatever this script writes, so it must touch only
INSTALLER_VERSION and BRIDGE_IMAGE, and refuse rather than guess when the file's layout changes.
"""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "monorepo_bump.py"

OLD_IMAGE = "registry.example.com/quovy-bridge@sha256:" + "a" * 64
NEW_IMAGE = "registry.example.com/quovy-bridge@sha256:" + "b" * 64

# The monorepo file's layout: BRIDGE_IMAGE wraps onto a second line, and the cosign pins and API
# address beside the two constants follow the release by hand.
BRIDGE_IMAGE_TS = f"""// The digest the current installer release pins.
export const BRIDGE_IMAGE =
  "{OLD_IMAGE}";

// The installer release the Azure install guide downloads.
export const INSTALLER_VERSION = "1.0.0";

export const COSIGN_VERSION = "3.1.4";
export const COSIGN_LINUX_AMD64_SHA256 =
  "{"c" * 64}";
export const INSTALLER_DEFAULT_API_URL = "https://bridge.example.com";
"""


class MonorepoBumpTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.target = self.tmp / "bridge-image.ts"
        self.target.write_text(BRIDGE_IMAGE_TS)
        self.write_releases(
            {"version": "1.0.0", "image": OLD_IMAGE},
            {"version": "1.0.1", "image": OLD_IMAGE},
            {"version": "1.1.0", "image": NEW_IMAGE},
        )

    def write_releases(self, *entries):
        self.releases = self.tmp / "releases.json"
        self.releases.write_text(json.dumps(list(entries)))

    def bump(self, version):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--releases", str(self.releases), version, str(self.target)],
            capture_output=True,
            text=True,
            check=False,
        )

    def assert_refused(self, version, message):
        before = self.target.read_text()
        result = self.bump(version)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(message, result.stderr)
        self.assertEqual(self.target.read_text(), before, "a refusal must leave the file untouched")

    def test_version_only_bump_keeps_the_image(self):
        result = self.bump("1.0.1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.target.read_text(),
            BRIDGE_IMAGE_TS.replace('INSTALLER_VERSION = "1.0.0"', 'INSTALLER_VERSION = "1.0.1"'),
        )
        self.assertIn('+export const INSTALLER_VERSION = "1.0.1";', result.stdout)

    def test_digest_bump_rewrites_both_constants_and_nothing_else(self):
        result = self.bump("1.1.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = BRIDGE_IMAGE_TS.replace('INSTALLER_VERSION = "1.0.0"', 'INSTALLER_VERSION = "1.1.0"').replace(
            OLD_IMAGE, NEW_IMAGE
        )
        self.assertEqual(self.target.read_text(), expected)
        self.assertIn(f'+  "{NEW_IMAGE}";', result.stdout)

    def test_already_current_is_a_no_op_with_empty_stdout(self):
        result = self.bump("1.0.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "", "the release workflow opens a PR only when stdout has a diff")
        self.assertIn("already names installer 1.0.0", result.stderr)
        self.assertEqual(self.target.read_text(), BRIDGE_IMAGE_TS)

    def test_missing_constant_is_refused(self):
        self.target.write_text(BRIDGE_IMAGE_TS.replace('export const INSTALLER_VERSION = "1.0.0";\n', ""))
        self.assert_refused("1.1.0", "expected exactly one `export const INSTALLER_VERSION")

    def test_duplicated_constant_is_refused(self):
        self.target.write_text(BRIDGE_IMAGE_TS + f'export const BRIDGE_IMAGE =\n  "{OLD_IMAGE}";\n')
        self.assert_refused("1.1.0", "expected exactly one `export const BRIDGE_IMAGE")

    def test_constant_that_is_not_a_plain_string_is_refused(self):
        self.target.write_text(
            BRIDGE_IMAGE_TS.replace('INSTALLER_VERSION = "1.0.0";', "INSTALLER_VERSION = `${MAJOR}.0.0`;")
        )
        self.assert_refused("1.1.0", "found 0 (and 1 declarations of INSTALLER_VERSION)")

    def test_version_without_a_release_entry_is_refused(self):
        self.assert_refused("2.0.0", "has 0 entries for version 2.0.0")

    def test_image_that_is_not_digest_pinned_is_refused(self):
        self.write_releases({"version": "1.1.0", "image": "registry.example.com/quovy-bridge:1.1.0"})
        self.assert_refused("1.1.0", "image is not a digest-pinned reference")

    def test_tag_prefixed_version_is_refused(self):
        self.assert_refused("v1.1.0", "without a v")


if __name__ == "__main__":
    unittest.main()
