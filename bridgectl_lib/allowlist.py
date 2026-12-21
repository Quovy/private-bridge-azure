"""allow: list, add to and remove from BRIDGE_ALLOWED_ORIGINS; identity-scope: BRIDGE_AZURE_IDENTITY_SCOPES."""

import json
import re
import urllib.parse

from . import addresses, azure, containerapp, discovery, logins, release_catalog
from .constants import (
    ADDRESS_FORMS,
    ALLOWED_ENV_NAME,
    EMPTY_ALLOWLIST_MIN_BRIDGE_VERSION,
    IDENTITY_SCOPES_ENV_NAME,
    KV_MIN_BRIDGE_VERSION,
    SMB_CREDENTIALS_ENV_NAME,
    SMB_MIN_BRIDGE_VERSION,
)
from .errors import BridgectlError, fail


def allowlist_body(record, allowed):
    """One PATCH that rewrites BRIDGE_ALLOWED_ORIGINS and nothing else; a parked
    container keeps its sleep command."""
    update = {ALLOWED_ENV_NAME: {"name": ALLOWED_ENV_NAME, "value": ",".join(allowed)}}
    return containerapp.containers_body(record, containerapp.restated_container(record, update))


def without_address(record, wanted):
    return [address for address in addresses.allowed_addresses(record) if addresses.canonical_address(address) != wanted]


def bridge_version_problem(args, record, minimum, unknown_why, old_why):
    """Why the installed release may not meet `minimum`, or None when releases.json proves it does."""
    digest = release_catalog.image_digest(record["image"])
    try:
        release = release_catalog.listed_release(digest, args.releases_file)
    except BridgectlError as error:
        return f"bridgectl could not read releases.json to check the installed bridge ({error})"
    if release is None:
        return f"the installed image {digest} is not a release in releases.json, so bridgectl cannot tell {unknown_why}"
    bridge = release.get("bridge", "")
    if not re.match(r"^\d+\.\d+\.\d+$", bridge) or release_catalog.parse_version(bridge) < minimum:
        return f"release {release.get('version', '?')} runs bridge {bridge or '?'}, which {old_why}"
    return None


def release_support_problem(args, record, scheme, minimum, what):
    """Why the installed release may not take a scheme:// address, or None when it can."""
    return bridge_version_problem(
        args,
        record,
        minimum,
        f"whether it reads {what}, and a bridge that does not refuses to start with a {scheme}:// address",
        f"does not read {what} and refuses to start with a {scheme}:// address",
    )


def empty_allowlist_problem(args, record):
    """Why the installed release may not start with an empty allowlist, or None when it can."""
    return bridge_version_problem(
        args,
        record,
        EMPTY_ALLOWLIST_MIN_BRIDGE_VERSION,
        "whether it starts with an empty allowlist, and an older bridge refuses to start with one",
        "refuses to start with an empty allowlist",
    )


# scheme: (first bridge that reads it, what it reads)
RELEASE_GATED_SCHEMES = {"kv": (KV_MIN_BRIDGE_VERSION, "Key Vault logins"), "smb": (SMB_MIN_BRIDGE_VERSION, "Windows file shares")}


def canonical_or_none(address):
    """`allow list` only reads, so an entry the grammar refuses is shown as stored rather than failing."""
    try:
        return addresses.canonical_address(address)
    except BridgectlError:
        return None


def list_note(entry, entries):
    """Why a listed entry does not scope the bridge the way it reads, or None."""
    if entry is None:
        return "not an address the bridge understands: it refuses to start until this is removed"
    broader = next((other for other in entries if other and addresses.http_covers(other, entry)), None)
    if broader:
        return f"narrows nothing: {broader} allows all of it"
    if addresses.bare_storage_account(entry):
        return "every file share in that storage account"
    return None


def widening_warnings(wanted, others):
    """What adding `wanted` opens beyond the entries it covers, or on a bare storage account."""
    narrower = [other for other in others if addresses.http_covers(wanted, other)]
    warnings = [
        f"Warning: {wanted} also allows every path outside {other}, which that entry limited the bridge to. "
        f"Remove {wanted} if only {other} should be reachable."
        for other in narrower
    ]
    if addresses.bare_storage_account(wanted) and not narrower:
        warnings.append(
            f"Warning: {wanted} lets the bridge list and read every file share in that storage account. "
            f"To limit it to one share, allow {wanted}/<share> instead and remove this entry."
        )
    return warnings


