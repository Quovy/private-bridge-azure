"""grant-secret, store-login and smb-login."""

import json

from . import addresses, azure, containerapp, discovery, prompts, storage
from . import vault as key_vault
from .constants import (
    ARM,
    CONTROL_RE,
    KEY_VAULT_SECRETS_ROLE,
    KEYVAULT_API_VERSION,
    LOGIN_CONTENT_TYPE,
    LOGIN_MAX_LENGTH,
    SMB_CREDENTIALS_ENV_NAME,
)
from .errors import BridgectlError, fail


def checked_key_vault_names(vault, secret=None):
    """Lowercased names, refused with the bridge's own rules before any Azure call."""
    vault = vault.strip().lower()
    secret = secret.strip().lower() if secret is not None else None
    why = addresses.key_vault_name_problem(vault) or (addresses.key_vault_secret_problem(secret) if secret is not None else None)
    if why:
        fail(f"That is not a Key Vault name the bridge accepts: {why}. Pass the names exactly as Key Vault shows them.")
    return vault, secret


def key_vault_id(subscription, vault):
    """Resource id of the customer's vault, refusing one the bridge's role cannot read."""
    args = [
        "keyvault",
        "show",
        *azure.subscription_args(subscription),
        "--name",
        vault,
        "--query",
        "{id:id,rbac:properties.enableRbacAuthorization}",
        "--only-show-errors",
        "--output",
        "json",
    ]
    output = azure.az_lookup(args)
    if not output:
        fail(
            f"No Key Vault named '{vault}' is visible in the current subscription. Pass the vault's "
            "name (not its URL), check 'az account show', and confirm you can read the vault."
        )
    info = azure.parse_json(output, args)
    # A role assignment means nothing to a vault that authorises with access policies.
    if not info.get("rbac"):
        fail(
            f"Key Vault {vault} uses access policies. Switch it to Azure role-based access control, "
            "or keep the login in a vault that uses it."
        )
    return info["id"]


def allowlist_hint(record, vault, secret):
    if secret is None:
        print(
            "The bridge reads only the secrets on its allowlist, one exact name each: "
            f"'bridgectl.py allow add kv://{vault}/<secret>' for every login it should read."
        )
        return
    address = f"kv://{vault}/{secret}"
    try:
        smb_password = address in smb_password_secrets(record)
    except BridgectlError:
        # A hint must not fail a grant that already succeeded; smb-login reports the unreadable value.
        smb_password = False
    if smb_password:
        print(f"{address} holds a file server password ({SMB_CREDENTIALS_ENV_NAME} names it): keep it off the allowlist.")
        return
    if address not in [addresses.canonical_address(a) for a in addresses.allowed_addresses(record)]:
        print(f"{address} is not on the allowlist yet: run 'bridgectl.py allow add {address}'.")


def grant_secret(subscription, record, vault, secret, vault_id=None):
    principal = storage.identity_principal_id(record)
    vault_id = vault_id or key_vault_id(subscription, vault)
    if secret is None:
        scope = vault_id
        note = f"on every secret in Key Vault {vault}"
    else:
        scope = f"{vault_id}/secrets/{secret}"
        note = f"on secret {secret} in Key Vault {vault} only"
    if storage.role_assignment_ids(subscription, principal, KEY_VAULT_SECRETS_ROLE, scope):
        print(f"The bridge identity already holds '{KEY_VAULT_SECRETS_ROLE}' {note}. Nothing changed.")
    else:
        storage.create_role_assignment(subscription, principal, KEY_VAULT_SECRETS_ROLE, scope)
        print(f"Granted '{KEY_VAULT_SECRETS_ROLE}' to the bridge identity {note}. Role assignments take a few minutes to apply.")
    if secret is None:
        print(
            f"The bridge can now read the value of every secret in {vault}, including ones added later; "
            "only its allowlist limits which ones it reads. Keep only Quovy logins in that vault, or "
            "grant per secret with --secret."
        )
    print(
        "To the bridge a missing secret and a missing grant look the same (Key Vault answers 403 to "
        "both), so if a read fails check the secret's name before the grant."
    )
    allowlist_hint(record, vault, secret)


