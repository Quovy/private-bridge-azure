#!/usr/bin/env bash
#
# Run by the template's deployment script (Microsoft.Resources/deploymentScripts), already
# signed in as the release import identity. Copies each release image from Quovy's registry
# into the customer's by digest, with its cosign signature tag, the same copy
# bridgectl.py import-image makes. `az acr import` runs inside Azure, so this container
# needs no network path to either registry.
#
# Env: PULL_TOKEN (secureValue), PULL_TOKEN_NAME, SOURCE_REGISTRY, TARGET_REGISTRY,
# TARGET_SUBSCRIPTION, IMPORTS (lines of "<repository> sha256:<hex> signed|unsigned").

set -euo pipefail

fail() { echo "ERROR: $*" >&2; exit 1; }

for v in PULL_TOKEN PULL_TOKEN_NAME SOURCE_REGISTRY TARGET_REGISTRY TARGET_SUBSCRIPTION IMPORTS; do
  [[ -n "${!v:-}" ]] || fail "$v is empty. Redeploy the release template unchanged."
done
# Role assignments made earlier in this deployment can take minutes to reach the registry.
ATTEMPTS="${ATTEMPTS:-10}"
RETRY_SECONDS="${RETRY_SECONDS:-30}"

# Prints present, imported or missing; fails on anything a person must fix.
import_ref() {
  local repository="$1" source_ref="$2" target_flag="$3" target="$4" err lowered attempt
  for (( attempt = 1; attempt <= ATTEMPTS; attempt++ )); do
    if err="$(az acr import --name "$TARGET_REGISTRY" --subscription "$TARGET_SUBSCRIPTION" \
        --source "$SOURCE_REGISTRY/$repository$source_ref" "$target_flag" "$target" \
        --username "$PULL_TOKEN_NAME" --password "$PULL_TOKEN" --only-show-errors --output none 2>&1)"; then
      echo imported; return 0
    fi
    # az can echo its arguments in an error, and the password is one of them.
    err="${err//"$PULL_TOKEN"/<redacted>}"
    lowered="$(tr '[:upper:]' '[:lower:]' <<<"$err")"
    # Checked first: the message names the digest, whose hex can contain "401" or "404".
    if [[ "$lowered" == *"already exists"* ]]; then echo present; return 0; fi
    if [[ "$lowered" == *unauthorized* || "$lowered" == *"authentication required"* || "$lowered" == *"(401)"* ]]; then
      fail "$SOURCE_REGISTRY refused the pull token $PULL_TOKEN_NAME. It has expired, was revoked, or the password was pasted incomplete. Ask Quovy for a new token and redeploy with it."
    fi
    if [[ "$lowered" == *"not found"* || "$lowered" == *manifest_unknown* || "$lowered" == *"(404)"* ]]; then
      echo missing; return 0
    fi
    if [[ "$lowered" == *authorizationfailed* || "$lowered" == *"does not have authorization"* || "$lowered" == *forbidden* ]] && (( attempt < ATTEMPTS )); then
      echo "the import identity's role on $TARGET_REGISTRY is not active yet; retrying in ${RETRY_SECONDS}s ($attempt/$ATTEMPTS)" >&2
      sleep "$RETRY_SECONDS"; continue
    fi
    fail "az acr import of $SOURCE_REGISTRY/$repository$source_ref into $TARGET_REGISTRY failed: $(tail -n 3 <<<"$err" | tr '\n' ' ')"
  done
}

while read -r repository digest signed; do
  [[ -n "$repository" ]] || continue
  [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || fail "'$digest' for $repository is not a sha256 digest. Pin the image by digest and redeploy."
  hex="${digest#sha256:}"
  result="$(import_ref "$repository" "@$digest" --repository "$repository")"
  [[ "$result" != missing ]] || fail "$SOURCE_REGISTRY/$repository@$digest does not exist. Deploy the image digests a release names; the release notes list them."
  echo "$repository@$digest: $result"
  [[ "$signed" == signed ]] || continue
  result="$(import_ref "$repository" ":sha256-$hex.sig" --image "$repository:sha256-$hex.sig")"
  [[ "$result" != missing ]] || fail "$SOURCE_REGISTRY/$repository has no signature tag sha256-$hex.sig, so $digest cannot be shown to come from Quovy's pipeline. Do not deploy it; ask Quovy."
  echo "$repository:sha256-$hex.sig: $result"
  result="$(import_ref "$repository" ":sha256-$hex.att" --image "$repository:sha256-$hex.att")"
  echo "$repository:sha256-$hex.att: $result"
done <<<"$IMPORTS"
echo "release images are in $TARGET_REGISTRY"
