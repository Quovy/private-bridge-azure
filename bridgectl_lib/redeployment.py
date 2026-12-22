"""redeploy."""

import datetime
import json
import tempfile
from pathlib import Path

from . import (
    addresses,
    azure,
    constants,
    containerapp,
    datadog_sidecar,
    discovery,
    images,
    prompts,
    release_catalog,
    release_import,
    sentinel,
    workspace_logs,
)
from .constants import (
    DATABASE_ENV_NAME,
    DATADOG_BASE_TAGS,
    DATADOG_DEFAULT_SITE,
    DATADOG_QUOVY_TAG_HANDLES,
    IDENTITY_SCOPES_ENV_NAME,
    SENTINEL_DEFAULT_STREAM,
    SMB_CREDENTIALS_ENV_NAME,
)
from .errors import BridgectlError, fail


def last_bridge_deployment(subscription, resource_group):
    """The newest successful deployment in the group that produced a bridge."""
    deployments = azure.az_json(
        "deployment",
        "group",
        "list",
        *azure.subscription_args(subscription),
        "--resource-group",
        resource_group,
        "--query",
        "[?properties.provisioningState=='Succeeded' && properties.outputs.containerAppName]"
        ".{name:name,timestamp:properties.timestamp,parameters:properties.parameters}",
    ) or []
    if not deployments:
        fail(
            f"Resource group {resource_group} has no successful deployment of the bridge template, "
            "so there are no parameters to re-run it with. Deploy the release template once as "
            "README.md describes; redeploy is for changing an installation that exists."
        )
    return max(deployments, key=lambda d: d.get("timestamp") or "")


# The tags the template sets itself: a customer tag of the same name must not be
# replayed as a customer tag (the template owns it), and union() has the template
# win anyway. Keyed by resource name, everything else a customer added rides along.
TEMPLATE_OWNED_TAG_KEYS = frozenset(containerapp.app_tags(0, False, False, False))


def tags_by_id(resources):
    """Tags of each bridge resource, keyed by resource id (for the restore backstop's diff)."""
    return {resource["id"]: resource.get("tags") or {} for resource in resources}


def customer_tags_by_name(resources):
    """Each bridge resource's non-template tags, keyed by resource name, for the resourceTags parameter."""
    by_name = {}
    for resource in resources:
        kept = {name: value for name, value in (resource.get("tags") or {}).items() if name not in TEMPLATE_OWNED_TAG_KEYS}
        if kept:
            by_name[resource["name"]] = kept
    return by_name


# What a customer may attach to the bridge subnets, each restated by the template's subnet PUTs.
SUBNET_ATTACHMENTS_QUERY = (
    "{networkSecurityGroup: networkSecurityGroup.id, routeTable: routeTable.id, serviceEndpoints: serviceEndpoints, "
    "natGateway: natGateway.id}"
)
NO_SUBNET_ATTACHMENTS = {
    "networkSecurityGroupId": "",
    "routeTableId": "",
    "serviceEndpoints": [],
    "natGatewayId": "",
    "keyVaultSubnetNetworkSecurityGroupId": "",
    "keyVaultSubnetRouteTableId": "",
    "keyVaultSubnetServiceEndpoints": [],
}


def subnet_show_args(subnet_id):
    return ["network", "vnet", "subnet", "show", "--ids", subnet_id, "--query", SUBNET_ATTACHMENTS_QUERY]


def service_endpoint(endpoint):
    # provisioningState is read-only; the PUT takes the rest as az shows it.
    return {name: endpoint[name] for name in ("service", "locations", "networkIdentifier") if endpoint.get(name) is not None}


