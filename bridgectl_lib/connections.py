"""connect and connections."""

import shlex
from urllib.parse import urlsplit

from . import (
    addresses,
    allowlist,
    azure,
    containerapp,
    database_credentials,
    discovery,
    logins,
    prompts,
    uninstall,
)
from .constants import IDENTITY_SCOPES_ENV_NAME
from .errors import BridgectlError, fail, read_section

CONNECTION_TYPES = ("https", "entra-api", "rdp", "azure-files", "windows-share", "mysql", "key-vault-login")

QUOVY_STEPS = {
    "https": "In Quovy, add the integration that uses this address (Settings > Integrations > Add, for a custom MCP "
    "server with Connection 'Through a bridge in your network') and pick this bridge.",
    "entra-api": "In Entra, assign the bridge identity (client id under 'bridgectl.py connections') an app role of "
    "the API's app registration, then add the integration in Quovy with Connection 'Through a bridge in your network'.",
    "rdp": "In Quovy, set up the Windows desktop under Settings > Remote desktops on this bridge.",
    "azure-files": "In Quovy, add it under Settings > Integrations > Add > Azure Files and pick this bridge.",
    "windows-share": "In Quovy, add a Windows file share integration with the share's UNC path and pick this bridge.",
    "mysql": "In Quovy, add it under Settings > Integrations > MySQL with this bridge, the host, port and database.",
    "key-vault-login": "Quovy's side (choosing 'Kept in your Key Vault' for a login) is not released yet.",
}


def value(args, name, question):
    given = getattr(args, name)
    return given.strip() if given else prompts.ask_line(question, f"--{name.replace('_', '-')}")


def typed_address(raw, scheme, prefix=None):
    """The canonical address, refused before any change when it is not the scheme this type connects."""
    text = raw.strip()
    if prefix and "://" not in text:
        text = f"{prefix}://{text}"
    address = addresses.canonical_address(text)
    if address.split(":", 1)[0] not in scheme:
        fail(f"{address} is not a {' or '.join(scheme)} address. Pass the address this connection type reaches.")
    return address


def kv_login_step(args, vault, secret):
    """Store the password (asked hidden by store-login), or only grant one already stored."""
    vault, secret = logins.checked_key_vault_names(vault, secret)
    return vault, secret, ["grant-secret" if args.login_stored else "store-login", "--vault", vault, "--secret", secret]


ADDRESS_TYPES = {
    "https": ("Address the bridge may reach (https://host[/path]): ", ("https", "http"), None),
    "rdp": ("Windows machine (host or host:port): ", ("rdp",), "rdp"),
}


def plan(args, record):
    """(steps, address, notes, after): command lines to run before and after 'allow add <address>', and what to print."""
    kind = args.type
    if kind in ADDRESS_TYPES:
        question, scheme, prefix = ADDRESS_TYPES[kind]
        return [], typed_address(value(args, "address", question), scheme, prefix), [], []
    if kind == "entra-api":
        address = typed_address(value(args, "address", "API address (https://host[/path]): "), ("https", "http"))
        parts = urlsplit(address)
        origin = allowlist.scope_origin(f"{parts.scheme}://{parts.netloc}")
        scope = value(args, "scope", "Scope (<Application ID URI>/.default): ")
        if problem := allowlist.scope_problem(scope):
            fail(f"{problem}. Nothing was changed.")
        return [], address, [], [["identity-scope", "add", origin, "--scope", scope]]
    if kind == "azure-files":
        account = value(args, "account", "Storage account name (not its URL): ").lower()
        share = value(args, "share", "File share (share or share/folder): ").strip("/")
        if not share:
            fail("Name the file share: a whole storage account is not connected this way.")
        grant = ["grant-storage", "--account", account, "--share", share.split("/", 1)[0], *(["--write"] if args.write else [])]
        return [grant], typed_address(f"https://{account}.file.core.windows.net/{share}", ("https",)), [], []
    if kind == "key-vault-login":
        vault, secret, step = kv_login_step(args, value(args, "vault", "Key Vault name: "), value(args, "secret", "Secret name: "))
        if f"kv://{vault}/{secret}" in logins.smb_password_secrets(record):
            fail(f"kv://{vault}/{secret} holds a file server password, which the bridge never reads as a login. Name another secret.")
        return [step], f"kv://{vault}/{secret}", [], []
    if kind == "windows-share":
        server = logins.smb_server(value(args, "server", "File server (smb://server): "))
        share = value(args, "share", "Share (share or share/folder): ").strip("/")
        address = typed_address(f"{server}/{share}", ("smb",))
        user = value(args, "user", "Account the bridge signs in as (DOMAIN\\user): ")
        vault, secret, step = kv_login_step(args, value(args, "vault", "Key Vault holding its password: "), value(args, "secret", "Secret name: "))
        login = {"user": user, "passwordSecret": f"kv://{vault}/{secret}"}
        if login["passwordSecret"] in {addresses.canonical_address(a) for a in addresses.allowed_addresses(record)}:
            fail(f"{login['passwordSecret']} is on the allowlist, so Quovy could read a file server password kept there. Name another secret.")
        held = {logins.smb_server(key): item for key, item in logins.smb_logins(record).items()}
        steps = [step]
        if held.get(server) != login:
            steps.append(["smb-login", server, "--user", user, "--secret", login["passwordSecret"]])
        notes = [] if args.login_stored else [
            f"store-login's 'allow add kv://{vault}/{secret}' hint does not apply here: a file server password stays off the allowlist."
        ]
        return steps, address, notes, []
    server = database_credentials.database_server(value(args, "server", "Database server (mysql://host[:port]): "))
    database = value(args, "database", "Database name: ").strip("/")
    if not database:
        fail("Name the database: a whole MySQL server is not connected this way.")
    address = typed_address(f"{server}/{database}", ("mysql",))
    if args.sign_in == "identity":
        client_id = record["identityClientId"] or "<the bridge identity's client id>"
        return [], address, [
            (
                "Signing in with the bridge's managed identity needs bridge 0.6.1 or later and a database user for it, "
                f"created as the server's Entra admin: CREATE AADUSER '<user>' IDENTIFIED BY '{client_id}';"
            )
        ], []
    if not args.login_stored:
        return [["set-database-credentials", server]], address, [], []
    held = database_credentials.held_credentials(record, containerapp.app_secrets(azure.access_token(args.subscription), record))
    if server not in held:
        fail(
            f"The bridge holds no credentials for {server}. Run without --login-stored, or "
            "'bridgectl.py set-database-credentials --reuse' first if a failed run stored them in Key Vault."
        )
    return [], address, [], []