def cmd_allow(args):
    if args.action != "list":
        if not args.address:
            fail(f"'allow {args.action}' needs an address: {ADDRESS_FORMS}.")
        wanted = addresses.canonical_address(args.address)
    record = discovery.installation(args.subscription, args.resource_group)
    current = addresses.allowed_addresses(record)
    if args.action == "list":
        if not current:
            print(
                "No addresses are allowed. The bridge allows no targets until 'allow add' or 'connect' adds one "
                "(bridges older than 0.11.6 refuse to start without one)."
            )
        listed = [canonical_or_none(address) for address in current]
        for address, entry in zip(current, listed):
            note = list_note(entry, listed)
            print(f"{address}  ({note})" if note else address)
        return
    canonical = {address: addresses.canonical_address(address) for address in current}
    if args.action == "add":
        if wanted in canonical.values():
            print(f"{wanted} is already allowed. Nothing changed.")
            return
        if wanted.startswith("kv://") and wanted in logins.smb_password_secrets(record):
            fail(
                f"{wanted} holds a file server password in {SMB_CREDENTIALS_ENV_NAME}. The bridge refuses to start "
                "when Quovy could also read it as a login; store desk logins in their own secret."
            )
        broader = next((other for other in canonical.values() if addresses.http_covers(other, wanted)), None)
        if broader and not args.yes:
            fail(
                f"{wanted} was not added: {broader} already allows every path under it, so it would narrow nothing "
                f"and only restart the bridge. To limit the bridge to {wanted}, add it with --yes, then "
                f"'bridgectl.py allow remove {broader}'."
            )
        scheme = wanted.split(":", 1)[0]
        if scheme in RELEASE_GATED_SCHEMES and not args.yes:
            minimum, what = RELEASE_GATED_SCHEMES[scheme]
            problem = release_support_problem(args, record, scheme, minimum, what)
            if problem:
                fail(
                    f"{wanted} was not added: {problem}. Upgrade the bridge first with "
                    f"'bridgectl.py upgrade', or pass --yes if it already reads {what}."
                )
        containerapp.patch_container_app(
            azure.access_token(args.subscription),
            record,
            lambda fresh: allowlist_body(fresh, [*without_address(fresh, wanted), wanted]),
        )
        print(f"Allowed {wanted}. {len(current) + 1} address(es) are now allowed.")
        for warning in widening_warnings(wanted, canonical.values()):
            print(warning)
        print(containerapp.restart_note(record))
        if wanted.startswith("kv://"):
            vault, secret = wanted.removeprefix("kv://").split("/")
            print(f"The bridge also needs a grant to read it: 'bridgectl.py grant-secret --vault {vault} --secret {secret}'.")
        return
    remaining = without_address(record, wanted)
    if len(remaining) == len(current):
        listed = ", ".join(current) or "(none)"
        fail(f"{wanted} is not on the allowlist, so there is nothing to remove. Allowed now: {listed}. Pass one of those exactly.")
    if not remaining and not args.yes:
        problem = empty_allowlist_problem(args, record)
        if problem:
            fail(
                f"{wanted} is the last allowed address, and {problem}. Remove it only if you mean to "
                "take the bridge offline: re-run with --yes, upgrade first with 'bridgectl.py upgrade', "
                "or 'allow add' the replacement first."
            )
    orphaned = []
    containerapp.patch_container_app(azure.access_token(args.subscription), record, lambda fresh: removal_body(fresh, wanted, orphaned))
    if remaining:
        print(f"Removed {wanted}. {len(remaining)} address(es) remain allowed.")
    else:
        print(f"Removed {wanted}. The bridge now allows no targets until 'allow add' or 'connect' adds one.")
    for origin in orphaned:
        print(f"Also removed the identity scope for {origin}, since no allowed address is left under it.")
    print(containerapp.restart_note(record))


def removal_body(record, wanted, orphaned):
    """allowlist_body without `wanted`, also dropping (into `orphaned`) the identity scope of an origin no entry is
    left under: the bridge would start with it, but a later 'allow add' would sign requests with it unasked. An
    unreadable variable is left for identity-scope to report."""
    remaining = without_address(record, wanted)
    body = allowlist_body(record, remaining)
    scopes = stored_scopes(record) or {}
    before = [canonical_or_none(address) for address in addresses.allowed_addresses(record)]
    after = [canonical_or_none(address) for address in remaining]
    kept = {
        origin: scope for origin, scope in scopes.items() if origin_allowed(origin, after) or not origin_allowed(origin, before)
    }
    orphaned[:] = [origin for origin in scopes if origin not in kept]
    if orphaned:
        container = body["properties"]["template"]["containers"][0]
        container["env"] = scopes_env(container["env"], kept)
    return body


def stored_scopes(record):
    """BRIDGE_AZURE_IDENTITY_SCOPES as {origin: scope}, keys as the bridge normalises them; None when the
    bridge would refuse it."""
    value = record["env"].get(IDENTITY_SCOPES_ENV_NAME, {}).get("value", "")
    try:
        data = json.loads(value) if value.strip() else {}
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or not all(isinstance(scope, str) and scope for scope in data.values()):
        return None
    origins = {key: stored_origin(key) for key in data}
    if None in origins.values():
        return None
    return {origins[key]: scope for key, scope in data.items()}


def stored_origin(key):
    """A stored key as env.ts originOf reads it (any host new URL() takes, IPv6 included), or None when the bridge
    would refuse it; scope_origin is stricter because an origin the allowlist grammar refuses is never reached."""
    try:
        parts = urllib.parse.urlsplit(key.strip())
        port = parts.port
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
        return None
    if parts.query or parts.fragment or parts.path not in ("", "/"):
        return None
    scheme = parts.scheme.lower()
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    default = 443 if scheme == "https" else 80
    return f"{scheme}://{host}" + (f":{port}" if port and port != default else "")


