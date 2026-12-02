"""Azure stubs and fixtures the bridgectl tests share. Not a test module: discovery skips it."""

import contextlib
import getpass
import io
import json
import os
import re
import shutil
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from bridgectl_names import bridgectl

from bridgectl_lib import azure, constants, prompts, redeployment, signatures

SUBSCRIPTION = "00000000-0000-0000-0000-000000000000"
REGISTRY_ID = (
    f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-registry/providers/"
    "Microsoft.ContainerRegistry/registries/contosoacr"
)
IDENTITY_ID = (
    f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-bridge/providers/"
    "Microsoft.ManagedIdentity/userAssignedIdentities/quovy-bridge-identity"
)
ACCOUNT_ID = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-data/providers/Microsoft.Storage/storageAccounts/contosofiles"
VNET_ID = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-network/providers/Microsoft.Network/virtualNetworks/hub-vnet"
SUBNET_ID = (
    f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-network/providers/"
    "Microsoft.Network/virtualNetworks/hub-vnet/subnets/quovy-bridge-subnet"
)
KEY_VAULT_REF = {
    "name": "bridge-key",
    "keyVaultUrl": "https://quovy-bridge-abc123.vault.azure.net/secrets/quovy-bridge-key",
    "identity": IDENTITY_ID,
}
DATABASE_REF = {
    "name": "database-credentials",
    "keyVaultUrl": "https://quovy-bridge-abc123.vault.azure.net/secrets/quovy-bridge-database-credentials",
    "identity": IDENTITY_ID,
}
CUSTOMER_VAULT_ID = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-secrets/providers/Microsoft.KeyVault/vaults/kv-contoso"
DIGEST = "sha256:" + "b" * 64
IMAGE_A = "ghcr.io/quovy/quovy-bridge@sha256:" + "a" * 64


def container_app(resource_group="rg-bridge", name="quovy-bridge", key_stored=False, replicas="2", image=IMAGE_A,
                  allowed="https://ims.internal.example.com,rdp://desk-1.corp.internal", health_port=None,
                  database_stored=False):
    env = [
        {"name": "QUOVY_API_URL", "value": "https://api.quovy.com"},
        {"name": "BRIDGE_ALLOWED_ORIGINS", "value": allowed},
        {"name": "AZURE_CLIENT_ID", "value": "client-id"},
    ]
    secrets = []
    probes = {}
    if health_port:
        env.append({"name": "BRIDGE_HEALTH_PORT", "value": str(health_port)})
    if key_stored:
        env.append({"name": "QUOVY_BRIDGE_KEY", "secretRef": "bridge-key"})
        env.append({"name": "BRIDGE_KEY_VERSION", "value": "old-version"})
        secrets.append(dict(KEY_VAULT_REF))
        if health_port:
            probes = {"probes": [bridgectl.liveness_probe(health_port)]}
    if database_stored:
        env.append({"name": "BRIDGE_DATABASE_CREDENTIALS", "secretRef": "database-credentials"})
        env.append({"name": "BRIDGE_DATABASE_CREDENTIALS_VERSION", "value": "db-old"})
        secrets.append(dict(DATABASE_REF))
    return {
        "name": name,
        "resourceGroup": resource_group,
        "id": (
            f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{resource_group}/providers/"
            f"Microsoft.App/containerApps/{name}"
        ),
        "tags": {
            "workload": "quovy-private-bridge",
            "replicas": replicas,
            "keyStored": "true" if key_stored else "false",
            **({"databaseCredentialsStored": "true"} if database_stored else {}),
        },
        "identity": {"userAssignedIdentities": {IDENTITY_ID: {"clientId": "client-id", "principalId": "principal-id"}}},
        "properties": {
            "environmentId": "/env/id",
            "runningStatus": "Running",
            "latestRevisionName": f"{name}--rev1",
            "configuration": {"secrets": secrets},
            "template": {
                "containers": [
                    {
                        "name": "quovy-bridge",
                        "image": image,
                        # Read with a newer API than bridgectl writes with; a PATCH carrying it gets a 400.
                        "imageType": "ContainerImage",
                        "resources": {"cpu": 0.25, "memory": "0.5Gi"},
                        "env": env,
                        **({} if key_stored else {"command": ["/bin/sh", "-c", "exec sleep infinity"]}),
                        **probes,
                    }
                ],
                "scale": (
                    {"minReplicas": int(replicas), "maxReplicas": int(replicas), "rules": []}
                    if key_stored
                    else {
                        "minReplicas": 0,
                        "maxReplicas": 1,
                        "rules": [{"name": "parked", "custom": {"type": "cron", "metadata": {"desiredReplicas": "1"}}}],
                    }
                ),
            },
        },
    }


