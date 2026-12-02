#!/usr/bin/env python3
"""Checks that the customer guide describes a released installer, and the current one on a release PR.

docs/customer-guide/build.py stamps the guide with INSTALLER_VERSION, and the guide tells a
customer which zip to download and which bridge it carries. A pin that lags VERSION sends them to
an older zip than the one Quovy hands out (0.7.2 against 0.7.3, rehearsal 2026-11-30). Like the
README pin, it may trail VERSION between releases, but not on a release PR, where the newest
releases.json entry is VERSION.
"""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "docs" / "customer-guide"))
import build
from release_notes import release_entry

VERSION = (ROOT / "VERSION").read_text().strip()
RELEASES = json.loads((ROOT / "releases.json").read_text())
PIN = build.INSTALLER_VERSION


def version_tuple(text):
    return tuple(int(part) for part in text.split("."))


class CustomerGuidePinTest(unittest.TestCase):
    def test_pin_names_a_release_in_releases_json(self):
        release_entry(PIN)
        self.assertLessEqual(version_tuple(PIN), version_tuple(VERSION))

    def test_release_pr_pins_this_release(self):
        newest = max((entry["version"] for entry in RELEASES), key=version_tuple)
        if newest == VERSION:
            self.assertEqual(
                PIN,
                VERSION,
                "release PR: bump INSTALLER_VERSION in docs/customer-guide/build.py, re-check the guide and rebuild it",
            )


if __name__ == "__main__":
    unittest.main()
