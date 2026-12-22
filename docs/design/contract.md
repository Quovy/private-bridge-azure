# Template and bridgectl contract

What `infra/main.bicep` deploys and what `bridgectl.py` may change afterwards, with the Azure
behaviour each rule rests on. [SECURITY.md](../../SECURITY.md) lists every write this package
makes; this page says why the template and the tool are shaped the way they are. Where a
statement rests on a measurement rather than on Azure's documentation, the date of the
measurement is given.

`tests/docs_parity_test.py` fails when the parameter table or the outputs list below drifts from
`infra/main.json`.

## Names

These names are the same in the template, the portal form, `bridgectl.py` and the docs.

| Thing | Name |
| --- | --- |
| Container app | `<baseName>` (default `quovy-bridge`) |
| The bridge container inside it | always `quovy-bridge`, whatever `baseName` is, so `bridgectl` can address it |
| Image repository | `quovy-bridge` (agent: `datadog-agent`, release import job: `quovy-bridge-import`) |
| Key Vault secret holding the bridge key | `quovy-bridge-key` |
| App secret referencing it | `bridge-key` |
| Log Analytics workspace | `<baseName>-logs` (when `logAnalyticsWorkspaceResourceId` is empty) |
| Key Vault | `<baseName>-<uniqueString(subscription, resource group, baseName)>`, cut to 24 characters |
| Bridge identity | `<baseName>-identity` |
| Container Apps environment | `<baseName>-environment` |
| New network, bridge subnet, vault subnet | `<baseName>-vnet`, `<baseName>-subnet`, `<baseName>-vault-subnet` |
| NAT gateway, public IP | `<baseName>-nat`, `<baseName>-egress-ip` |
| Vault private endpoint, DNS link | `<baseName>-vault-pe`, `<baseName>-link` |
| Release import identity, job, script | `<baseName>-import-identity`, `<baseName>-import`, `<baseName>-import-release` |
| Diagnostic settings | `quovy-bridge-logs` (Container Apps environment), `quovy-bridge-vault-logs` (Key Vault) |
| Template Spec `install` creates | `quovy-private-bridge`, version = the installer `VERSION` |

`bridgectl` finds an installation by the tag `workload=quovy-private-bridge`; `--resource-group`
picks one when there are several.

## Parameters

Scope: resource group. Type is the ARM type in `infra/main.json` (`@secure()` strings are
`securestring`). "required" means the template has no default.

