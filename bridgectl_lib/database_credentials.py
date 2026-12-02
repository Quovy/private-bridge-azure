"""set-database-credentials."""

import json

from . import addresses, azure, containerapp, discovery, prompts, vault
from .constants import (
    APP_SECRET_NAME,
    DATABASE_APP_SECRET_NAME,
    DATABASE_ENV_NAME,
    DATABASE_VAULT_SECRET_NAME,
    DATABASE_VERSION_ENV_NAME,
)
from .errors import BridgectlError, fail


def database_server(raw):
    """The canonical mysql://host:port a credential is keyed by, as env.ts keys it."""
    address = addresses.canonical_address(raw)
    if not address.startswith("mysql://") or address.count("/") > 2:
        fail(
            f"Credentials are held per database server: use mysql://host[:port] without a "
            f"database name (got '{raw.strip()}')."
        )
    return address


def held_credentials(record, secrets):
    """The credentials the bridge holds now, keyed by canonical server address.

    Read through listSecrets, which returns a Key Vault reference's value too,
    so merging needs no Key Vault data-plane role and works behind the vault's
    private endpoint.
    """
    item = record["env"].get(DATABASE_ENV_NAME)
    if not item:
        return {}
    if "secretRef" in item:
        raw = next((s.get("value") for s in secrets if s.get("name") == item["secretRef"]), None)
        if raw is None:
            fail(
                f"{DATABASE_ENV_NAME} refers to the secret '{item['secretRef']}', which the "
                "container app does not have. Remove that reference, then run this again."
            )
    else:
        raw = item.get("value", "")
    try:
        data = json.loads(raw or "{}")
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict) or not all(isinstance(v, dict) for v in data.values()):
        fail(
            f"The bridge's {DATABASE_ENV_NAME} is not a JSON object of credentials keyed by "
            "address, so it cannot be merged. Fix or remove it on the container app, then run this again."
        )
    return {database_server(address): value for address, value in data.items()}


def read_database_login(server, prompt=None):
    prompt = prompt or prompts.hidden
    user = prompt(f"Database user for {server} (input is hidden): ").strip()
    password = prompt("Password for that user (input is hidden): ")
    if not user or not password:
        fail("A database user and a password are both needed. Nothing was changed.")
    return user, password


def attach_database_credentials_body(record, vault_name, version, secrets):
    """One PATCH that points the bridge at the stored credentials; a parked
    container keeps its sleep command and scale."""
    container = containerapp.restated_container(
        record,
        {
            DATABASE_ENV_NAME: {"name": DATABASE_ENV_NAME, "secretRef": DATABASE_APP_SECRET_NAME},
            # Changing only a secret makes no new revision, so the bridge would
            # keep the old value; the version forces one that reads the new one.
            DATABASE_VERSION_ENV_NAME: {"name": DATABASE_VERSION_ENV_NAME, "value": version},
        },
    )
    body = containerapp.containers_body(record, container)
    # A secret set by hand for this variable is replaced by the Key Vault one.
    replaced = record["env"].get(DATABASE_ENV_NAME, {}).get("secretRef")
    dropped = {DATABASE_APP_SECRET_NAME} | ({replaced} - {APP_SECRET_NAME, None})
    secrets = [s for s in secrets if s.get("name") not in dropped]
    secrets.append(containerapp.vault_secret_ref(record, vault_name, DATABASE_APP_SECRET_NAME, DATABASE_VAULT_SECRET_NAME))
    body["tags"] = containerapp.app_tags_for(record, database_credentials_stored=True)
    body["properties"]["configuration"] = {"secrets": secrets}
    return body


def unattached_vault_version(token, record, vault_name, retry):
    """Version of credentials stored in Key Vault that the bridge does not run on yet, else None.

    A run whose PATCH failed leaves them there; storing again from what the app holds would drop them.
    """
    stored = vault.secret_metadata(token, record, vault_name, DATABASE_VAULT_SECRET_NAME)
    if stored is None:
        return None
    version = vault.secret_version(stored, retry=retry)
    referenced = record["env"].get(DATABASE_ENV_NAME, {}).get("secretRef") == DATABASE_APP_SECRET_NAME
    # A redeploy sets no version variable; the unversioned reference then runs the latest.
    attached = record["env"].get(DATABASE_VERSION_ENV_NAME, {}).get("value")
    return None if referenced and attached in (None, version) else version


