#!/usr/bin/env python3
"""Checks that every place naming the right to purge a Key Vault names a role that has it.

Key Vault Contributor lists Microsoft.KeyVault/locations/deletedVaults/purge/action in its
notActions and Key Vault Administrator has no control-plane purge either; Contributor and
Owner on the subscription carry it. A customer told the wrong role is denied mid-uninstall.
"""

import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def tracked_files_naming_the_right():
    listed = subprocess.run(
        ["git", "grep", "-l", "purge/action", "--", ".", ":!tests", ":!infra/main.json"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    )
    return listed.stdout.split()


def flattened(path):
    text = re.sub(r'"\s*\n\s*"', "", (ROOT / path).read_text()).replace("`", "")
    return re.sub(r"\s+", " ", text)


class PurgeRoleTest(unittest.TestCase):
    def test_every_purge_right_names_contributor_or_owner(self):
        paths = tracked_files_naming_the_right()
        self.assertTrue(paths)
        for path in paths:
            text = flattened(path)
            for match in re.finditer(r"purge/action", text):
                with self.subTest(path=path, at=match.start()):
                    self.assertIn("Contributor or Owner", text[match.end():match.end() + 160])


if __name__ == "__main__":
    unittest.main()
