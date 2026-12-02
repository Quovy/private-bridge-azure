"""set-datadog-key and the metrics-only Datadog agent container."""

from . import (
    azure,
    containerapp,
    discovery,
    images,
    prompts,
    release_catalog,
    vault,
)
from .constants import (
    AGENT_REPOSITORY,
    APP_SECRET_NAME,
    CONTAINER_NAME,
    DATADOG_APP_SECRET_NAME,
    DATADOG_BASE_TAGS,
    DATADOG_CHECKS_PATH,
    DATADOG_CHECKS_SECRET_NAME,
    DATADOG_CLOUD_PROVIDER_METADATA,
    DATADOG_CONTAINER_NAME,
    DATADOG_DEFAULT_SITE,
    DATADOG_DISABLED,
    DATADOG_KEY_RE,
    DATADOG_VAULT_SECRET_NAME,
    DATADOG_VERSION_ENV_NAME,
    DEFAULT_HEALTH_PORT,
    DIGEST_RE,
    HEALTH_PATH,
    KEY_PREFIX,
)
from .errors import fail


def datadog_http_check(port):
    """The agent's only check, the template's datadogHttpCheck."""
    return (
        "init_config: {}\ninstances:\n  - name: bridge-healthz\n"
        f"    url: http://localhost:{port}{HEALTH_PATH}\n    timeout: 5\n"
    )


def datadog_agent_container(image, site, hostname, tags):
    """The template's datadogAgentContainerKeyVault, so set-datadog-key and a deployment agree."""
    return {
        "name": DATADOG_CONTAINER_NAME,
        "image": image,
        "env": [
            {"name": "DD_API_KEY", "secretRef": DATADOG_APP_SECRET_NAME},
            {"name": "DD_SITE", "value": site},
            {"name": "DD_HOSTNAME", "value": hostname},
            {"name": "DD_TAGS", "value": tags},
            {"name": "DD_CONFD_PATH", "value": DATADOG_CHECKS_PATH},
            *({"name": name, "value": "false"} for name in DATADOG_DISABLED),
            {"name": "DD_CLOUD_PROVIDER_METADATA", "value": DATADOG_CLOUD_PROVIDER_METADATA},
        ],
        "resources": {"cpu": 0.25, "memory": "0.5Gi"},
        "volumeMounts": [{"volumeName": DATADOG_CHECKS_SECRET_NAME, "mountPath": DATADOG_CHECKS_PATH}],
    }


def agent_reads_quovy_key(agent):
    """True for the template's datadogAgentContainerFromQuovy, whose key the bridge writes."""
    env = {e.get("name"): e for e in (agent or {}).get("env") or []}
    return "secretRef" not in env.get("DD_API_KEY", {"secretRef": None}) and "DD_SECRET_BACKEND_TYPE" in env


def datadog_volume():
    return {
        "name": DATADOG_CHECKS_SECRET_NAME,
        "storageType": "Secret",
        "secrets": [{"secretRef": DATADOG_CHECKS_SECRET_NAME, "path": "http_check.yaml"}],
    }


def bridge_public_ids(secrets):
    """(workspace, bridge) public ids from the stored bridge key, or None while none is stored.

    A key reads qbr_<workspace>.<bridge>.<secret>; only the two ids are kept.
    """
    raw = next((s.get("value") for s in secrets if s.get("name") == APP_SECRET_NAME), None) or ""
    parts = raw.strip().removeprefix(KEY_PREFIX).split(".")
    if not raw.strip().startswith(KEY_PREFIX) or len(parts) != 3 or not all(parts[:2]):
        return None
    return parts[0], parts[1]


def datadog_tags(ids):
    extra = f" workspace:{ids[0]} bridge:{ids[1]}" if ids else ""
    return DATADOG_BASE_TAGS + extra


def agent_repository(record):
    """Where the agent image lives: beside the bridge image, in the same registry."""
    registry = release_catalog.login_server(record["image"])
    if not release_catalog.in_azure_registry(registry):
        fail(
            f"The bridge image comes from {registry}, which carries no Datadog agent image. Import both "
            "into your own registry with 'bridgectl.py import-image --agent-digest ...' and redeploy with it."
        )
    return f"{registry}/{AGENT_REPOSITORY}"


def release_agent_digest(release):
    digest = release_catalog.image_digest(release.get("agentImage", ""))
    if not DIGEST_RE.match(digest):
        fail(
            f"Release {release.get('version', '?')} pins no Datadog agent image: the agent ships from installer "
            "0.2.0. Pass --version (or --releases-file) for a release that has one."
        )
    return digest


def read_datadog_key(prompt=None):
    prompt = prompt or prompts.hidden
    key = prompt("Paste the Datadog API key (input is hidden): ").strip()
    if not DATADOG_KEY_RE.match(key):
        fail("That is not a Datadog API key: it is 32 lowercase hexadecimal characters. Nothing was changed.")
    return key


