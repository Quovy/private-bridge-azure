#!/usr/bin/env bash
# Print the "Deploy to Azure" portal URL for a release tag.
#
# The portal fetches infra/main.json and infra/createUiDefinition.json over HTTPS
# without credentials, so the tag must exist on the public repository.
#
#   ./scripts/deploy-url.sh v0.1.0
set -euo pipefail

if [[ $# -ne 1 || -z "$1" ]]; then
  printf 'Usage: %s <tag>\n' "$0" >&2
  printf 'Example: %s v0.1.0\n' "$0" >&2
  exit 2
fi
tag="$1"

project_root="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
repository="$(sed -n 's/^RELEASES_REPOSITORY = "\(.*\)"$/\1/p' "$project_root/bridgectl_lib/constants.py")"
if [[ -z "$repository" ]]; then
  printf 'bridgectl_lib/constants.py has no line RELEASES_REPOSITORY = "OWNER/NAME".\n' >&2
  exit 1
fi
base_url="https://raw.githubusercontent.com/${repository}/${tag}"
template_url="${base_url}/infra/main.json"
ui_url="${base_url}/infra/createUiDefinition.json"

encoded="$(
  python3 - "$template_url" "$ui_url" <<'PY'
import sys, urllib.parse
print(urllib.parse.quote(sys.argv[1], safe=""))
print(urllib.parse.quote(sys.argv[2], safe=""))
PY
)"
template_encoded="$(printf '%s\n' "$encoded" | sed -n 1p)"
ui_encoded="$(printf '%s\n' "$encoded" | sed -n 2p)"

deploy_url="https://portal.azure.com/#create/Microsoft.Template/uri/${template_encoded}/createUIDefinitionUri/${ui_encoded}"

printf 'Deploy to Azure URL:\n\n%s\n\n' "$deploy_url"
printf 'Markdown button:\n\n'
printf '[![Deploy to Azure](https://aka.ms/deploytoazurebutton)](%s)\n\n' "$deploy_url"
printf 'Both files must return HTTP 200 without authentication. Check with:\n'
printf '  curl -sSf -o /dev/null -w "%%{http_code}\\n" %s\n' "$template_url"
printf '  curl -sSf -o /dev/null -w "%%{http_code}\\n" %s\n' "$ui_url"
