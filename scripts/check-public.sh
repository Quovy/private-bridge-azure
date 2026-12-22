#!/usr/bin/env bash
# This repository is public. Fail on anything that must never be published:
# customer names, Quovy's own test networks and staging hosts, cloud account
# ids, internal resource names, ticket ids and rehearsal resource groups.
# The deny list lives here so the rule outlives any one review.
set -euo pipefail

project_root="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$project_root"

# Customer names, lower case. Empty until a maintainer fills it in; an empty
# pattern would match every line, so the check is skipped while it is empty.
customer_names=()

# Case-insensitive patterns. Each entry is "<label>|<extended regex>".
patterns=(
  'development hostname|quovy\.dev'
  'staging hostname|staging\.quovy'
  'organisation name|finalmindai'
  'monorepo URL|github\.com/quovy/quovy([^a-z0-9_-]|$)'
  'internal resource name|rg-quovy-|acrquovy|kv-quovy-'
  'ticket id|QUO-[0-9]+'
  # [-] keeps this line out of a plain git grep for the group prefix.
  'rehearsal resource group|rg-qpb[-]'
  '12-digit account id|(^|[^0-9A-Za-z])[0-9]{12}([^0-9A-Za-z]|$)'
  'GUID-shaped id|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
  'private 10.x address|(^|[^0-9.])10\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}'
  'private 172.16-31.x address|(^|[^0-9.])172\.(1[6-9]|2[0-9]|3[01])\.[0-9]{1,3}\.[0-9]{1,3}'
  'private 192.168.x address|(^|[^0-9.])192\.168\.[0-9]{1,3}\.[0-9]{1,3}'
)

# Allowed tokens are removed from a matching line before it is re-tested, so
# an allowed value never hides a denied one beside it: documentation ranges,
# the nil GUID used as a placeholder, and Azure built-in role definition ids
# (Key Vault Secrets User and Officer, AcrPull, Container Registry Data Importer and
# Data Reader, Container Apps Contributor, Monitoring Metrics Publisher), and the signing identities, by exact name,
# that releases.json and the docs print for cosign verify: the bridge image's and the
# release import job's.
allow='10\.0\.[0-9]{1,3}\.[0-9]{1,3}'
allow+='|00000000-0000-0000-0000-000000000000'
allow+='|roleDefinitions/[0-9a-f-]{36}'
allow+='|4633458b-17de-408a-b874-0445c86b69e6'
allow+='|7f951dda-4ed3-4680-a7ca-43fe172d538d'
allow+='|b86a8fe4-44ce-4948-aee5-eccb2c155cd7'
allow+='|358470bc-b998-42bd-ab17-a7e34c199c0f'
allow+='|577a9874-89fd-4f24-9dbd-b5034d0ad23a'
allow+='|3913510d-42f4-4e42-8a64-420c390055eb'
allow+='|https://github\.com/Quovy/quovy/\.github/workflows/bridge-image\.yml@refs/heads/main'
allow+='|https://github\.com/Quovy/quovy/\.github/workflows/bridge-import-image\.yml@refs/heads/main'

if [[ ${#customer_names[@]} -gt 0 ]]; then
  joined="$(IFS='|'; printf '%s' "${customer_names[*]}")"
  patterns+=("customer name|${joined}")
fi

# The deny list itself is the only file allowed to contain these strings.
files="$(git ls-files | grep -vxE 'scripts/check-public\.sh' || true)"
if [[ -z "$files" ]]; then
  printf 'check-public: no tracked files to scan.\n' >&2
  exit 0
fi

hits=0
for entry in "${patterns[@]}"; do
  label="${entry%%|*}"
  regex="${entry#*|}"
  # grep exits 1 on no match, which is the good case.
  matches="$(printf '%s\n' "$files" | xargs grep -nHIiE -- "$regex" 2>/dev/null |
    sed -E "s#(${allow})##g" | grep -iE -- "$regex" || true)"
  if [[ -n "$matches" ]]; then
    hits=1
    printf '%s:\n%s\n\n' "$label" "$matches" >&2
  fi
done

if [[ "$hits" != "0" ]]; then
  printf 'check-public: the lines above must not be published. Replace them with documentation examples.\n' >&2
  exit 1
fi
printf 'check-public: no denied strings found.\n'
