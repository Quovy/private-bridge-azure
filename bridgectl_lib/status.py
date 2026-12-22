"""list and status."""

from . import (
    addresses,
    azure,
    containerapp,
    database_credentials,
    datadog_sidecar,
    discovery,
    logins,
    release_catalog,
    release_import,
    sentinel,
    vault,
    workspace_logs,
)
from .constants import (
    DEFAULT_HEALTH_PORT,
    HEALTH_ENV_NAME,
    HEALTH_PATH,
    KEY_VERSION_ENV_NAME,
    LOG_LINES,
    QUOVY_REMINDER,
    SENTINEL_DEFAULT_STREAM,
)
from .errors import BridgectlError, read_section


def cmd_list(args):
    records = discovery.discover(args.subscription, args.resource_group)
    print(f"{'RESOURCE GROUP':<32} {'APP':<22} {'REPLICAS':<10} {'KEY':<22} IMAGE")
    for record in sorted(records, key=lambda r: r["resourceGroup"]):
        stored = record["keyStoredTag"] == "true"
        key = (
            "stored, attached"
            if stored and record["keyAttached"]
            else "stored, detached"
            if stored
            else "not stored"
        )
        replicas = f"{record['minReplicas']}-{record['maxReplicas']} (want {record['replicasTag'] or '?'})"
        print(
            f"{record['resourceGroup']:<32} {record['name']:<22} {replicas:<10} "
            f"{key:<22} {release_catalog.image_digest(record['image'])}"
        )


def key_version_state(subscription, record):
    version = record["env"].get(KEY_VERSION_ENV_NAME, {}).get("value")
    if version:
        return f"secret version {version}"
    # redeploy passes keyStored without the key, so the template sets no BRIDGE_KEY_VERSION;
    # the unversioned Key Vault reference resolves the latest version.
    try:
        token = azure.access_token(subscription)
        response = azure.arm_request(token, "GET", vault.secret_url(record, discovery.vault_for(subscription, record)))
    except BridgectlError:
        return "secret version ? (the latest in Key Vault; it could not be read)"
    version = (response.get("properties", {}).get("secretUriWithVersion") or "?").rsplit("/", 1)[-1]
    return f"secret version {version} (the latest in Key Vault; set-key --reuse records it on the app)"


def cmd_status(args):
    record = discovery.installation(args.subscription, args.resource_group)
    print(f"Bridge           {record['name']} in {record['resourceGroup']}")
    print(f"Status           {record['runningStatus'] or '?'} (revision {record['latestRevision'] or '?'})")
    print(f"State            {install_state(record)}")
    print(
        f"Replicas         min {record['minReplicas']} / max {record['maxReplicas']} "
        f"(deployed with replicas={record['replicasTag'] or '?'})"
    )
    print(f"Image            {record['image']}")
    if record["keyAttached"]:
        print(f"Key              {key_version_state(args.subscription, record)}")
    print(f"Health           {health_state(record)}")
    print(f"Allowed          {allowed_state(record)}")
    print(f"Databases        {database_credentials.database_state(args.subscription, record)}")
    for index, line in enumerate(logins.login_state(args.subscription, record)):
        print(f"{'Key Vault logins' if index == 0 else '':<17}{line}")
    print(f"Datadog          {datadog_sidecar.datadog_state(record)}")
    print(f"Sentinel         {sentinel_state(record)}")
    for index, line in enumerate(release_import.release_import_state(args.subscription, record)):
        print(f"{'Release import' if index == 0 else '':<17}{line}")
    replicas, problem = read_section(
        "the replica list",
        lambda: azure.az_json(
            "containerapp",
            "replica",
            "list",
            *azure.subscription_args(args.subscription),
            "--resource-group",
            record["resourceGroup"],
            "--name",
            record["name"],
            "--query",
            "[].{name:name,state:properties.runningState,restarts:properties.containers[0].restartCount}",
        )
        or [],
    )
    print(f"\nRunning replicas\n  {problem}" if problem else f"\nRunning replicas ({len(replicas)})")
    for replica in replicas or []:
        restarts = replica.get("restarts")
        restarts = "" if restarts is None else f" restarts {restarts}"
        print(f"  {replica.get('state', '?'):<12} {replica.get('name', '')}{restarts}")
    print(f"\nLast {LOG_LINES} bridge log lines")
    log_lines, problem = read_section(
        "the bridge logs", lambda: workspace_logs.workspace_log_lines(args.subscription, record, LOG_LINES, bridge_only=True)
    )
    for line in [problem] if problem else log_lines:
        print(f"  {line}")
    print(f"\n{QUOVY_REMINDER}")


def allowed_state(record):
    current = addresses.allowed_addresses(record)
    if not current:
        return "none (idle until 'bridgectl.py allow add' or 'bridgectl.py connect' adds a target)"
    return f"{len(current)} address(es) (run 'bridgectl.py allow list' to view)"


def sentinel_state(record):
    endpoint, dcr_id, stream = sentinel.sentinel_config(record)
    if endpoint and dcr_id:
        return f"enabled ({endpoint}, {dcr_id}, stream {stream or SENTINEL_DEFAULT_STREAM})"
    if endpoint or dcr_id or stream:
        return "partially configured (run 'bridgectl.py sentinel status')"
    return "off"


def health_state(record):
    port = containerapp.health_port(record)
    if port is None:
        return (
            "off: no liveness probe. With bridge 0.7.0 or later, turn it on with "
            f"'bridgectl.py redeploy --health-port {DEFAULT_HEALTH_PORT}'"
        )
    probed = any(
        p.get("type") == "Liveness" and (p.get("httpGet") or {}).get("port") == port
        for p in record["container"].get("probes") or []
    )
    if probed:
        return (
            f"liveness probe on port {port} {HEALTH_PATH}: the platform restarts a bridge about 6.5 minutes "
            "after it loses Quovy; restarts are counted per replica below"
        )
    if record["keyAttached"]:
        return f"{HEALTH_ENV_NAME}={port} is set but no probe uses it; run set-key --reuse to add it"
    return f"port {port} {HEALTH_PATH}; set-key adds the liveness probe when it starts the bridge"


def install_state(record):
    if record["keyStoredTag"] != "true":
        return "parked: no key is stored, so the container sleeps and scales to zero until set-key runs"
    if not record["keyAttached"]:
        return "parked after a redeploy: the key is stored but not attached; run set-key --reuse"
    if record["minReplicas"] in (0, None):
        return "stopped: the key is attached but the app is scaled to zero; run set-key --reuse to restore the replica count"
    return f"running on the stored key with {record['minReplicas']} replica(s)"
