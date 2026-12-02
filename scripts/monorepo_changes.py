#!/usr/bin/env python3
"""Everything the monorepo bump PR commits for an installer release, as one change set.

    python3 scripts/monorepo_changes.py [--releases releases.json] VERSION BRIDGE_IMAGE_TS ASSETS_DIR LISTING_JSON

The web app serves the zip that bridge-image.ts's INSTALLER_VERSION names from
apps/web/public/downloads, so the commit that moves INSTALLER_VERSION also adds that version's
zip and .sha256 and deletes the previous version's two files. BRIDGE_IMAGE_TS is a copy of the
monorepo's file, rewritten in place (scripts/monorepo_bump.py); ASSETS_DIR holds the release's
two published assets; LISTING_JSON is the contents API listing of the downloads directory, or
[] when it does not exist yet. Prints {"add": [{"path", "file"}], "delete": [path], "diff": str}
on stdout; add and delete are both empty when the monorepo already serves the release.
Refuses a zip that does not match its .sha256. Standard library only.
"""

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import monorepo_bump

TARGET = "apps/web/src/features/bridges/bridge-image.ts"
DOWNLOADS = "apps/web/public/downloads"


def asset_names(version):
    zip_name = f"quovy-private-bridge-v{version}.zip"
    return zip_name, f"{zip_name}.sha256"


def verified_assets(assets_dir, version):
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
        sys.exit(f"{zip_name} has sha256 {actual} but {sum_name} says {fields[0]}; refusing to commit it")
    return zip_path, sum_path


def git_blob_sha(path):
    return subprocess.run(["git", "hash-object", str(path)], capture_output=True, text=True, check=True).stdout.strip()


def change_set(version, ts_path, assets, listing, releases):
    if not isinstance(listing, list):
        sys.exit(f"{DOWNLOADS} is not a directory in the monorepo listing")
    previous = monorepo_bump.constant_match(ts_path.read_text(), "INSTALLER_VERSION", ts_path).group(2)
    if not monorepo_bump.VERSION_SHAPE.fullmatch(previous):
        sys.exit(f"{ts_path}: INSTALLER_VERSION {previous!r} is not MAJOR.MINOR.PATCH")
    present = {entry["name"]: entry["sha"] for entry in listing if entry.get("type") == "file"}
    # The web app's test lists every entry and allows only the pair INSTALLER_VERSION names, as files.
    allowed = {*asset_names(previous), *asset_names(version)}
    strays = sorted(
        entry["name"]
        for entry in listing
        if entry["name"].startswith("quovy-private-bridge-") and (entry["name"] not in allowed or entry.get("type") != "file")
    )
    if strays:
        sys.exit(f"{DOWNLOADS} holds installer entries other than the {previous} and {version} files: {', '.join(strays)}; remove them first")
    add = [{"path": f"{DOWNLOADS}/{p.name}", "file": str(p)} for p in assets if present.get(p.name) != git_blob_sha(p)]
    delete = [] if previous == version else [f"{DOWNLOADS}/{n}" for n in asset_names(previous) if n in present]

    _, diff = monorepo_bump.bump(version, ts_path, releases)
    if diff:
        add.insert(0, {"path": TARGET, "file": str(ts_path)})
    return {"add": add, "delete": delete, "diff": diff}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--releases", default=str(monorepo_bump.ROOT / "releases.json"))
    parser.add_argument("version")
    parser.add_argument("bridge_image_ts")
    parser.add_argument("assets_dir")
    parser.add_argument("listing")
    args = parser.parse_args()

    if not monorepo_bump.VERSION_SHAPE.fullmatch(args.version):
        sys.exit(f"version must be MAJOR.MINOR.PATCH without a v: {args.version!r}")
    assets = verified_assets(args.assets_dir, args.version)
    listing = json.loads(Path(args.listing).read_text())
    changes = change_set(args.version, Path(args.bridge_image_ts), assets, listing, args.releases)
    json.dump(changes, sys.stdout, indent=2)
    print()


if __name__ == "__main__":
    main()
