"""logs, and the Log Analytics queries status reuses."""

import datetime
import json
import re

from . import azure, discovery
from .constants import (
    CONTAINER_NAME,
    LIVE_LOG_TAIL,
    LOG_SETTING_NAME,
    SINCE_MINUTES,
    SINCE_RE,
)
from .errors import fail


def diagnostic_workspace_id(subscription, environment_id):
    """Resource id of the workspace the template's diagnostic setting sends logs to."""
    return azure.az_lookup(
        [
            "monitor",
            "diagnostic-settings",
            "show",
            *azure.subscription_args(subscription),
            "--name",
            LOG_SETTING_NAME,
            "--resource",
            environment_id,
            "--query",
            "workspaceId",
            "--only-show-errors",
            "--output",
            "tsv",
        ]
    )


def diagnostic_workspace(subscription, environment_id):
    """Customer id of the workspace the template's diagnostic setting sends logs to.
    The template's azure-monitor destination leaves appLogsConfiguration without one."""
    workspace_id = diagnostic_workspace_id(subscription, environment_id)
    if not workspace_id:
        return None
    # workspace_id may live in another subscription (for example a central Sentinel workspace),
    # so omit the bridge's --subscription and let --ids carry the workspace's own subscription.
    return azure.az_json("monitor", "log-analytics", "workspace", "show", "--ids", workspace_id, "--query", "customerId")


def workspace_log_lines(subscription, record, take, since=None, bridge_only=False):
    """Log lines from the Log Analytics workspace the environment writes to."""
    _, installed = azure.run_az(
        ["extension", "show", "--name", "log-analytics", "--only-show-errors", "--output", "none"],
        allow_failure=True,
    )
    if not installed:
        return ["(install the Azure CLI extension to read logs: az extension add --name log-analytics)"]
    workspace = azure.az_json(
        "containerapp",
        "env",
        "show",
        *azure.subscription_args(subscription),
        "--ids",
        record["environmentId"],
        "--query",
        "properties.appLogsConfiguration.logAnalyticsConfiguration.customerId",
    )
    if not workspace:
        workspace = diagnostic_workspace(subscription, record["environmentId"])
    if not workspace:
        return ["(this bridge's environment sends logs to no Log Analytics workspace)"]
    # Environments that log through diagnostic settings write ContainerAppConsoleLogs
    # (ContainerAppName, Log); older ones write the custom table with _CL/_s suffixes.
    # A fuzzy union over both reads whichever exists in this workspace.
    query = (
        "union isfuzzy=true ContainerAppConsoleLogs, ContainerAppConsoleLogs_CL "
        "| extend app = coalesce(column_ifexists('ContainerAppName', ''), column_ifexists('ContainerAppName_s', '')), "
        "line = coalesce(column_ifexists('Log', ''), column_ifexists('Log_s', '')) "
        f"| where app == '{record['name']}' "
    )
    if since:
        query += f"| where TimeGenerated > ago({since}m) "
    if bridge_only:
        query += "| where line contains 'bridge.' "
    query += f"| project TimeGenerated, Log = line | order by TimeGenerated desc | take {take}"
    rows = azure.az_json(
        "monitor",
        "log-analytics",
        "query",
        *azure.subscription_args(subscription),
        "--workspace",
        workspace,
        "--analytics-query",
        query,
    ) or []
    if not rows:
        what = "bridge.* lines" if bridge_only else "log lines"
        return [f"(no {what} yet; a parked bridge writes nothing, and new lines take a few minutes to appear)"]
    return [f"{row.get('TimeGenerated', '?')}  {row.get('Log', '')}" for row in reversed(rows)]


def parse_since(text):
    match = SINCE_RE.match(text.strip())
    if not match or int(match.group(1)) == 0:
        fail(f"--since must be a number followed by m, h or d, such as 30m, 1h or 2d (got '{text}').")
    return int(match.group(1)) * SINCE_MINUTES[match.group(2)]


def log_timestamp(text):
    # Container Apps writes seven fractional digits and a Z, which fromisoformat
    # does not take on every Python this may run on.
    text = re.sub(r"(\.\d{1,6})\d*", r"\1", text.strip()).replace("Z", "+00:00")
    try:
        stamp = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=datetime.UTC)


def live_log_lines(output, cutoff):
    lines = []
    for raw in output.splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            entry = json.loads(raw)
        except json.JSONDecodeError:
            lines.append(raw)
            continue
        stamp = log_timestamp(str(entry.get("TimeStamp", "")))
        if stamp is not None and stamp < cutoff:
            continue
        lines.append(f"{entry.get('TimeStamp', '?')}  {entry.get('Log', '')}")
    return lines


def cmd_logs(args):
    minutes = parse_since(args.since)
    record = discovery.installation(args.subscription, args.resource_group)
    cutoff = datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=minutes)
    output, ok = azure.run_az(
        [
            "containerapp",
            "logs",
            "show",
            *azure.subscription_args(args.subscription),
            "--resource-group",
            record["resourceGroup"],
            "--name",
            record["name"],
            "--container",
            CONTAINER_NAME,
            "--type",
            "console",
            "--follow",
            "false",
            "--tail",
            str(LIVE_LOG_TAIL),
            "--format",
            "json",
            "--only-show-errors",
        ],
        allow_failure=True,
    )
    lines = live_log_lines(output, cutoff) if ok else []
    if lines:
        for line in lines:
            print(line)
        return
    reason = "no replica is running" if not ok else f"the running replica printed nothing in the last {args.since}"
    print(f"({reason}; reading Log Analytics instead, where lines arrive a few minutes late)")
    for line in workspace_log_lines(args.subscription, record, LIVE_LOG_TAIL, since=minutes):
        print(line)
