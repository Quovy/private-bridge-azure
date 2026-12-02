#!/usr/bin/env python3
"""scripts/release_notes.py, run against a throwaway copy of the files that pin a release.

The script is the only check that releases.json agrees with VERSION and the image pins in
infra/main.parameters.json, and it writes the notes customers verify against, so each
refusal is asserted by its exact message.
"""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "release_notes.py"
TEMPLATE = ROOT / ".github" / "release-notes.md.tmpl"

VERSION = "9.8.7"
BRIDGE = "sha256:" + "a" * 64
AGENT = "sha256:" + "c" * 64
JOB = "sha256:" + "b" * 64
IMAGE = "registry.example.com/quovy-bridge@" + BRIDGE
AGENT_IMAGE = "registry.example.com/datadog-agent@" + AGENT
JOB_IMAGE = "registry.example.com/quovy-bridge-import@" + JOB
# Split so check-public.sh does not depend on this file being allowed.
MONOREPO = "https://github.com/" + "Quovy/quovy"
IDENTITY = MONOREPO + "/.github/workflows/bridge-image.yml@refs/heads/main"


def entry(**overrides):
    value = {
        "version": VERSION,
        "bridge": "1.2.3",
        "image": IMAGE,
        "signingIdentity": IDENTITY,
        "agent": "7.84.6",
        "agentImage": AGENT_IMAGE,
        "agentSource": "gcr.io/datadoghq/agent@" + AGENT,
        "importImage": JOB_IMAGE,
    }
    value.update(overrides)
    return {k: v for k, v in value.items() if v is not None}


class ReleasesCatalogueTest(unittest.TestCase):
    def test_every_release_is_signed_by_the_quovy_workflow(self):
        # cosign checks this against the image's certificate, so an entry signed elsewhere is unverifiable
        # under this identity and must not be listed, not relabelled.
        releases = json.loads((ROOT / "releases.json").read_text())
        self.assertTrue(releases)
        for release in releases:
            with self.subTest(version=release.get("version")):
                self.assertEqual(release.get("signingIdentity"), IDENTITY)


class ReleaseNotesTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        (self.root / "scripts").mkdir()
        (self.root / "infra").mkdir()
        (self.root / ".github").mkdir()
        shutil.copy(SCRIPT, self.root / "scripts" / "release_notes.py")
        shutil.copy(TEMPLATE, self.root / ".github" / "release-notes.md.tmpl")
        self.write(version=VERSION, releases=[entry()], parameters=self.parameters())

    def tearDown(self):
        self.directory.cleanup()

    @staticmethod
    def parameters(image=IMAGE, agent=AGENT_IMAGE, job=JOB_IMAGE):
        parameters = {"containerImage": {"value": image}, "importJobImage": {"value": job}}
        if agent is not None:
            parameters["datadogAgentImage"] = {"value": agent}
        return {"parameters": parameters}

    def write(self, version=None, releases=None, parameters=None):
        if version is not None:
            (self.root / "VERSION").write_text(version + "\n")
        if releases is not None:
            (self.root / "releases.json").write_text(json.dumps(releases))
        if parameters is not None:
            (self.root / "infra" / "main.parameters.json").write_text(json.dumps(parameters))

    def run_script(self, *args):
        return subprocess.run(
            [sys.executable, str(self.root / "scripts" / "release_notes.py"), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def assertRefused(self, message, *args):
        result = self.run_script(*(args or ("v" + VERSION,)))
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(result.stderr.strip(), message)
        self.assertFalse((self.root / "dist").exists(), "a refused release must leave no notes behind")

    def test_notes_fill_every_placeholder_and_are_written_to_dist(self):
        result = self.run_script("v" + VERSION)
        self.assertEqual(result.returncode, 0, result.stderr)
        notes = (self.root / "dist" / "release-notes.md").read_text()
        self.assertNotIn("{{", notes)
        self.assertEqual(result.stdout, notes + "\n")
        for text in (
            f"installer v{VERSION}",
            "bridge **1.2.3**",
            f"`{BRIDGE}`",
            f"cosign verify {IMAGE}",
            f"--certificate-identity '{IDENTITY}'",
            f"tag `sha256-{'a' * 64}.sig`",
            f"attestation tag `sha256-{'a' * 64}.att`",
            f"`{AGENT_IMAGE}`",
            f"`gcr.io/datadoghq/agent@{AGENT}`",
            "gcr.io/datadoghq/agent:7.84.6",
            f"`{JOB_IMAGE}`",
            f"`quovy-private-bridge-v{VERSION}.zip`",
            f"import-image --digest {BRIDGE}",
        ):
            self.assertIn(text, notes)

    def test_check_validates_the_version_file_and_writes_nothing(self):
        result = self.run_script("--check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout,
            f"releases.json entry {VERSION} matches VERSION and infra/main.parameters.json\n",
        )
        self.assertFalse((self.root / "dist").exists())

    def test_check_refuses_what_the_tag_run_refuses(self):
        self.write(releases=[entry(importImage=IMAGE)])
        self.assertRefused(
            f"releases.json importImage {IMAGE!r} is not the importJobImage pinned in "
            f"infra/main.parameters.json ({JOB_IMAGE})",
            "--check",
        )

    def test_tag_and_version_differ(self):
        self.assertRefused("VERSION is 9.8.7 but the tag is v9.8.8. Bump VERSION and re-tag.", "v9.8.8")

    def test_no_entry_for_version(self):
        self.write(releases=[entry(version="9.8.6")])
        self.assertRefused("releases.json has 0 entries for version 9.8.7; expected exactly one")

    def test_duplicate_entries_for_version(self):
        self.write(releases=[entry(), entry()])
        self.assertRefused("releases.json has 2 entries for version 9.8.7; expected exactly one")

    def test_entry_lacks_a_required_field(self):
        for key in ("bridge", "image", "signingIdentity", "agent", "agentSource"):
            with self.subTest(key=key):
                self.write(releases=[entry(**{key: None})])
                self.assertRefused(f"releases.json entry 9.8.7 lacks {key!r}")

    def test_entry_lacks_agent_image_when_no_agent_is_pinned(self):
        # With datadogAgentImage pinned, the mismatch check fires first (see the next test).
        self.write(releases=[entry(agentImage=None)], parameters=self.parameters(agent=None))
        self.assertRefused("releases.json entry 9.8.7 lacks 'agentImage'")

    def test_entry_lacks_agent_image_while_one_is_pinned(self):
        self.write(releases=[entry(agentImage=None)])
        self.assertRefused(
            "releases.json agentImage None is not the datadogAgentImage pinned in "
            f"infra/main.parameters.json ({AGENT_IMAGE})"
        )

    def test_entry_lacks_import_image(self):
        self.write(releases=[entry(importImage=None)])
        self.assertRefused(
            "releases.json entry 9.8.7 lacks 'importImage': bridgectl.py install presets the "
            "wizard's importJobImage from it"
        )

    def test_signing_identity_is_not_a_bridge_signer(self):
        for identity in (
            MONOREPO + "/.github/workflows/bridge-import-image.yml@refs/heads/main",
            "https://github.com/example/bridge/.github/workflows/bridge-image.yml@refs/heads/main",
            IDENTITY.replace("refs/heads/main", "refs/heads/dev"),
        ):
            with self.subTest(identity=identity):
                self.write(releases=[entry(signingIdentity=identity)])
                self.assertRefused(
                    f"releases.json signingIdentity {identity!r} is not a bridge image-signing workflow: "
                    f"expected {IDENTITY}"
                )

    def test_image_digest_is_not_the_pinned_one(self):
        other = "registry.example.com/quovy-bridge@sha256:" + "d" * 64
        self.write(releases=[entry(image=other)])
        self.assertRefused(
            f"releases.json image {other} does not carry the digest pinned in infra/main.parameters.json ({BRIDGE})"
        )

    def test_agent_image_is_not_the_pinned_one(self):
        other = "registry.example.com/datadog-agent@sha256:" + "d" * 64
        self.write(releases=[entry(agentImage=other)])
        self.assertRefused(
            f"releases.json agentImage {other!r} is not the datadogAgentImage pinned in "
            f"infra/main.parameters.json ({AGENT_IMAGE})"
        )

    def test_import_image_is_not_the_pinned_one(self):
        other = "registry.example.com/quovy-bridge-import@sha256:" + "d" * 64
        self.write(releases=[entry(importImage=other)])
        self.assertRefused(
            f"releases.json importImage {other!r} is not the importJobImage pinned in "
            f"infra/main.parameters.json ({JOB_IMAGE})"
        )

    def test_agent_source_is_not_datadogs_image_at_the_agent_digest(self):
        # az acr import keeps the digest, so the mirror and its source carry the same hex.
        other = "gcr.io/datadoghq/agent@sha256:" + "d" * 64
        self.write(releases=[entry(agentSource=other)])
        self.assertRefused(f"releases.json agentSource {other} is not gcr.io/datadoghq/agent@{AGENT}")

    def test_container_image_is_not_digest_pinned(self):
        tagged = "registry.example.com/quovy-bridge:1.2.3"
        self.write(parameters=self.parameters(image=tagged))
        self.assertRefused(f"infra/main.parameters.json containerImage is not digest-pinned: {tagged}")


if __name__ == "__main__":
    unittest.main()