def attach(token, record, vault_name, version):
    containerapp.patch_container_app(
        token, record, lambda fresh: attach_database_credentials_body(fresh, vault_name, version, containerapp.app_secrets(token, fresh))
    )


def cmd_set_database_credentials(args):
    if args.reuse and (args.address or args.remove):
        fail("--reuse attaches what Key Vault already holds: run it without an address or --remove.")
    if not args.reuse and not args.address:
        fail("Name the database server: 'bridgectl.py set-database-credentials mysql://host[:port]', or use --reuse.")
    server = None if args.reuse else database_server(args.address)
    record = discovery.installation(args.subscription, args.resource_group)
    discovery.require_identity(record)
    discovery.replicas_from_tag(record)
    vault_name = discovery.vault_for(args.subscription, record)
    token = azure.access_token(args.subscription)
    retry = vault.rerun(record, args.subscription, "set-database-credentials --reuse")
    if args.reuse:
        version = vault.stored_key_version(
            token,
            record,
            vault_name,
            DATABASE_VAULT_SECRET_NAME,
            retry,
            "Run 'bridgectl.py set-database-credentials mysql://host[:port]' without --reuse.",
        )
        attach(token, record, vault_name, version)
        print(f"Attached the credentials stored in Key Vault {vault_name} (secret version {version}).")
        print(containerapp.restart_note(record))
        return
    if (pending := unattached_vault_version(token, record, vault_name, retry)) is not None:
        fail(
            f"Key Vault {vault_name} already holds database credentials (secret version {pending}) that the bridge "
            f"does not run on yet, probably from a run whose last step failed. Storing now would replace them. Run "
            f"'{retry}' to attach them, then run this command again. If the bridge's {DATABASE_ENV_NAME} was set by "
            f"hand on purpose, delete {DATABASE_VAULT_SECRET_NAME} in Key Vault {vault_name} instead: --reuse would "
            "replace what it holds."
        )
    secrets = containerapp.app_secrets(token, record)
    held = held_credentials(record, secrets)
    if args.remove:
        if server not in held:
            listed = ", ".join(sorted(held)) or "(none)"
            fail(f"No credentials are held for {server}, so there is nothing to remove. Held now: {listed}. Pass one of those exactly.")
        del held[server]
    else:
        user, password = read_database_login(server)
        # Keep a tls setting made by hand; the bridge defaults it to true.
        held[server] = {"user": user, "password": password, **{k: v for k, v in held.get(server, {}).items() if k == "tls"}}
        del password
    version = vault.store_secret(
        token,
        record,
        vault_name,
        DATABASE_VAULT_SECRET_NAME,
        json.dumps(held, separators=(",", ":")),
        "Quovy private bridge database credentials",
        retry,
    )
    with vault.after_stored("The database credentials", vault_name, version, retry):
        attach(token, record, vault_name, version)
    verb = f"Removed the credentials for {server}" if args.remove else f"Stored the credentials for {server}"
    print(f"{verb} in Key Vault {vault_name} (secret version {version}).")
    print(f"The bridge holds credentials for {len(held)} database server(s): {', '.join(sorted(held)) or '(none)'}.")
    if args.remove and held == {}:
        print("Earlier secret versions keep the old values; delete them in Key Vault if they must go.")
    allowed = [addresses.canonical_address(address) for address in addresses.allowed_addresses(record)]
    if not args.remove and not any(a == server or a.startswith(server + "/") for a in allowed):
        print(f"{server} is not on the allowlist yet: run 'bridgectl.py allow add {server}/<database>'.")
    print(containerapp.restart_note(record))


def database_state(subscription, record):
    if DATABASE_ENV_NAME not in record["env"]:
        return "no database credentials; set-database-credentials stores them"
    try:
        held = held_credentials(record, containerapp.app_secrets(azure.access_token(subscription), record))
    except BridgectlError as error:
        return f"{DATABASE_ENV_NAME} is set, but its addresses could not be read: {error}"
    addresses = ", ".join(sorted(held)) or "none"
    if record["databaseCredentialsStoredTag"] != "true":
        return (
            f"credentials for {addresses}, set outside bridgectl: a redeploy drops them. Run "
            "set-database-credentials for any one of them to move them all into Key Vault"
        )
    return f"credentials in Key Vault for {addresses}"
