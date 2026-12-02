"""Every tracked file names this repository as bridgectl_lib/constants.py does.

The move to a new repository changes RELEASES_REPOSITORY and every mention in one commit; a
mention this test cannot see would keep sending customers to the old, private repository.
"""

import re
import subprocess
import unittest
from pathlib import Path

from bridgectl_names import bridgectl

ROOT = Path(__file__).resolve().parent.parent
# Quovy/quovy is the monorepo; any other Quovy repository is this one.
MENTION = re.compile(r"Quovy(?:/|%2F)([A-Za-z0-9._-]+)")


def tracked_text():
    names = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True, text=True).stdout
    for name in filter(None, names.split("\0")):
        try:
            yield name, (ROOT / name).read_text()
        except (UnicodeDecodeError, FileNotFoundError):
            continue


class RepositoryNameTest(unittest.TestCase):
    def test_every_mention_is_the_constant_or_the_monorepo(self):
        expected = bridgectl.RELEASES_REPOSITORY.split("/")[1]
        others = sorted(
            f"{name}: {match}"
            for name, text in tracked_text()
            for match in MENTION.findall(text)
            if match.removesuffix(".git") not in ("quovy", expected)
        )
        self.assertEqual(others, [], f"name {bridgectl.RELEASES_REPOSITORY} (bridgectl_lib/constants.py) or the monorepo")

    def test_the_constant_is_mentioned_where_customers_read_it(self):
        for name in ("README.md", "RELEASING.md", ".github/ISSUE_TEMPLATE/config.yml"):
            with self.subTest(name):
                self.assertIn(bridgectl.RELEASES_REPOSITORY, (ROOT / name).read_text())


if __name__ == "__main__":
    unittest.main()
