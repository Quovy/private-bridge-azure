"""sentinel set / status / clear."""

from . import allowlist, azure, containerapp, discovery, storage
from .constants import (
    MONITORING_METRICS_PUBLISHER_ROLE,
    SENTINEL_DCR_ID_ENV_NAME,
    SENTINEL_DCR_ID_RE,
    SENTINEL_DCR_RESOURCE_ID_RE,
    SENTINEL_DEFAULT_STREAM,
    SENTINEL_ENDPOINT_ENV_NAME,
    SENTINEL_ENDPOINT_RE,
    SENTINEL_MIN_BRIDGE_VERSION,
    SENTINEL_STREAM_ENV_NAME,
    SENTINEL_STREAM_RE,
)
from .errors import fail

SENTINEL_ENV_NAMES = (SENTINEL_ENDPOINT_ENV_NAME, SENTINEL_DCR_ID_ENV_NAME, SENTINEL_STREAM_ENV_NAME)


def parse_sentinel_endpoint(value):
    cleaned = (value or "").strip()
    if not SENTINEL_ENDPOINT_RE.fullmatch(cleaned):
        fail(
            f"'{value}' is not a valid Azure Monitor Logs Ingestion endpoint. "
            "Use https://<host>.monitor.azure.com (for example https://dce-quovy-xxxx.eastus2-1.ingest.monitor.azure.com)."
        )
    return cleaned.rstrip("/")


def parse_sentinel_dcr_id(value):
    cleaned = (value or "").strip()
    if not SENTINEL_DCR_ID_RE.fullmatch(cleaned):
        fail(
            f"'{value}' is not a valid Data Collection Rule immutable ID. "
            "Use dcr-<32 lowercase hex characters>."
        )
    return cleaned


def parse_sentinel_stream(value):
    cleaned = (value or "").strip()
    if not SENTINEL_STREAM_RE.fullmatch(cleaned):
        fail(
            f"'{value}' is not a valid Sentinel custom stream name. "
            f"Use Custom-<name>_CL (default {SENTINEL_DEFAULT_STREAM})."
        )
    return cleaned


def parse_dcr_resource_id(value):
    cleaned = (value or "").strip()
    match = SENTINEL_DCR_RESOURCE_ID_RE.fullmatch(cleaned)
    if not match:
        fail(
            f"'{value}' is not a Data Collection Rule resource ID. "
            "Use /subscriptions/<id>/resourceGroups/<group>/providers/Microsoft.Insights/dataCollectionRules/<name>."
        )
    return cleaned, match.group(1), match.group(2)


def sentinel_config(record):
    """Return (endpoint, dcr_id, stream) from the running container's env."""
    env = record["env"]
    return (
        env.get(SENTINEL_ENDPOINT_ENV_NAME, {}).get("value", ""),
        env.get(SENTINEL_DCR_ID_ENV_NAME, {}).get("value", ""),
        env.get(SENTINEL_STREAM_ENV_NAME, {}).get("value", ""),
    )


def sentinel_env(env, endpoint="", dcr_id="", stream=""):
    """Return container env with BRIDGE_SENTINEL_* set together or removed together."""
    kept = [dict(item) for item in env if item.get("name") not in SENTINEL_ENV_NAMES]
    if endpoint and dcr_id:
        kept.extend([
            {"name": SENTINEL_ENDPOINT_ENV_NAME, "value": endpoint},
            {"name": SENTINEL_DCR_ID_ENV_NAME, "value": dcr_id},
            {"name": SENTINEL_STREAM_ENV_NAME, "value": stream or SENTINEL_DEFAULT_STREAM},
        ])
    return kept


def _patch_sentinel_env(args, record, endpoint="", dcr_id="", stream=""):
    def body(fresh):
        return containerapp.containers_body(
            fresh,
            dict(fresh["container"], env=sentinel_env(fresh["container"].get("env", []), endpoint, dcr_id, stream)),
        )

    containerapp.patch_container_app(azure.access_token(args.subscription), record, body)


