#!/usr/bin/env bash
# Pre-flight for the bridge installer. Runs every check whose failure would
# otherwise surface only after the delegated subnet has been created, and
# prints one PASS/FAIL line per check with the fix under each FAIL.
#
#   ./scripts/preflight.sh -g <resource group> --vnet <network resource id> \
#       --subnet <free /27, e.g. 10.0.250.0/27> [--location <region>] \
#       [--parameters my-parameters.json]
#   ./scripts/preflight.sh -g <resource group> --vnet-prefix <cidr, e.g. 10.0.0.0/16> \
#       --location <region> --subnet <cidr> [--parameters my-parameters.json]
#
# --vnet is networkMode=existing; --vnet-prefix is networkMode=new, where the
# template creates the network, so there is nothing to read yet.
# --from-install leaves the footer to bridgectl.py install: it continues
# after a pass, and only it knows which steps come next.
#
# Needs `az` logged in with the target subscription selected. Nothing is
# created: the last check is `az deployment group what-if`, where an Azure
# Policy denial shows up before anything exists.
set -euo pipefail

project_root="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
template="$project_root/infra/main.json"

usage() {
  printf 'Usage: %s -g <resource group> --vnet <network resource id> --subnet <cidr> [--location <region>] [--parameters <file>]\n' "$0" >&2
  printf '       %s -g <resource group> --vnet-prefix <cidr> --location <region> --subnet <cidr> [--parameters <file>]\n' "$0" >&2
  exit 2
}

