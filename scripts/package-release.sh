#!/usr/bin/env bash
# Maintainer tooling: builds the zip release.yml attaches to a GitHub release.
# Customers install from that zip (bridgectl.py install), so it is the product.
set -euo pipefail

project_root="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
version="$(tr -d '[:space:]' <"$project_root/VERSION")"
if [[ ! "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  printf 'VERSION must contain a semantic version.\n' >&2
  exit 1
fi

if ! git -C "$project_root" diff --quiet || ! git -C "$project_root" diff --cached --quiet; then
  printf 'Commit or stash changes before creating a release archive.\n' >&2
  exit 1
fi

# A release must not ship an image that can be re-pointed after review.
image="$(python3 -c '
import json, pathlib, sys
path = pathlib.Path(sys.argv[1]) / "infra" / "main.parameters.json"
print(json.loads(path.read_text())["parameters"]["containerImage"]["value"])
' "$project_root")"
if [[ ! "$image" =~ @sha256:[a-f0-9]{64}$ ]]; then
  printf 'infra/main.parameters.json does not pin containerImage by digest (expected ...@sha256:<64 hex>). Refusing to package.\n' >&2
  exit 1
fi

agent_image="$(python3 -c '
import json, pathlib, sys
path = pathlib.Path(sys.argv[1]) / "infra" / "main.parameters.json"
print(json.loads(path.read_text())["parameters"].get("datadogAgentImage", {}).get("value", ""))
' "$project_root")"
if [[ -n "$agent_image" && ! "$agent_image" =~ @sha256:[a-f0-9]{64}$ ]]; then
  printf 'infra/main.parameters.json does not pin datadogAgentImage by digest. Refusing to package.\n' >&2
  exit 1
fi

# The import job verifies every later release, so its own image is pinned like the bridge.
import_image="$(python3 -c '
import json, pathlib, sys
path = pathlib.Path(sys.argv[1]) / "infra" / "main.parameters.json"
print(json.loads(path.read_text())["parameters"].get("importJobImage", {}).get("value", ""))
' "$project_root")"
if [[ ! "$import_image" =~ @sha256:[a-f0-9]{64}$ ]]; then
  printf 'infra/main.parameters.json does not pin importJobImage by digest (the digest bridge-import-image.yml printed). Refusing to package.\n' >&2
  exit 1
fi

if [[ -x "$project_root/scripts/validate.sh" ]]; then
  "$project_root/scripts/validate.sh"
fi

contents=(infra bridgectl.py bridgectl_lib tools/connect_targets.py scripts/preflight.sh releases.json VERSION monitoring docs/design/contract.md)
for optional in README.md CHECKLIST.md SECURITY.md; do
  if [[ -f "$project_root/$optional" ]]; then
    contents+=("$optional")
  fi
done

mkdir -p "$project_root/dist"
release_root="quovy-private-bridge-v${version}"
archive_name="${release_root}.zip"
archive_path="$project_root/dist/$archive_name"
release_temp="$(mktemp -d)"
trap 'rm -rf "$release_temp"' EXIT HUP INT TERM

# Export a tar tree first: git archive --format=zip embeds the commit hash as
# the archive comment, which the customer artifact should not carry.
# git archive (tar.umask) and tar (the umask) both mask the modes the zip records, so pin them.
umask 022
export TZ=UTC
git -C "$project_root" -c tar.umask=022 archive --format=tar --prefix="${release_root}/" HEAD -- "${contents[@]}" |
  tar -xf - -C "$release_temp"

# The same tag must zip to the same sha256 anywhere: zip -X stores only a local-time DOS
# timestamp, and -r adds entries in directory read order.
commit_time="$(git -C "$project_root" log -1 --format=%cd --date=format-local:%Y%m%d%H%M.%S HEAD)"
(
  cd "$release_temp"
  find "$release_root" -exec touch -h -t "$commit_time" {} +
  find "$release_root" | LC_ALL=C sort | zip -X -q -@ "$release_temp/$archive_name"
)
mv "$release_temp/$archive_name" "$archive_path"

# The same bytes under a versionless name: releases/latest/download/<name> is the stable link.
latest_name="quovy-private-bridge.zip"
cp "$archive_path" "$project_root/dist/$latest_name"
if command -v sha256sum >/dev/null 2>&1; then
  archive_hash="$(sha256sum "$archive_path" | awk '{print $1}')"
else
  archive_hash="$(shasum -a 256 "$archive_path" | awk '{print $1}')"
fi
# Each .sha256 names its own file, so `shasum -a 256 -c` passes on either download.
for name in "$archive_name" "$latest_name"; do
  printf '%s  %s\n' "$archive_hash" "$name" >"$project_root/dist/${name}.sha256"
done

printf 'Release archive: %s\n' "$archive_path"
printf 'SHA-256 file:    %s.sha256\n' "$archive_path"
printf 'Latest copy:     %s (and .sha256)\n' "$project_root/dist/$latest_name"
printf 'Pinned image:    %s\n' "$image"
if [[ -n "$agent_image" ]]; then
  printf 'Pinned agent:    %s\n' "$agent_image"
fi
printf 'Pinned job:      %s\n' "$import_image"