def cmd_sentinel(args):
    if args.action in ("status", "clear"):
        if args.endpoint or args.dcr_id or args.stream or args.yes:
            fail(f"'sentinel {args.action}' takes only an optional --dcr-resource-id.")
        endpoint = dcr_id = stream = ""
    else:
        if not args.endpoint or not args.dcr_id:
            fail("'sentinel set' requires both --endpoint <https://...monitor.azure.com> and --dcr-id <dcr-...>.")
        endpoint = parse_sentinel_endpoint(args.endpoint)
        dcr_id = parse_sentinel_dcr_id(args.dcr_id)
        stream = parse_sentinel_stream(args.stream or SENTINEL_DEFAULT_STREAM)

    dcr_info = parse_dcr_resource_id(args.dcr_resource_id) if args.dcr_resource_id else None
    record = discovery.installation(args.subscription, args.resource_group)

    if args.action == "status":
        _print_status(record, dcr_info)
        return
    if args.action == "clear":
        _clear_sentinel(args, record, dcr_info)
        return

    if not args.yes:
        required = ".".join(str(part) for part in SENTINEL_MIN_BRIDGE_VERSION)
        problem = allowlist.bridge_version_problem(
            args,
            record,
            SENTINEL_MIN_BRIDGE_VERSION,
            unknown_why=(
                f"whether it supports Sentinel audit export (needs bridge {required}+). "
                "Upgrade first ('bridgectl.py upgrade') or pass --yes if this image supports it."
            ),
            old_why=(
                f"predates Sentinel audit export (needs bridge {required}+). "
                "Upgrade first ('bridgectl.py upgrade') or pass --yes to override."
            ),
        )
        if problem:
            fail(f"{problem} Nothing was changed.")

    role_note = _ensure_dcr_role(record, dcr_info)
    unchanged = sentinel_config(record) == (endpoint, dcr_id, stream)
    if not unchanged:
        _patch_sentinel_env(args, record, endpoint, dcr_id, stream)
    header = (
        f"Sentinel audit export on {record['name']} is already configured with those values:"
        if unchanged
        else f"Configured Sentinel audit export on {record['name']}:"
    )
    print(header)
    print(f"  Endpoint   {endpoint}")
    print(f"  DCR ID     {dcr_id}")
    print(f"  Stream     {stream}")
    print(f"  DCR role   {role_note}")
    if not unchanged:
        print(containerapp.restart_note(record))


def _ensure_dcr_role(record, dcr_info):
    if not dcr_info:
        principal = record["identityPrincipalId"] or "<bridge managed identity>"
        return (
            f"skipped (no --dcr-resource-id given). Ensure a SOC admin grants '{MONITORING_METRICS_PUBLISHER_ROLE}' "
            f"on the DCR to principal {principal}."
        )
    dcr_id, dcr_sub, dcr_name = dcr_info
    principal = storage.identity_principal_id(record)
    if storage.role_assignment_ids(dcr_sub, principal, MONITORING_METRICS_PUBLISHER_ROLE, dcr_id):
        return f"already holds '{MONITORING_METRICS_PUBLISHER_ROLE}' on {dcr_name}"
    storage.create_role_assignment(dcr_sub, principal, MONITORING_METRICS_PUBLISHER_ROLE, dcr_id)
    return f"granted '{MONITORING_METRICS_PUBLISHER_ROLE}' on {dcr_name} (role assignments take a few minutes to apply)"


def _print_status(record, dcr_info):
    endpoint, dcr_id, stream = sentinel_config(record)
    if not endpoint and not dcr_id and not stream:
        print("Sentinel export  not configured")
    elif endpoint and dcr_id:
        print("Sentinel export  enabled")
        print(f"Endpoint         {endpoint}")
        print(f"DCR immutable ID {dcr_id}")
        print(f"Stream           {stream or SENTINEL_DEFAULT_STREAM}")
    else:
        print("Sentinel export  partially configured (set both BRIDGE_SENTINEL_ENDPOINT and BRIDGE_SENTINEL_DCR_ID)")
        if endpoint:
            print(f"Endpoint         {endpoint}")
        if dcr_id:
            print(f"DCR immutable ID {dcr_id}")
        if stream:
            print(f"Stream           {stream}")
    if record["identityPrincipalId"]:
        print(f"Identity         {record['identityPrincipalId']}")
    if dcr_info:
        dcr_res_id, dcr_sub, dcr_name = dcr_info
        principal = storage.identity_principal_id(record)
        held = bool(storage.role_assignment_ids(dcr_sub, principal, MONITORING_METRICS_PUBLISHER_ROLE, dcr_res_id))
        state = f"granted on {dcr_name}" if held else f"not granted on {dcr_name}"
        print(f"DCR role         {MONITORING_METRICS_PUBLISHER_ROLE}: {state}")


def _clear_sentinel(args, record, dcr_info):
    endpoint, dcr_id, stream = sentinel_config(record)
    removed_env = bool(endpoint or dcr_id or stream)
    if removed_env:
        _patch_sentinel_env(args, record)
        print(f"Cleared Sentinel audit export environment variables on {record['name']}.")
    else:
        print(f"Sentinel audit export is already not configured on {record['name']}.")

    if dcr_info:
        dcr_res_id, dcr_sub, dcr_name = dcr_info
        principal = storage.identity_principal_id(record)
        ids = storage.role_assignment_ids(dcr_sub, principal, MONITORING_METRICS_PUBLISHER_ROLE, dcr_res_id)
        if ids:
            azure.run_az(
                [
                    "role",
                    "assignment",
                    "delete",
                    *azure.subscription_args(dcr_sub),
                    "--ids",
                    *ids,
                    "--only-show-errors",
                    "--output",
                    "none",
                ]
            )
            print(f"Removed '{MONITORING_METRICS_PUBLISHER_ROLE}' on {dcr_name}.")
        else:
            print(f"No '{MONITORING_METRICS_PUBLISHER_ROLE}' assignment found on {dcr_name}.")
    else:
        print(
            f"Note: any '{MONITORING_METRICS_PUBLISHER_ROLE}' role assignment on your Data Collection Rule "
            "was left in place. Pass --dcr-resource-id <id> to remove it, or remove it in Azure."
        )

    if removed_env:
        print(containerapp.restart_note(record))