def subnet_attachments(record, deployment):
    """The network security groups, route tables, service endpoints and NAT gateway on the bridge subnets now."""
    subnet_id = discovery.environment_subnet(record["environmentId"])
    if not subnet_id:
        fail(
            f"The bridge environment {record['environmentId']} names no subnet, so redeploy cannot read what is "
            "attached to it to keep. Check the environment with 'az containerapp env show --ids <id>'."
        )
    replayed = deployment.get("parameters") or {}
    bridge = azure.az_json(*subnet_show_args(subnet_id)) or {}
    vault = {}
    # keyVaultPrivateEndpoint is replayed from the deployment, and the vault subnet exists only with it.
    if (replayed.get("keyVaultPrivateEndpoint") or {}).get("value"):
        # A vault subnet deleted by hand holds nothing to keep, and this deployment recreates it.
        args = [*subnet_show_args(discovery.vault_subnet_id(subnet_id)), "--only-show-errors", "--output", "json"]
        output = azure.az_lookup(args)
        vault = (azure.parse_json(output, args) if output else None) or {}
    nat_gateway = bridge.get("natGateway") or ""
    if (replayed.get("staticEgressIp") or {}).get("value"):
        # The template attaches its own gateway; a different one would be swapped out without a word.
        own = (
            f"/subscriptions/{record['subscriptionId']}/resourceGroups/{record['resourceGroup']}/providers/"
            f"Microsoft.Network/natGateways/{subnet_id.rsplit('/', 1)[-1].removesuffix('-subnet')}-nat"
        )
        if nat_gateway and nat_gateway.lower() != own.lower():
            fail(
                f"The bridge subnet has the NAT gateway {nat_gateway}, not the template's {own}. This installation "
                "has staticEgressIp, which redeploy replays, so it would put the template's gateway back in its "
                "place. Detach yours first, or deploy the template yourself with staticEgressIp false and "
                f"natGatewayId {nat_gateway}."
            )
        nat_gateway = ""
    return {
        "networkSecurityGroupId": bridge.get("networkSecurityGroup") or "",
        "routeTableId": bridge.get("routeTable") or "",
        "serviceEndpoints": [service_endpoint(e) for e in bridge.get("serviceEndpoints") or []],
        "natGatewayId": nat_gateway,
        "keyVaultSubnetNetworkSecurityGroupId": vault.get("networkSecurityGroup") or "",
        "keyVaultSubnetRouteTableId": vault.get("routeTable") or "",
        "keyVaultSubnetServiceEndpoints": [service_endpoint(e) for e in vault.get("serviceEndpoints") or []],
    }


def external_log_workspace_id(subscription, record, deployment):
    """Existing workspace id from the environment diagnostic setting when deployment history predates the parameter."""
    if "logAnalyticsWorkspaceResourceId" in (deployment.get("parameters") or {}):
        return None
    workspace_id = workspace_logs.diagnostic_workspace_id(subscription, record["environmentId"])
    own_workspace_id = (
        f"/subscriptions/{record['subscriptionId']}/resourceGroups/{record['resourceGroup']}"
        f"/providers/Microsoft.OperationalInsights/workspaces/{record['name']}-logs"
    )
    if workspace_id and workspace_id.lower() != own_workspace_id.lower():
        return workspace_id
    return None


def redeploy_parameters(
    deployment, record, health_port_value=None, datadog_agent=None, agent_image=None, job=None, resource_tags=None,
    attachments=None, log_workspace_id=None,
):
    parameters = {
        name: {"value": spec["value"]}
        for name, spec in (deployment.get("parameters") or {}).items()
        if isinstance(spec, dict) and "value" in spec
    }
    # Read from the installation, never from the old deployment: a redeploy that
    # passed keyStored=false would detach a stored key and park the bridge.
    parameters["keyStored"] = {"value": record["keyStoredTag"] == "true"}
    # Also from the installation: a deployment made before healthPort existed
    # would otherwise take the template default and probe an image that may
    # predate /healthz.
    if health_port_value is None:
        health_port_value = containerapp.health_port(record) or 0
    parameters["healthPort"] = {"value": health_port_value}
    parameters["databaseCredentialsStored"] = {"value": record["databaseCredentialsStoredTag"] == "true"}
    # allow and upgrade (or the import job) change these after deployment; replaying the old ones would undo them.
    parameters["allowedAddresses"] = {"value": addresses.allowed_addresses(record)}
    parameters["containerImage"] = {"value": record["image"]}
    # smb-login writes these after deployment; the value names Key Vault secrets, never a password.
    parameters["smbCredentials"] = {"value": record["env"].get(SMB_CREDENTIALS_ENV_NAME, {}).get("value", "")}
    # identity-scope and allow remove write this one.
    parameters["azureIdentityScopes"] = {"value": record["env"].get(IDENTITY_SCOPES_ENV_NAME, {}).get("value", "")}
    # sentinel set / clear write these after deployment; replaying the old deployment would undo them.
    sentinel_endpoint, sentinel_dcr_id, sentinel_stream = sentinel.sentinel_config(record)
    sentinel_stream = sentinel_stream or SENTINEL_DEFAULT_STREAM
    previous_dcr_id = parameters.get("sentinelDcrImmutableId", {}).get("value", "")
    if sentinel_endpoint and sentinel_dcr_id:
        parameters["sentinelLogsEndpoint"] = {"value": sentinel_endpoint}
        parameters["sentinelDcrImmutableId"] = {"value": sentinel_dcr_id}
        parameters["sentinelStreamName"] = {"value": sentinel_stream}
        # Only replay sentinelDcrResourceId when the live DCR matches the deployment that set it;
        # after a DCR rotation via sentinel set, replaying the old resource ID would target the stale DCR.
        if previous_dcr_id == sentinel_dcr_id:
            parameters.setdefault("sentinelDcrResourceId", {"value": ""})
        else:
            parameters["sentinelDcrResourceId"] = {"value": ""}
    else:
        parameters["sentinelLogsEndpoint"] = {"value": ""}
        parameters["sentinelDcrImmutableId"] = {"value": ""}
        parameters["sentinelStreamName"] = {"value": SENTINEL_DEFAULT_STREAM}
        parameters["sentinelDcrResourceId"] = {"value": ""}
    # The agent, too, is whatever set-datadog-key or the last deployment left running, unless
    # --datadog-agent changes it.
    agent = record["agent"]
    from_quovy = agent is not None and datadog_sidecar.agent_reads_quovy_key(agent)
    key_vault = agent is not None and not from_quovy and record["datadogApiKeyStoredTag"] == "true"
    parameters["datadogApiKeyStored"] = {"value": key_vault}
    parameters["datadogAgent"] = {"value": from_quovy if datadog_agent is None else datadog_agent}
    if agent is not None:
        parameters["datadogAgentImage"] = {"value": agent["image"]}
        tags = datadog_sidecar.agent_env(record, "DD_TAGS", DATADOG_BASE_TAGS).removeprefix(DATADOG_BASE_TAGS)
        parameters["datadogTags"] = {"value": tags.replace(DATADOG_QUOVY_TAG_HANDLES, "").strip()}
        if not from_quovy:
            parameters["datadogSite"] = {"value": datadog_sidecar.agent_env(record, "DD_SITE", DATADOG_DEFAULT_SITE)}
    elif datadog_agent:
        parameters["datadogAgentImage"] = {"value": agent_image}
    # The release import job, too, is whatever is installed: the token stays in the vault.
    parameters["pullTokenStored"] = {"value": job is not None}
    if job is not None:
        container = release_import.job_container(job)
        parameters["importJobImage"] = {"value": container["image"]}
        parameters["pullTokenName"] = {"value": release_import.job_env(job, "PULL_TOKEN_NAME")}
        parameters["autoUpgrade"] = {"value": release_import.job_env(job, "AUTO_UPGRADE") == "true"}
    # The customer's own tags on each resource, passed back so the deployment PUT re-applies
    # them instead of dropping them. The template unions them under its own tags.
    parameters["resourceTags"] = {"value": resource_tags or {}}
    # From the subnets, not the deployment: a subnet PUT drops whatever it omits, and what to keep
    # may have been attached by hand, which no deployment records.
    for name, value in (attachments or NO_SUBNET_ATTACHMENTS).items():
        parameters[name] = {"value": value}
    if "logAnalyticsWorkspaceResourceId" not in parameters and log_workspace_id:
        parameters["logAnalyticsWorkspaceResourceId"] = {"value": log_workspace_id}
    return {
        "$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#",
        "contentVersion": "1.0.0.0",
        "parameters": parameters,
    }