def datadog_body(record, agent, secrets, version, vault_name, port):
    """One PATCH that adds (or, with agent None, removes) the agent with its key and check."""
    owned = {DATADOG_APP_SECRET_NAME, DATADOG_CHECKS_SECRET_NAME}
    secrets = [s for s in secrets if s.get("name") not in owned]
    volumes = [v for v in record["volumes"] if v.get("name") != DATADOG_CHECKS_SECRET_NAME]
    others = [c for c in record["containers"] if c.get("name") not in (CONTAINER_NAME, DATADOG_CONTAINER_NAME)]
    containers = [record["container"], *others]
    if agent is not None:
        # Changing only a secret makes no new revision; the version forces one.
        agent["env"].append({"name": DATADOG_VERSION_ENV_NAME, "value": version})
        containers.insert(1, agent)
        secrets += [
            containerapp.vault_secret_ref(record, vault_name, DATADOG_APP_SECRET_NAME, DATADOG_VAULT_SECRET_NAME),
            {"name": DATADOG_CHECKS_SECRET_NAME, "value": datadog_http_check(port)},
        ]
        volumes.append(datadog_volume())
    return {
        "tags": containerapp.app_tags_for(record, datadog_api_key_stored=agent is not None),
        "properties": {
            "configuration": {"secrets": secrets},
            "template": {"containers": containers, "volumes": volumes},
        },
    }


def agent_env(record, name, default=""):
    agent = record["agent"] or {}
    return next((e.get("value", "") for e in agent.get("env") or [] if e.get("name") == name), default)


def cmd_set_datadog_key(args):
    record = discovery.installation(args.subscription, args.resource_group)
    discovery.replicas_from_tag(record)
    token = azure.access_token(args.subscription)
    if args.remove:
        if record["agent"] is None and record["datadogApiKeyStoredTag"] != "true":
            print("No Datadog agent runs beside this bridge. Nothing changed.")
            return
        containerapp.patch_container_app(
            token, record, lambda fresh: datadog_body(fresh, None, containerapp.app_secrets(token, fresh), None, None, None)
        )
        print(
            f"Removed the Datadog agent from {record['name']}; nothing is sent to Datadog any more. The key stays "
            f"in Key Vault as {DATADOG_VAULT_SECRET_NAME}; delete it there, and revoke it in Datadog."
        )
        return
    discovery.require_identity(record)
    port = containerapp.health_port(record)
    if port is None:
        fail(
            f"The agent checks the bridge's {HEALTH_PATH}, which is off on this installation. Turn it on with "
            f"'bridgectl.py redeploy --health-port {DEFAULT_HEALTH_PORT}' (bridge 0.7.0 or later), then run this again."
        )
    if record["agent"] is not None:
        image = record["agent"]["image"]
        if args.version:
            fail(f"The agent already runs {image}; move it with 'bridgectl.py upgrade --version {args.version}'.")
    else:
        repository = agent_repository(record)
        releases = (
            release_catalog.load_releases(args)
            if args.version
            else release_catalog.releases_listing(release_catalog.image_digest(record["image"]), args.releases_file)
        )
        image = f"{repository}@{release_agent_digest(release_catalog.pick_release(releases, args.version))}"
        images.require_imported(args.subscription, repository, release_catalog.image_digest(image))
    vault_name = discovery.vault_for(args.subscription, record)
    site = args.site or agent_env(record, "DD_SITE", DATADOG_DEFAULT_SITE)
    chosen = "".join(f" --{flag} {value}" for flag, value in (("version", args.version), ("releases-file", args.releases_file)) if value)
    retry = vault.rerun(record, args.subscription, f"set-datadog-key --reuse --site {site}{chosen}")
    if args.reuse:
        version = vault.stored_key_version(
            token,
            record,
            vault_name,
            DATADOG_VAULT_SECRET_NAME,
            retry,
            "Run 'bridgectl.py set-datadog-key' without --reuse and paste the key Quovy issued.",
        )
    else:
        key = read_datadog_key()
        version = vault.store_secret(token, record, vault_name, DATADOG_VAULT_SECRET_NAME, key, "Datadog API key", retry)
        del key
    with vault.after_stored("The Datadog key", vault_name, version, retry):
        ids = bridge_public_ids(containerapp.app_secrets(token, record))
        agent = datadog_agent_container(image, site, vault_name, datadog_tags(ids))
        containerapp.patch_container_app(
            token, record, lambda fresh: datadog_body(fresh, agent, containerapp.app_secrets(token, fresh), version, vault_name, port)
        )
    verb = "Re-attached the stored Datadog key" if args.reuse else "Stored the Datadog key"
    print(
        f"{verb} in Key Vault {vault_name} (secret version {version}) and started the agent "
        f"beside {record['name']}, reporting to {site} as host {vault_name}."
    )
    if ids is None:
        print("No bridge key is stored yet, so the agent reports without bridge and workspace tags; run this again with --reuse after set-key.")
    print(containerapp.restart_note(record))


def datadog_state(record):
    if record["agent"] is None:
        return "off: 'redeploy --datadog-agent on' starts the metrics-only Datadog agent"
    if agent_reads_quovy_key(record["agent"]):
        return (
            f"agent as host {agent_env(record, 'DD_HOSTNAME', '?')}, reporting with the key Quovy sends "
            "(it waits until Quovy sends one)"
        )
    site = agent_env(record, "DD_SITE", "?")
    version = agent_env(record, DATADOG_VERSION_ENV_NAME, "?")
    return f"agent reporting to {site} as host {agent_env(record, 'DD_HOSTNAME', '?')}, key version {version}"
