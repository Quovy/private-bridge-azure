"""The argument parser and main()."""

import argparse
import os
import sys

from . import (
    allowlist,
    azure,
    connections,
    database_credentials,
    datadog_sidecar,
    images,
    keys,
    logins,
    placeholders,
    preflight_check,
    redeployment,
    release_import,
    sentinel,
    status,
    storage,
    template_spec,
    uninstall,
    upgrade,
    workspace_logs,
)
from .constants import (
    ADDRESS_FORMS,
    DATADOG_DEFAULT_SITE,
    DATADOG_SITES,
    DEFAULT_HEALTH_PORT,
)
from .errors import BridgectlError

DEBUG_ENV = "BRIDGECTL_DEBUG"


def port_number(text):
    if not text.isdigit() or int(text) > 65535:
        raise argparse.ArgumentTypeError(f"'{text}' is not a port: use 1 to 65535, or 0 for none")
    return int(text)


def add_signature_flags(parser):
    signature = parser.add_mutually_exclusive_group()
    signature.add_argument(
        "--skip-signature",
        action="store_true",
        help="Go ahead without cosign checking the signature, which is otherwise required whenever the signing "
        "identity is known. Prints a warning; check the copy yourself before deploying.",
    )
    signature.add_argument(
        "--require-signature",
        action="store_true",
        help="Also fail when no signing identity is known (an unlisted digest without --signing-identity), "
        "instead of printing that the copy is unverified.",
    )


