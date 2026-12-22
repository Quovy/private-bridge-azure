"""Names shared with the template, the form and the bridge's env.ts contract."""

import re
from pathlib import Path

WORKLOAD_TAG = "quovy-private-bridge"
KEY_PREFIX = "qbr_"
VAULT_SECRET_NAME = "quovy-bridge-key"
APP_SECRET_NAME = "bridge-key"
CONTAINER_NAME = "quovy-bridge"
KEY_ENV_NAME = "QUOVY_BRIDGE_KEY"
KEY_VERSION_ENV_NAME = "BRIDGE_KEY_VERSION"
LOG_SETTING_NAME = "quovy-bridge-logs"
SMB_CREDENTIALS_ENV_NAME = "BRIDGE_SMB_CREDENTIALS"
IDENTITY_SCOPES_ENV_NAME = "BRIDGE_AZURE_IDENTITY_SCOPES"
HEALTH_ENV_NAME = "BRIDGE_HEALTH_PORT"
DATABASE_VAULT_SECRET_NAME = "quovy-bridge-database-credentials"
DATABASE_APP_SECRET_NAME = "database-credentials"
DATABASE_ENV_NAME = "BRIDGE_DATABASE_CREDENTIALS"
DATABASE_VERSION_ENV_NAME = "BRIDGE_DATABASE_CREDENTIALS_VERSION"
DATADOG_CONTAINER_NAME = "datadog-agent"
DATADOG_VAULT_SECRET_NAME = "quovy-bridge-datadog-api-key"
DATADOG_APP_SECRET_NAME = "datadog-api-key"
DATADOG_CHECKS_SECRET_NAME = "datadog-checks"
DATADOG_VERSION_ENV_NAME = "DATADOG_API_KEY_VERSION"
DATADOG_CHECKS_PATH = "/etc/datadog-agent/quovy.d"
# The template's datadogKeysMount and datadogKeysPath: the EmptyDir the bridge writes Quovy's key into.
DATADOG_KEYS_VOLUME_NAME = "datadog-keys"
DATADOG_KEYS_MOUNT = "/run/quovy-datadog"
DATADOG_KEYS_PATH = f"{DATADOG_KEYS_MOUNT}/keys"
DATADOG_DISABLED = (
    "DD_LOGS_ENABLED",
    "DD_APM_ENABLED",
    "DD_PROCESS_AGENT_ENABLED",
    "DD_PROCESS_CONFIG_PROCESS_COLLECTION_ENABLED",
    "DD_PROCESS_CONFIG_CONTAINER_COLLECTION_ENABLED",
    "DD_PROCESS_CONFIG_PROCESS_DISCOVERY_ENABLED",
    "DD_REMOTE_CONFIGURATION_ENABLED",
    "DD_ENABLE_GOHAI",
    "DD_INVENTORIES_ENABLED",
    "DD_DISCOVERY_ENABLED",
    "DD_ORCHESTRATOR_EXPLORER_ENABLED",
    "DD_AGENT_TELEMETRY_ENABLED",
    "DD_AUTOCONFIG_FROM_ENVIRONMENT",
)
# An empty value leaves the agent's six-provider default; a JSON list replaces it.
DATADOG_CLOUD_PROVIDER_METADATA = "[]"
DATADOG_BASE_TAGS = "env:prod deployment-model:bridge component:bridge"
DATADOG_QUOVY_TAG_HANDLES = "ENC[workspace_tag] ENC[bridge_tag]"
DATADOG_DEFAULT_SITE = "datadoghq.com"
DATADOG_SITES = (
    "datadoghq.com",
    "us3.datadoghq.com",
    "us5.datadoghq.com",
    "datadoghq.eu",
    "ap1.datadoghq.com",
    "ap2.datadoghq.com",
    "ddog-gov.com",
)
DATADOG_KEY_RE = re.compile(r"^[a-f0-9]{32}$")
AGENT_REPOSITORY = "datadog-agent"
HEALTH_PATH = "/healthz"
# What CONTAINERAPP_API_VERSION accepts in a container. Newer az extensions read
# with a newer API and return more (imageType), which a PATCH then rejects with a 400.
CONTAINER_FIELDS = ("name", "image", "command", "args", "env", "resources", "volumeMounts", "probes")
VOLUME_FIELDS = ("name", "storageType", "storageName", "secrets", "mountOptions")
DEFAULT_HEALTH_PORT = 8080
# The first bridge release that serves /healthz; an older one fails every probe.
HEALTH_SINCE_BRIDGE = (0, 7, 0)
ARM = "https://management.azure.com"
ARM_ATTEMPTS = 3
ARM_TRANSIENT_STATUSES = (429, 500, 502, 503, 504)
# az calls end at these limits instead of hanging; the long ones copy images or wait on a deployment or deletion.
AZ_READ_TIMEOUT_SECONDS = 300
AZ_TIMEOUT_SECONDS = 900
AZ_LONG_TIMEOUT_SECONDS = 3600
AZ_LONG_COMMANDS = {"az deployment group create", "az resource delete", "az keyvault purge", "az acr import"}
COSIGN_TIMEOUT_SECONDS = 300
PREFLIGHT_TIMEOUT_SECONDS = 1800
KEYVAULT_API_VERSION = "2023-07-01"
CONTAINERAPP_API_VERSION = "2024-03-01"
LOG_LINES = 20
SOURCE_REGISTRY = "quovybridge.azurecr.io"
IMAGE_REPOSITORY = "quovy-bridge"
DIGEST_RE = re.compile(r"^sha256:[a-f0-9]{64}$")
TEMPLATE_PATH = Path(__file__).resolve().parents[1] / "infra" / "main.json"
FORM_PATH = Path(__file__).resolve().parents[1] / "infra" / "createUiDefinition.json"
VERSION_PATH = Path(__file__).resolve().parents[1] / "VERSION"
RELEASES_PATH = Path(__file__).resolve().parents[1] / "releases.json"
PREFLIGHT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "preflight.sh"
TEMPLATE_SPEC_NAME = "quovy-private-bridge"
FORM_VIEW_SCHEMA = "https://schema.management.azure.com/schemas/2021-09-09/uiFormDefinition.schema.json#"
PORTAL_SPEC_URL = "https://portal.azure.com/#create/Microsoft.Template/templateSpecVersionId/"
# install imports the image and bakes these into the Template Spec, so its
# wizard does not ask for them.
PRESET_PARAMETERS = ("containerImage", "containerRegistryResourceId", "datadogAgentImage", "importJobImage")
PRESET_ELEMENTS = ("imageInfo", "containerImage", "datadogAgentImage", "containerRegistry", "importJobImage")
# A wizard that pulls from Quovy's registry has no registry to import into, so no pull token.
PULL_TOKEN_PARAMETERS = ("pullTokenName", "pullToken", "pullTokenExpiry", "autoUpgrade")
PULL_TOKEN_ELEMENTS = ("pullTokenInfo", "usePullToken", *PULL_TOKEN_PARAMETERS)
# install chose the network and ran preflight on it, so its wizard does not ask again.
NETWORK_CHOICE_PARAMETERS = ("networkMode", "virtualNetworkResourceId", "vnetAddressPrefix")
NETWORK_CHOICE_ELEMENTS = ("virtualNetwork", "regionNote", *NETWORK_CHOICE_PARAMETERS)
IMPORT_JOB_SUFFIX = "-import"
IMPORT_CONTAINER_NAME = "quovy-bridge-import"
IMPORT_REPOSITORY = "quovy-bridge-import"
PULL_TOKEN_SECRET_NAME = "quovy-bridge-pull-token"
IMPORT_STATE_SECRET_NAME = "quovy-bridge-import-state"
PULL_TOKEN_NAME_RE = re.compile(r"^[A-Za-z0-9-]{5,50}$")
EXPIRY_RE = re.compile(r"^20[0-9]{2}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$")
TOKEN_WARN_DAYS = 7
# The one place that names this repository: scripts/deploy-url.sh reads it, and
# tests/repository_name_test.py fails on any other name in a tracked file.
RELEASES_REPOSITORY = "Quovy/private-bridge-azure"
RAW_BASE = f"https://raw.githubusercontent.com/{RELEASES_REPOSITORY}"
ALLOWED_ENV_NAME = "BRIDGE_ALLOWED_ORIGINS"
# The same grammar as apps/bridge/src/env.ts, so an address bridgectl accepts
# is one the bridge starts with.
HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$")
DATABASE_PORTS = {"mysql": 3306}
RDP_PORT = 3389
HTTP_PORTS = {"http": 80, "https": 443}
ADDRESS_FORMS = (
    "https://host[:port][/path] for a server, mysql://host[:port][/database] for a "
    "database, rdp://host[:port] for a remote desktop, smb://server[:port]/share[/folder] "
    "for a Windows file share, or kv://vault/secret for a login kept in your Key Vault"
)
# Key Vault's naming rules, as apps/bridge parses kv://vault/secret.
KV_ADDRESS_RE = re.compile(r"^kv://([^/?#]+)/([^/?#]+)$", re.IGNORECASE)
KEY_VAULT_NAME_RE = re.compile(r"^[a-z][a-z0-9-]{1,22}[a-z0-9]$")
KEY_VAULT_SECRET_RE = re.compile(r"^[0-9a-z-]{1,127}$")
KEY_VAULT_SECRETS_ROLE = "Key Vault Secrets User"
LOGIN_CONTENT_TYPE = "Quovy private bridge desk login"
# The bridge refuses a stored login longer than this (JavaScript string length).
LOGIN_MAX_LENGTH = 511
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
# The first bridge that reads kv:// addresses; an older one refuses to start with one.
# Set when the release with the secret capability is cut (0.8.0 in the plan).
KV_MIN_BRIDGE_VERSION = (0, 8, 0)
# The first bridge that reads Windows file shares; an older one refuses to start with smb://.
SMB_MIN_BRIDGE_VERSION = (0, 10, 0)
# The first bridge that connects idle with an empty BRIDGE_ALLOWED_ORIGINS; an older one refuses to start.
EMPTY_ALLOWLIST_MIN_BRIDGE_VERSION = (0, 11, 6)
# The first bridge that exports audit logs to Microsoft Sentinel via Azure Monitor Logs Ingestion API.
SENTINEL_MIN_BRIDGE_VERSION = (0, 11, 7)
SENTINEL_ENDPOINT_ENV_NAME = "BRIDGE_SENTINEL_ENDPOINT"
SENTINEL_DCR_ID_ENV_NAME = "BRIDGE_SENTINEL_DCR_ID"
SENTINEL_STREAM_ENV_NAME = "BRIDGE_SENTINEL_STREAM"
SENTINEL_DEFAULT_STREAM = "Custom-QuovyBridgeAudit_CL"
SENTINEL_ENDPOINT_RE = re.compile(r"^https://[a-z0-9-]+(\.[a-z0-9-]+)*\.monitor\.azure\.com/?$")
SENTINEL_DCR_ID_RE = re.compile(r"^dcr-[0-9a-f]{32}$")
SENTINEL_STREAM_RE = re.compile(r"^Custom-[A-Za-z0-9_]+_CL$")
SENTINEL_DCR_RESOURCE_ID_RE = re.compile(
    r"^/subscriptions/([^/]+)/resourceGroups/(?:[^/]+)/providers/"
    r"Microsoft\.Insights/dataCollectionRules/([^/]+)$",
    re.IGNORECASE,
)
MONITORING_METRICS_PUBLISHER_ROLE = "Monitoring Metrics Publisher"
SMB_PORT = 445
SMB_ADDRESS_RE = re.compile(r"^smb://([^/:?#@\\]+)(?::(\d{1,5}))?/([^?#]*)$", re.IGNORECASE)
# Windows refuses these in a file or folder name; a control character can split a log line.
SMB_BAD_NAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
IMAGE_RE = re.compile(
    rf"^(?P<repository>ghcr\.io/quovy/{IMAGE_REPOSITORY}|[a-z0-9]+\.azurecr\.io/{IMAGE_REPOSITORY})"
    r"(?::[A-Za-z0-9._-]+)?(?:@sha256:[a-f0-9]{64})?$"
)
SINCE_RE = re.compile(r"^(\d+)([mhd])$")
SINCE_MINUTES = {"m": 1, "h": 60, "d": 1440}
LIVE_LOG_TAIL = 300
# FileREST with an OAuth token accepts only the privileged file data roles; the SMB
# role earlier releases granted gets a 403.
STORAGE_ROLES = {
    "share": "Storage File Data Privileged Reader",
    "share_write": "Storage File Data Privileged Contributor",
    "container": "Storage Blob Data Reader",
}
SMB_SHARE_ROLE = "Storage File Data SMB Share Reader"
# Resource types the template creates, in the order they can be deleted. The
# bridge subnet (untagged, found through the environment) is deleted between the
# two groups: the environment must be gone before the subnet can go, and a NAT
# gateway cannot be deleted while a subnet still uses it.
DELETE_ORDER = (
    # An environment with a job in it cannot be deleted.
    "Microsoft.App/jobs",
    "Microsoft.Resources/deploymentScripts",
    "Microsoft.App/containerApps",
    "Microsoft.App/managedEnvironments",
    "Microsoft.ManagedIdentity/userAssignedIdentities",
    "Microsoft.KeyVault/vaults",
    "Microsoft.OperationalInsights/workspaces",
    "Microsoft.Network/privateEndpoints",
    # A private DNS zone with a virtual network link cannot be deleted.
    "Microsoft.Network/privateDnsZones/virtualNetworkLinks",
    "Microsoft.Network/privateDnsZones",
)
# Azure deletes a private endpoint's network interface with the endpoint.
DELETE_SKIP = ("Microsoft.Network/networkInterfaces",)
DELETE_AFTER_SUBNET = (
    "Microsoft.Network/natGateways",
    "Microsoft.Network/publicIPAddresses",
    "Microsoft.Network/virtualNetworks",
)
# The template's API versions. Without one, `az resource delete` takes the newest a type
# lists, which a region may not serve yet (eastus2 refused privateEndpoints 2026-07-01).
DELETE_API_VERSIONS = {
    "Microsoft.App/jobs": "2024-03-01",
    "Microsoft.Resources/deploymentScripts": "2023-08-01",
    "Microsoft.App/containerApps": "2024-03-01",
    "Microsoft.App/managedEnvironments": "2024-03-01",
    "Microsoft.ManagedIdentity/userAssignedIdentities": "2023-01-31",
    "Microsoft.KeyVault/vaults": "2023-07-01",
    "Microsoft.OperationalInsights/workspaces": "2023-09-01",
    "Microsoft.Network/privateEndpoints": "2024-05-01",
    "Microsoft.Network/privateDnsZones/virtualNetworkLinks": "2024-06-01",
    "Microsoft.Network/privateDnsZones": "2024-06-01",
    "Microsoft.Network/natGateways": "2024-05-01",
    "Microsoft.Network/publicIPAddresses": "2024-05-01",
    "Microsoft.Network/virtualNetworks": "2024-05-01",
}

