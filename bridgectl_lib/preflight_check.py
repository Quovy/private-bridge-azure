"""preflight: runs scripts/preflight.sh, standalone and from install."""

import subprocess

from . import azure, constants
from .constants import PREFLIGHT_TIMEOUT_SECONDS
from .errors import fail


def cmd_preflight(args):
    if not args.resource_group:
        fail("preflight needs --resource-group: the group the bridge will be deployed into.")
    if args.vnet_prefix and not args.location:
        fail("preflight --vnet-prefix needs --location: a new network has no region to take it from.")
    run_preflight(
        args.resource_group,
        args.subnet,
        vnet=args.vnet,
        vnet_prefix=args.vnet_prefix,
        location=args.location,
        parameters=args.parameters,
        subscription=args.subscription,
    )


def run_preflight(resource_group, subnet, vnet=None, vnet_prefix=None, location=None, parameters=None, subscription=None, from_install=False):
    """Run the script and exit with its code when a check fails; its report is already on stdout."""
    if not constants.PREFLIGHT_PATH.exists():
        fail(
            f"{constants.PREFLIGHT_PATH} is missing. preflight ships as scripts/preflight.sh next to "
            "bridgectl.py in the release zip and in a checkout; run this command from one of those."
        )
    if subscription:
        require_selected_subscription(subscription)
    if vnet:
        command = [str(constants.PREFLIGHT_PATH), "-g", resource_group, "--vnet", vnet, "--subnet", subnet]
    else:
        command = [str(constants.PREFLIGHT_PATH), "-g", resource_group, "--vnet-prefix", vnet_prefix, "--subnet", subnet]
    if location:
        command += ["--location", location]
    if parameters:
        command += ["--parameters", parameters]
    if from_install:
        command.append("--from-install")
    # The script prints its own PASS/FAIL report, so stdout is inherited rather than captured.
    try:
        result = azure.run_process(command, PREFLIGHT_TIMEOUT_SECONDS, capture=False)
    except subprocess.TimeoutExpired:
        fail(
            f"preflight did not finish within {PREFLIGHT_TIMEOUT_SECONDS // 60} minutes and was stopped; it changes "
            f"nothing. {azure.AZ_CHECKS}, check your network, then run it again."
        )
    except OSError as error:
        fail(f"{constants.PREFLIGHT_PATH} could not be started ({error}). Run it with 'bash {constants.PREFLIGHT_PATH}' to see why.")
    if result.returncode:
        fail(
            f"preflight found a problem (exit {result.returncode}); nothing was created. Its report above marks "
            "each check FAIL with the fix: make those fixes, then run the command again."
        )


def require_selected_subscription(subscription):
    """preflight.sh runs az in the subscription 'az account set' selected; refuse to check a different one."""
    selected = azure.az_json("account", "show", "--query", "{id:id,name:name}") or {}
    if not selected.get("id"):
        fail("'az account show' names no subscription. Run 'az login', then run the command again.")
    if subscription.lower() not in (selected["id"].lower(), (selected.get("name") or "").lower()):
        fail(
            f"preflight checks the subscription selected in az ({selected['name']}), not --subscription {subscription}. "
            f"Run 'az account set --subscription {subscription}', then run the command again."
        )
