#!/usr/bin/env bash
# Run every check that does not need an Azure subscription.
set -euo pipefail

project_root="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$project_root"

bash -n scripts/*.sh infra/scripts/*.sh

# CI installs the pinned shellcheck and fails on any finding. Locally, running
# without it only prints a note, so validate.sh still runs everywhere.
if command -v shellcheck >/dev/null 2>&1; then
  shellcheck scripts/*.sh infra/scripts/*.sh
elif [[ -n "${CI:-}" ]]; then
  printf 'shellcheck is not installed; CI must run it.\n' >&2
  exit 1
else
  printf 'shellcheck not installed; skipping it (CI runs it). Install it with: mise install shellcheck, or brew install shellcheck\n' >&2
fi

# A different Bicep can compile the same source to a different main.json, which
# would fail the drift check below on a PR that never touched the template.
bicep_version="$(sed -n 's/^BICEP_VERSION = "\(.*\)"$/\1/p' mise.toml)"
if [[ -z "$bicep_version" ]]; then
  printf 'mise.toml has no line BICEP_VERSION = "X.Y.Z"; validate.sh and both workflows read it with that exact form.\n' >&2
  exit 1
fi
installed_bicep="$(az bicep version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1 || true)"
if [[ "$installed_bicep" != "$bicep_version" ]]; then
  printf 'Bicep CLI is %s; infra/main.json is compiled with %s (mise.toml). Install it with:\n  az bicep install --version v%s\n' \
    "${installed_bicep:-not installed}" "$bicep_version" "$bicep_version" >&2
  exit 1
fi

# infra/main.json is the compiled template the portal downloads. A stale copy
# would deploy something other than what infra/main.bicep says.
compiled="$(mktemp)"
trap 'rm -f "$compiled"' EXIT HUP INT TERM
az bicep build --file infra/main.bicep --outfile "$compiled"
if ! python3 - "$compiled" infra/main.json <<'PY'
import json, sys

def load(path):
    document = json.loads(open(path).read())
    # The generator stamp changes with the Bicep version and is not meaningful.
    document.get("metadata", {}).pop("_generator", None)
    return document

if load(sys.argv[1]) != load(sys.argv[2]):
    print(
        "infra/main.json is out of date. Regenerate it with:\n"
        "  az bicep build --file infra/main.bicep --outfile infra/main.json",
        file=sys.stderr,
    )
    raise SystemExit(1)
PY
then
  exit 1
fi

python3 -c 'import json, pathlib; json.loads(pathlib.Path("infra/main.parameters.json").read_text())'

if [[ -x scripts/check-public.sh ]]; then
  scripts/check-public.sh
else
  printf 'scripts/check-public.sh not present; skipping the public-repo check.\n' >&2
fi

python3 -m unittest discover -s tests -p '*_test.py'

printf 'validation passed\n'