def cmd_grant_secret(args):
    if bool(args.secret) == bool(args.all_secrets):
        fail("Pass exactly one of --secret <name> (that secret only) or --all-secrets (the whole vault).")
    vault, secret = checked_key_vault_names(args.vault, args.secret)
    record = discovery.installation(args.subscription, args.resource_group)
    grant_secret(args.subscription, record, vault, secret)


def read_login_password(address, prompt=None):
    prompt = prompt or prompts.hidden
    password = prompt(f"Password for {address} (input is hidden): ")
    if not password:
        fail("No password was entered. Nothing was changed.")
    if CONTROL_RE.search(password):
        fail("That password contains a line break or another control character, which the bridge refuses. Nothing was changed; enter it as typed at the sign-in screen.")
    # JavaScript counts UTF-16 code units, so a character outside the BMP counts twice there.
    if len(password.encode("utf-16-le")) // 2 > LOGIN_MAX_LENGTH:
        fail(f"That password is longer than {LOGIN_MAX_LENGTH} characters, which the bridge refuses. Nothing was changed.")
    return password


def cmd_store_login(args):
    vault, secret = checked_key_vault_names(args.vault, args.secret)
    record = discovery.installation(args.subscription, args.resource_group)
    storage.identity_principal_id(record)
    vault_id = key_vault_id(args.subscription, vault)
    address = f"kv://{vault}/{secret}"
    password = read_login_password(address)
    token = azure.access_token(args.subscription)
    url = f"{ARM}{vault_id}/secrets/{secret}?api-version={KEYVAULT_API_VERSION}"
    response = azure.arm_request(token, "PUT", url, key_vault.store_secret_body(password, LOGIN_CONTENT_TYPE))
    del password
    version = key_vault.secret_version(response, retry=f"bridgectl.py store-login --vault {vault} --secret {secret}")
    print(f"Stored the login as secret {secret} in Key Vault {vault} (secret version {version}).")
    retry = key_vault.rerun(record, args.subscription, f"grant-secret --vault {vault} --secret {secret}")
    with key_vault.after_stored(f"The login {secret}", vault, version, retry):
        grant_secret(args.subscription, record, vault, secret, vault_id)


def smb_server(raw):
    """Canonical smb://server:port of a file server, as BRIDGE_SMB_CREDENTIALS keys it, or fail."""
    value = raw.strip().removesuffix("/")
    address = addresses.smb_address(f"{value}/x") if value.lower().startswith("smb://") else None
    if not address or address.count("/") != 3:
        fail(f"'{raw.strip()}' is not a file server. Write it as smb://server or smb://server:port, with no share or user name.")
    return address.rsplit("/", 1)[0]


def smb_logins(record):
    value = record["env"].get(SMB_CREDENTIALS_ENV_NAME, {}).get("value", "")
    try:
        logins = json.loads(value) if value else {}
    except json.JSONDecodeError:
        logins = None
    if not isinstance(logins, dict):
        fail(f"{SMB_CREDENTIALS_ENV_NAME} on {record['name']} is not a JSON object, so bridgectl cannot change it safely. Fix it in the portal first.")
    return logins


def smb_password_secrets(record):
    return {
        addresses.canonical_address(login["passwordSecret"])
        for login in smb_logins(record).values()
        if isinstance(login, dict) and isinstance(login.get("passwordSecret"), str)
    }