def build_parser():
    parser = argparse.ArgumentParser(
        prog="bridgectl.py", description="Operate a Quovy Private Bridge installed in Azure."
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--resource-group",
        "-g",
        help="Resource group holding the bridge. Required when one subscription has more than one.",
    )
    common.add_argument(
        "--subscription",
        default=os.environ.get("AZURE_SUBSCRIPTION_ID"),
        help="Azure subscription holding the bridge. Defaults to your active az subscription.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    def add(name, handler, help_text):
        subparser = subparsers.add_parser(name, help=help_text, parents=[common])
        subparser.set_defaults(handler=handler, subparser=subparser)
        return subparser

    preflight = add("preflight", preflight_check.cmd_preflight, "Before deploying: check providers, the subnet, the region and a what-if, with the fix under each failure.")
    network = preflight.add_mutually_exclusive_group(required=True)
    network.add_argument("--vnet", help="Resource id of the existing virtual network the bridge subnet is created in (networkMode=existing).")
    network.add_argument("--vnet-prefix", help="Address space of the network the template creates, such as 10.0.0.0/16 (networkMode=new). Needs --location.")
    preflight.add_argument("--subnet", required=True, help="Free address range for the bridge subnet, a /27 such as 10.0.250.0/27.")
    preflight.add_argument("--location", help="Region to deploy into. Defaults to the network's region; required with --vnet-prefix.")
    preflight.add_argument("--parameters", help="Your deployment parameters file, used for the what-if instead of placeholders.")
    add("list", status.cmd_list, "List installed bridges: resource group, replicas, image and key state.")
    add("status", status.cmd_status, "Show one bridge's replicas, image and recent log lines.")
    set_key = add("set-key", keys.cmd_set_key, "Store the bridge key in Key Vault and start the bridge.")
    set_key.add_argument(
        "--reuse",
        action="store_true",
        help="Skip the prompt and re-attach the key already stored in Key Vault.",
    )
    database = add(
        "set-database-credentials",
        database_credentials.cmd_set_database_credentials,
        "Store a MySQL server's user and password in Key Vault for the bridge's password sign-in.",
    )
    database.add_argument("address", nargs="?", help="The database server, mysql://host[:port]; credentials are held per server.")
    database.add_argument("--remove", action="store_true", help="Drop this server's credentials instead of storing them.")
    database.add_argument(
        "--reuse", action="store_true", help="Skip the prompts and attach the credentials already stored in Key Vault."
    )
    install = add(
        "install",
        template_spec.cmd_install,
        "Check the deployment (preflight) and the release signature, and store the installer wizard as a Template Spec "
        "in --resource-group. The bridge pulls from Quovy's registry unless you pass --registry. Asks for whatever flag "
        "is missing when there is a choice.",
    )
    install.add_argument(
        "--registry",
        help="Opt-in, for a tenant that may not pull from outside: name of your Azure Container Registry (not its "
        "login server). The release is imported into it with a pull token from Quovy, and the bridge pulls from there.",
    )
    install.add_argument("--vnet", help="Resource id of the existing virtual network the bridge subnet is created in. Asked for when missing.")
    install.add_argument("--subnet", help="Free address range for the bridge subnet, a /27. Defaults to the first free /27 in --vnet.")
    install.add_argument("--token-name", help="With --registry: name of the pull token Quovy issued. Asked for when the image is not imported yet.")
    install.add_argument("--digest", help="Image digest, sha256:<64 hex>. Defaults to this release's entry in releases.json.")
    install.add_argument("--tag", help="Bridge version of --digest, such as 0.7.0. Required with --digest.")
    install.add_argument(
        "--signing-identity",
        help="Signing identity for cosign verify. Defaults to this release's entry in releases.json.",
    )
    add_signature_flags(install)
    import_image_parser = add(
        "import-image",
        images.cmd_import_image,
        "Copy the bridge image from Quovy's registry into your own registry with the pull token Quovy issued.",
    )
    import_image_parser.add_argument(
        "--registry", required=True, help="Name of your Azure Container Registry (not its login server)."
    )
    import_image_parser.add_argument(
        "--digest", required=True, help="Image digest from the release notes, sha256:<64 hex>."
    )
    import_image_parser.add_argument(
        "--token-name", help="Name of the pull token Quovy issued. Asked for when omitted."
    )
    import_image_parser.add_argument(
        "--tag", required=True, help="Bridge version from the release notes, such as 0.6.1; the digest is tagged with it in your registry."
    )
    import_image_parser.add_argument(
        "--agent-digest", help="Datadog agent digest from agentImage in releases.json, to import beside the bridge."
    )
    import_image_parser.add_argument(
        "--agent-tag", help="Datadog agent version from releases.json (agent), such as 7.84.6; tags --agent-digest."
    )
    import_image_parser.add_argument(
        "--signing-identity",
        help="Signing identity from the release notes; defaults to the releases.json entry pinning --digest. "
        "The imported copy is verified against it with cosign.",
    )
    add_signature_flags(import_image_parser)
    datadog = add(
        "set-datadog-key",
        datadog_sidecar.cmd_set_datadog_key,
        "Store a Datadog API key in Key Vault and run the metrics-only Datadog agent beside the bridge.",
    )
    datadog.add_argument("--reuse", action="store_true", help="Skip the prompt and re-attach the key already stored in Key Vault.")
    datadog.add_argument("--site", choices=DATADOG_SITES, help=f"Datadog site, such as datadoghq.eu. Defaults to the agent's current site, else {DATADOG_DEFAULT_SITE}.")
    datadog.add_argument("--remove", action="store_true", help="Stop the agent and send nothing to Datadog; the key stays in Key Vault.")
    datadog.add_argument("--version", help="Installer release X.Y.Z whose agent image to start. Defaults to the newest in this copy's releases.json, or on main when it does not list the installed bridge.")
    datadog.add_argument("--releases-file", help="The releases.json inside the newest release zip, for when GitHub cannot be read.")
    allow = add("allow", allowlist.cmd_allow, "List, add or remove the addresses the bridge may reach.")
    allow.add_argument("action", choices=["list", "add", "remove"])
    allow.add_argument("address", nargs="?", help=f"Required for add and remove: {ADDRESS_FORMS}.")
    allow.add_argument(
        "--yes",
        action="store_true",
        help="Allow removing the last address, which stops the bridge starting, adding a kv:// address without checking the installed release, or adding a path a broader entry already covers.",
    )
    allow.add_argument(
        "--releases-file",
        help="Local copy of releases.json, used to check that the installed bridge reads kv:// addresses.",
    )
    identity_scope = add(
        "identity-scope",
        allowlist.cmd_identity_scope,
        "List, add (or replace) or remove the Entra scope the bridge requests with its identity for an allowed server.",
    )
    identity_scope.add_argument("action", choices=["list", "add", "remove"])
    identity_scope.add_argument("origin", nargs="?", help="Required for add and remove: an allowed server, https://host[:port], no path.")
    identity_scope.add_argument("--scope", help="Required for add: <Application ID URI>/.default from the API's app registration.")
    logs = add("logs", workspace_logs.cmd_logs, "Print the bridge's raw log lines from the running replica, or Log Analytics when none runs.")
    logs.add_argument("--since", default="1h", help="How far back to read: a number followed by m, h or d. Default 1h.")
    upgrade_parser = add("upgrade", upgrade.cmd_upgrade, "Move the bridge to a release's image digest; nothing else changes.")
    upgrade_parser.add_argument("--version", help="Installer release X.Y.Z. Defaults to the latest release on main.")
    upgrade_parser.add_argument(
        "--releases-file",
        help="The releases.json inside the newest release zip, for when GitHub cannot be read.",
    )
    add_signature_flags(upgrade_parser)
    rotate = add("rotate", keys.cmd_rotate, "Store a key rotated in Quovy; today the same as set-key, with a warning.")
    rotate.set_defaults(reuse=False)
    grant = add("grant-storage", storage.cmd_grant_storage, "Give the bridge identity read access (or, with --write, write access) to a file share or blob container.")
    grant.add_argument("--account", required=True, help="Storage account name.")
    grant.add_argument("--share", help="Azure Files share name; grants on the whole account, the narrowest Azure allows.")
    grant.add_argument("--container", help="Blob container name; grants on that container only.")
    grant.add_argument(
        "--write",
        action="store_true",
        help="With --share: grant Storage File Data Privileged Contributor, so Quovy can write files. Account-wide.",
    )
    grant_secret_parser = add(
        "grant-secret",
        logins.cmd_grant_secret,
        "Give the bridge identity Key Vault Secrets User on one secret, or a whole vault, in your Key Vault.",
    )
    grant_secret_parser.add_argument("--vault", required=True, help="Name of your Key Vault (not its URL).")
    grant_secret_parser.add_argument("--secret", help="Secret name; grants on that secret only, the narrowest scope.")
    grant_secret_parser.add_argument(
        "--all-secrets", action="store_true", help="Grant on the whole vault: the bridge can read every secret in it."
    )
    store_login = add(
        "store-login",
        logins.cmd_store_login,
        "Store a desk or application password in your Key Vault at a hidden prompt, then grant the bridge that secret.",
    )
    store_login.add_argument("--vault", required=True, help="Name of your Key Vault (not its URL).")
    store_login.add_argument("--secret", required=True, help="Secret name to write; a new version if it exists.")
    smb_login = add(
        "smb-login",
        logins.cmd_smb_login,
        "Give the bridge the account it signs in to a Windows file server with; the password stays in your Key Vault.",
    )
    smb_login.add_argument("server", help="The file server, smb://server or smb://server:port.")
    smb_login.add_argument("--user", help="The account, such as CORP\\svc-quovy.")
    smb_login.add_argument("--secret", help="kv://<vault>/<secret> holding the account's password (store-login writes it).")
    smb_login.add_argument("--remove", action="store_true", help="Drop the login for this server.")
    connect = add(
        "connect",
        lambda args: connections.cmd_connect(args, main),
        "Add one connection after install: runs the existing commands it needs in order, asking for what is missing.",
    )
    connect.add_argument("type", choices=connections.CONNECTION_TYPES)
    connect.add_argument("--address", help="https, entra-api and rdp: the address the bridge may reach.")
    connect.add_argument("--scope", help="entra-api: <Application ID URI>/.default from the API's app registration.")
    connect.add_argument("--account", help="azure-files: the storage account name.")
    connect.add_argument("--share", help="azure-files and windows-share: share or share/folder.")
    connect.add_argument("--write", action="store_true", help="azure-files: also let Quovy write files (account-wide grant).")
    connect.add_argument("--server", help="windows-share: smb://server; mysql: mysql://host[:port].")
    connect.add_argument("--user", help="windows-share: the account the bridge signs in as, such as CORP\\svc-quovy.")
    connect.add_argument("--vault", help="windows-share and key-vault-login: your Key Vault name.")
    connect.add_argument("--secret", help="windows-share and key-vault-login: the secret holding the password.")
    connect.add_argument("--database", help="mysql: the database name.")
    connect.add_argument("--sign-in", choices=["password", "identity"], default="password", help="mysql: a stored password (default) or the bridge's managed identity.")
    connect.add_argument("--login-stored", action="store_true", help="The password is already stored: grant or reuse it instead of asking for it.")
    connect.add_argument("--releases-file", help="Local copy of releases.json, passed to 'allow add' to check that the bridge reads kv:// and smb:// addresses.")
    connect.add_argument("--yes", action="store_true", help="Passed to 'allow add': skip its release check and its covered-address refusal.")
    connect.add_argument("--dry-run", action="store_true", help="Print the steps and change nothing.")
    add("connections", connections.cmd_connections, "List what the bridge is connected to: addresses, logins, identity scopes and role grants.")
    redeploy = add("redeploy", redeployment.cmd_redeploy, "Re-run the release template with the installation's current parameters, after what-if.")
    redeploy.add_argument(
        "--health-port",
        type=port_number,
        metavar="PORT",
        help=f"Port for the /healthz liveness probe (bridge 0.7.0 or later), or 0 for none. Defaults to the installation's current setting; {DEFAULT_HEALTH_PORT} is the template default.",
    )
    redeploy.add_argument(
        "--datadog-agent",
        choices=("on", "off"),
        help="Run the metrics-only Datadog agent on the key Quovy sends, or not. Defaults to the installation's current setting.",
    )
    redeploy.add_argument(
        "--pull-token",
        action="store_true",
        help="Ask for a pull token Quovy issued: the deployment imports the release with it and adds (or keeps) the hourly release import job.",
    )
    redeploy.add_argument("--token-name", help="With --pull-token: the token name Quovy sent. Asked for when omitted.")
    redeploy.add_argument("--token-expires", help="With --pull-token: the token expiry date, YYYY-MM-DD. Asked for when omitted.")
    redeploy.add_argument(
        "--auto-upgrade",
        choices=("on", "off"),
        help="Let the release import job move the bridge onto each release it imports, or only import. Defaults to the current setting.",
    )
    pull_token = add(
        "set-pull-token",
        release_import.cmd_set_pull_token,
        "Store a new pull token from Quovy (a rotation) for the release import job, at a hidden prompt.",
    )
    pull_token.add_argument("--token-name", help="The token name Quovy sent. Asked for when omitted.")
    pull_token.add_argument("--token-expires", help="The token expiry date, YYYY-MM-DD. Asked for when omitted.")
    sentinel_cmd = add(
        "sentinel",
        sentinel.cmd_sentinel,
        "Configure, inspect or clear Microsoft Sentinel audit log export (DCR/DCE Logs Ingestion API).",
    )
    sentinel_cmd.add_argument("action", choices=("set", "status", "clear"))
    sentinel_cmd.add_argument(
        "--endpoint",
        help="For 'set': Data Collection Endpoint (DCE) or DCR Logs Ingestion URI (https://<host>.monitor.azure.com).",
    )
    sentinel_cmd.add_argument(
        "--dcr-id",
        help="For 'set': Data Collection Rule immutable ID (dcr-<32 lowercase hex characters>).",
    )
    sentinel_cmd.add_argument(
        "--stream",
        help="For 'set': Custom Logs Ingestion API stream name (default Custom-QuovyBridgeAudit_CL).",
    )
    sentinel_cmd.add_argument(
        "--dcr-resource-id",
        help="Optional Data Collection Rule resource ID. 'set' grants Monitoring Metrics Publisher on it; "
        "'status' checks the role; 'clear' removes it.",
    )
    sentinel_cmd.add_argument(
        "--releases-file",
        help="Path to a local releases.json instead of fetching from GitHub (for 'set' version check).",
    )
    sentinel_cmd.add_argument(
        "--yes",
        action="store_true",
        help="For 'set': skip the bridge version check.",
    )
    add("uninstall", uninstall.cmd_uninstall, "Delete everything the template created, after you type the resource group name.")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    placeholders.refuse_in_args(args.subparser, args)
    args.handler(args)


def unexpected(error):
    sent = (
        f"The last change sent to Azure was {azure.last_change} (check whether it completed); nothing after it was sent."
        if azure.last_change
        else "No change had been sent to Azure."
    )
    return (
        f"an unexpected error stopped the command ({type(error).__name__}: {error}). {sent} "
        f"Run the same command with {DEBUG_ENV}=1 set to print the traceback, and send it to Quovy with the command you ran."
    )


def run(command, argv=None):
    """Run a command's main; every failure ends in one 'Stopped:' line and an exit code, never a traceback."""
    azure.record_change(None)
    try:
        command(argv)
    except BridgectlError as error:
        print(f"\nStopped: {error}" + (f"\n{error.next_step}" if error.next_step else ""), file=sys.stderr)
        return error.exit_code
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
    except Exception as error:
        if os.environ.get(DEBUG_ENV) == "1":
            raise
        print(f"\nStopped: {unexpected(error)}", file=sys.stderr)
        return 1
    return 0