def cmd_connect(args, run_command):
    """Run the existing commands for one connection in order; each step is a bridgectl.py line the customer can re-run."""
    record = discovery.installation(args.subscription, args.resource_group)
    steps, address, notes, after = plan(args, record)
    allow = ["allow", "add", address, *(["--releases-file", args.releases_file] if args.releases_file else [])]
    steps = [*steps, [*allow, *(["--yes"] if args.yes else [])], *after]
    target = ["-g", record["resourceGroup"], *(["--subscription", args.subscription] if args.subscription else [])]
    lines = [shlex.join(["./bridgectl.py", *step]) for step in steps]
    print(f"Connecting {args.type} through {record['name']} in {record['resourceGroup']}, in {len(steps)} step(s):")
    for number, line in enumerate(lines, start=1):
        print(f"  {number}. {line}")
    if args.dry_run:
        print("Dry run: nothing was changed.")
        return
    for number, (step, line) in enumerate(zip(steps, lines), start=1):
        print(f"\nStep {number}/{len(steps)}: {line}")
        try:
            run_command([*step, *target])
        except BridgectlError as error:
            done = f"Steps 1 to {number - 1} finished. " if number > 1 else ""
            error.next_step = (
                f"{done}Fix this, then run the same 'connect' again, with --login-stored if a step already "
                f"stored a password (store-login and set-database-credentials say so), so it is not asked for again. "
                f"{error.next_step or ''}"
            ).strip()
            raise
    for note in notes:
        print(f"\n{note}")
    print(f"\n{QUOVY_STEPS[args.type]}")


def identity_scopes(record):
    item = record["env"].get(IDENTITY_SCOPES_ENV_NAME, {})
    if "secretRef" in item:
        return [f"held in the container app secret '{item['secretRef']}', not shown here"]
    scopes = allowlist.stored_scopes(record)
    if scopes is None:
        return [f"{IDENTITY_SCOPES_ENV_NAME} is not a JSON object: {item.get('value', '')}"]
    return [f"{origin} signed for {audience}" for origin, audience in scopes.items()] or [
        "none (Azure Storage and Microsoft Graph need no entry)"
    ]


def role_grants(subscription, record):
    if not record["identityId"]:
        return ["no user-assigned identity"]
    identity = {"id": record["identityId"], "name": record["identityId"].rsplit("/", 1)[-1]}
    grants, unread = uninstall.held_assignments(subscription, [identity])
    if unread:
        return [f"could not read the identity's role assignments: {unread[0]}"]
    return [f"{grant['role']} on {grant['scope']}" for grant in grants] or ["none"]


def section(title, lines):
    for index, line in enumerate(lines):
        print(f"{title if index == 0 else '':<17}{line}")


def cmd_connections(args):
    record = discovery.installation(args.subscription, args.resource_group)
    print(f"Bridge           {record['name']} in {record['resourceGroup']}")
    section(
        "Identity",
        [f"client id {record['identityClientId'] or '?'}, principal id {record['identityPrincipalId'] or '?'}",
         "(the ids a MySQL AADUSER or an Entra app role assignment names)"],
    )
    section("Allowed", addresses.allowed_addresses(record) or ["none: the bridge refuses to start until 'allow add' gives it one"])
    section("Databases", [database_credentials.database_state(args.subscription, record)])
    servers, problem = read_section("the file server logins", lambda: logins.smb_logins(record))
    section(
        "File servers",
        [problem] if problem else
        [f"{server} as {login.get('user', '?')}, password in {login.get('passwordSecret', 'the setting itself')}"
         for server, login in servers.items() if isinstance(login, dict)] or ["none; smb-login adds one"],
    )
    section("Key Vault logins", logins.login_state(args.subscription, record))
    section("Identity scopes", identity_scopes(record))
    grants, problem = read_section("the identity's role assignments", lambda: role_grants(args.subscription, record))
    section("Role grants", [problem] if problem else grants)
