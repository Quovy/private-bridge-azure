"""Restate the bridge container and PATCH the container app; the only code that PATCHes it."""

import time

from . import azure, discovery
from .constants import (
    ARM,
    CONTAINER_NAME,
    CONTAINERAPP_API_VERSION,
    HEALTH_ENV_NAME,
    HEALTH_PATH,
    WORKLOAD_TAG,
)
from .errors import fail


def app_url(record, action=""):
    return f"{ARM}{record['resourceId']}{action}?api-version={CONTAINERAPP_API_VERSION}"


def patch_container_app(token, record, mutate):
    """The only container app PATCH: mutate(fresh) builds the body from the app as read just before it is sent.

    Every body restates whole containers, so one built from an earlier read would revert a change made since,
    such as the import job rolling the image at :17 past the hour.
    """
    # Azure refuses (409) a write to the app while an update provisions: ours, the import job's or another admin's.
    app = wait_while_provisioning(
        token,
        record,
        f"An earlier update of {record['name']} is still provisioning after five minutes, so this change was not "
        "sent. Check 'bridgectl.py status' and run the command again.",
    )
    fresh = discovery.install_record(dict(app, resourceGroup=record["resourceGroup"]))
    body = mutate(fresh)
    expected = body.get("tags")
    if expected is not None:
        # A tags PATCH replaces the whole set; the customer's own tags (cost center, policy) ride along.
        body["tags"] = {**(app.get("tags") or {}), **expected}
    azure.arm_request(token, "PATCH", app_url(record), body)
    after = wait_while_provisioning(
        token,
        record,
        f"The update of {record['name']} is still provisioning after five minutes. Check 'bridgectl.py status' before the next change.",
    )
    if expected is not None:
        check_tags(record, expected, after.get("tags") or {})
    sent = (body.get("properties") or {}).get("template", {}).get("containers")
    changed = overwritten_fields(sent, after) if sent else []
    if changed:
        # Container Apps ignores If-Match and returns no ETag, so a write landing during ours shows only afterwards.
        print(
            f"Another update changed {record['name']} while this one applied: {'; '.join(changed)}. "
            "Check 'bridgectl.py status' and run the command again if this change is missing."
        )
    return after


def overwritten_fields(sent, app):
    """Image and env differences between the containers sent and the app as read back."""
    found = {c.get("name"): c for c in app["properties"]["template"]["containers"]}
    changed = []
    for container in sent:
        name = container.get("name")
        now = found.get(name) or {}
        if now.get("image") != container.get("image"):
            changed.append(f"{name} runs {now.get('image', 'nothing')}, not {container.get('image')}")
        values = {e.get("name"): (e.get("value"), e.get("secretRef")) for e in now.get("env") or []}
        wanted = {e.get("name"): (e.get("value"), e.get("secretRef")) for e in container.get("env") or []}
        names = sorted(n for n in values.keys() | wanted.keys() if values.get(n) != wanted.get(n))
        if names and name in found:
            changed.append(f"{name} has different {', '.join(names)}")
    return changed


def wait_while_provisioning(token, record, timeout_message):
    for _ in range(60):
        app = azure.arm_request(token, "GET", app_url(record))
        if (app.get("properties") or {}).get("provisioningState") != "InProgress":
            return app
        time.sleep(5)
    fail(timeout_message)


def app_secrets(token, record):
    """The app's secrets with their values, which the list and show output omit.

    Restating configuration.secrets from the list output would re-PUT every
    plain secret the customer added (a database credential, say) with no value.
    """
    return azure.arm_request(token, "POST", app_url(record, "/listSecrets")).get("value") or []


def restated_container(record, env_updates, drop_command=False, **fields):
    """The bridge container with its whole environment, for a merge PATCH.

    JSON merge patch replaces arrays whole, so every container update restates
    the full container rather than only the fields that change.
    """
    env = {name: dict(item) for name, item in record["env"].items()}
    env.update(env_updates)
    container = {k: v for k, v in record["container"].items() if not (drop_command and k == "command")}
    container.update(fields, env=list(env.values()))
    return container


def health_port(record):
    """The port the bridge serves /healthz on, or None when the endpoint is off."""
    value = record["env"].get(HEALTH_ENV_NAME, {}).get("value", "")
    return int(value) if value.isdigit() and int(value) > 0 else None


def liveness_probe(port):
    """The template's livenessProbe variable, so set-key and a deployment agree."""
    return {
        "type": "Liveness",
        "httpGet": {"path": HEALTH_PATH, "port": port},
        "initialDelaySeconds": 10,
        "periodSeconds": 30,
        "timeoutSeconds": 5,
        "failureThreshold": 3,
    }


def containers_body(record, container):
    others = [c for c in record["containers"] if c.get("name") != CONTAINER_NAME]
    return {"properties": {"template": {"containers": [container, *others]}}}


def app_tags(replicas, key_stored, database_credentials_stored, datadog_api_key_stored):
    return {
        "workload": WORKLOAD_TAG,
        "replicas": str(replicas),
        "keyStored": "true" if key_stored else "false",
        "databaseCredentialsStored": "true" if database_credentials_stored else "false",
        "datadogApiKeyStored": "true" if datadog_api_key_stored else "false",
    }


def app_tags_for(record, **overrides):
    """app_tags with each value the record's tags hold, except the ones a command changes."""
    values = {
        "key_stored": record["keyStoredTag"] == "true",
        "database_credentials_stored": record["databaseCredentialsStoredTag"] == "true",
        "datadog_api_key_stored": record["datadogApiKeyStoredTag"] == "true",
        **overrides,
    }
    # The tag is checked only when read: a caller that passes replicas has already validated its own.
    if "replicas" not in values:
        values["replicas"] = discovery.replicas_from_tag(record)
    return app_tags(**values)


def vault_secret_ref(record, vault_name, app_secret_name, vault_secret_name):
    """An app secret that is a Key Vault reference, read with the bridge identity."""
    return {
        "name": app_secret_name,
        "keyVaultUrl": f"https://{vault_name}.vault.azure.net/secrets/{vault_secret_name}",
        "identity": record["identityId"],
    }


def check_tags(record, expected, found):
    if any(found.get(name) != value for name, value in expected.items()):
        wanted = " ".join(f"{name}={value}" for name, value in expected.items())
        fail(
            f"The update went through but the container app's tags read {found}, not {expected}. "
            "bridgectl finds and sizes the bridge by those tags; set them with\n"
            f"  az tag update --resource-id {record['resourceId']} --operation merge --tags {wanted}"
        )


def restart_note(record):
    if record["keyAttached"]:
        return (
            "The bridge is restarting on a new revision; any remote desktop session open "
            "through it has ended. It reconnects to Quovy within about a minute."
        )
    return "The bridge is parked, so nothing restarts; the new list applies when set-key starts it."