def tagged(resource_type, name):
    return {"id": f"/rg/{name}", "type": resource_type, "name": name, "location": "westeurope"}


def assert_az_accepts(args):
    """Fail the way az does on argument combinations it refuses, which a canned answer would hide."""
    if "--tag" in args and ({"-g", "--resource-group"} & set(args)):
        raise AssertionError(f"az refuses --tag together with --resource-group: {list(args)}")


# What az prints when the caller may not read a resource: a failure, not an absence.
AZ_DENIED = "ERROR: (AuthorizationFailed) The client does not have authorization to perform action"
REGISTRY_NOT_FOUND = "ERROR: The resource with name 'nosuch' and type 'Microsoft.ContainerRegistry/registries' could not be found"


class FakeAzure:
    """Answers az and Resource Manager calls from canned data and records writes."""

    def __init__(self, apps=(), vaults=("quovy-bridge-abc123",), stored_version="v2"):
        self.apps = list(apps)
        self.vaults = list(vaults)
        self.stored_version = stored_version
        self.requests = []
        self.az_calls = []
        self.registry = {"loginServer": "contosoacr.azurecr.io", "id": REGISTRY_ID}
        self.missing_sources = set()
        self.import_failure = None
        # What 'az acr login --expose-token' answers; None means a token.
        self.login_failure = None
        self.manifest_present = True
        # Answers for the first `acr manifest show` calls, in order, then manifest_present; a string is az's error.
        self.manifest_answers = []
        self.group_location = "westeurope"
        self.spec_files = None
        self.spec_versions = ["0.1.0"]
        self.ts_result = (f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-bridge/providers/Microsoft.Resources/templateSpecs/quovy-private-bridge/versions/0.1.0", True)
        # What listSecrets returns: the values the list output never carries.
        self.secret_values = None
        self.tags_after_patch = None
        self.live_logs = ("", False)
        # appLogsConfiguration's workspace (null with the template's azure-monitor destination)
        # and the workspace resource id the quovy-bridge-logs diagnostic setting names.
        self.env_workspace = "workspace-id"
        self.diagnostic_workspace = None
        self.role_assignments = []
        self.resources = []
        # What `resource list` returns once a deployment has run, when it differs.
        self.resources_after_deploy = None
        self.deployments = []
        self.storage_account = ACCOUNT_ID
        # 'az account show': the subscription 'az account set' selected.
        self.selected_subscription = SUBSCRIPTION
        self.cosign = mock.Mock(return_value=("", True))
        self.purge_protection = None
        self.purge_result = ("", True)
        # Resource ids whose 'az resource delete' fails, with az's message.
        self.delete_failures = {}
        self.subnets = None
        # 'network vnet show --ids' for install's subnet allocation: a /16 with its first /24 in use.
        self.vnet = {"addressSpace": {"addressPrefixes": ["10.0.0.0/16"]}, "subnets": [{"addressPrefix": "10.0.0.0/24"}]}
        # Candidates install lists when a flag is missing: group names, vnet records.
        self.groups = ["rg-bridge"]
        self.vnets = [{"id": VNET_ID, "name": "hub-vnet", "resourceGroup": "rg-network", "location": "westeurope"}]
        self.environment_apps = None
        # The subscription az uses without --subscription; the bridge's resources all live in SUBSCRIPTION.
        self.active_subscription = SUBSCRIPTION
        # 'network vnet subnet show --query privateEndpoints[].id' answers, by subnet name.
        self.subnet_endpoints = {}
        # redeploy's subnet show answers ({networkSecurityGroup, routeTable, serviceEndpoints}), by subnet name.
        # The bridge subnet always exists; any other subnet is missing unless listed.
        self.subnet_attachments = {}
        # az's error for that subnet show, by subnet name.
        self.subnet_read_failures = {}
        # az's error for 'network vnet show --ids', as when the network is gone or unreadable.
        self.vnet_read_failure = None
        # provisioningState answers for the GETs after a PATCH, in order; then none.
        self.provisioning = []
        # The same for the GETs before the first PATCH, while another writer's update provisions.
        self.provisioning_before = []
        # 'az keyvault show --name' answers for the customer's own vaults.
        self.key_vaults = {"kv-contoso": {"id": CUSTOMER_VAULT_ID, "rbac": True}}
        # Scopes 'role assignment list --all --include-inherited' returns.
        self.role_scopes = []
        # 'role assignment list --assignee-object-id <principal> --all' answers by principal; a string is az's error.
        self.held_assignments = {}
        # Assignment ids whose 'role assignment delete --ids' fails, with az's message.
        self.role_delete_failures = {}
        # az's message for a failing 'role assignment create'.
        self.role_create_failure = None
        # 'containerapp job show' and the newest 'job execution list' entry; a (message, False) pair is az failing,
        # and a list answers successive reads in order (the last one repeats).
        self.import_job = None
        # az's error text for a failing 'containerapp replica list'.
        self.replica_list_error = None
        self.job_execution = None
        # Resource Manager GETs of the import job's two secrets and the database credentials, by name; absent is a 404.
        self.vault_secrets = {}
        # The status every container app or job PATCH is refused with, to test what a failure after a stored secret says.
        self.patch_status = None
        # The parameters file 'deployment group create' read, before its temp dir went.
        self.parameters_seen = None

    def run_az(self, args, allow_failure=False):
        assert_az_accepts(args)
        head = tuple(args[:2])
        self.az_calls.append(list(args))
        if head == ("containerapp", "job"):
            if args[2] == "show":
                job = self.import_job
                if isinstance(job, list):
                    job = job.pop(0) if len(job) > 1 else job[0]
                if isinstance(job, tuple):
                    return job
                return (json.dumps(job), True) if job else ("ERROR: (ResourceNotFound)", False)
            return json.dumps(self.job_execution)
        if head == ("acr", "show"):
            if isinstance(self.registry, tuple):
                return self.registry
            return (json.dumps(self.registry), True) if self.registry else (REGISTRY_NOT_FOUND, False)
        if head == ("acr", "login"):
            return self.login_failure or ("fake-acr-token", True)
        if head == ("acr", "import"):
            if self.import_failure:
                return self.import_failure
            source = args[args.index("--source") + 1]
            if any(source.endswith(suffix) for suffix in self.missing_sources):
                return (f"ERROR: manifest for {source} not found", False)
            return ("", True)
        if head == ("acr", "manifest"):
            present = self.manifest_answers.pop(0) if self.manifest_answers else self.manifest_present
            if isinstance(present, str):
                return present, False
            return ("", True) if present else ("ERROR: Error: manifest unknown: manifest unknown", False)
        if head == ("group", "show"):
            return (self.group_location, True) if self.group_location else ("ERROR: ResourceGroupNotFound", False)
        if head == ("ts", "create"):
            self.spec_files = {
                flag: json.loads(Path(args[args.index(flag) + 1]).read_text())
                for flag in ("--template-file", "--ui-form-definition")
            }
            return self.ts_result
        if head == ("ts", "list"):
            return json.dumps(self.spec_versions), True
        if head == ("containerapp", "list"):
            if "--environment" in args:
                if self.subscription_of(args) != SUBSCRIPTION:
                    return json.dumps([])
                names = self.environment_apps if self.environment_apps is not None else [a["name"] for a in self.apps]
                return json.dumps(names)
            return json.dumps(self.apps)
        if head == ("containerapp", "logs"):
            return self.live_logs
        if head == ("resource", "show"):
            return json.dumps(self.purge_protection)
        if head == ("keyvault", "purge"):
            return self.purge_result
        if head == ("keyvault", "show"):
            vault = self.key_vaults.get(args[args.index("--name") + 1])
            if isinstance(vault, tuple):
                return vault
            return (json.dumps(vault), True) if vault else ("ERROR: The Vault 'x' not found", False)
        if head == ("keyvault", "list"):
            group = args[args.index("--resource-group") + 1]
            vaults = [v for v in self.vaults if v.endswith(group[-3:])] if len(self.vaults) > 1 else self.vaults
            return json.dumps(vaults)
        if head == ("account", "get-access-token"):
            return "token"
        if head == ("account", "show"):
            return json.dumps({"id": self.selected_subscription, "name": "Contoso production"})
        if head == ("extension", "show"):
            return "", True
        if head == ("containerapp", "env"):
            if "properties.vnetConfiguration.infrastructureSubnetId" in args:
                return json.dumps(SUBNET_ID)
            return json.dumps(self.env_workspace)
        if head == ("monitor", "diagnostic-settings"):
            return (self.diagnostic_workspace, True) if self.diagnostic_workspace else ("ERROR: (ResourceNotFound)", False)
        if head == ("monitor", "log-analytics") and args[2] == "workspace":
            return json.dumps("diagnostic-customer-id")
        if head == ("containerapp", "replica"):
            if self.replica_list_error:
                raise bridgectl.BridgectlError(bridgectl.az_failure(args, self.replica_list_error))
            return json.dumps([{"name": "r1", "state": "Running", "restarts": 3}])
        if head == ("monitor", "log-analytics"):
            return json.dumps(
                [{"TimeGenerated": "t2", "Log": "bridge.connected"}, {"TimeGenerated": "t1", "Log": "bridge.fetch"}]
            )
        if head == ("storage", "account"):
            if isinstance(self.storage_account, tuple):
                return self.storage_account
            return (self.storage_account, True) if self.storage_account else ("ERROR: (ResourceNotFound) not found", False)
        if head == ("identity", "show"):
            return json.dumps(f"principal-{args[args.index('--ids') + 1].rsplit('/', 1)[-1]}")
        if head == ("role", "assignment"):
            if args[2] == "list":
                if "--assignee-object-id" in args:
                    held = self.held_assignments.get(args[args.index("--assignee-object-id") + 1], [])
                    return (held, False) if isinstance(held, str) else (json.dumps(held), True)
                if "--all" in args:
                    return json.dumps(self.role_scopes)
                if isinstance(self.role_assignments, dict):
                    # Keyed by role name, or by scope for roles granted at several scopes.
                    scope = args[args.index("--scope") + 1]
                    if scope in self.role_assignments:
                        return json.dumps(self.role_assignments[scope])
                    return json.dumps(self.role_assignments.get(args[args.index("--role") + 1], []))
                return json.dumps(self.role_assignments)
            if allow_failure:
                failure = self.role_delete_failures.get(args[args.index("--ids") + 1])
                return (failure, False) if failure else ("", True)
            if args[2] == "create" and self.role_create_failure:
                raise bridgectl.BridgectlError(bridgectl.az_failure(args, self.role_create_failure))
            return ""
        if head == ("resource", "list"):
            return json.dumps(self.resources)
        if head == ("network", "vnet") and args[2] == "show":
            if self.vnet_read_failure:
                raise bridgectl.BridgectlError(self.vnet_read_failure)
            if "subnets[].name" in args:
                return json.dumps(self.subnets) if self.subnets is not None else ""
            return json.dumps(self.vnet) if self.vnet is not None else ""
        if head == ("network", "vnet") and args[2:4] == ["subnet", "show"]:
            subnet = arg_after(args, "--ids").rsplit("/", 1)[-1]
            if arg_after(args, "--query") == redeployment.SUBNET_ATTACHMENTS_QUERY:
                attached = self.subnet_attachments.get(subnet)
                if subnet in self.subnet_read_failures:
                    shown, ok = self.subnet_read_failures[subnet], False
                elif attached is None and subnet != SUBNET_ID.rsplit("/", 1)[-1]:
                    shown, ok = f"ERROR: (NotFound) Resource '{subnet}' was not found.", False
                else:
                    shown, ok = json.dumps({"networkSecurityGroup": None, "routeTable": None, "serviceEndpoints": None, "natGateway": None, **(attached or {})}), True
                if allow_failure:
                    return shown, ok
                if not ok:
                    raise bridgectl.BridgectlError(bridgectl.az_failure(args, shown))
                return shown
            return json.dumps(self.subnet_endpoints.get(subnet, []))
        if head == ("network", "vnet") and args[2] == "list":
            location = re.search(r"location=='([^']+)'", args[args.index("--query") + 1]).group(1)
            return json.dumps([v for v in self.vnets if v["location"] == location])
        if head == ("group", "list"):
            return json.dumps(self.groups)
        if head == ("resource", "delete") and args[args.index("--ids") + 1] in self.delete_failures:
            raise bridgectl.BridgectlError(self.delete_failures[args[args.index("--ids") + 1]])
        if head in (("resource", "delete"), ("network", "vnet")):
            return ""
        if head == ("deployment", "group"):
            if args[2] == "create":
                self.parameters_seen = json.loads(Path(args[args.index("--parameters") + 1][1:]).read_text())
                if self.resources_after_deploy is not None:
                    self.resources = self.resources_after_deploy
            if args[2] == "list":
                return json.dumps(self.deployments)
            if args[2] == "what-if":
                return "~ Microsoft.App/containerApps/quovy-bridge (what-if output)"
            return ""
        if head == ("tag", "update"):
            return ""
        raise AssertionError(f"unexpected az call: {args}")

    def subscription_of(self, args):
        return arg_after(args, "--subscription") if "--subscription" in args else self.active_subscription

    def arm_request(self, token, method, url, body=None):
        self.requests.append((method, url, body))
        if method == "PATCH" and self.patch_status:
            raise bridgectl.BridgectlError(
                f"Azure rejected the PATCH request ({self.patch_status}): refused",
                status=self.patch_status,
                next_step=bridgectl.arm_next_step(self.patch_status, "PATCH"),
            )
        for name in (bridgectl.PULL_TOKEN_SECRET_NAME, bridgectl.IMPORT_STATE_SECRET_NAME, bridgectl.DATABASE_VAULT_SECRET_NAME):
            if f"/secrets/{name}?" in url and method == "GET":
                if name not in self.vault_secrets:
                    raise bridgectl.BridgectlError("Azure rejected the GET request (404): not found", status=404)
                if isinstance(self.vault_secrets[name], Exception):
                    raise self.vault_secrets[name]
                return self.vault_secrets[name]
        if "Microsoft.KeyVault" in url and method == "PUT":
            return {"properties": {"secretUriWithVersion": f"https://v.vault.azure.net/secrets/quovy-bridge-key/{self.stored_version}"}}
        if "Microsoft.KeyVault" in url and method == "GET":
            if self.stored_version is None:
                raise bridgectl.BridgectlError("Azure rejected the GET request (404): not found", status=404)
            return {"properties": {"secretUriWithVersion": f"https://v.vault.azure.net/secrets/quovy-bridge-key/{self.stored_version}"}}
        if url.endswith("/listSecrets?api-version=2024-03-01") and method == "POST":
            if self.secret_values is None:
                return {"value": [dict(s) for s in self.apps[0]["properties"]["configuration"]["secrets"]]}
            return {"value": self.secret_values}
        if "Microsoft.App/containerApps" in url and method == "GET":
            # ARM's GET carries no resourceGroup, which the az list output does.
            app = json.loads(json.dumps(next(a for a in self.apps if url.startswith(bridgectl.ARM + a["id"] + "?"))))
            del app["resourceGroup"]
            patched = any(r[0] == "PATCH" for r in self.requests)
            answers = self.provisioning if patched else self.provisioning_before
            app["properties"]["provisioningState"] = answers.pop(0) if answers else "Succeeded"
            # A PATCH replaces tags and containers whole (measured on Container Apps 2024-03-01).
            for _method, patch_url, patch in [r for r in self.requests if r[0] == "PATCH" and r[2]]:
                if patch_url.split("?")[0] != url.split("?")[0]:
                    continue
                if "tags" in patch:
                    app["tags"] = dict(patch["tags"])
                containers = ((patch.get("properties") or {}).get("template") or {}).get("containers")
                if containers is not None:
                    app["properties"]["template"]["containers"] = json.loads(json.dumps(containers))
            if self.tags_after_patch is not None and patched:
                app["tags"] = self.tags_after_patch
            return app
        return {}


@contextlib.contextmanager
def fake_azure(fake, key="qbr_" + "k" * 40, which="/usr/bin/cosign"):
    """which is what shutil.which answers for cosign; None means cosign is not installed."""
    found = mock.Mock(side_effect=lambda name: which if name == "cosign" else None)
    prompt = mock.Mock(return_value=key)
    signatures.cosign_path.cache_clear()
    # An empty cache, so a cosign fetched on this machine cannot stand in for the one PATH lacks.
    with tempfile.TemporaryDirectory() as cache, mock.patch.dict(os.environ, {"XDG_CACHE_HOME": cache}
    ), mock.patch.object(azure, "run_az", fake.run_az), mock.patch.object(azure, "arm_request", fake.arm_request
    ), mock.patch.object(getpass, "getpass", prompt), mock.patch.object(signatures, "run_cosign", fake.cosign
    ), mock.patch.object(shutil, "which", found), mock.patch.object(prompts, "stdin_is_terminal", return_value=True
    ), mock.patch.object(urllib.request, "urlopen", side_effect=urllib.error.URLError("tests are offline")):
        yield prompt


def run_main(argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        bridgectl.main(argv)
    return out.getvalue()


def patches(fake):
    return [r for r in fake.requests if r[0] == "PATCH"]


def patched_container(fake):
    return patches(fake)[0][2]["properties"]["template"]["containers"][0]


def patched_env(fake):
    return {item["name"]: item.get("value") for item in patched_container(fake)["env"]}


def az_call(fake, *head):
    return next(c for c in fake.az_calls if c[: len(head)] == list(head))


def arg_after(call, flag):
    return call[call.index(flag) + 1]


def releases_file(directory, entries):
    path = Path(directory) / "releases.json"
    path.write_text(json.dumps(entries))
    return str(path)


def with_releases(testcase, entries):
    """Patch the copy's own releases.json (constants.RELEASES_PATH) to list entries."""
    directory = tempfile.TemporaryDirectory()
    testcase.addCleanup(directory.cleanup)
    return mock.patch.object(constants, "RELEASES_PATH", Path(releases_file(directory.name, entries)))


def github_releases(version, entries):
    """fetch_text side effect serving main/VERSION and that tag's releases.json."""
    answers = {"VERSION": f"{version}\n", "releases.json": json.dumps(entries)}
    return lambda url, missing=None: answers[url.rsplit("/", 1)[1]]


RELEASES = [
    {"version": "0.1.0", "bridge": "0.6.1", "image": f"ghcr.io/quovy/quovy-bridge@{DIGEST}", "signingIdentity": "https://github.com/example/"},
    {"version": "0.0.9", "bridge": "0.6.0", "image": "ghcr.io/quovy/quovy-bridge@sha256:" + "c" * 64},
]
IMPORT_ARGV = ["import-image", "--registry", "contosoacr", "--digest", DIGEST, "--token-name", "cust-token", "--tag", "0.6.1"]
AGENT_DIGEST = "sha256:" + "e" * 64


def with_agent(app, image=f"contosoacr.azurecr.io/datadog-agent@{AGENT_DIGEST}", site="datadoghq.eu"):
    """An installation set-datadog-key has already run on."""
    agent = bridgectl.datadog_agent_container(image, site, "quovy-bridge-abc123", bridgectl.datadog_tags(("wsp_1", "brg_2")))
    agent["env"].append({"name": "DATADOG_API_KEY_VERSION", "value": "dd-old"})
    app["properties"]["template"]["containers"].append(agent)
    app["properties"]["template"]["volumes"] = [bridgectl.datadog_volume()]
    app["properties"]["configuration"]["secrets"] += [
        {"name": "datadog-api-key", "keyVaultUrl": "https://quovy-bridge-abc123.vault.azure.net/secrets/quovy-bridge-datadog-api-key", "identity": IDENTITY_ID},
        {"name": "datadog-checks", "value": bridgectl.datadog_http_check(8080)},
    ]
    app["tags"]["datadogApiKeyStored"] = "true"
    return app


def with_quovy_agent(app, image=f"contosoacr.azurecr.io/datadog-agent@{AGENT_DIGEST}"):
    """An installer 0.3.0 deployment: the agent reads the key the bridge writes for it."""
    agent = bridgectl.datadog_agent_container(image, "unused", "quovy-bridge-abc123", "unused")
    agent["command"] = ["/bin/sh", "-c", f"rm -rf /etc/services.d/sysprobe; until [ -s {bridgectl.DATADOG_KEYS_PATH}/api_key ]; do sleep 5; done; exec /bin/entrypoint.sh"]
    agent["env"][:4] = [
        {"name": "DD_API_KEY", "value": "ENC[api_key]"},
        {"name": "DD_SITE", "value": "ENC[site]"},
        {"name": "DD_HOSTNAME", "value": "quovy-bridge-abc123"},
        {"name": "DD_TAGS", "value": f"{bridgectl.DATADOG_BASE_TAGS} {bridgectl.DATADOG_QUOVY_TAG_HANDLES}"},
        {"name": "DD_SECRET_BACKEND_TYPE", "value": "file.text"},
        {"name": "DD_SECRET_BACKEND_CONFIG", "value": json.dumps({"secrets_path": bridgectl.DATADOG_KEYS_PATH})},
        {"name": "DD_SECRET_REFRESH_INTERVAL", "value": "60"},
    ]
    mount = {"volumeName": bridgectl.DATADOG_KEYS_VOLUME_NAME, "mountPath": bridgectl.DATADOG_KEYS_MOUNT}
    agent["volumeMounts"].append(mount)
    bridge = app["properties"]["template"]["containers"][0]
    bridge["env"].append({"name": "BRIDGE_DATADOG_DIR", "value": bridgectl.DATADOG_KEYS_PATH})
    bridge["volumeMounts"] = [mount]
    app["properties"]["template"]["containers"].append(agent)
    app["properties"]["template"]["volumes"] = [
        bridgectl.datadog_volume(),
        {"name": bridgectl.DATADOG_KEYS_VOLUME_NAME, "storageType": "EmptyDir"},
    ]
    app["properties"]["configuration"]["secrets"] += [{"name": "datadog-checks", "value": bridgectl.datadog_http_check(8080)}]
    return app


JOB_IMAGE ="contosoacr.azurecr.io/quovy-bridge-import@sha256:" + "c" * 64


def import_job(auto_upgrade="false", token_name="contoso"):
    env = {
        "PULL_TOKEN_NAME": token_name,
        "AUTO_UPGRADE": auto_upgrade,
        "PULL_TOKEN_SECRET": "quovy-bridge-pull-token",
        "STATE_SECRET": "quovy-bridge-import-state",
    }
    return {
        "name": "quovy-bridge-import",
        "id": f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-bridge/providers/Microsoft.App/jobs/quovy-bridge-import",
        "tags": {"workload": "quovy-private-bridge"},
        "properties": {
            "template": {
                "containers": [
                    {
                        "name": "quovy-bridge-import",
                        "image": JOB_IMAGE,
                        # Read back with a newer API than bridgectl writes with; a PATCH carrying it gets a 400.
                        "imageType": "ContainerImage",
                        "env": [{"name": k, "value": v} for k, v in env.items()],
                        "resources": {"cpu": 0.5, "memory": "1Gi"},
                    }
                ]
            }
        },
    }
