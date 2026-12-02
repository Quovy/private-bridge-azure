#!/usr/bin/env python3
"""Point the web app's bridge-image.ts at an installer release.

    python3 scripts/monorepo_bump.py 0.7.2 path/to/bridge-image.ts
    python3 scripts/monorepo_bump.py --releases releases.json 0.7.2 path/to/bridge-image.ts

Rewrites INSTALLER_VERSION to the version and BRIDGE_IMAGE to that version's
releases.json image, in place, and prints the diff on stdout; stdout stays empty when the file
is already current. Nothing else in the file changes: its cosign pins and API address follow
the release by hand. Standard library only.
"""

import argparse
import difflib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# The values land inside a TypeScript string literal, so only these shapes are accepted.
VERSION_SHAPE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
IMAGE_SHAPE = re.compile(r"[a-z0-9.-]+(/[a-z0-9._-]+)+@sha256:[a-f0-9]{64}")


def release_image(releases_path, version):
    entries = [e for e in json.loads(Path(releases_path).read_text()) if e.get("version") == version]
    if len(entries) != 1:
        sys.exit(f"{releases_path} has {len(entries)} entries for version {version}; expected exactly one")
    image = entries[0].get("image", "")
    if not IMAGE_SHAPE.fullmatch(image):
        sys.exit(f"{releases_path} entry {version} image is not a digest-pinned reference: {image!r}")
    return image


def constant_match(source, name, path):
    declarations = len(re.findall(rf"\bconst\s+{name}\b", source))
    matches = list(re.finditer(rf'^(export const {name} =\s*)"([^"\n]*)";', source, re.MULTILINE))
    if declarations != 1 or len(matches) != 1:
        sys.exit(
            f"{path}: expected exactly one `export const {name} = \"...\";`, found {len(matches)} "
            f"(and {declarations} declarations of {name}). The file's layout changed: update "
            "scripts/monorepo_bump.py or make the bump by hand."
        )
    return matches[0]


def set_constant(source, name, value, path):
    match = constant_match(source, name, path)
    return f'{source[: match.start()]}{match.group(1)}"{value}";{source[match.end() :]}'


def bump(version, path, releases):
    """Rewrite path in place for the release; return its image and the diff, empty when already current."""
    image = release_image(releases, version)
    before = path.read_text()
    after = set_constant(before, "INSTALLER_VERSION", version, path)
    after = set_constant(after, "BRIDGE_IMAGE", image, path)
    if after == before:
        return image, ""
    path.write_text(after)
    return image, "".join(
        difflib.unified_diff(before.splitlines(True), after.splitlines(True), f"a/{path.name}", f"b/{path.name}")
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--releases", default=str(ROOT / "releases.json"))
    parser.add_argument("version")
    parser.add_argument("file")
    args = parser.parse_args()

    if not VERSION_SHAPE.fullmatch(args.version):
        sys.exit(f"version must be MAJOR.MINOR.PATCH without a v: {args.version!r}")
    path = Path(args.file)
    image, diff = bump(args.version, path, args.releases)
    if not diff:
        print(f"{path} already names installer {args.version} and {image}; nothing to change.", file=sys.stderr)
    sys.stdout.write(diff)


if __name__ == "__main__":
    main()