resource_group=""
vnet_id=""
vnet_prefix=""
subnet_prefix=""
location=""
parameters_file=""
from_install=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -g | --resource-group) [[ $# -ge 2 ]] || usage; resource_group="$2"; shift 2 ;;
    --vnet) [[ $# -ge 2 ]] || usage; vnet_id="$2"; shift 2 ;;
    --vnet-prefix) [[ $# -ge 2 ]] || usage; vnet_prefix="$2"; shift 2 ;;
    --subnet) [[ $# -ge 2 ]] || usage; subnet_prefix="$2"; shift 2 ;;
    --location) [[ $# -ge 2 ]] || usage; location="$2"; shift 2 ;;
    --parameters) [[ $# -ge 2 ]] || usage; parameters_file="$2"; shift 2 ;;
    --from-install) from_install=1; shift ;;
    -h | --help) usage ;;
    *) printf 'Unknown argument: %s\n' "$1" >&2; usage ;;
  esac
done
# bridgectl_lib.placeholders is the one definition of a placeholder; bridgectl.py refuses
# them before it calls this script, so only a direct run can get this far with one.
python3 - "$project_root" --resource-group "$resource_group" --vnet "$vnet_id" --vnet-prefix "$vnet_prefix" \
  --subnet "$subnet_prefix" --location "$location" --parameters "$parameters_file" <<'PY'
import sys

sys.path.insert(0, sys.argv[1])
from bridgectl_lib import errors, placeholders

try:
    placeholders.refuse(zip(sys.argv[2::2], sys.argv[3::2]))
except errors.UsageError as error:
    print(f"\nStopped: {error}", file=sys.stderr)
    sys.exit(error.exit_code)
PY
if [[ -n "$vnet_id" && -n "$vnet_prefix" ]]; then
  printf -- '--vnet and --vnet-prefix are mutually exclusive: --vnet for an existing network, --vnet-prefix for the new one the template creates.\n' >&2
  exit 2
fi
if [[ -n "$vnet_prefix" ]]; then
  [[ -n "$resource_group" && -n "$subnet_prefix" ]] || usage
  if [[ -z "$location" ]]; then
    printf -- '--vnet-prefix needs --location: a new network has no region to take it from.\n' >&2
    exit 2
  fi
else
  [[ -n "$resource_group" && -n "$vnet_id" && -n "$subnet_prefix" ]] || usage
fi
if [[ -n "$parameters_file" && ! -f "$parameters_file" ]]; then
  printf 'Parameters file not found: %s\n' "$parameters_file" >&2
  exit 2
fi

# az JSON goes to Python as files: one argument over 128 KB (a subscription's
# deleted vaults, a busy network) fails to exec on Linux.
work_dir="$(mktemp -d)"
trap 'rm -rf "$work_dir"' EXIT HUP INT TERM

failures=0
pass() { printf 'PASS %s\n' "$1"; }
# A WARN names a fix but does not fail the run: it matters only on some install paths.
warn() {
  printf 'WARN %s\n' "$1"
  shift
  local line
  for line in "$@"; do
    printf '     fix: %s\n' "$line"
  done
}
fail() {
  failures=$((failures + 1))
  printf 'FAIL %s\n' "$1"
  shift
  local line
  for line in "$@"; do
    printf '     fix: %s\n' "$line"
  done
}

# 1. Resource providers. Registration is subscription-wide and idempotent.
providers=(Microsoft.App Microsoft.OperationalInsights Microsoft.KeyVault Microsoft.ManagedIdentity Microsoft.Network)
for namespace in "${providers[@]}"; do
  state="$(az provider show --namespace "$namespace" --query registrationState --output tsv 2>/dev/null || printf 'Unknown')"
  if [[ "$state" == "Registered" ]]; then
    pass "resource provider $namespace is registered"
  else
    fail "resource provider $namespace is $state" \
      "az provider register --namespace $namespace --wait"
  fi
done

# 2. The network: address space, existing subnets and region in one call. A
# new network is checked as one with no subnets yet. The template creates the
# vault subnet in either mode, only when a parameters file turns on the
# private endpoint.
vault_prefix=""
if [[ -n "$parameters_file" ]]; then
  vault_prefix="$(
    python3 - "$template" "$parameters_file" <<'PY'
import json, sys

template_path, parameters_path = sys.argv[1:3]
try:
    parameters = json.load(open(parameters_path)).get("parameters", {})
except (OSError, ValueError, AttributeError):
    parameters = {}  # what-if reports an unreadable parameters file itself

def value(name):
    entry = parameters.get(name)
    return entry.get("value") if isinstance(entry, dict) else None

if value("keyVaultPrivateEndpoint") is True:
    print(value("keyVaultSubnetPrefix") or json.load(open(template_path))["parameters"]["keyVaultSubnetPrefix"]["defaultValue"])
PY
  )"
fi

# One PASS, or one FAIL with a fix per finding plus the closing hint.
report() {
  local label="$1" errors="$2" hint="$3" line
  if [[ -z "$errors" ]]; then
    pass "$label"
    return
  fi
  fixes=()
  while IFS= read -r line; do fixes+=("$line"); done <<<"$errors"
  fail "$label" "${fixes[@]}" "$hint"
}

vnet_json="$work_dir/vnet.json"
vnet_location=""
if [[ -n "$vnet_prefix" ]]; then
  where="the new network"
  subnet_hint="pick a /27 inside $vnet_prefix, such as 10.0.250.0/27 inside 10.0.0.0/16"
else
  where="the network"
  subnet_hint="pick a /27 inside the address space that no subnet uses: az network vnet subnet list --ids $vnet_id --query '[].addressPrefix' --output tsv"
  az network vnet show --ids "$vnet_id" --output json >"$vnet_json" 2>/dev/null || true
fi
if [[ -z "$vnet_prefix" && ! -s "$vnet_json" ]]; then
  fail "virtual network $vnet_id is readable" \
    "check the resource id (az network vnet list --query '[].id' --output tsv) and that you have Network Contributor on it"
else
  # ipaddress does the CIDR arithmetic; the result is one line per finding.
  subnet_report="$(
    python3 - "$subnet_prefix" "$vault_prefix" "$vnet_prefix" "$vnet_json" "$where" <<'PY'
import ipaddress, json, sys

wanted, vault_text, space_text, vnet_path, where = sys.argv[1:6]

def parse(text, key):
    try:
        return ipaddress.ip_network(text, strict=True)
    except ValueError as error:
        print(f"{key}=not a valid CIDR ({error})")
        return None

if space_text:
    space = parse(space_text, "space-error")
    vnet = {"addressSpace": {"addressPrefixes": [space_text] if space else []}, "subnets": []}
else:
    vnet = json.load(open(vnet_path))
    print("location=" + vnet.get("location", ""))
spaces = [ipaddress.ip_network(p) for p in vnet.get("addressSpace", {}).get("addressPrefixes", [])]

def check(text, key, size, label):
    network = parse(text, key)
    if not network:
        return None
    if network.prefixlen > size:
        print(f"{key}=/{network.prefixlen} is smaller than the /{size} {label}")
    # An invalid new address space is its own finding.
    if (spaces or not space_text) and not any(network.subnet_of(s) for s in spaces if s.version == network.version):
        print(f"{key}=outside the address space " + ", ".join(str(s) for s in spaces) + f" of {where}")
    for existing in vnet.get("subnets", []):
        prefixes = existing.get("addressPrefixes") or []
        if existing.get("addressPrefix"):
            prefixes = [existing["addressPrefix"], *prefixes]
        for prefix in prefixes:
            other = ipaddress.ip_network(prefix)
            if other.version == network.version and network.overlaps(other):
                print(f"{key}=overlaps subnet {existing.get('name', '?')} ({other})")
    return network

subnet = check(wanted, "error", 27, "Container Apps needs")
if vault_text:
    vault = check(vault_text, "vault-error", 28, "the private endpoint subnet needs")
    if subnet and vault and vault.version == subnet.version and vault.overlaps(subnet):
        print(f"vault-error=overlaps the bridge subnet {subnet}")
PY
  )"
  vnet_location="$(printf '%s\n' "$subnet_report" | sed -n 's/^location=//p')"
  if [[ -n "$vnet_prefix" ]]; then
    report "network address space $vnet_prefix is a valid CIDR" \
      "$(printf '%s\n' "$subnet_report" | sed -n 's/^space-error=//p')" \
      "use a private range in CIDR notation that no network you peer with uses, such as 10.0.0.0/16"
  fi
  report "subnet $subnet_prefix is a free /27 inside $where" \
    "$(printf '%s\n' "$subnet_report" | sed -n 's/^error=//p')" "$subnet_hint"
  if [[ -n "$vault_prefix" ]]; then
    report "vault subnet $vault_prefix is a free /28 inside $where, clear of the bridge subnet" \
      "$(printf '%s\n' "$subnet_report" | sed -n 's/^vault-error=//p')" \
      "set keyVaultSubnetPrefix in $parameters_file to a /28 inside the address space that no subnet, the bridge subnet included, uses"
  fi
fi

# 3. Region. The environment's subnet must be in the environment's region, so
# the deployment region is the network's region, full stop.
group_location="$(az group show --name "$resource_group" --query location --output tsv 2>/dev/null || true)"
if [[ -z "$location" ]]; then
  location="${group_location:-$vnet_location}"
fi
if [[ -n "$vnet_prefix" ]]; then
  # The network is created in --location, so the only region constraint is
  # that Container Apps environments exist there. Display names are compared
  # lower-cased without spaces: "West Europe" is westeurope.
  app_regions="$(az provider show --namespace Microsoft.App --query "resourceTypes[?resourceType=='managedEnvironments'].locations[]" --output tsv 2>/dev/null || true)"
  wanted_region="$(printf '%s' "$location" | tr -d ' ' | tr '[:upper:]' '[:lower:]')"
  if [[ -z "$app_regions" ]]; then
    fail "Container Apps environments are offered in $location" \
      "could not read the Microsoft.App regions; check them by hand: az provider show --namespace Microsoft.App --query \"resourceTypes[?resourceType=='managedEnvironments'].locations\""
  elif printf '%s\n' "$app_regions" | tr -d ' ' | tr '[:upper:]' '[:lower:]' | grep -qxF -- "$wanted_region"; then
    pass "Container Apps environments are offered in $location"
  else
    fail "Container Apps environments are offered in $location" \
      "pick a region from: az provider show --namespace Microsoft.App --query \"resourceTypes[?resourceType=='managedEnvironments'].locations\" --output tsv"
  fi
elif [[ -z "$vnet_location" ]]; then
  fail "deployment region matches the network's region" \
    "fix the network check above first"
elif [[ "$location" == "$vnet_location" ]]; then
  pass "deployment region $location matches the network's region"
else
  fail "deployment region $location matches the network's region $vnet_location" \
    "deploy into $vnet_location: the bridge environment must sit in the same region as its subnet" \
    "if $resource_group already exists elsewhere, create a resource group in $vnet_location for the bridge"
fi

# 4. what-if. Azure Policy denials (Key Vault network rules, purge
# protection) and missing rights on the network's resource group show here.
region_hint="${vnet_location:-<region>}"
[[ -z "$vnet_prefix" ]] || region_hint="$location"
if [[ -z "$group_location" ]]; then
  fail "what-if deployment against infra/main.json" \
    "the resource group does not exist yet; create it and rerun: az group create --name $resource_group --location $region_hint"
else
  whatif_args=(--resource-group "$resource_group" --template-file "$template")
  if [[ -n "$parameters_file" ]]; then
    whatif_args+=(--parameters "@$parameters_file")
  else
    # Placeholders: nothing is deployed, so the image and address only have to
    # satisfy the template's own guards (one address, a pinned image or the
    # rehearsal-only override). The image comes from the release defaults.
    whatif_args+=(--parameters "@$project_root/infra/main.parameters.json")
    whatif_args+=(--parameters 'allowedAddresses=["https://preflight.invalid"]' allowUnpinnedImage=true)
  fi
  if [[ -n "$vnet_prefix" ]]; then
    whatif_args+=(--parameters networkMode=new "vnetAddressPrefix=$vnet_prefix" "location=$location" "bridgeSubnetPrefix=$subnet_prefix" --no-pretty-print --output none)
  else
    whatif_args+=(--parameters "virtualNetworkResourceId=$vnet_id" "bridgeSubnetPrefix=$subnet_prefix" --no-pretty-print --output none)
  fi
  if whatif_output="$(az deployment group what-if "${whatif_args[@]}" 2>&1)"; then
    pass "what-if deployment against infra/main.json"
  else
    fixes=()
    while IFS= read -r line; do
      [[ -n "$line" ]] && fixes+=("$line")
    done < <(printf '%s\n' "$whatif_output" | grep -iE 'error|denied|policy|authorization|invalid' | head -5)
    if printf '%s' "$whatif_output" | grep -qi 'RequestDisallowedByPolicy'; then
      fixes+=("an Azure Policy assignment denies a resource; ask for a policy exemption on $resource_group (CHECKLIST.md, step 1)")
    fi
    [[ ${#fixes[@]} -gt 0 ]] || fixes+=("rerun by hand to see the full error: az deployment group what-if ${whatif_args[*]}")
    fail "what-if deployment against infra/main.json" "${fixes[@]}"
  fi
fi

# 5. A soft-deleted vault from an earlier install. The vault name derives from
# the subscription, the resource group and baseName, so a reinstall into a
# group with the same name collides with it 30 s into the deployment.
check_deleted_vault() {
  local base_name deleted_json="$work_dir/deleted-vaults.json" found
  base_name="$(
    python3 - "$template" "${parameters_file:-$project_root/infra/main.parameters.json}" <<'PY'
import json, sys

base_name = json.load(open(sys.argv[1]))["parameters"]["baseName"]["defaultValue"]
try:
    value = json.load(open(sys.argv[2]))["parameters"]["baseName"]["value"]
    base_name = value if isinstance(value, str) else base_name
except (OSError, ValueError, KeyError, TypeError):
    pass  # what-if reports an unreadable parameters file itself
print(base_name)
PY
  )"
  if ! az keyvault list-deleted --resource-type vault --output json >"$deleted_json" 2>/dev/null; then
    fail "no soft-deleted Key Vault blocks the vault name" \
      "az keyvault list-deleted failed; listing deleted vaults needs Microsoft.KeyVault/locations/deletedVaults/read on the subscription"
    return
  fi
  # One line per match: name, region, and whether purge protection holds it.
  found="$(
    python3 - "$resource_group" "$base_name" "$deleted_json" <<'PY'
import json, re, sys

group, base_name = sys.argv[1].lower(), sys.argv[2]
deleted = json.loads(open(sys.argv[3]).read() or "[]")
name = re.compile(re.escape(base_name) + "-[a-z0-9]+")
for vault in deleted:
    props = vault.get("properties", {})
    parts = props.get("vaultId", "").split("/")
    vault_group = parts[4].lower() if len(parts) > 4 else ""
    if vault_group == group and name.fullmatch(vault.get("name", "")):
        protected = "protected" if props.get("purgeProtectionEnabled") else "purgeable"
        print(vault["name"], props.get("location", ""), protected, props.get("scheduledPurgeDate", ""))
PY
  )"
  if [[ -z "$found" ]]; then
    pass "no soft-deleted Key Vault blocks the vault name"
    return
  fi
  local name region protection purge_date
  read -r name region protection purge_date <<<"$found"
  if [[ "$protection" == "purgeable" ]]; then
    fail "Key Vault name $name is free (an earlier install left it soft-deleted)" \
      "az keyvault purge --name $name --location $region" \
      "purging needs Microsoft.KeyVault/locations/deletedVaults/purge/action on the subscription (Contributor or Owner there, or a custom role with that action)"
  else
    fail "Key Vault name $name is free (an earlier install left it soft-deleted with purge protection)" \
      "nobody can purge it; Azure purges it on $purge_date" \
      "until then, deploy with a different baseName or into a resource group with a different name"
  fi
}
check_deleted_vault

# 6. bridgectl.py install stores the wizard as a Template Spec in the group; the CLI
# path needs no such right, so a missing one is a WARN.
check_template_spec_rights() {
  local group_id permissions="$work_dir/permissions.json" missing
  if [[ -z "$group_location" ]]; then
    warn "you may create the installer's Template Spec in $resource_group" \
      "the resource group does not exist yet; create it and rerun (see the what-if check above)"
    return
  fi
  group_id="$(az group show --name "$resource_group" --query id --output tsv 2>/dev/null || true)"
  if [[ -z "$group_id" ]] || ! az rest --method get --url "https://management.azure.com${group_id}/providers/Microsoft.Authorization/permissions?api-version=2022-04-01" --output json >"$permissions" 2>/dev/null; then
    warn "you may create the installer's Template Spec in $resource_group" \
      "could not read your permissions on the group; check them by hand: az role assignment list --assignee <you> --resource-group $resource_group --include-inherited"
    return
  fi
  # A permission entry grants an action when one of its actions matches and
  # none of its notActions does; Azure compares case-insensitively.
  missing="$(
    python3 - "$permissions" <<'PY'
import fnmatch, json, sys

wanted = ["Microsoft.Resources/templateSpecs/write", "Microsoft.Resources/templateSpecs/versions/write"]
entries = json.load(open(sys.argv[1])).get("value", [])

def matches(action, patterns):
    return any(fnmatch.fnmatchcase(action.lower(), pattern.lower()) for pattern in patterns)

for action in wanted:
    if not any(matches(action, e.get("actions", [])) and not matches(action, e.get("notActions", [])) for e in entries):
        print(action)
PY
  )"
  if [[ -z "$missing" ]]; then
    pass "you may create the installer's Template Spec in $resource_group"
  else
    warn "you may create the installer's Template Spec in $resource_group (missing: $(printf '%s' "$missing" | tr '\n' ' '))" \
      "bridgectl.py install needs Contributor (or Template Spec Contributor) on $resource_group; ask for it, or have someone who holds it run install"
  fi
}
check_template_spec_rights

if [[ "$failures" -gt 0 ]]; then
  printf '\n%d check(s) failed. Fix them before deploying.\n' "$failures" >&2
  exit 1
fi
if [[ -z "$from_install" ]]; then
  printf '\nAll checks passed. Next: ./bridgectl.py install -g %s, or the what-if in CHECKLIST.md to deploy from the CLI.\n' "$resource_group"
fi
