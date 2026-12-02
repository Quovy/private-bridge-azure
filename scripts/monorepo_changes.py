#!/usr/bin/env python3
"""Everything the monorepo bump PR commits for an installer release, as one change set.

    python3 scripts/monorepo_changes.py [--releases releases.json] VERSION BRIDGE_IMAGE_TS ASSETS_DIR

BRIDGE_IMAGE_TS is a copy of the monorepo's file, rewritten in place (scripts/monorepo_bump.py);
ASSETS_DIR holds the release's published zip and .sha256. The PR commits only bridge-image.ts:
the monorepo's web deploys fetch the zip INSTALLER_VERSION names from the GitHub release and
upload it themselves, so the release's two assets must exist and agree before the PR is opened.
Prints {"add": [{"path", "file"}], "diff": str} on stdout; add is empty when the monorepo
already names the release. Refuses a zip that does not match its .sha256. Standard library only.
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

import monorepo_bump

TARGET = "apps/web/src/features/bridges/bridge-image.ts"


def asset_names(version):
    zip_name = f"quovy-private-bridge-v{version}.zip"
    return zip_name, f"{zip_name}.sha256"


def verify_assets(assets_dir, version):
    zip_name, sum_name = asset_names(version)
    zip_path, sum_path = Path(assets_dir) / zip_name, Path(assets_dir) / sum_name
    for path in (zip_path, sum_path):
        if not path.is_file():
            sys.exit(f"{path} is missing: download the release's {zip_name} and {sum_name} first")
    fields = sum_path.read_text().split()
    if len(fields) != 2 or fields[1] != zip_name:
        sys.exit(f"{sum_path} is not one `<sha256>  {zip_name}` line")
    actual = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    if fields[0] != actual:
        sys.exit(f"{zip_name} has sha256 {actual} but {sum_name} says {fields[0]}; refusing to point the web app at it")


def change_set(version, ts_path, releases):
    _, diff = monorepo_bump.bump(version, ts_path, releases)
    add = [{"path": TARGET, "file": str(ts_path)}] if diff else []
    return {"add": add, "diff": diff}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--releases", default=str(monorepo_bump.ROOT / "releases.json"))
    parser.add_argument("version")
    parser.add_argument("bridge_image_ts")
    parser.add_argument("assets_dir")
    args = parser.parse_args()

    if not monorepo_bump.VERSION_SHAPE.fullmatch(args.version):
        sys.exit(f"version must be MAJOR.MINOR.PATCH without a v: {args.version!r}")
    verify_assets(args.assets_dir, args.version)
    changes = change_set(args.version, Path(args.bridge_image_ts), args.releases)
    json.dump(changes, sys.stdout, indent=2)
    print()


if __name__ == "__main__":
    main()
