#!/usr/bin/env python3
"""Check that releases.json agrees with the release pins, and write the release notes.

    python3 scripts/release_notes.py v0.4.0   # validate, write dist/release-notes.md, print it
    python3 scripts/release_notes.py --check  # validate VERSION's entry only, write nothing

The notes carry what SECURITY.md tells customers to verify against, so they are
generated from the files that pin the release (VERSION, infra/main.parameters.json,
releases.json), never typed. Standard library only.
"""

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# The bridge image signer; check-public.sh allows it (parity-tested).
BRIDGE_SIGNING_IDENTITY = "https://github.com/Quovy/quovy/.github/workflows/bridge-image.yml@refs/heads/main"


def read_version():
    return (ROOT / "VERSION").read_text().strip()


def read_pins():
    parameters = json.loads((ROOT / "infra" / "main.parameters.json").read_text())["parameters"]
    return {
        "image": parameters["containerImage"]["value"],
        "agent": parameters.get("datadogAgentImage", {}).get("value", ""),
        "job": parameters.get("importJobImage", {}).get("value", ""),
    }


def check_tag(tag, version):
    if tag.removeprefix("v") != version:
        sys.exit(f"VERSION is {version} but the tag is v{tag.removeprefix('v')}. Bump VERSION and re-tag.")


def pinned_digest(image):
    match = re.search(r"@(sha256:([a-f0-9]{64}))$", image)
    if not match:
        sys.exit(f"infra/main.parameters.json containerImage is not digest-pinned: {image}")
    return match.group(1), match.group(2)


def release_entry(version):
    entries = [e for e in json.loads((ROOT / "releases.json").read_text()) if e.get("version") == version]
    if len(entries) != 1:
        sys.exit(f"releases.json has {len(entries)} entries for version {version}; expected exactly one")
    return entries[0]


def check_entry(entry, version, pins, digest):
    for key in ("bridge", "image", "signingIdentity"):
        if not entry.get(key):
            sys.exit(f"releases.json entry {version} lacks {key!r}")
    if entry["signingIdentity"] != BRIDGE_SIGNING_IDENTITY:
        sys.exit(
            f"releases.json signingIdentity {entry['signingIdentity']!r} is not a bridge image-signing "
            f"workflow: expected {BRIDGE_SIGNING_IDENTITY}"
        )
    if not entry["image"].endswith("@" + digest):
        sys.exit(
            f"releases.json image {entry['image']} does not carry the digest pinned in "
            f"infra/main.parameters.json ({digest})"
        )
    agent = pins["agent"]
    if agent and entry.get("agentImage") != agent:
        sys.exit(
            f"releases.json agentImage {entry.get('agentImage')!r} is not the datadogAgentImage pinned in "
            f"infra/main.parameters.json ({agent})"
        )
    for key in ("agent", "agentImage", "agentSource"):
        if not entry.get(key):
            sys.exit(f"releases.json entry {version} lacks {key!r}")
    if not entry.get("importImage"):
        sys.exit(
            f"releases.json entry {version} lacks 'importImage': bridgectl.py install presets the "
            "wizard's importJobImage from it"
        )
    if entry["importImage"] != pins["job"]:
        sys.exit(
            f"releases.json importImage {entry['importImage']!r} is not the importJobImage pinned in "
            f"infra/main.parameters.json ({pins['job']})"
        )
    agent_digest = entry["agentImage"].split("@", 1)[-1]
    if entry["agentSource"] != "gcr.io/datadoghq/agent@" + agent_digest:
        sys.exit(f"releases.json agentSource {entry['agentSource']} is not gcr.io/datadoghq/agent@{agent_digest}")


def validate(tag):
    version = read_version()
    check_tag(tag, version)
    pins = read_pins()
    digest, hex_digest = pinned_digest(pins["image"])
    entry = release_entry(version)
    check_entry(entry, version, pins, digest)
    return {
        "TAG": tag,
        "VERSION": version,
        "BRIDGE_VERSION": entry["bridge"],
        "DIGEST": digest,
        "IMAGE": entry["image"],
        "SIGNING_IDENTITY": entry["signingIdentity"],
        "SIGNATURE_TAG": f"sha256-{hex_digest}.sig",
        "SBOM_ATTACHMENT": f"sha256-{hex_digest}.att",
        "ZIP": f"quovy-private-bridge-{tag}.zip",
        "AGENT_VERSION": entry["agent"],
        "AGENT_IMAGE": entry["agentImage"],
        "AGENT_SOURCE": entry["agentSource"],
        "IMPORT_IMAGE": entry["importImage"],
    }


def render(values):
    template = (ROOT / ".github" / "release-notes.md.tmpl").read_text()
    return re.sub(r"\{\{(\w+)\}\}", lambda m: values[m.group(1)], template)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("tag", nargs="?", help="the release tag, v<VERSION>")
    mode.add_argument("--check", action="store_true", help="validate the releases.json entry for VERSION")
    args = parser.parse_args(argv)

    if args.check:
        values = validate("v" + read_version())
        print(f"releases.json entry {values['VERSION']} matches VERSION and infra/main.parameters.json")
        return

    notes = render(validate(args.tag))
    (ROOT / "dist").mkdir(exist_ok=True)
    (ROOT / "dist" / "release-notes.md").write_text(notes)
    print(notes)


if __name__ == "__main__":
    main()
