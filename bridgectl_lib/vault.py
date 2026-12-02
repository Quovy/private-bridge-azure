"""Key Vault secrets, written and read through Resource Manager, never the data plane."""

import contextlib

from . import azure
from .constants import ARM, KEYVAULT_API_VERSION, VAULT_SECRET_NAME, WORKLOAD_TAG
from .errors import BridgectlError, fail


def secret_url(record, vault_name, secret_name=VAULT_SECRET_NAME):
    return (
        f"{ARM}/subscriptions/{record['subscriptionId']}/resourceGroups/"
        f"{record['resourceGroup']}/providers/Microsoft.KeyVault/vaults/{vault_name}"
        f"/secrets/{secret_name}?api-version={KEYVAULT_API_VERSION}"
    )


def secret_version(response, retry):
    uri = response.get("properties", {}).get("secretUriWithVersion") or ""
    version = uri.rsplit("/", 1)[-1]
    if not version:
        fail(f"Azure stored the secret but returned no version. Run '{retry}' to attach it.")
    return version


def store_secret_body(value, content_type="Quovy private bridge key"):
    return {
        "properties": {"value": value, "contentType": content_type},
        "tags": {"workload": WORKLOAD_TAG},
    }


def store_secret(token, record, vault_name, secret_name, value, content_type, retry):
    """Write the secret with a Resource Manager PUT; returns the new secret version."""
    body = store_secret_body(value, content_type)
    response = azure.arm_request(token, "PUT", secret_url(record, vault_name, secret_name), body)
    del body
    return secret_version(response, retry=retry)


def secret_metadata(token, record, vault_name, secret_name):
    """A secret's metadata and tags through Resource Manager (never its value), or None when there is none."""
    try:
        return azure.arm_request(token, "GET", secret_url(record, vault_name, secret_name))
    except BridgectlError as error:
        if error.status == 404:
            return None
        raise


def rerun(record, subscription, command):
    """The bridgectl command line that repeats a step against this installation."""
    target = f" --subscription {subscription}" if subscription else ""
    return f"bridgectl.py {command} -g {record['resourceGroup']}{target}"


@contextlib.contextmanager
def after_stored(what, vault_name, version, retry):
    """A step that fails after a secret was stored says the secret is safe and how to finish."""
    try:
        yield
    except BridgectlError as error:
        # Sign-in, permission and missing-resource hints say what to fix first; a bare "run it again" would
        # contradict the finishing command.
        fix = f"{error.next_step}\n" if error.next_step and error.status in (401, 403, 404) else ""
        raise BridgectlError(
            f"{error}\n{fix}{what} is stored in Key Vault {vault_name} (secret version {version}); only the step after "
            f"it failed. Finish with: {retry}",
            status=error.status,
        ) from None


def stored_key_version(
    token,
    record,
    vault_name,
    secret_name=VAULT_SECRET_NAME,
    retry="bridgectl.py set-key --reuse",
    instead="Run 'bridgectl.py set-key' without --reuse and paste the key shown in Quovy.",
):
    """Version of the secret already in the vault, read through Resource Manager.

    The control-plane read returns the secret's URI but never its value, so the
    administrator needs no data-plane role on the vault.
    """
    stored = secret_metadata(token, record, vault_name, secret_name)
    if stored is None:
        fail(f"Key Vault {vault_name} holds no secret named {secret_name}, so there is nothing to reuse. {instead}")
    return secret_version(stored, retry=retry)
