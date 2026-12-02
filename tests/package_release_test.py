#!/usr/bin/env python3
"""Builds the release zip with scripts/package-release.sh and checks what it holds.

Customers install from the zip, not a clone: a file it leaves out, a tool that lost its
execute bit or a README link to a file it does not carry is broken in the only copy they
have. The script runs on a commit, in a temporary repository, of the working tree's shipped
files plus a few that must stay out. scripts/validate.sh is not copied (the script skips it
when absent), so this test does not run the suite it belongs to.
"""

import hashlib
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
VERSION = (ROOT / "VERSION").read_text().strip()
PREFIX = f"quovy-private-bridge-v{VERSION}"
LINK = re.compile(r"\]\(([^)#:\s]+)(?:#[^)]*)?\)")
# An even second: a zip timestamp has two-second resolution.
COMMIT_DATE = "2026-11-30T12:34:56Z"
COMMIT_TIME = datetime.fromisoformat(COMMIT_DATE).timetuple()[:6]

# What a customer gets, listed apart from package-release.sh on purpose: the script's own
# list is what this test checks. Tests, workflows and maintainer scripts stay out.
SHIPPED = (
    "infra",
    "bridgectl.py",
    "bridgectl_lib",
    "tools/connect_targets.py",
    "scripts/preflight.sh",
    "releases.json",
    "VERSION",
    "monitoring",
    "docs/design/contract.md",
    "README.md",
    "CHECKLIST.md",
    "SECURITY.md",
)
EXECUTABLE = ("bridgectl.py", "tools/connect_targets.py", "scripts/preflight.sh")
# Tracked but not shipped: copied so a widened contents list puts them in the zip.
UNSHIPPED = (
    "scripts/package-release.sh",
    "RELEASING.md",
    "CHANGELOG.md",
    ".github/workflows/release.yml",
    "tests/package_release_test.py",
)


def git(*args, cwd=ROOT):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout


def tracked_files():
    return [path for path in git("ls-files", "-z").split("\0") if path and (ROOT / path).is_file()]


TRACKED = tracked_files()


def is_shipped(path):
    return any(path == entry or path.startswith(entry + "/") for entry in SHIPPED)


def build_release(workdir, tz="UTC"):
    """Commits the shipped and UNSHIPPED files in workdir at COMMIT_DATE and packages them in time zone tz."""
    for path in [*filter(is_shipped, TRACKED), *UNSHIPPED]:
        target = workdir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / path, target)
    identity = {
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
        "GIT_AUTHOR_DATE": COMMIT_DATE,
        "GIT_COMMITTER_DATE": COMMIT_DATE,
    }
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "--no-verify", "-m", "release"]):
        subprocess.run(["git", *args], cwd=workdir, env={**os.environ, **identity}, check=True, capture_output=True)
    subprocess.run(
        ["bash", str(workdir / "scripts" / "package-release.sh")],
        cwd=workdir, env={**os.environ, "TZ": tz}, check=True, capture_output=True,
    )
    return workdir / "dist" / f"{PREFIX}.zip"


@unittest.skipUnless(shutil.which("zip"), "zip is not installed")
class PackageReleaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = Path(tempfile.mkdtemp())
        cls.archive = build_release(cls.temp / "first")
        # Another checkout, built 14 hours ahead of UTC (a POSIX zone, so it needs no tzdata).
        cls.rebuilt = build_release(cls.temp / "second", tz="QPB-14")
        with zipfile.ZipFile(cls.archive) as archive:
            cls.entries = archive.infolist()
            cls.infos = {info.filename: info for info in cls.entries if not info.is_dir()}
            cls.comment = archive.comment

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.temp, ignore_errors=True)

    def shipped(self):
        return {PurePosixPath(name).relative_to(PREFIX) for name in self.infos}

    def test_zip_holds_exactly_the_shipped_tracked_files(self):
        expected = {PurePosixPath(path) for path in TRACKED if is_shipped(path)}
        self.assertIn(PurePosixPath("infra/main.json"), expected)
        self.assertIn(PurePosixPath("bridgectl_lib/cli.py"), expected)
        self.assertEqual(self.shipped(), expected)
        self.assertTrue(all(name.startswith(PREFIX + "/") for name in self.infos))

    def test_tools_keep_their_execute_bit(self):
        for path in EXECUTABLE:
            with self.subTest(path=path):
                mode = self.infos[f"{PREFIX}/{path}"].external_attr >> 16
                self.assertTrue(mode & 0o100, oct(mode))

    def test_sha256_file_matches_the_zip(self):
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        sidecar = self.archive.with_name(self.archive.name + ".sha256").read_text()
        self.assertEqual(sidecar, f"{digest}  {self.archive.name}\n")

    def test_versionless_copy_is_the_same_zip_and_each_sha256_checks_its_own_name(self):
        # The web app links releases/latest/download/quovy-private-bridge.zip; customers run shasum -c on it.
        latest = self.archive.with_name("quovy-private-bridge.zip")
        self.assertEqual(latest.read_bytes(), self.archive.read_bytes())
        for name in (self.archive.name, latest.name):
            with self.subTest(name=name):
                check = subprocess.run(
                    [*(["sha256sum"] if shutil.which("sha256sum") else ["shasum", "-a", "256"]), "-c", f"{name}.sha256"],
                    cwd=self.archive.parent, capture_output=True, text=True, check=False,
                )
                self.assertEqual(check.returncode, 0, check.stdout + check.stderr)

    def test_release_publishes_the_versioned_and_versionless_pairs(self):
        # Dropping either pair breaks a link: older guides name the version, the web app names latest.
        workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text()
        create = workflow[workflow.index("gh release create"):]
        create = create[: create.index("\n\n")]
        for asset in (
            'dist/quovy-private-bridge-"$GITHUB_REF_NAME".zip ',
            'dist/quovy-private-bridge-"$GITHUB_REF_NAME".zip.sha256',
            "dist/quovy-private-bridge.zip ",
            "dist/quovy-private-bridge.zip.sha256",
        ):
            self.assertIn(asset, create)

    def test_two_builds_of_one_commit_have_the_same_sha256(self):
        # Customers check the published sha256; anyone must be able to rebuild it from the tag.
        self.assertEqual(
            hashlib.sha256(self.rebuilt.read_bytes()).hexdigest(),
            hashlib.sha256(self.archive.read_bytes()).hexdigest(),
        )

    def test_entries_are_sorted_and_stamped_with_the_commit_time_in_utc(self):
        names = [info.filename for info in self.entries]
        self.assertEqual(names, sorted(names, key=lambda name: name.rstrip("/").encode()))
        self.assertIn(f"{PREFIX}/", names)
        self.assertEqual({info.date_time for info in self.entries}, {COMMIT_TIME})

    def test_zip_carries_no_commit_hash(self):
        self.assertEqual(self.comment, b"")

    def test_every_relative_link_in_a_shipped_markdown_file_is_shipped(self):
        shipped = self.shipped()
        markdown = [path for path in shipped if path.suffix == ".md"]
        self.assertIn(PurePosixPath("README.md"), markdown)
        for doc in markdown:
            for target in LINK.findall((ROOT / doc).read_text()):
                resolved = PurePosixPath(posixpath.normpath(doc.parent / target))
                with self.subTest(doc=str(doc), target=target):
                    self.assertTrue(
                        any(resolved == path or resolved in path.parents for path in shipped),
                        f"{doc} links to {target}, not in the zip",
                    )


if __name__ == "__main__":
    unittest.main()
