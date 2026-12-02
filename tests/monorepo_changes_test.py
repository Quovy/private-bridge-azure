"""scripts/monorepo_changes.py, run against throwaway release assets, listings and bridge-image.ts copies.

The web app serves the zip INSTALLER_VERSION names, so the one commit the bump PR makes must
carry the rewritten bridge-image.ts, exactly the new version's two files and the deletion of
exactly the previous version's two, never a zip that does not match its .sha256, and nothing at
all when the monorepo already serves the release.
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
        self.listing = self.tmp / "listing.json"
        self.write_listing(self.entry(OLD_ZIP), self.entry(f"{OLD_ZIP}.sha256"), self.entry("README.md"))

    def entry(self, name, data=b"old bytes"):
        # git's own object id, so a wrong formula in the script cannot agree with a copy of itself here.
        blob = self.tmp / "blob"
        blob.write_bytes(data)
        sha = subprocess.run(["git", "hash-object", str(blob)], capture_output=True, text=True, check=True).stdout
        return {"name": name, "type": "file", "sha": sha.strip()}

    def write_listing(self, *entries):
        self.listing.write_text(json.dumps(list(entries)))

    def run_script(self, version="1.1.0"):
        args = [str(self.releases), version, str(self.bridge_image), str(self.assets), str(self.listing)]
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

    def test_release_commits_constants_new_pair_and_deletes_exactly_the_previous_pair(self):
        changes = self.changes()
        self.assertEqual(
            changes["add"],
            [
                {"path": TARGET, "file": str(self.bridge_image)},
                {"path": f"{DOWNLOADS}/{NEW_ZIP}", "file": str(self.assets / NEW_ZIP)},
                {"path": f"{DOWNLOADS}/{NEW_ZIP}.sha256", "file": str(self.assets / f"{NEW_ZIP}.sha256")},
            ],
        )
        self.assertEqual(changes["delete"], [f"{DOWNLOADS}/{OLD_ZIP}", f"{DOWNLOADS}/{OLD_ZIP}.sha256"])
        self.assertIn('+export const INSTALLER_VERSION = "1.1.0";', changes["diff"])
        self.assertEqual(self.bridge_image.read_text(), bridge_image_ts("1.1.0"))

    def test_installer_files_of_another_version_are_refused(self):
        self.write_listing(
            self.entry(OLD_ZIP), self.entry(f"{OLD_ZIP}.sha256"), self.entry("quovy-private-bridge-v0.9.0.zip")
        )
        self.assert_refused("other than the 1.0.0 and 1.1.0 files: quovy-private-bridge-v0.9.0.zip")

    def test_installer_named_directory_is_refused(self):
        self.write_listing({"name": "quovy-private-bridge-v0.9.0", "type": "dir", "sha": "0" * 40})
        self.assert_refused("other than the 1.0.0 and 1.1.0 files: quovy-private-bridge-v0.9.0;")

    def test_directory_named_like_the_new_zip_is_refused(self):
        self.write_listing({"name": NEW_ZIP, "type": "dir", "sha": "0" * 40})
        self.assert_refused(f"other than the 1.0.0 and 1.1.0 files: {NEW_ZIP};")

    def test_already_served_release_is_a_no_op(self):
        self.bridge_image.write_text(bridge_image_ts("1.1.0"))
        self.write_listing(self.entry(NEW_ZIP, self.zip_bytes), self.entry(f"{NEW_ZIP}.sha256", self.sum_text.encode()))
        self.assertEqual(self.changes(), {"add": [], "delete": [], "diff": ""})

    def test_current_constants_with_the_zip_missing_still_add_the_zip(self):
        self.bridge_image.write_text(bridge_image_ts("1.1.0"))
        self.write_listing(self.entry(NEW_ZIP, b"stale"), self.entry(f"{NEW_ZIP}.sha256", self.sum_text.encode()))
        changes = self.changes()
        self.assertEqual(changes["add"], [{"path": f"{DOWNLOADS}/{NEW_ZIP}", "file": str(self.assets / NEW_ZIP)}])
        self.assertEqual((changes["delete"], changes["diff"]), ([], ""))

    def test_missing_directory_is_a_first_add(self):
        self.write_listing()
        changes = self.changes()
        self.assertEqual(
            [entry["path"] for entry in changes["add"]],
            [TARGET, f"{DOWNLOADS}/{NEW_ZIP}", f"{DOWNLOADS}/{NEW_ZIP}.sha256"],
        )
        self.assertEqual(changes["delete"], [])

    def test_zip_that_does_not_match_its_checksum_is_refused(self):
        (self.assets / NEW_ZIP).write_bytes(self.zip_bytes + b"tampered")
        self.assert_refused("refusing to commit it")

    def test_checksum_naming_another_file_is_refused(self):
        (self.assets / f"{NEW_ZIP}.sha256").write_text(self.sum_text.replace(NEW_ZIP, OLD_ZIP))
        self.assert_refused(f"is not one `<sha256>  {NEW_ZIP}` line")

    def test_missing_asset_is_refused(self):
        (self.assets / f"{NEW_ZIP}.sha256").unlink()
        self.assert_refused("is missing")

    def test_listing_that_is_not_a_directory_is_refused(self):
        self.listing.write_text(json.dumps(self.entry(NEW_ZIP)))
        self.assert_refused("is not a directory")

    def test_previous_version_that_is_not_a_version_is_refused(self):
        self.bridge_image.write_text(bridge_image_ts("../1.0.0"))
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is not MAJOR.MINOR.PATCH", result.stderr)
        self.assertEqual(self.bridge_image.read_text(), bridge_image_ts("../1.0.0"))

    def test_tag_prefixed_version_is_refused(self):
        self.assert_refused("without a v", version="v1.1.0")


if __name__ == "__main__":
    unittest.main()