| Parameter | Type | Default | Notes |
| --- | --- | --- | --- |
| `baseName` | string | `quovy-bridge` | Prefixes every name. 3-20 characters, lowercase letters, digits and hyphens, starting with a letter, ending with a letter or digit, no `--` (Key Vault's naming rule). Enforced with `fail()` before anything is created, and by the form's regex. |
| `location` | string | `resourceGroup().location` | |
| `networkMode` | string | `existing` | `existing` adds subnets to your network (in that network's own resource group); `new` creates `<baseName>-vnet`. |
| `virtualNetworkResourceId` | string | `''` | Required with `existing`. |
| `vnetAddressPrefix` | string | `10.0.0.0/16` | `new` only. |
| `bridgeSubnetPrefix` | string | `10.0.250.0/27` | The bridge subnet, in either mode, delegated to `Microsoft.App/environments`. /27 or larger. |
| `networkSecurityGroupId` | string | `''` | Your network security group, attached to the bridge subnet. Every deployment writes that subnet, and a write without a group detaches the one it has, so a group attached by hand is kept only if named here. `redeploy` passes the group on the subnet now. Must be a `Microsoft.Network/networkSecurityGroups` resource ID, enforced with `fail()`. It must be in the network's region. |
| `routeTableId` | string | `''` | Your route table, attached to the bridge subnet (for example one that sends egress through your firewall). Kept or detached on each deployment like `networkSecurityGroupId`; `redeploy` passes the route table on the subnet now. Must be a `Microsoft.Network/routeTables` resource ID, enforced with `fail()`. |
| `serviceEndpoints` | array | `[]` | Service endpoints on the bridge subnet, each `{ service, locations }` (and `networkIdentifier` where set) as the subnet API takes them. A deployment writes exactly this list; `redeploy` passes the endpoints on the subnet now. Not in the form. |
| `containerImage` | string | required | `infra/main.parameters.json` and each release pin it by digest. The deployment fails unless it contains `@sha256:` (or `allowUnpinnedImage`), and, with a private registry, unless it is in that registry. |
| `allowUnpinnedImage` | bool | `false` | Rehearsals only; not in the form. |
| `containerRegistryResourceId` | string | `''` | Empty: the app pulls from Quovy's registry without signing in. When set (your own registry, opt-in): `AcrPull` for the bridge identity on that registry, and the app pulls with that identity. |
| `quovyApiUrl` | string | `https://bridge.quovy.com` | The host serves only the bridge API. |
| `allowedAddresses` | array | `[]` | Joined with `,` into `BRIDGE_ALLOWED_ORIGINS`. Empty connects idle until addresses are added with `bridgectl` (bridge 0.11.6+; older bridges exit when empty). |
| `replicas` | int | `2` | 1-5. |
| `bridgeKey` | securestring | `''` | Written only as the secret `quovy-bridge-key` (never a tag, output or env value); must start with `qbr_`. Sets `BRIDGE_KEY_VERSION` from the new secret version so a new key rolls a revision. |
| `keyStored` | bool | `false` | The key is already in the vault. With `keyStored` or `bridgeKey` the bridge starts; with neither it is parked (see below). |
| `databaseCredentialsStored` | bool | `false` | Attaches `quovy-bridge-database-credentials` as app secret `database-credentials` and `BRIDGE_DATABASE_CREDENTIALS`. Only `bridgectl set-database-credentials` writes that secret. |
| `azureIdentityScopes` | string | `''` | `BRIDGE_AZURE_IDENTITY_SCOPES` when non-empty. Written after install by `bridgectl identity-scope`. |
| `smbCredentials` | string | `''` | `BRIDGE_SMB_CREDENTIALS` when non-empty: JSON naming each file server's account and the `kv://` address of its password, never a password. Written by `bridgectl smb-login`; not in the form. |
| `httpsProxy` | string | `''` | `HTTPS_PROXY` for the bridge and the import job. |
| `noProxy` | string | `''` | `NO_PROXY`. The image sets `NODE_USE_ENV_PROXY=1`, so without it allowlisted internal hosts also go through the proxy. |
| `staticEgressIp` | bool | `false` | NAT gateway and public IP on the bridge subnet. Without it the bridge still has outbound access, from addresses that change; only an IP allowlist on the far side needs it. |
| `natGatewayId` | string | `''` | Your NAT gateway, attached to the bridge subnet. Only without `staticEgressIp`; both set is a `fail()`. Kept or detached on each deployment like `networkSecurityGroupId`; `redeploy` passes the gateway on the subnet now, or none with `staticEgressIp`. Must be a `Microsoft.Network/natGateways` resource ID, enforced with `fail()`. |
| `logAnalyticsWorkspaceResourceId` | string | `''` | Optional resource ID of an existing Log Analytics or Microsoft Sentinel workspace (same or another subscription). When set, the template skips creating `<baseName>-logs` and routes both `quovy-bridge-logs` and `quovy-bridge-vault-logs` there. Must be a `Microsoft.OperationalInsights/workspaces` resource ID, enforced with `fail()`. |
| `logRetentionDays` | int | `90` | Used only when creating `<baseName>-logs` (`logAnalyticsWorkspaceResourceId` is empty). |
| `sentinelLogsEndpoint` | string | `''` | Optional Data Collection Endpoint (DCE) or DCR Logs Ingestion URI (`https://<host>.monitor.azure.com`) for Microsoft Sentinel audit export (`BRIDGE_SENTINEL_ENDPOINT`, trailing `/` stripped). Set together with `sentinelDcrImmutableId`, or leave both empty; enforced with `fail()`. |
| `sentinelDcrImmutableId` | string | `''` | Optional immutable ID (`dcr-<32 lowercase hex>`) of the Sentinel Data Collection Rule (`BRIDGE_SENTINEL_DCR_ID`). Set together with `sentinelLogsEndpoint`, or leave both empty; enforced with `fail()`. |
| `sentinelStreamName` | string | `Custom-QuovyBridgeAudit_CL` | Custom Logs Ingestion API stream name (`BRIDGE_SENTINEL_STREAM`, `Custom-<name>_CL`). Set on the container only when Sentinel is configured; enforced with `fail()`. |
| `sentinelDcrResourceId` | string | `''` | Optional `Microsoft.Insights/dataCollectionRules` resource ID (same or another subscription) so `sentinel-access.bicep` grants the bridge identity `Monitoring Metrics Publisher` (`3913510d-42f4-4e42-8a64-420c390055eb`) on it. Requires Sentinel configured; leave empty if a SOC admin grants the role separately. Enforced with `fail()`. |
| `keyVaultPrivateEndpoint` | bool | `false` | Vault reachable only through a private endpoint: vault subnet, endpoint, `privatelink.vaultcore.azure.net` zone linked to the network, vault `publicNetworkAccess: Disabled` and `defaultAction: Deny`. |
| `keyVaultSubnetPrefix` | string | `10.0.250.32/28` | A second, undelegated subnet: a subnet delegated to `Microsoft.App/environments` cannot hold a private endpoint's network interface. |
| `keyVaultSubnetNetworkSecurityGroupId` | string | `''` | Your network security group, attached to the vault subnet. Used only with `keyVaultPrivateEndpoint`. Kept or detached on each deployment like `networkSecurityGroupId`; `redeploy` passes the group on the vault subnet now. Must be a `Microsoft.Network/networkSecurityGroups` resource ID, enforced with `fail()`. |
| `keyVaultSubnetRouteTableId` | string | `''` | Your route table, attached to the vault subnet. Used only with `keyVaultPrivateEndpoint`. Kept or detached like `routeTableId`; `redeploy` passes the route table on the vault subnet now. Must be a `Microsoft.Network/routeTables` resource ID, enforced with `fail()`. |
| `keyVaultSubnetServiceEndpoints` | array | `[]` | Service endpoints on the vault subnet, as in `serviceEndpoints`. Used only with `keyVaultPrivateEndpoint`. `redeploy` passes the endpoints on the vault subnet now. Not in the form. |
| `enablePurgeProtection` | bool | `false` | Emitted as `null` when false (Azure rejects an explicit `false`). Cannot be turned off later. |
| `customCaCertificate` | string | `''` | PEM chain as app secret `custom-ca`, mounted at `/etc/quovy/ca.pem`, `NODE_EXTRA_CA_CERTS` points at it. The import job gets the same secret and mount, with `CUSTOM_CA_FILE` pointing at it. A secret volume is the only file mount Container Apps offers without a storage account. |
| `healthPort` | int | `8080` | 0-65535. `BRIDGE_HEALTH_PORT` and the liveness probe when non-zero; the bridge serves nothing when it is unset. Needs bridge 0.7.0 or later; 0 for an older image. |
| `datadogApiKeyStored` | bool | `false` | Runs the agent with the key `bridgectl set-datadog-key` stored as `quovy-bridge-datadog-api-key`. Not in the form. |
| `datadogAgent` | bool | `true` | Runs the agent with the key Quovy sends the bridge (see Datadog agent). `install` presets it false when no agent image comes with the release. Not in the form. |
| `datadogSite` | string | `datadoghq.com` | `DD_SITE` for a stored key; one of the seven Datadog sites. |
| `datadogAgentImage` | string | `''` | Pinned by digest, in the bridge's registry (Quovy's when there is no private registry). The parameters file and `install` set it from the release. |
| `datadogTags` | string | `''` | Extra host tags. |
| `pullTokenName` | string | `''` | Name of the registry pull token Quovy issued; required with a token. |
| `pullToken` | securestring | `''` | Written only as the secret `quovy-bridge-pull-token` and the deployment script's `secureValue`. Turns on the release import (see below). |
| `pullTokenExpiry` | string | `''` | `YYYY-MM-DD`, required with a token; set as the secret's `exp` attribute. |
| `pullTokenStored` | bool | `false` | The token is already in the vault: keeps the import job without writing the token again. `redeploy` sets it from the job's existence. |
| `importJobImage` | string | `''` | Pinned by digest, in the bridge's registry; `install` sets it from the release. |
| `autoUpgrade` | bool | `false` | Lets the import job move the bridge onto each release it imports. |
| `releaseRepository` | string | `quovy-bridge` | Rehearsals only. |
| `releaseTag` | string | `stable` | The tag the release pipeline moves; rehearsals only. |
| `resourceTags` | object | `{}` | Customer tags to keep, keyed by resource name. Not in the form. See Tags. |

Outputs: `containerAppName`, `keyVaultName`, `identityClientId`, `identityPrincipalId`, `egressIp`
(empty without a static egress IP), `importJobName` (empty without a pull token).

The portal form (`infra/createUiDefinition.json`) asks on Basics for the bridge key, the replica
count and **Show advanced settings** (unticked by default). The Advanced step is visible only
when that box is ticked; unticked, every parameter it sets deploys the default in the table above
(the images deploy `main.parameters.json`'s digests), whatever the hidden fields hold.

## Resources

- Log Analytics workspace, `PerGB2018` (created only when `logAnalyticsWorkspaceResourceId` is empty;
  otherwise diagnostic settings route straight to the supplied workspace, including cross-subscription).
- Key Vault: RBAC authorization, soft delete 7 days, purge protection only with
  `enablePurgeProtection`. Its only secrets are the ones named on this page. Diagnostic setting
  `quovy-bridge-vault-logs` sends `AuditEvent` logs to the workspace (still without `sharedKey` or
  `listKeys()`).
- Bridge identity (user-assigned) with Key Vault Secrets User
  (`4633458b-17de-408a-b874-0445c86b69e6`) on the vault.
- Container Apps environment: Consumption workload profile, `internal: true`, the bridge subnet
  as its infrastructure subnet, `appLogsConfiguration.destination: azure-monitor`, plus the
  diagnostic setting `quovy-bridge-logs` sending `ContainerAppConsoleLogs` and
  `ContainerAppSystemLogs` to the workspace. Never the `log-analytics` destination: it needs
  the workspace's shared key, which would land in deployment history.
- Container app: no ingress, the bridge identity, 0.25 CPU / 0.5Gi per container, single revision
  mode. It depends on the vault role assignment, the registry grant, the Sentinel DCR role
  assignment, the vault endpoint and the release import, because Container Apps resolves the image
  and the secret references while it creates the app.

The bridge container's environment is `QUOVY_API_URL`, `BRIDGE_ALLOWED_ORIGINS`,
`AZURE_CLIENT_ID` (the bridge identity's client id), `BRIDGE_AZURE_RESOURCE_ID` (the container
app's own resource id, `resourceId('Microsoft.App/containerApps', baseName)`) and the optional
variables the parameters above name. The bridge sends `BRIDGE_AZURE_RESOURCE_ID` to Quovy in
its hello as `azureResourceId`, which the bridge's page in Quovy links to the Azure portal. A
bridge from before that hello field ignores the variable. Logs land in the `ContainerAppConsoleLogs` table (columns `ContainerAppName`, `Log`).
`bridgectl logs` queries `union isfuzzy=true ContainerAppConsoleLogs, ContainerAppConsoleLogs_CL`
so it also reads installations from before the diagnostic-setting route.

Modules: `network.bicep` (new network, NAT gateway, public IP, and the call to `subnet.bicep`,
which writes both subnets in the network's own resource group), `vault-endpoint.bicep`,
`release-import.bicep` (before the app) and `import-job.bicep` (after it; one module would be a
dependency cycle). `registry-access.bicep` makes one registry role assignment per call, and `sentinel-access.bicep`
grants `Monitoring Metrics Publisher` (`3913510d-42f4-4e42-8a64-420c390055eb`) on an existing
Data Collection Rule in any subscription or resource group. Modules
are wired with ids built from names and explicit `dependsOn`, not module outputs, so what-if can
show values before the resources exist; every `fail()` check is in `main.bicep`.

The two subnets are written as child resources one after the other: two subnet writes on one
network at once collide. A new network declares no inline `subnets`, because a network PUT with
that property replaces the subnet list and would drop subnets you added. A PUT without it keeps
them (measured 2026-11-03), although what-if still lists them as deletes under
`properties.subnets`.

## Egress

The bridge only connects out. A firewall in front of the bridge subnet must allow HTTPS (443) to:

| Destination | Why | When |
| --- | --- | --- |
| `bridge.quovy.com` | The Quovy API (`quovyApiUrl`) | always |
| `quovybridge.azurecr.io` | The registry serving the bridge and agent images | no private registry; with a pull token, the release import job reads it |
| `*.blob.core.windows.net` (East US 2) | Its image layers: the registry has no dedicated data endpoint, so layers come from its region's blob storage | as `quovybridge.azurecr.io` |
| your registry's login server and data endpoints | Your copy of the images | your own registry |
| `login.microsoftonline.com` | Managed identity tokens (Microsoft Entra ID) | always |
| `<vault>.vault.azure.net` | The bridge key and other secrets | always (private endpoint with `keyVaultPrivateEndpoint`) |
| Azure Monitor | Container Apps logs to the workspace | always |
| `mcr.microsoft.com`, `*.data.mcr.microsoft.com` | Container Apps system containers | always |
| Datadog intake for your site (for example `*.datadoghq.com`) | Agent metrics | `datadogAgent` or a stored Datadog key |
| `tuf-repo-cdn.sigstore.dev` | `cosign verify`'s trust root | with a pull token, the release import job runs `cosign verify`; also from where `bridgectl` runs (`install`, `import-image`, `upgrade`), not otherwise the bridge subnet |

Microsoft lists the platform's own dependencies for a workload profiles environment in
[Securing a virtual network in Azure Container Apps](https://learn.microsoft.com/azure/container-apps/firewall-integration),
and the registry endpoints in
[Configure rules to access an Azure container registry behind a firewall](https://learn.microsoft.com/azure/container-registry/container-registry-firewall-access-rules).

The template creates no network security group or firewall rule; restricting outbound traffic
is yours to configure. In a network security group of your own on the bridge subnet, these
service tags cover the Azure destinations above on TCP 443: `AzureContainerRegistry.EastUS2` and
`Storage.EastUS2` for Quovy's registry (the global `AzureContainerRegistry` and `Storage`, or your
registry's region, with your own), `AzureActiveDirectory`, `AzureKeyVault`, `AzureMonitor`,
`MicrosoftContainerRegistry` and `AzureFrontDoor.FirstParty`. Container Apps supports a network
security group on its infrastructure subnet
([firewall-integration](https://learn.microsoft.com/azure/container-apps/firewall-integration)).
Name it in `networkSecurityGroupId`, or attach it and let `redeploy` carry it: a deployment that
omits it detaches it. The same holds for a route table (`routeTableId`), service endpoints
(`serviceEndpoints`) and your own NAT gateway (`natGatewayId`) on the bridge subnet, and a network
security group, route table and service endpoints on the vault subnet (`keyVaultSubnetNetworkSecurityGroupId`,
`keyVaultSubnetRouteTableId`, `keyVaultSubnetServiceEndpoints`).
A network security group takes addresses and service tags, not host names, and
`bridge.quovy.com`'s addresses change, so allow the Quovy API by name on a firewall. Do not deny
Azure DNS (`168.63.129.16`).

## Parking and starting

`keyAvailable` = `keyStored` or a non-empty `bridgeKey`. It decides the shape of the app and its
`keyStored` tag.

Without a key the bridge would exit at once, so the container is parked:
`command: ["/bin/sh", "-c", "echo \"Parked: ...\"; exec sleep infinity"]`, no `bridge-key`
secret, no `QUOVY_BRIDGE_KEY`, scale `minReplicas: 0`, `maxReplicas: 1` and one cron rule `parked`
(`Etc/UTC`, start `0 0 1 1 *`, end `1 0 1 1 *`, `desiredReplicas: "1"`). Each part is needed,
measured 2026-10-27:

- Azure rejects `maxReplicas: 0`.
- A container that exits keeps the revision activating with one replica, so the parked one sleeps.
- With no scale rules, or a cron rule asking for 0 replicas, Container Apps keeps one replica.
  A rule asking for one replica in a one-minute window each 1 January scales to zero outside it.

Parking needs `/bin/sh` and `sleep` in the image.

With a key: app secret `bridge-key` is a Key Vault reference to
`https://<vault>.vault.azure.net/secrets/quovy-bridge-key` through the bridge identity,
`QUOVY_BRIDGE_KEY=secretref:bridge-key`, no `command`, scale min = max = `replicas`,
`rules: []`.

Liveness probe (when `healthPort` is non-zero and there is a key; the parked sleep serves
nothing): `GET /healthz` on `healthPort`, initial delay 10 s, period 30 s, timeout 5 s, failure
threshold 3. The bridge answers 200 for five minutes after it starts or loses Quovy and 503
after, so a bridge that stays disconnected restarts about 6.5 minutes in. A bridge older than
0.7.0 fails every probe and restarts about every two minutes.

## Tags

Every taggable resource carries `workload=quovy-private-bridge`. The container app also carries
`replicas=<n>`, `keyStored`, `databaseCredentialsStored` and `datadogApiKeyStored`
(`true`/`false`), which `bridgectl` reads to find and size the bridge. Subnets and untaggable
types (role assignments, diagnostic settings, DNS zone groups, deployments) carry none.

A deployment PUT replaces a resource's whole tag set (measured 2026-11-02), and so does a tags
PATCH on the container app (measured 2026-10-30). So each resource's tags are
`union(resourceTags[?<its name>] ?? {}, <its own tags>)`: keyed by name so one resource's tags
never spread to another, and with the template's tags last so a customer key never overrides
`workload` or the app's four tags. `redeploy` passes the tags already on each resource through
`resourceTags`, so a redeploy drops none, then re-adds by resource id any customer tag that went
missing anyway.

## Datadog agent

With `datadogApiKeyStored`, or with `datadogAgent` and a key (and no stored Datadog key), the app
runs a second container `datadog-agent` (0.25 CPU / 0.5Gi). It is metrics only: logs, APM,
process and container collection, process discovery, remote configuration, inventories,
discovery, orchestrator explorer, agent telemetry and environment autodiscovery are off, and
`DD_CLOUD_PROVIDER_METADATA` is `[]`. Its one check is an HTTP check of the bridge's
`/healthz`, held in app secret `datadog-checks` and mounted at `/etc/datadog-agent/quovy.d`,
which `DD_CONFD_PATH` names (replacing the agent's default host checks). `DD_HOSTNAME` is the
vault name. The deployment fails without a pinned agent image in the bridge's registry, or with
`healthPort` 0.

- **Stored key:** `DD_API_KEY` from app secret `datadog-api-key`, a Key Vault reference to
  `quovy-bridge-datadog-api-key`.
- **Key from Quovy:** the bridge writes the key, site and workspace and bridge tags it receives
  into an `EmptyDir` volume `datadog-keys` mounted at `/run/quovy-datadog` in both containers
  (`BRIDGE_DATADOG_DIR=/run/quovy-datadog/keys`). The agent reads them through its `file.text`
  secret backend (`ENC[api_key]`, `ENC[site]`, `ENC[workspace_tag] ENC[bridge_tag]`, refresh
  60 s), waits for `api_key` before starting, and removes its system-probe service first.

Measured behaviour behind those settings (2026-10-28):

- Agent 7.78 and later starts system-probe for discovery and sends agent telemetry unless
  `DD_DISCOVERY_ENABLED` and `DD_AGENT_TELEMETRY_ENABLED` are false, and its process discovery
  check posts a process list unless `DD_PROCESS_CONFIG_PROCESS_DISCOVERY_ENABLED` is false.
- An empty `DD_CLOUD_PROVIDER_METADATA` is ignored and keeps all six providers; `[]` is decoded
  as an empty list. In `main.json` it compiles to `[[]`, ARM's escape for a literal `[`.
- The image's process supervisor starts system-probe whatever the configuration says, and
  system-probe resolves no secrets, so with `DD_SITE=ENC[site]` it fails and restarts every two
  seconds. Hence the removal of its service in the key-from-Quovy container.
- The `EmptyDir` mounts as `drwxrwxrwx root:root`; files the bridge (uid `node`) writes there with
  modes 0700/0600 are readable by the root agent.

`template.containers` is `concat([bridge], agentContainers)`, and the two agent variants are
written out literally, so each one can be compared field by field with `bridgectl`'s copy.

## Release import

With a pull token (`pullToken`, or `pullTokenStored` on a redeploy) and a private registry:

- identity `<baseName>-import-identity`, never the bridge identity, with Key Vault Secrets User
  on the secret `quovy-bridge-pull-token` only, Key Vault Secrets Officer
  (`b86a8fe4-44ce-4948-aee5-eccb2c155cd7`) on the secret `quovy-bridge-import-state` only, and
  Container Registry Data Importer and Data Reader (`577a9874-89fd-4f24-9dbd-b5034d0ad23a`) on
  your registry;
- with a token given: both secrets (`quovy-bridge-import-state` = `{}`) and the deployment script
  `<baseName>-import-release` (`infra/scripts/import-release.sh`), which `az acr import`s the bridge,
  job and agent digests, with the cosign `.sig`/`.att` tags of the first two, before the app is
  created. A refused token or a missing signature fails the deployment;
- job `<baseName>-import` in the bridge environment, cron `17 * * * *`, replica timeout 30 minutes,
  container `quovy-bridge-import` (0.5 CPU / 1Gi), env `AZURE_CLIENT_ID VAULT_NAME PULL_TOKEN_SECRET
  PULL_TOKEN_NAME STATE_SECRET SOURCE_REGISTRY RELEASE_REPOSITORY RELEASE_TAG TARGET_REGISTRY_ID
  CONTAINER_APP_ID CONTAINER_NAME AUTO_UPGRADE MAX_FAILURES TOKEN_WARN_DAYS HTTPS_PROXY NO_PROXY
  CUSTOM_CA_FILE`. With `customCaCertificate`, `CUSTOM_CA_FILE` is `/etc/quovy/ca.pem` (job secret and
  volume `custom-ca`, as on the app) and the job's `az`, `curl` and `cosign` trust that chain as well as
  the public roots; empty otherwise. Import job images before 0.1.3 ignore it.
  It records each run's outcome as tags on `quovy-bridge-import-state`, which `bridgectl status`
  reads through Azure Resource Manager;
- with `autoUpgrade`, Container Apps Contributor (`358470bc-b998-42bd-ab17-a7e34c199c0f`) for the
  import identity on the bridge's container app only.

## bridgectl

`bridgectl.py` needs Python 3.12 or newer (Cloud Shell has it) and the standard library only; it
shells out to `az` and calls Azure Resource Manager directly for the writes below.

### Every container app update goes through one function

`patch_container_app(token, record, mutate)` is the only container app PATCH (the import job's
`PULL_TOKEN_NAME` update in `set-pull-token` is a job, not the app). It:

1. waits up to five minutes for `provisioningState` to leave `InProgress`, because Azure refuses
   (409) the next write until then;
2. builds the body with `mutate(fresh)` from that re-read, not from the state the command started
   with. JSON merge patch replaces arrays whole, so every body restates whole containers, and one
   built from an older read would revert a change made since (the import job rolls the image at
   :17 past the hour);
3. merges the app's current tags under the bridgectl tags, since the PATCH replaces the whole tag
   set, and checks them on read-back;
4. warns, naming each sent container whose image or env differs on read-back. Container Apps
   returns no ETag and ignores `If-Match` (measured 2026-10-30 on API versions 2024-03-01,
   2025-01-01 and 2025-07-01), so a write that lands during ours only shows afterwards.

Containers are restated with the fields API version 2024-03-01 accepts (`name`, `image`,
`command`, `args`, `env`, `resources`, `volumeMounts`, `probes`): newer `az containerapp`
extensions read with a newer API and return `imageType`, which the PATCH rejects with a 400
(measured 2026-10-28). `configuration.secrets` is restated from `POST .../listSecrets`, because the
list and show output carry no values and restating them would blank any plain secret you added.
`listSecrets` also returns a Key Vault reference's resolved value (measured 2026-10-28), so
`set-database-credentials` needs no data-plane role and works behind the private endpoint.

Requests to Azure Resource Manager: at most three attempts. A 429 is retried for any method (the
write was not processed), a 500/502/503/504 only for a GET, waiting `Retry-After` up to 60 s.
A GET that times out (120 s) or whose connection drops is retried once; a write that does fails
saying it may have applied and is safe to repeat.

Errors: every `az` call runs with no terminal on stdin and a time limit (5 minutes for a read, 15
for a change, 60 for `acr import`, `deployment group create`, `resource delete` and `keyvault
purge`), `cosign` 5 minutes and
`preflight.sh` 30; a timeout or Ctrl-C stops the whole process group. A `show` that fails counts as "absent" only when az says not found (a 404,
`ResourceNotFound`, `manifest unknown`); any other failure stops with az's first lines and what to
check. A command stops with one `Stopped:` line saying what to do next. An exception bridgectl did
not expect prints its type, the last change sent to Azure and `BRIDGECTL_DEBUG=1`, which re-runs
with the traceback; Ctrl-C exits 130. A step that fails after a secret was stored (`set-key`,
`set-database-credentials`, `set-datadog-key`, `set-pull-token`, `store-login`) says the secret and its
version are safe and names the command that finishes the job (`--reuse`, or `grant-secret`). `status`
prints a section it cannot read (replicas, logs, the release import job, its Key Vault secrets) as one
`could not read ...` line and goes on.

Placeholders: right after parsing, and on an answer typed at a line prompt (`--token-name`,
`--token-expires`), a value that
is wholly a placeholder from the instructions (`<anything>`, or exactly `VNET_RESOURCE_ID`,
`SUBNET_CIDR`, `REGISTRY_NAME`, `RESOURCE_GROUP` or `REGION`) stops the command before any `az`
call or later prompt, with one line per value: `--vnet: '<VNET_RESOURCE_ID>' is a placeholder from
the instructions; replace it with your value.` Defaults count too (`--subscription` from
`AZURE_SUBSCRIPTION_ID`). It exits 2, argparse's usage-error code. A value
that only contains `<` or a capitalised word (`kv://<vault>/<secret>`, `rg-REGION`) is used as
given. Hidden prompts are exempt: a secret is never echoed back. `scripts/preflight.sh` run directly and
`tools/connect_targets.py` (its options and every targets-file field, as `<file> <key>:`) refuse the same way.

### Commands

- **`set-key`** reads the key at a hidden prompt, requires `qbr_`, `PUT`s `quovy-bridge-key`
  through Azure Resource Manager (the value is never on a command line or in a file), then in one
  PATCH: secret `bridge-key`, `QUOVY_BRIDGE_KEY`, `BRIDGE_KEY_VERSION`, the container without its
  parked `command`, scale min = max = the `replicas` tag with `rules: []`, the liveness probe when
  `BRIDGE_HEALTH_PORT` is set, and the tags with `keyStored=true`. `--reuse` re-attaches the stored
  secret without a prompt. `rotate` is the same after a reminder.
- **`set-database-credentials mysql://host[:port]`** reads user and password at hidden prompts
  (`--remove` drops a server), merges them into the JSON in `quovy-bridge-database-credentials`
  (read through `listSecrets`), `PUT`s it, and in one PATCH attaches `database-credentials`,
  `BRIDGE_DATABASE_CREDENTIALS`, `BRIDGE_DATABASE_CREDENTIALS_VERSION` and
  `databaseCredentialsStored=true`. `--reuse` attaches the stored secret without prompting. While the
  vault holds a version the app does not run on (it does not reference `database-credentials`, or its
  `BRIDGE_DATABASE_CREDENTIALS_VERSION` is older: a run whose PATCH failed), storing or removing refuses
  and names `--reuse`, since merging from the app would drop what that run stored.
- **`set-datadog-key`** reads a 32-hex key, `PUT`s `quovy-bridge-datadog-api-key`, and in one PATCH
  adds the agent container (the same one the template builds), `datadog-checks` and its volume,
  `DATADOG_API_KEY_VERSION` and `datadogApiKeyStored=true`. `--reuse`, `--site`, `--remove`. The
  image is the running agent's, else the release's agent under the bridge's registry.
- **`allow add|remove`** uses the bridge's address grammar and stores canonical forms:
  `https://host[:port][/path]` without the default port, `mysql://host:port[/db]`,
  `rdp://host:port`, `kv://vault/secret` lowercased, and `smb://server:port/share[/folder]`
  lowercased with percent-encoded segments, so a comma never splits the list. `kv://` needs
  bridge 0.8.0 and `smb://` bridge 0.10.0 (an older bridge refuses to start with one); `allow
  add` checks the installed digest's release, refuses when it cannot tell, and `--yes` skips the
  check. It PATCHes only `template.containers` and keeps a parked `command`. The bridge lets a
  request through when any entry covers it (same origin, then a whole-segment path prefix, paths
  compared percent-encoded), so an `https://` entry beside a broader one narrows nothing: `allow add`
  refuses one unless `--yes` (it would only restart the bridge), warns when the new entry covers
  narrower ones, and warns on a bare `https://<account>.file.core.windows.net` (every share of the
  account). `allow list` marks a covered entry `(narrows nothing: <broader> allows all of it)`, a bare
  account `(every file share in that storage account)` and an entry the grammar refuses.
  `allow remove` of the last entry is allowed without `--yes` when `releases.json` shows the
  installed bridge is 0.11.6 or later (which connects idle); on older or unlisted images it
  refuses unless `--yes` is passed. `allow remove` of the last entry under an origin that has an identity scope drops that scope in the
  same PATCH: the bridge would start with it, but a later `allow add` would sign requests with it
  unasked. An unreadable `BRIDGE_AZURE_IDENTITY_SCOPES` is left as it is.
- **`identity-scope list|add|remove <origin> [--scope <uri>/.default]`** rewrites only
  `BRIDGE_AZURE_IDENTITY_SCOPES`, a JSON object of origin to Entra scope that the bridge (every
  installable release) reads at start. The key is an origin, `http(s)://host[:port]` with no path,
  normalised as env.ts `originOf` does, because the bridge looks a scope up by the request's origin;
  that is also why it is a command of its own and not an `allow add` flag, whose entries carry paths.
  `add` replaces the origin's scope, refuses an origin no allowlist entry sits under, a scope that is
  not `<resource>/.default` (Entra issues a managed identity's client-credentials token only for that),
  and a variable that is not a JSON object; removing the last scope drops the variable, as the
  template omits it when empty. Storage and Microsoft Graph need no entry. `list` marks a scope no
  allowlist entry uses.
- **`smb-login smb://server[:port] --user U --secret kv://...`** (or `--remove`) rewrites only
  `BRIDGE_SMB_CREDENTIALS`.
- **`grant-secret --vault <name> (--secret <name> | --all-secrets)`** assigns Key Vault Secrets
  User to the bridge identity on one secret or the whole vault, refuses a vault without RBAC
  authorization, and does nothing when the assignment exists. Azure accepts and enforces a role
  assignment scoped to one secret (measured 2026-10-28).
- **`store-login`** reads a password hidden, refuses what the bridge refuses (empty, control
  characters, over 511 UTF-16 units), `PUT`s it into your vault, then makes the per-secret grant.
- **`connect <type>`** asks for missing values with `ask_line`, checks every address against the
  grammar before any change, then runs existing commands in order through `main` (`grant-storage`,
  `grant-secret` or `store-login`, `smb-login`, `set-database-credentials`, then `allow add`, and for
  `entra-api` `identity-scope add` after `allow add`), so it has no PATCH, vault write or role assignment of its own. It skips `smb-login` when the same login is
  held; `--login-stored` turns `store-login` into `grant-secret` and drops `set-database-credentials` once
  the bridge holds that server's credentials.
  `--yes` and `--releases-file` go to `allow add`. Before any change it refuses an empty share or MySQL
  database (that would allow the whole account or server), a `key-vault-login` secret that holds a file
  server password, a `windows-share` secret already on the allowlist and an `entra-api` scope `identity-scope`
  would refuse. A failed step names the steps that finished.
- **`connections`** is read-only: allowlist, `database_state`, `BRIDGE_SMB_CREDENTIALS`,
  `login_state`, `BRIDGE_AZURE_IDENTITY_SCOPES` and, for the identity, `identity show` then
  `role assignment list --all` in the current subscription (a grant in another subscription is not listed).
- **`upgrade`** PATCHes only the image (and the agent's, to the release's agent, in the same
  revision). It refuses an image outside `<registry>.azurecr.io/quovy-bridge` or
  `ghcr.io/quovy/quovy-bridge`, a digest not yet imported into your own registry (Quovy's needs no
  import), and a bridge older than 0.7.0 while `BRIDGE_HEALTH_PORT` is set.
- **`import-image --tag <bridge version>`** imports the digest under that tag plus its cosign
  `.sig`/`.att` tags, and verifies the copy with `cosign`. `--agent-digest
  --agent-tag` imports the agent too.
- **Signature verification** (`import-image`, `install`, `upgrade`): with a signing identity known
  (`--signing-identity`, else `releases.json`), `cosign` must verify the copy against exactly that
  identity (`--certificate-identity`, not a pattern); `--skip-signature`
  goes ahead with a warning. With no identity known the copy is reported unverified, and
  `--require-signature` makes that a failure. When `cosign` is not on the PATH, bridgectl downloads
  the pinned `cosign` release for its platform (linux and macOS, amd64 and arm64) into
  `$XDG_CACHE_HOME/quovy-bridge` (default `~/.cache/quovy-bridge`), refuses to run it unless its
  sha256 matches the constant built in (a mismatch deletes the file), and reuses the cached copy
  whose sha256 still matches; a platform with no pinned build stops the command before the token
  prompt or any change. Quovy's registry is read without signing in, through an empty temporary
  `DOCKER_CONFIG`, so a saved (possibly stale) login for it in `~/.docker` is not sent. For your own
  `*.azurecr.io` registry it signs `cosign` in itself with
  `az acr login --expose-token`, passing the token through a 0600 temporary `DOCKER_CONFIG` that
  is removed afterwards (never on argv or in output). `install` and `import-image` import again
  when the digest or its `sha256-<hex>.sig` tag is missing from the registry, and print which
  piece was missing; a missing `.att` tag is not counted.
- **`install`** asks for the resource group and the virtual network it was not
  given (`-g`, `--vnet`): the only candidate in the subscription is used and named,
  several are a numbered choice, none is an error naming how to create one, and without a
  terminal a missing value fails naming the flag. A group that already runs a bridge is refused
  before any change, naming `upgrade -g <group>` and `redeploy -g <group>`: a second wizard would
  pick another free /27. Networks are offered in the group's region only. The bridge subnet is
  `--subnet` or the first free /27 in the network's address space
  that overlaps no subnet; the Key Vault subnet is the first free /28 after it. No room is an
  error. It then runs `preflight` with those values and stops on a failure, before any change.
  `preflight.sh` checks the subscription `az account set` selected, so `--subscription` naming
  another one stops with that `az account set` command.
  By default it verifies the release's images in Quovy's registry and imports nothing: no
  registry, no pull token, and the Form view drops the pull token fields. With `--registry
  <name>` (opt-in) it imports the release into that registry (no token prompt when it is already
  there) and presets your copies, the registry and the import job image. It then creates
  Template Spec `quovy-private-bridge` version `VERSION` from `main.json` with the image
  parameters preset and `networkMode`, `virtualNetworkResourceId`, `bridgeSubnetPrefix` and
  `keyVaultSubnetPrefix` preset to the chosen network, and the portal form converted to Form view
  (Basics becomes a step with a resource scope, the image fields dropped, the network choice
  dropped in favour of those presets, and the bridge and Key Vault subnet fields starting at the
  chosen prefixes). It prints the portal link. `preflight` checks `templateSpecs/write` and `templateSpecs/versions/write`.
- **`sentinel`** `set`, `status`, `clear` configures higher-level Quovy audit log export to
  Microsoft Sentinel via Azure Monitor Logs Ingestion API (`BRIDGE_SENTINEL_ENDPOINT`,
  `BRIDGE_SENTINEL_DCR_ID`, `BRIDGE_SENTINEL_STREAM`). `set` validates `--endpoint`, `--dcr-id`,
  `--stream` (default `Custom-QuovyBridgeAudit_CL`) and optional `--dcr-resource-id`, gates on
  bridge 0.11.7+ unless `--yes`, idempotently grants `Monitoring Metrics Publisher` on the DCR
  when `--dcr-resource-id` is given, and PATCHes the container app. `status` prints the current
  configuration (and checks the DCR role when `--dcr-resource-id` is passed). `clear` removes the
  three env vars and leaves any DCR role assignment in place unless `--dcr-resource-id` is given.
- **`redeploy`** replays the last successful bridge deployment, except that `keyStored`,
  `healthPort` (0 when the env var is absent; `--health-port` overrides it), `allowedAddresses`,
  `containerImage`, `databaseCredentialsStored`, `smbCredentials`, `azureIdentityScopes`,
  `sentinelLogsEndpoint`, `sentinelDcrImmutableId`, `sentinelStreamName`, `sentinelDcrResourceId`
  (cleared to `''` if Sentinel is not configured on the running app), `pullTokenStored`
  (with a job, also its `importJobImage`, `pullTokenName` and `autoUpgrade`) and the Datadog parameters
  come from the running installation, since `set-key`, `set-database-credentials`, `allow`, `smb-login`, `identity-scope`, `upgrade` and
  the import job change them after a deployment. `networkSecurityGroupId`, `routeTableId`, `serviceEndpoints` and `natGatewayId`
  (none with `staticEgressIp`) are what is on the bridge subnet now, and the three `keyVaultSubnet*`
  attachments what is on the vault subnet now (none without `keyVaultPrivateEndpoint`), since any of them may have been attached by hand. `datadogApiKeyStored` needs both the tag and a running agent that uses the stored
  key; `datadogAgent` follows a running key-from-Quovy agent unless `--datadog-agent on|off`. It
  shows what-if and deploys after a typed `yes`. A new template parameter fails
  `test_every_template_parameter_has_a_redeploy_source` until it has a source.
- **`uninstall`** refuses while other apps run in the bridge environment (listed in the
  `--subscription` it was given), deletes the role
  assignments the bridge's identities hold (read first: a grant outlives its identity), then in
  order: jobs, deployment scripts, the app, the environment, identities, the vault, the template's
  `<baseName>-logs` workspace (never an external Log Analytics or Sentinel workspace),
  private endpoints (their network interfaces go with them), DNS links, DNS zones (a zone with a
  link cannot be deleted), then the bridge and vault subnets, then NAT gateway, public IP and a
  template-created network (a NAT gateway in use by a subnet cannot be deleted). A template-created
  network that now holds subnets of yours is kept. `tools/connect_targets.py`'s `private-endpoints`
  subnet in a template-created network is the bridge's while every endpoint in it is a tagged one
  this uninstall deletes first. In a network of yours it is only named, with its delete command,
  when it holds this bridge's endpoints and no others: the tool reuses a subnet of that name it
  did not create.
  The bridge subnet is read from the environment; on a re-run (`-g`) after the environment is
  gone, from the newest successful bridge deployment's `virtualNetworkResourceId` and `baseName`.
  What it cannot place is listed to remove by hand and the run ends without `Done`. With `-g`,
  "no installation found" and a tagged app without its `quovy-bridge` container go on with what
  is tagged in the group; any other discovery error (az, sign-in) stops with nothing deleted. A failed delete names what was already deleted and says to re-run
  `uninstall -g <resource group>`. It then purges the vault unless it has purge
  protection: a soft-deleted vault keeps its name, which derives from the subscription,
  resource group and `baseName`, and blocks a reinstall there. Purging needs `Microsoft.KeyVault/locations/deletedVaults/purge/action` on the subscription
  (Contributor or Owner there; Key Vault Contributor does not carry it). Each
  delete passes the template's API version, because without one `az` picks the newest a type
  lists, which a region may not serve yet (seen 2026-10-28 for private endpoints). A failed delete
  still purges a vault already deleted. It keeps the install wizard (Template Spec
  `quovy-private-bridge`) for a reinstall; a run that deletes its plan ends with the wizard's
  `az ts delete` command, then "If you have not already, remove the bridge in Quovy".
- **`list`, `status`, `logs`, `allow list`, `identity-scope list`** only read. `status` shows each `kv://` entry's grant,
  counting assignments on the secret, the vault and its ancestors.

Confirmations (`uninstall`, `redeploy`) and hidden prompts read one line of stdin when there is
no terminal, so they can be piped.

## Distribution

CI builds the bridge image once, signs the digest with cosign and publishes the same digest to
Quovy's registry `quovybridge.azurecr.io`, repository `quovy-bridge`, which serves pulls without
signing in. By default the bridge pulls its pinned digest from there and you need no registry
(`containerRegistryResourceId` empty); `cosign verify` reads the signature from there too.

For a tenant that may not pull from outside, importing into your own registry stays an opt-in:
Quovy issues an expiring pull token that can only read the release repositories (the bridge,
the release import job and the Datadog agent), which it can revoke per customer, and you import
the digest into your registry (`install --registry`, `import-image`, or the release import job)
and deploy with `containerRegistryResourceId` set.

Signatures use cosign's older bundle format, which stores a `sha256-<hex>.sig` tag beside the
image. cosign 3's default stores a referrer with no such tag, and `az acr import` does not copy
referrers, so the tag is what lets an import carry the signature along.

Each release is a GitHub release of this public repository, available as soon as it is published;
you choose when to install or upgrade. The zip is
`https://github.com/Quovy/private-bridge-azure/releases/latest/download/quovy-private-bridge.zip`,
with `quovy-private-bridge.zip.sha256` beside it.
A bare `upgrade` reads `releases.json` from this repository (main's `VERSION`, then that tag);
from a zip up to v0.7.3 it 404s, so pass `--releases-file releases.json` from the newest zip.

`infra/main.parameters.json` pins every image by digest, and `scripts/package-release.sh` refuses
to package a release otherwise. Release zips are frozen: a `bridgectl` fix reaches you only in a
new release.
