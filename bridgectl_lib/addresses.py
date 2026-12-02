"""The env.ts address grammar, and the addresses BRIDGE_ALLOWED_ORIGINS holds."""

import re
import urllib.parse

from .constants import (
    ADDRESS_FORMS,
    ALLOWED_ENV_NAME,
    DATABASE_PORTS,
    HOST_RE,
    HTTP_PORTS,
    KEY_VAULT_NAME_RE,
    KEY_VAULT_SECRET_RE,
    KV_ADDRESS_RE,
    RDP_PORT,
    SMB_ADDRESS_RE,
    SMB_BAD_NAME_RE,
    SMB_PORT,
)
from .errors import fail


def safe_path(path):
    if "\\" in path or "//" in path:
        return False
    for segment in path.split("/"):
        if not segment:
            continue
        if segment in (".", ".."):
            return False
        decoded = urllib.parse.unquote(segment)
        if decoded in (".", "..") or "/" in decoded or "\\" in decoded:
            return False
    return True


def canonical_address(raw):
    """The canonical form of one allowlist entry, or why the bridge would refuse it."""
    value = raw.strip()

    def refuse(why):
        fail(f"'{value}' is not an address the bridge understands: {why}. Use {ADDRESS_FORMS}.")

    if not value:
        refuse("it is empty")
    if value.lower().startswith("smb:"):
        return smb_address(value) or refuse(
            'a file share address is smb://server[:port]/share[/folder], with no "..", ".", '
            "user name, empty folder or character Windows refuses in a name"
        )
    if value.lower().startswith("kv:"):
        match = KV_ADDRESS_RE.match(value)
        if not match:
            refuse("a Key Vault address is kv://vault/secret, one exact secret with no version, path or query")
        vault, secret = (part.strip().lower() for part in match.groups())
        why = key_vault_name_problem(vault) or key_vault_secret_problem(secret)
        if why:
            refuse(why)
        return f"kv://{vault}/{secret}"
    parts = urllib.parse.urlsplit(value)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if parts.username or parts.password:
        refuse("it must not carry a user name or password")
    if parts.query or parts.fragment:
        refuse("it must not carry a query string or fragment")
    if not host or not HOST_RE.match(host):
        refuse("the host must be a DNS name or IPv4 address")
    try:
        port = parts.port
    except ValueError:
        port = 0
    if port == 0:
        refuse("the port must be a number from 1 to 65535")
    if scheme == "rdp":
        if parts.path not in ("", "/"):
            refuse("a remote desktop address takes no path")
        return f"rdp://{host}:{port or RDP_PORT}"
    if scheme in DATABASE_PORTS:
        database = parts.path.removeprefix("/")
        if "/" in database:
            refuse("a database address takes at most one path segment, the database name")
        suffix = f"/{database}" if database else ""
        return f"{scheme}://{host}:{port or DATABASE_PORTS[scheme]}{suffix}"
    if scheme in HTTP_PORTS:
        if not safe_path(parts.path):
            refuse('its path contains "..", ".", an empty segment, an encoded slash or a backslash')
        origin = f"{scheme}://{host}" + (f":{port}" if port and port != HTTP_PORTS[scheme] else "")
        return origin + parts.path.rstrip("/")
    refuse(f"'{scheme or '(none)'}://' is not a scheme the bridge supports")


def smb_address(value):
    """Canonical smb://server:port/share[/folder...], as packages/types bridgeSmbAddress writes it, or None."""
    match = SMB_ADDRESS_RE.match(value.strip())
    if not match:
        return None
    server = match.group(1).lower()
    port = int(match.group(2)) if match.group(2) else SMB_PORT
    if not HOST_RE.match(server) or not 1 <= port <= 65535:
        return None
    names = []
    for part in match.group(3).removesuffix("/").split("/"):
        # decodeURIComponent throws on a stray % or bytes that are not UTF-8; unquote would pass them.
        if re.search(r"%(?![0-9a-fA-F]{2})", part):
            return None
        try:
            name = urllib.parse.unquote(part, errors="strict")
        except UnicodeDecodeError:
            return None
        if name in ("", ".", "..") or SMB_BAD_NAME_RE.search(name):
            return None
        names.append(urllib.parse.quote(name.lower(), safe="-_.!~*'()"))
    return f"smb://{server}:{port}/" + "/".join(names)


def key_vault_name_problem(vault):
    if not KEY_VAULT_NAME_RE.match(vault) or "--" in vault:
        return (
            f"the vault name '{vault}' must be 3 to 24 letters, digits and hyphens, start with a "
            "letter, end with a letter or digit, and have no '--'"
        )
    return None


def key_vault_secret_problem(secret):
    if not KEY_VAULT_SECRET_RE.match(secret):
        return f"the secret name '{secret}' must be 1 to 127 letters, digits and hyphens: one exact name, no wildcard"
    return None


def http_covers(broad, narrow):
    """Whether canonical http(s) entry `broad` lets through every path `narrow` does, as env.ts
    isHttpUrlAllowed matches: same origin, then a whole-segment path prefix."""
    return broad.startswith(("http://", "https://")) and url_encoded(narrow).startswith(f"{url_encoded(broad)}/")


def url_encoded(entry):
    """The entry as the bridge's new URL() holds its path: a space or non-ASCII letter percent-encoded,
    an existing %XX kept, so `site photos` and `site%20photos` compare equal."""
    return urllib.parse.quote(entry, safe=":/%!$&'()*+,;=@[]^|")


def bare_storage_account(entry):
    """Whether the entry is an Azure Files account with no share, which the bridge then reads in full."""
    return entry.startswith("https://") and entry.endswith(".file.core.windows.net")


def allowed_addresses(record):
    value = record["env"].get(ALLOWED_ENV_NAME, {}).get("value", "")
    return [item.strip() for item in value.split(",") if item.strip()]
