"""Find the installation by its workload tag, and the candidates for install's missing flags."""

from . import azure, prompts
from .constants import (
    APP_SECRET_NAME,
    CONTAINER_FIELDS,
    CONTAINER_NAME,
    DATADOG_CONTAINER_NAME,
    KEY_ENV_NAME,
    VOLUME_FIELDS,
    WORKLOAD_TAG,
)
from .errors import fail


def bridge_apps(subscription, resource_group=None):
    """The container apps tagged as a bridge, in resource_group when given; empty when there are none."""
    records = azure.az_json(
        "containerapp",
        "list",
        *azure.subscription_args(subscription),
        "--query",
        f"[?tags.workload=='{WORKLOAD_TAG}']",
    ) or []
    if resource_group:
        records = [r for r in records if r["resourceGroup"].lower() == resource_group.lower()]
    return records


def discover(subscription, resource_group=None):
    """Find every installed bridge by tag. This is the only state lookup."""
    records = bridge_apps(subscription, resource_group)
    if not records:
        where = f" in resource group {resource_group}" if resource_group else ""
        fail(
            f"No Quovy Private Bridge installation was found{where}. "
            "Check that 'az account show' names the subscription you deployed to "
            "(switch with 'az account set --subscription <name>'), and that the "
            "deployment finished."
        )
    return [install_record(r) for r in records]


def writable_container(container):
    """The fields a container PATCH accepts; a read also carries ones it refuses (imageType: a 400)."""
    return {k: v for k, v in container.items() if k in CONTAINER_FIELDS}


def install_record(record):
    containers = [writable_container(c) for c in record["properties"]["template"]["containers"]]
    container = next((c for c in containers if c.get("name") == CONTAINER_NAME), None)
    if container is None:
        fail(
            f"The container app {record['name']} has no container named {CONTAINER_NAME} "
            f"(found {', '.join(c.get('name', '?') for c in containers) or 'none'}). "
            "It was not deployed by this installer's template; redeploy the release template."
        )
    env = {item["name"]: item for item in container.get("env", [])}
    secrets = record["properties"]["configuration"].get("secrets") or []
    attached = any(s.get("name") == APP_SECRET_NAME for s in secrets)
    identities = (record.get("identity") or {}).get("userAssignedIdentities") or {}
    identity_id, identity = next(iter(identities.items()), ("", {}))
    scale = record["properties"]["template"].get("scale") or {}
    tags = record.get("tags") or {}
    return {
        "name": record["name"],
        "resourceGroup": record["resourceGroup"],
        "resourceId": record["id"],
        "subscriptionId": record["id"].split("/")[2],
        "environmentId": record["properties"]["environmentId"],
        "image": container["image"],
        "container": container,
        "containers": containers,
        "env": env,
        "identityId": identity_id,
        "identityClientId": identity.get("clientId", ""),
        "identityPrincipalId": identity.get("principalId", ""),
        "replicasTag": tags.get("replicas", ""),
        "keyStoredTag": tags.get("keyStored", ""),
        "databaseCredentialsStoredTag": tags.get("databaseCredentialsStored", ""),
        "datadogApiKeyStoredTag": tags.get("datadogApiKeyStored", ""),
        "agent": next((c for c in containers if c.get("name") == DATADOG_CONTAINER_NAME), None),
        "volumes": [
            {k: v for k, v in volume.items() if k in VOLUME_FIELDS}
            for volume in record["properties"]["template"].get("volumes") or []
        ],
        "minReplicas": scale.get("minReplicas"),
        "maxReplicas": scale.get("maxReplicas"),
        "keyAttached": attached and KEY_ENV_NAME in env,
        "runningStatus": record["properties"].get("runningStatus", ""),
        "latestRevision": record["properties"].get("latestRevisionName", ""),
    }


def installation(subscription, resource_group):
    records = discover(subscription, resource_group)
    if len(records) > 1:
        groups = ", ".join(sorted(r["resourceGroup"] for r in records))
        fail(
            f"More than one bridge is installed in this subscription ({groups}). "
            "Re-run with --resource-group to say which one you mean."
        )
    return records[0]


def environment_subnet(environment_id):
    return azure.az_json(
        "containerapp",
        "env",
        "show",
        "--ids",
        environment_id,
        "--query",
        "properties.vnetConfiguration.infrastructureSubnetId",
    )


def vault_subnet_id(subnet_id):
    """The template names the vault subnet after the bridge subnet: <baseName>-vault-subnet."""
    return subnet_id.removesuffix("-subnet") + "-vault-subnet"


def tagged_resources(subscription, resource_group):
    return azure.az_json(
        "resource",
        "list",
        *azure.subscription_args(subscription),
        "--resource-group",
        resource_group,
        # az rejects --tag together with --resource-group, so the tag is filtered here.
        "--query",
        f"[?tags.workload=='{WORKLOAD_TAG}'].{{id:id,type:type,name:name,location:location,tags:tags}}",
    ) or []


def require_identity(record):
    """Refuse an app without the identity its Key Vault references are read with."""
    if not record["identityId"]:
        fail(f"The container app {record['name']} has no user-assigned identity, so it cannot read Key Vault. Redeploy the release template.")


def vault_for(subscription, record):
    vaults = azure.az_json(
        "keyvault",
        "list",
        *azure.subscription_args(subscription),
        "--resource-group",
        record["resourceGroup"],
        "--query",
        f"[?tags.workload=='{WORKLOAD_TAG}'].name",
    ) or []
    if len(vaults) != 1:
        fail(
            f"Expected one Key Vault tagged workload={WORKLOAD_TAG} in resource group "
            f"{record['resourceGroup']}, found {len(vaults)}. The installer template "
            "creates it; redeploy the release template into this resource group."
        )
    return vaults[0]


def replicas_from_tag(record):
    value = record["replicasTag"]
    if not value.isdigit() or not 1 <= int(value) <= 5:
        fail(
            f"The container app {record['name']} has no usable 'replicas' tag "
            f"(found {value!r}). The installer template writes it; redeploy the "
            "release template, then run set-key again."
        )
    return int(value)


def pick(kind, candidates, flag, none_hint):
    """One candidate is used and named; several are a numbered choice; none fails naming the flag."""
    if not candidates:
        fail(f"No {kind} was found in this subscription. {none_hint} Then pass it with {flag}.")
    if len(candidates) == 1:
        label, value = candidates[0]
        print(f"Using the only {kind}: {label}")
        return value
    return candidates[prompts.choose(kind, [label for label, _ in candidates], flag)][1]


def pick_resource_group(subscription):
    names = azure.az_json("group", "list", *azure.subscription_args(subscription), "--query", "[].name") or []
    return pick(
        "resource group",
        [(name, name) for name in sorted(names)],
        "--resource-group",
        "Create one with 'az group create --name <name> --location <region>'.",
    )


def pick_virtual_network(subscription, location):
    networks = azure.az_json(
        "network",
        "vnet",
        "list",
        *azure.subscription_args(subscription),
        "--query",
        f"[?location=='{location}'].{{id:id,name:name,resourceGroup:resourceGroup}}",
    ) or []
    return pick(
        f"virtual network in {location}",
        [(f"{n['name']} (resource group {n['resourceGroup']})", n["id"]) for n in sorted(networks, key=lambda n: n["id"])],
        "--vnet",
        "Create one there, or choose a resource group in your network's region.",
    )