def bridge_resource_tags(subscription, resource_group):
    """Tags of every bridge resource in the group, by resource id."""
    return tags_by_id(discovery.tagged_resources(subscription, resource_group))


def restore_tags(subscription, resource_group, before):
    """Backstop for resourceTags: re-add, by resource id, any customer tag the deployment dropped.

    resourceTags carries each resource's tags through the deployment keyed by resource name, so
    this finds nothing on the happy path. It stays because it is keyed by id, not name: if a
    deployed resource's actual name ever diverges from the name the template keys resourceTags by,
    the template's union misses it, and only this id-based pass puts the tag back (a deployment PUT
    replaces each resource's whole tag set, so a dropped customer tag is otherwise lost for good).
    """
    after = bridge_resource_tags(subscription, resource_group)
    for resource_id, tags in before.items():
        current = after.get(resource_id)
        if current is None:
            continue
        dropped = [f"{name}={value}" for name, value in tags.items() if name not in current]
        if not dropped:
            continue
        command = ["tag", "update", "--resource-id", resource_id, "--operation", "Merge", "--tags", *dropped]
        try:
            azure.run_az([*command, "--only-show-errors", "--output", "none"])
        except BridgectlError as error:
            fail(
                f"Redeployed, but could not put back the tags the deployment removed from {resource_id} ({error}). "
                f"Re-add them: az {' '.join(command)}"
            )
        print(f"Put back tags {', '.join(dropped)} on {resource_id.rsplit('/', 1)[-1]}.")


def local_release_agent_image(subscription, record):
    """This release's agent, from the bridge's registry, where import-image or install put it."""
    version = release_catalog.own_version()
    entry = release_catalog.local_release(version)
    if entry is None:
        fail(f"releases.json in this copy has no entry for installer {version}, so it names no Datadog agent image. Run this from the release zip of the installer you deployed.")
    digest = datadog_sidecar.release_agent_digest(entry)
    repository = datadog_sidecar.agent_repository(record)
    images.require_imported(subscription, repository, digest)
    return f"{repository}@{digest}"