def cmd_smb_login(args):
    server = smb_server(args.server)
    record = discovery.installation(args.subscription, args.resource_group)
    logins = {smb_server(key): value for key, value in smb_logins(record).items()}
    login = None
    if args.remove:
        if server not in logins:
            fail(f"{SMB_CREDENTIALS_ENV_NAME} holds no login for {server}. Logins now: {', '.join(logins) or '(none)'}. Pass one of those exactly.")
    else:
        if not args.user or not args.secret:
            fail("smb-login needs --user (the account, such as CORP\\svc-quovy) and --secret kv://<vault>/<secret> holding its password.")
        secret = addresses.canonical_address(args.secret)
        if not secret.startswith("kv://"):
            fail(f"--secret must be kv://<vault>/<secret>, the Key Vault secret holding the password, not {secret}.")
        # The bridge refuses to start when Quovy could also read the password as a login.
        if secret in {addresses.canonical_address(a) for a in addresses.allowed_addresses(record)}:
            fail(
                f"{secret} is on the allowlist, so Quovy could read the file server password. Remove it first: "
                f"'bridgectl.py allow remove {secret}'."
            )
        login = {"user": args.user.strip(), "passwordSecret": secret}
        if logins.get(server) == login:
            print(f"The bridge already signs in to {server} as {login['user']} with the password in {secret}. Nothing changed.")
            return

    def body(fresh):
        logins.clear()
        logins.update((smb_server(key), value) for key, value in smb_logins(fresh).items())
        logins.pop(server, None)
        if login:
            logins[server] = login
        env = {name: dict(item) for name, item in fresh["env"].items()}
        env.pop(SMB_CREDENTIALS_ENV_NAME, None)
        if logins:
            env[SMB_CREDENTIALS_ENV_NAME] = {"name": SMB_CREDENTIALS_ENV_NAME, "value": json.dumps(logins, separators=(",", ":"))}
        return containerapp.containers_body(fresh, dict(fresh["container"], env=list(env.values())))

    containerapp.patch_container_app(azure.access_token(args.subscription), record, body)
    if args.remove:
        print(f"Removed the login for {server}. {len(logins)} file server login(s) remain.")
    else:
        vault, name = secret.removeprefix("kv://").split("/")
        print(f"The bridge signs in to {server} as {args.user.strip()} with the password in {secret}.")
        print(f"If the password is not stored yet: 'bridgectl.py store-login --vault {vault} --secret {name}' (it also grants the bridge that secret).")
        print(f"Then allow the shares the bridge may read: 'bridgectl.py allow add {server}/<share>[/<folder>]'. Do not allow {secret} itself.")
    print(containerapp.restart_note(record))


def login_state(subscription, record):
    """One line per kv:// allowlist entry: whether the bridge identity may read it."""
    logins = [a for a in addresses.allowed_addresses(record) if a.lower().startswith("kv:")]
    if not logins:
        return ["no kv:// addresses; store-login and grant-secret set one up"]
    try:
        scopes = secrets_user_scopes(subscription, storage.identity_principal_id(record))
    except BridgectlError as error:
        return [f"{len(logins)} kv:// address(es); their grants could not be checked: {error}"]
    vault_ids = {}
    lines = []
    for address in logins:
        try:
            address = addresses.canonical_address(address)
            vault, secret = address.removeprefix("kv://").split("/")
            if vault not in vault_ids:
                vault_ids[vault] = key_vault_id(subscription, vault).lower()
            state = grant_state(scopes, vault_ids[vault], vault, secret)
        except BridgectlError as error:
            state = f"could not be checked: {error}"
        lines.append(f"{address}: {state}")
    return lines


def secrets_user_scopes(subscription, principal):
    """Every scope, lowercased, at which the identity holds the role, inherited ones included."""
    scopes = azure.az_json(
        "role",
        "assignment",
        "list",
        *azure.subscription_args(subscription),
        "--assignee",
        principal,
        "--role",
        KEY_VAULT_SECRETS_ROLE,
        "--all",
        "--include-inherited",
        "--query",
        "[].scope",
    ) or []
    return [scope.lower().rstrip("/") for scope in scopes]


def grant_state(scopes, vault_id, vault, secret):
    if f"{vault_id}/secrets/{secret}" in scopes:
        return f"'{KEY_VAULT_SECRETS_ROLE}' on the secret"
    if vault_id in scopes:
        return f"'{KEY_VAULT_SECRETS_ROLE}' on the whole vault"
    # A root assignment ("/") lowercases and strips to "".
    inherited = [scope for scope in scopes if vault_id.startswith(scope + "/")]
    if inherited:
        return f"'{KEY_VAULT_SECRETS_ROLE}' inherited from {max(inherited, key=len) or '/'}"
    return f"no grant, so the bridge gets a 403; run 'bridgectl.py grant-secret --vault {vault} --secret {secret}'"
