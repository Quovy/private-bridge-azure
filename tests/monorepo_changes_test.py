"""scripts/monorepo_changes.py, run against throwaway release assets and bridge-image.ts copies.

The web app links the zip INSTALLER_VERSION names on the GitHub release, so the bump PR commits only the
rewritten bridge-image.ts: never a file under the web app's downloads directory, never a deletion,
nothing when the monorepo already names the release, and no PR at all for a release whose zip
does not match its .sha256 (the install guide would link a zip that fails its own check).
"""

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "monorepo_changes.py"
TARGET = "apps/web/src/features/bridges/bridge-image.ts"
DOWNLOADS = "apps/web/public/downloads"
NEW_ZIP = "quovy-private-bridge-v1.1.0.zip"
OLD_ZIP = "quovy-private-bridge-v1.0.0.zip"
IMAGE = "registry.example.com/quovy-bridge@sha256:" + "a" * 64


def bridge_image_ts(version):
    return f'export const BRIDGE_IMAGE =\n  "{IMAGE}";\nexport const INSTALLER_VERSION = "{version}";\n'


class MonorepoChangesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.assets = self.tmp / "assets"
        self.assets.mkdir()
        self.zip_bytes = b"PK\x03\x04 installer 1.1.0"
        (self.assets / NEW_ZIP).write_bytes(self.zip_bytes)
        self.sum_text = f"{hashlib.sha256(self.zip_bytes).hexdigest()}  {NEW_ZIP}\n"
        (self.assets / f"{NEW_ZIP}.sha256").write_text(self.sum_text)
        self.releases = self.tmp / "releases.json"
        self.releases.write_text(json.dumps([{"version": v, "image": IMAGE} for v in ("1.0.0", "1.1.0")]))
        self.bridge_image = self.tmp / "bridge-image.ts"
        self.bridge_image.write_text(bridge_image_ts("1.0.0"))

    def run_script(self, version="1.1.0"):
        args = [str(self.releases), version, str(self.bridge_image), str(self.assets)]
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--releases", *args], capture_output=True, text=True, check=False
        )

    def changes(self, version="1.1.0"):
        result = self.run_script(version)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def assert_refused(self, message, version="1.1.0"):
        result = self.run_script(version)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(result.stdout, "", "a refusal must print no change set for the workflow to apply")
        self.assertIn(message, result.stderr)
        self.assertEqual(self.bridge_image.read_text(), bridge_image_ts("1.0.0"), "a refusal must not rewrite the file")

    def test_release_commits_only_bridge_image_ts(self):
        changes = self.changes()
        self.assertEqual(set(changes), {"add", "diff"}, "no delete: older guides still link their release")
        self.assertEqual(changes["add"], [{"path": TARGET, "file": str(self.bridge_image)}])
        self.assertFalse([e for e in changes["add"] if e["path"].startswith(DOWNLOADS)], "the web app links the release's zip")
        self.assertIn('+export const INSTALLER_VERSION = "1.1.0";', changes["diff"])
        self.assertEqual(self.bridge_image.read_text(), bridge_image_ts("1.1.0"))

    def test_already_named_release_is_a_no_op(self):
        self.bridge_image.write_text(bridge_image_ts("1.1.0"))
        self.assertEqual(self.changes(), {"add": [], "diff": ""})

    def test_zip_that_does_not_match_its_checksum_is_refused(self):
        (self.assets / NEW_ZIP).write_bytes(self.zip_bytes + b"tampered")
        self.assert_refused("refusing to point the web app at it")

    def test_checksum_naming_another_file_is_refused(self):
        (self.assets / f"{NEW_ZIP}.sha256").write_text(self.sum_text.replace(NEW_ZIP, OLD_ZIP))
        self.assert_refused(f"is not one `<sha256>  {NEW_ZIP}` line")

    def test_missing_asset_is_refused(self):
        (self.assets / f"{NEW_ZIP}.sha256").unlink()
        self.assert_refused("is missing")

    def test_tag_prefixed_version_is_refused(self):
        self.assert_refused("without a v", version="v1.1.0")


if __name__ == "__main__":
    unittest.main()