def cmd_redeploy(args):
    if not constants.TEMPLATE_PATH.exists():
        fail(f"{constants.TEMPLATE_PATH} is missing. Run this command from the unpacked release zip or a checkout.")
    record = discovery.installation(args.subscription, args.resource_group)
    if DATABASE_ENV_NAME in record["env"] and record["databaseCredentialsStoredTag"] != "true":
        fail(
            f"{DATABASE_ENV_NAME} was set on the container app outside bridgectl, and a redeploy "
            "would drop it. Run 'bridgectl.py set-database-credentials mysql://<host>:<port>' for "
            "one of its servers first: that moves all of them into Key Vault, where redeploy keeps them."
        )
    deployment = last_bridge_deployment(args.subscription, record["resourceGroup"])
    datadog_agent = None if args.datadog_agent is None else args.datadog_agent == "on"
    agent_image = None
    if datadog_agent and record["agent"] is None:
        agent_image = local_release_agent_image(args.subscription, record)
    job = release_import.import_job(args.subscription, record)
    # Read every bridge resource's tags once, before what-if: the customer's tags go into
    # resourceTags so the deployment keeps them (what-if then shows no tag change), and the
    # same snapshot is the backstop restore_tags diffs against afterwards.
    resources = discovery.tagged_resources(args.subscription, record["resourceGroup"])
    before_tags = tags_by_id(resources)
    resource_tags = customer_tags_by_name(resources)
    document = redeploy_parameters(
        deployment, record, args.health_port, datadog_agent, agent_image, job, resource_tags,
        attachments=subnet_attachments(record, deployment),
        log_workspace_id=external_log_workspace_id(args.subscription, record, deployment),
    )
    if (args.pull_token or args.auto_upgrade is not None) and not (
        document["parameters"].get("containerRegistryResourceId") or {}
    ).get("value"):
        fail(
            "The release import job copies releases into your own registry, and this bridge pulls from Quovy's "
            "registry with none. 'bridgectl.py upgrade' moves it to a new release."
        )
    if args.auto_upgrade is not None:
        if job is None and not args.pull_token:
            fail("--auto-upgrade needs the release import job: add it with --pull-token.")
        document["parameters"]["autoUpgrade"] = {"value": args.auto_upgrade == "on"}
    if args.pull_token:
        name, password, expiry = release_import.read_pull_token(args.token_name, args.token_expires)
        document["parameters"]["pullTokenName"] = {"value": name}
        document["parameters"]["pullToken"] = {"value": password}
        document["parameters"]["pullTokenExpiry"] = {"value": expiry}
        if job is None:
            document["parameters"]["importJobImage"] = {"value": release_import.local_release_import_image(record)}
        del password
    print(f"Re-running the release template in {record['resourceGroup']} with the parameters of deployment "
          f"{deployment['name']} ({deployment.get('timestamp', '?')}):")
    for name, spec in sorted(document["parameters"].items()):
        shown = "(hidden)" if name == "pullToken" else json.dumps(spec["value"])
        print(f"  {name:<28} {shown}")
    with tempfile.TemporaryDirectory() as directory:
        parameters_path = Path(directory) / "redeploy.parameters.json"
        parameters_path.write_text(json.dumps(document, indent=2) + "\n")
        common = [
            *azure.subscription_args(args.subscription),
            "--resource-group",
            record["resourceGroup"],
            "--template-file",
            str(constants.TEMPLATE_PATH),
            "--parameters",
            f"@{parameters_path}",
            "--only-show-errors",
        ]
        print("\nPreviewing the change (az deployment group what-if). This takes a minute.\n")
        print(azure.run_az(["deployment", "group", "what-if", *common]))
        print(
            "\nThe container app may show Modify (a new revision). Anything marked Delete, or a "
            "change to the Key Vault or the bridge subnet, is a stop. A subnet listed inside the virtual "
            "network's properties.subnets on a networkMode=new install is not a stop; a Delete of a "
            ".../subnets/<name> resource still is. Tags you added ride along in resourceTags, so what-if "
            "shows them unchanged."
        )
        prompts.confirm("yes", "\nType 'yes' to deploy: ")
        stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%d%H%M%S")
        azure.run_az(["deployment", "group", "create", "--name", f"bridgectl-redeploy-{stamp}", *common, "--output", "none"])
    restore_tags(args.subscription, record["resourceGroup"], before_tags)
    print(f"\nRedeployed {record['name']}. Run 'bridgectl.py status' in a minute.")
    if args.health_port and containerapp.health_port(record) is None:
        print(
            "The liveness probe is on: a bridge older than 0.7.0 fails it and restarts about every two "
            "minutes; 'bridgectl.py redeploy --health-port 0' turns it off."
        )
    if record["keyStoredTag"] != "true":
        print("The bridge is still parked: run 'bridgectl.py set-key' to store the key and start it.")
