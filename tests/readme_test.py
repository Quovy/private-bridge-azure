#!/usr/bin/env python3
"""Checks that README.md sends customers to one released tag of this repository.

The Deploy to Azure button and the clone line are the two public install paths. A
button on `main` deploys whatever was merged last; a button and a clone on different
tags install different templates; a tag after VERSION does not exist yet. The button
must also be exactly what scripts/deploy-url.sh prints, so the repository name in the
URL is the one the script (and bridgectl's release lookups) use.

The pin may trail VERSION between releases, but not on a release PR: there the newest
releases.json entry is VERSION, the tag that PR is about to cut, so the README must
name it. Otherwise a release ships a README that installs the previous one.
"""

import json
import re
import subprocess
import unittest
from pathlib import Path

from bridgectl_names import bridgectl

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text()
VERSION = (ROOT / "VERSION").read_text().strip()
RELEASES = json.loads((ROOT / "releases.json").read_text())

BUTTON = re.compile(r"^\[!\[Deploy to Azure\]\(https://aka\.ms/deploytoazurebutton\)\]\(.*\)$", re.MULTILINE)
CLONE = re.compile(r"^git clone --branch (\S+) --depth 1 (\S+)\ncd (\S+)$", re.MULTILINE)


def version_tuple(text):
    return tuple(int(part) for part in text.split("."))


class ReadmePinTest(unittest.TestCase):
    def test_one_button_and_one_clone_line(self):
        self.assertEqual(len(BUTTON.findall(README)), 1)
        self.assertEqual(len(re.findall(r"^git clone ", README, re.MULTILINE)), 1)
        self.assertIsNotNone(CLONE.search(README), "the clone line is followed by its cd line")

    def test_clone_pins_a_released_tag_of_this_repository(self):
        tag, url, directory = CLONE.search(README).groups()
        self.assertRegex(tag, r"^v\d+\.\d+\.\d+$")
        self.assertLessEqual(version_tuple(tag[1:]), version_tuple(VERSION))
        newest = max((entry["version"] for entry in RELEASES), key=version_tuple)
        if newest == VERSION:
            self.assertEqual(tag, f"v{VERSION}", "release PR: bump the README button and clone line to this release")
        self.assertEqual(url, f"https://github.com/{bridgectl.RELEASES_REPOSITORY}.git")
        self.assertEqual(directory, bridgectl.RELEASES_REPOSITORY.split("/")[1])

    def test_button_is_what_deploy_url_prints_for_the_clone_tag(self):
        tag = CLONE.search(README).group(1)
        printed = subprocess.run(
            ["bash", str(ROOT / "scripts" / "deploy-url.sh"), tag],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        self.assertEqual(BUTTON.search(README).group(0), BUTTON.search(printed).group(0))


if __name__ == "__main__":
    unittest.main()