QUOVY_REMINDER = (
    "What Quovy sees: open Settings → Private bridges in Quovy. A bridge that is "
    "running here but not listed as connected there usually cannot reach the Quovy "
    "API host on port 443, or holds a key Quovy has since replaced."
)
# install, import-image and upgrade verify the copy with cosign; without one on PATH
# (Cloud Shell) bridgectl fetches this release, checks the sha256, and caches it.
COSIGN_VERSION = "v3.1.4"
COSIGN_RELEASE_URL = f"https://github.com/sigstore/cosign/releases/download/{COSIGN_VERSION}/"
COSIGN_SHA256 = {
    "linux-amd64": "424e2c97d0b45fd7a6b608a87f090f35633f4c23ece5f092d48bba11aaf4bbfa",
    "linux-arm64": "ade83b7aac62e131cacfe96d958948b2150cc9efec46a570a2649b8e27dedad2",
    "darwin-amd64": "9d1e4abe2b6be279ed0d2ff706fde1ccd738747c834e3e6d44039c238867334f",
    "darwin-arm64": "9f9b8cd557cf2e5b3df3373a00baa005a86b02391e3e06dd0ce37b3a1533d3a4",
}
COSIGN_CACHE_DIR = "quovy-bridge"
COSIGN_INSTALL_URL = "https://docs.sigstore.dev/cosign/system_config/installation/"
# The username ACR expects with an Entra access token from 'az acr login --expose-token'.
ACR_TOKEN_USERNAME = "00000000-0000-0000-0000-000000000000"
