"""set-key and rotate: the bridge key in the vault and its reference on the app."""

from . import azure, containerapp, datadog_sidecar, discovery, prompts, vault
from .constants import (
    APP_SECRET_NAME,
    DATADOG_CONTAINER_NAME,
    KEY_ENV_NAME,
    KEY_PREFIX,
    KEY_VERSION_ENV_NAME,
    VAULT_SECRET_NAME,
)
from .errors import fail


def attach_key_body(record, vault_name, version, replicas, secrets, ids=None):
    """The one container app PATCH that attaches the key and starts the bridge.

    ids are the (workspace, bridge) public ids of that key, which the Datadog
    agent beside the bridge, if any, carries as tags.
    """
    # The parked install runs a sleep command under a cron scale rule; both
    # must go in this same PATCH or the bridge never starts.
    container = containerapp.restated_container(
        record,
        {
            KEY_ENV_NAME: {"name": KEY_ENV_NAME, "secretRef": APP_SECRET_NAME},
            KEY_VERSION_ENV_NAME: {"name": KEY_VERSION_ENV_NAME, "value": version},
        },
        drop_command=True,
    )
    # A parked revision has no probe (its sleep command serves nothing); the
    # running one gets the template's probe in this same PATCH.
    port = containerapp.health_port(record)
    if port:
        others = [p for p in container.get("probes") or [] if p.get("type") != "Liveness"]
        container["probes"] = [*others, containerapp.liveness_probe(port)]
    body = containerapp.containers_body(record, container)
    if ids is not None:
        tags = {"name": "DD_TAGS", "value": datadog_sidecar.datadog_tags(ids)}
        body["properties"]["template"]["containers"] = [
            dict(c, env=[tags if e.get("name") == "DD_TAGS" else e for e in c.get("env") or []])
            if c.get("name") == DATADOG_CONTAINER_NAME and not datadog_sidecar.agent_reads_quovy_key(c)
            else c
            for c in body["properties"]["template"]["containers"]
        ]
    secrets = [s for s in secrets if s.get("name") != APP_SECRET_NAME]
    secrets.append(containerapp.vault_secret_ref(record, vault_name, APP_SECRET_NAME, VAULT_SECRET_NAME))
    body["tags"] = containerapp.app_tags_for(record, replicas=replicas, key_stored=True)
    body["properties"]["configuration"] = {"secrets": secrets}
    body["properties"]["template"]["scale"] = {"minReplicas": replicas, "maxReplicas": replicas, "rules": []}
    return body


def attach_key(token, record, vault_name, version, replicas, ids=None):
    def body(fresh):
        secrets = containerapp.app_secrets(token, fresh)
        return attach_key_body(fresh, vault_name, version, replicas, secrets, ids or datadog_sidecar.bridge_public_ids(secrets))

    containerapp.patch_container_app(token, record, body)


def read_key(prompt=None):
    prompt = prompt or prompts.hidden
    key = prompt("Paste the bridge key shown in Quovy (input is hidden): ").strip()
    if not key:
        fail("No key was entered. Copy it from Settings → Private bridges in Quovy and try again.")
    if not key.startswith(KEY_PREFIX):
        fail(
            f"That is not a bridge key: it must start with '{KEY_PREFIX}'. Copy the key "
            "exactly as Quovy showed it when the bridge was created or rotated."
        )
    return key


def cmd_set_key(args):
    record = discovery.installation(args.subscription, args.resource_group)
    discovery.require_identity(record)
    replicas = discovery.replicas_from_tag(record)
    vault_name = discovery.vault_for(args.subscription, record)
    key = None if args.reuse else read_key()
    token = azure.access_token(args.subscription)
    retry = vault.rerun(record, args.subscription, "set-key --reuse")
    ids = None
    if key is None:
        version = vault.stored_key_version(token, record, vault_name, retry=retry)
    else:
        version = vault.store_secret(token, record, vault_name, VAULT_SECRET_NAME, key, "Quovy private bridge key", retry)
        ids = datadog_sidecar.bridge_public_ids([{"name": APP_SECRET_NAME, "value": key}])
        del key
    with vault.after_stored("The bridge key", vault_name, version, retry):
        attach_key(token, record, vault_name, version, replicas, ids)
    verb = "Re-attached the stored key" if args.reuse else f"Stored the key in Key Vault {vault_name}"
    print(
        f"{verb} (secret version {version}) and started {record['name']} with "
        f"{replicas} replica(s). Run 'bridgectl.py status' in a minute, then check "
        "Settings → Private bridges in Quovy."
    )
    if record["agent"] is None:
        print(f"Datadog agent {datadog_sidecar.datadog_state(record)}.")


def cmd_rotate(args):
    print(
        "Rotate in Settings → Private bridges first, then paste the new key here. By default "
        "Quovy keeps accepting the old key for 24 hours, so the bridge stays connected if you "
        "run this within that window. If \"Keep the current key working for 24 hours\" was "
        "unticked, the old key stopped at once and the bridge is offline until this command "
        "finishes."
    )
    cmd_set_key(args)