def scope_origin(raw):
    """The origin env.ts originOf keys a scope by: http(s)://host[:port], no path."""
    address = addresses.canonical_address(raw)
    if not address.startswith(("http://", "https://")) or address.count("/") != 2:
        fail(
            f"'{raw.strip()}' is not an origin. A scope covers every path on one server: give "
            "https://host[:port] (or http://), with no path, as the server appears on the allowlist."
        )
    return address


def origin_allowed(origin, entries):
    return any(entry and (entry == origin or addresses.http_covers(origin, entry)) for entry in entries)


def scope_problem(scope):
    if SCOPE_RE.match(scope):
        return None
    return (
        f"'{scope}' is not a scope the bridge's identity can request. Write it as <Application ID URI>/.default, "
        "such as api://claims-api.example.com/.default, with the URI from the app registration's "
        "'Expose an API' page"
    )


# Managed identity tokens are client-credentials tokens, which Entra issues only for {resource}/.default.
SCOPE_RE = re.compile(r"^[^\s<>,\"]+/\.default$")


def scopes_env(env, scopes):
    """The container env with BRIDGE_AZURE_IDENTITY_SCOPES set to `scopes`, or left out when empty as the
    template leaves it."""
    kept = [dict(item) for item in env if item.get("name") != IDENTITY_SCOPES_ENV_NAME]
    if scopes:
        kept.append({"name": IDENTITY_SCOPES_ENV_NAME, "value": json.dumps(scopes, separators=(",", ":"))})
    return kept


def cmd_identity_scope(args):
    if args.action == "list" and args.origin:
        fail("'identity-scope list' takes no origin: it lists every scope.")
    if args.action != "add" and args.scope:
        fail(f"'identity-scope {args.action}' takes no --scope.")
    if args.action != "list":
        if not args.origin:
            fail(f"'identity-scope {args.action}' needs an origin: https://host[:port].")
        origin = scope_origin(args.origin)
    if args.action == "add":
        scope = (args.scope or "").strip()
        if not scope:
            fail("'identity-scope add' needs --scope <Application ID URI>/.default.")
        problem = scope_problem(scope)
        if problem:
            fail(f"{problem}. Nothing was changed.")
    record = discovery.installation(args.subscription, args.resource_group)
    scopes = stored_scopes(record)
    if scopes is None and args.action == "list":
        print(f"{record['env'][IDENTITY_SCOPES_ENV_NAME]['value']}  (not a JSON object of origin to scope: the bridge refuses to start; fix it in the portal)")
        return
    if scopes is None:
        fail(
            f"{IDENTITY_SCOPES_ENV_NAME} on {record['name']} is not a JSON object of origin to scope, so the bridge "
            "refuses to start and bridgectl cannot change it safely. Fix it in the portal first."
        )
    entries = [canonical_or_none(address) for address in addresses.allowed_addresses(record)]
    if args.action == "list":
        if not scopes:
            print("No identity scopes are set. The bridge signs requests with its identity only for Azure Storage and Microsoft Graph.")
        for listed, scope in scopes.items():
            note = "" if origin_allowed(listed, entries) else "  (not on the allowlist, so never used)"
            print(f"{listed}  {scope}{note}")
        return
    if args.action == "add":
        if not origin_allowed(origin, entries):
            fail(
                f"{origin} is not on the allowlist, so the bridge would never reach it. Allow it first: "
                f"'bridgectl.py allow add {origin}[/path]'."
            )
        if scopes.get(origin) == scope:
            print(f"{origin} already requests {scope}. Nothing changed.")
            return
    elif origin not in scopes:
        fail(f"{IDENTITY_SCOPES_ENV_NAME} holds no scope for {origin}. Scopes now: {', '.join(scopes) or '(none)'}. Pass one of those.")

    replaced = []

    def body(fresh):
        current = stored_scopes(fresh)
        if current is None:
            fail(f"{IDENTITY_SCOPES_ENV_NAME} on {record['name']} changed while this ran and is no longer a JSON object. Nothing was changed.")
        replaced[:] = [current.pop(origin)] if origin in current else []
        if args.action == "add":
            if not origin_allowed(origin, [canonical_or_none(address) for address in addresses.allowed_addresses(fresh)]):
                fail(f"{origin} left the allowlist while this ran. Nothing was changed.")
            current[origin] = scope
        return containerapp.containers_body(fresh, dict(fresh["container"], env=scopes_env(fresh["container"].get("env", []), current)))

    containerapp.patch_container_app(azure.access_token(args.subscription), record, body)
    if args.action == "remove":
        print(f"Removed the scope for {origin}. The bridge no longer signs requests to it with its identity.")
    else:
        print(f"Replaced {replaced[0]} with {scope} for {origin}." if replaced else f"The bridge now requests {scope} for {origin}.")
        principal = f" (principal id {record['identityPrincipalId']})" if record["identityPrincipalId"] else ""
        print(
            f"The API must accept the bridge's managed identity: in Entra, assign that identity{principal} an app role "
            "of the API's app registration."
        )
    print(containerapp.restart_note(record))
