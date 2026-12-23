# Security model

## Every write this package makes to your tenant

This is the complete list. Nothing else is created, changed or deleted.

| When | Operation | Target | Performed by |
| --- | --- | --- | --- |
| Deployment | Create a Log Analytics workspace (unless `logAnalyticsWorkspaceResourceId` names an existing Log Analytics or Microsoft Sentinel workspace), a Key Vault, a user-assigned managed identity, a Container Apps environment and one container app | The resource group you chose | ARM template |
| Deployment | Create the diagnostic setting `quovy-bridge-logs` on the Container Apps environment (`ContainerAppConsoleLogs` and `ContainerAppSystemLogs`) and `quovy-bridge-vault-logs` on the Key Vault (`AuditEvent`), both targeting `<baseName>-logs` or the existing workspace in `logAnalyticsWorkspaceResourceId` (by resource ID only; the template never calls `listKeys()`) | The resource group you chose | ARM template |
| Deployment | Create the bridge subnet, delegated to `Microsoft.App/environments` | **Your existing virtual network**, in its own resource group (`networkMode=existing`), or a new virtual network in the resource group you chose (`networkMode=new`) | ARM template |
| Deployment | Create a NAT gateway and a public IP, and attach the gateway to the bridge subnet, only when `staticEgressIp` is true | The resource group you chose, and the subnet above | ARM template |
| Deployment | Only when `keyVaultPrivateEndpoint` is true: create the subnet `<baseName>-vault-subnet` (not delegated) for the vault's endpoint; the private DNS zone `privatelink.vaultcore.azure.net` with the link `<baseName>-link` to the network; the private endpoint `<baseName>-vault-pe` (group `vault`) in that subnet with the zone group `default`; and set the vault's public network access to `Disabled` | **Your existing virtual network** (`networkMode=existing`) or the new one, and the resource group you chose | ARM template |
| Deployment | Write one secret, `quovy-bridge-key`, from the wizard's bridge key field (the `@secure()` parameter `bridgeKey`), only when a key is given | The new Key Vault | ARM template |
| Deployment | Assign `Key Vault Secrets User` (role id `4633458b-17de-408a-b874-0445c86b69e6`) to the bridge identity | The new Key Vault, whole vault | ARM template |
| Deployment | Assign `AcrPull` (role id `7f951dda-4ed3-4680-a7ca-43fe172d538d`) to the bridge identity, only when `containerRegistryResourceId` is set (your own registry, opt-in) | **Your existing container registry**, at registry scope: every repository in it | ARM template |
| Deployment | Assign `Monitoring Metrics Publisher` (role id `3913510d-42f4-4e42-8a64-420c390055eb`) to the bridge identity, only when `sentinelDcrResourceId` is set (optional Microsoft Sentinel DCR ingestion) | **Your existing Data Collection Rule**, scoped to that DCR only | ARM template |
| Deployment | Store the PEM chain from `customCaCertificate` as the plain app secret `custom-ca`, mounted at `/etc/quovy/ca.pem` and named by `NODE_EXTRA_CA_CERTS`, only when a chain is given | The container app | ARM template |
| Deployment | Run the `datadog-agent` container beside the bridge, with an `EmptyDir` volume `datadog-keys` mounted in both containers (the bridge writes Quovy's Datadog key there) and the plain secret `datadog-checks` (the agent's check, mounted as a file), unless `datadogAgent` is false or the bridge is parked | The container app | ARM template |
| Deployment, with a pull token | Write the secrets `quovy-bridge-pull-token` (the token password from the `@secure()` parameter `pullToken`, with its expiry) and `quovy-bridge-import-state` (`{}`); create the identity `<baseName>-import-identity` and assign it `Key Vault Secrets User` (`4633458b-17de-408a-b874-0445c86b69e6`) on the first secret only and `Key Vault Secrets Officer` (`b86a8fe4-44ce-4948-aee5-eccb2c155cd7`) on the second only | The new Key Vault | ARM template |
| Deployment, with a pull token | Assign `Container Registry Data Importer and Data Reader` (`577a9874-89fd-4f24-9dbd-b5034d0ad23a`) to the import identity, and run the deployment script `<baseName>-import-release` as that identity: `az acr import` of the bridge, release import job and Datadog agent digests, with the bridge's and the job's `.sig`/`.att` tags. Azure creates a temporary storage account and container instance for the script and deletes them when it succeeds | **Your existing container registry**, and the resource group you chose | ARM template |
| Deployment, with a pull token | Create the Container Apps job `<baseName>-import` in the bridge environment; with `autoUpgrade`, assign `Container Apps Contributor` (`358470bc-b998-42bd-ab17-a7e34c199c0f`) to the import identity on the bridge's container app only | The resource group you chose, and the container app | ARM template |
| Deployment | Leave a deployment-history entry for each module the template runs: `<baseName>-network`; `<baseName>-vault-endpoint` (with `keyVaultPrivateEndpoint`); `<baseName>-release-import` and `<baseName>-import-job` (with a pull token); and the nested `bridge-subnet-<hash>` (which writes the subnets), `registry-access-<hash>` / `registry-import-access-<hash>` (private registry / pull token) and `sentinel-access-<hash>` (with `sentinelDcrResourceId`). Each records the module's parameters, never a secret: the `@secure()` values `bridgeKey` and `pullToken` are not written to deployment history (`release-import` passes `pullToken` only as the secret and the deployment script's `secureValue`), as Azure confirmed for `bridgeKey` under [The bridge key](#the-bridge-key). Deleting any of these entries is safe; `uninstall` does not remove them | The resource group you chose, except `bridge-subnet-<hash>` in **your existing virtual network's resource group** with `networkMode=existing`, `registry-access-<hash>` / `registry-import-access-<hash>` in **your container registry's resource group**, and `sentinel-access-<hash>` in **your Data Collection Rule's resource group** | ARM template |
| Every hour, with a pull token | The job reads `quovy-bridge-pull-token`; when Quovy's `stable` release is not in your registry and its signature verifies, `az acr import`s it with its `.sig`/`.att` tags; writes a new version of `quovy-bridge-import-state` (value and tags: result, digest, version, time, failure count, message). With `autoUpgrade`, also updates the container app's bridge image to that digest (one new revision) | **Your existing container registry**, the new Key Vault, the container app | The release import job |
| `install` | `cosign verify` of the release's image, then create the Template Spec `quovy-private-bridge` holding the release template, with the images as its defaults, and the wizard. By default the images are Quovy's and nothing else is written. With `--registry`, first the same import as `import-image` (skipped when a digest is already there) for the bridge and the Datadog agent, and your copies become the defaults | The resource group you chose, and with `--registry` **your existing container registry** | bridgectl.py |
| `import-image` | `az acr import` of one image digest from Quovy's registry under its version tag, plus the cosign signature and attestation tags beside it; then a read of that manifest and `cosign verify` of the copy (required when the signing identity is known; `--skip-signature` skips it with a warning). With `--agent-digest`, also the Datadog agent digest under its version tag | **Your existing container registry** | bridgectl.py |
| `set-key`, `rotate` | `PUT` one secret, `quovy-bridge-key` | The new Key Vault | bridgectl.py |
| `set-key`, `rotate` | Update the container app: attach the secret reference `bridge-key`, set `QUOVY_BRIDGE_KEY` and `BRIDGE_KEY_VERSION`, set min and max replicas, restate the existing secrets from `listSecrets` so none loses its value, write the five tags (`workload`, `replicas`, `keyStored=true`, `databaseCredentialsStored`, `datadogApiKeyStored`) and read them back | The container app | bridgectl.py |
| `set-database-credentials` | `PUT` one secret, `quovy-bridge-database-credentials` (every server's sign-in as one JSON value; `--remove` drops one server) | The new Key Vault | bridgectl.py |
| `set-database-credentials` | Update the container app: attach the secret reference `database-credentials`, set `BRIDGE_DATABASE_CREDENTIALS` and `BRIDGE_DATABASE_CREDENTIALS_VERSION`, restate the existing secrets from `listSecrets`, write the five tags with `databaseCredentialsStored=true` (one new revision) | The container app | bridgectl.py |
| `set-datadog-key` | `PUT` one secret, `quovy-bridge-datadog-api-key` | The new Key Vault | bridgectl.py |
| `set-datadog-key` | Update the container app: add the `datadog-agent` container, the secret reference `datadog-api-key`, the plain secret `datadog-checks` (the agent's check, mounted as a file) and its volume, restate the existing secrets from `listSecrets`, write the five tags with `datadogApiKeyStored=true` (one new revision). `--remove` takes all of it out again and writes nothing to the vault | The container app | bridgectl.py |
| `allow add`, `allow remove` | Update the container app: rewrite `BRIDGE_ALLOWED_ORIGINS` (one new revision) | The container app | bridgectl.py |
| `identity-scope add`, `identity-scope remove` | Update the container app: rewrite `BRIDGE_AZURE_IDENTITY_SCOPES` (one new revision) | The container app | bridgectl.py |
| `smb-login` | Update the container app: rewrite `BRIDGE_SMB_CREDENTIALS` (the account name and the `kv://` address of its password, never the password; one new revision) | The container app | bridgectl.py |
| `sentinel set`, `sentinel clear` | Update the container app: set or remove `BRIDGE_SENTINEL_ENDPOINT`, `BRIDGE_SENTINEL_DCR_ID` and `BRIDGE_SENTINEL_STREAM` (one new revision). With `--dcr-resource-id`, `sentinel set` also assigns `Monitoring Metrics Publisher` to the bridge identity on that Data Collection Rule, and `sentinel clear` deletes that assignment | The container app, and with `--dcr-resource-id` **your existing Data Collection Rule** | bridgectl.py |
| `upgrade` | `cosign verify` of the new digest first (`--skip-signature` skips it with a warning); then update the container app: change the image to the digest `releases.json` pins (one new revision) | The container app | bridgectl.py |
| `grant-storage` | Assign `Storage Blob Data Reader` on one blob container, or `Storage File Data Privileged Reader` on a storage account (Azure takes no assignment on a single share), to the bridge identity. The privileged role is the only one Azure honours for file reads over REST with a managed identity; it is read-only but bypasses the shares' NTFS ACLs, so it reads every file in every share of the account. With `--write`, `Storage File Data Privileged Contributor` on the storage account instead: it can read, write and delete every file in every share of the account, whatever the NTFS ACLs say. Azure offers no narrower scope; the paths Quovy writes to are limited by the integration's path policy in Quovy, not by Azure | **Your existing storage account** | bridgectl.py |
| `grant-secret` | Assign `Key Vault Secrets User` to the bridge identity on one secret (`--secret`), or on the whole vault (`--all-secrets`, which lets the bridge read the value of every secret in it, including ones added later). Refused for a vault that uses access policies | **Your existing Key Vault** | bridgectl.py |
| `store-login` | `PUT` one secret, the name you pass, as a new version through Azure Resource Manager (content type `Quovy private bridge desk login`, tag `workload=quovy-private-bridge`, which replaces any tags the secret had); then the `grant-secret --secret` assignment above on that secret | **Your existing Key Vault** | bridgectl.py |
| `redeploy` | `az deployment group what-if`, then after a typed `yes` `az deployment group create` with the parameters of the last successful bridge deployment, except that `keyStored`, the allowlist and the image come from the running installation. Then `az tag update --operation Merge` puts back the tags you added that the deployment removed from the bridge's resources. With `--pull-token`, the token from a hidden prompt goes to the deployment as `pullToken`, through a parameters file in a private temporary directory deleted after the deployment | The resource group you chose | bridgectl.py |
| `set-pull-token` | `PUT` the secrets `quovy-bridge-pull-token` (with its expiry) and `quovy-bridge-import-state` (`{}`); with a new token name, update the job's `PULL_TOKEN_NAME` | The new Key Vault, the release import job | bridgectl.py |
| `uninstall` | After you type the resource group name: delete every role assignment the bridge and import identities hold, wherever its scope; then every resource tagged `workload=quovy-private-bridge` in it, and the bridge and vault subnets from your network; then purge the soft-deleted Key Vault unless it has purge protection. It refuses while other container apps run in the bridge environment, and keeps a template-created network that holds subnets of yours | The resource group you chose, **your existing virtual network**, and the scopes of those role assignments (such as your registry, storage account or Key Vault) | bridgectl.py |
| `connect` | Nothing of its own: it prints, then runs in order, the commands above that one connection needs (`grant-storage`, `store-login` or `grant-secret`, `smb-login`, `set-database-credentials`, `allow add`, `identity-scope add`), each making the writes of its row. `--dry-run` only prints them | As those rows | bridgectl.py |
| `list`, `status`, `logs`, `allow list`, `identity-scope list`, `sentinel status`, `connections` | Nothing. Read-only queries of the container app, its replicas and the Log Analytics workspace; `status` also reads the role assignments on each `kv://` address's secret and vault, `sentinel status` reads the Sentinel environment variables and (with `--dcr-resource-id`) checks the DCR role assignment, and `connections` reads the role assignments the bridge identity holds | (nothing) | bridgectl.py |

By default one row touches a resource you already own: the subnet added to your network.
With your own registry, the `AcrPull` grant on it and the image written into it are two
more. With a pull token, the import identity's role on that registry and
the job's hourly imports into it are a fourth and fifth. With `keyVaultPrivateEndpoint`,
the vault subnet and the DNS zone link on your network are two more. With
`sentinelDcrResourceId`, the `Monitoring Metrics Publisher` grant on your Data Collection
Rule is one more. The template writes
the bridge key secret only when the deployment is given one, and the two pull token
secrets only when it is given a token; a redeploy without them leaves the stored ones alone.
`grant-storage`, `grant-secret`, `store-login` and `sentinel set --dcr-resource-id` also
write to resources you own (a storage account, a Key Vault, a Data Collection Rule), and
only when you run them; `uninstall` deletes the role assignments they and the template made
there, and never deletes an external Log Analytics or Microsoft Sentinel workspace named by
`logAnalyticsWorkspaceResourceId`.

With your own registry, the `AcrPull` grant is made at registry scope, not on the
`quovy-bridge` repository, so the bridge identity can pull any image in that registry. Use a registry dedicated to
the bridge image, or one holding nothing the bridge should not read.

Every resource is tagged `workload=quovy-private-bridge`, and the container app also
carries `replicas=<n>`, `keyStored=<true|false>`, `databaseCredentialsStored=<true|false>`
and `datadogApiKeyStored=<true|false>`. `set-key`, `set-database-credentials` and
`set-datadog-key` write all five together and keep any tags of your own. `bridgectl.py redeploy`
keeps them too: it passes the tags already on each resource back into the template, so re-running
the template never drops a tag you added. `bridgectl.py`
finds the installation by those tags and keeps no state on the machine it runs from.

## Data flow and trust boundaries

The bridge opens **one outbound WebSocket** to the Quovy bridge host (`QUOVY_API_URL`,
`https://bridge.quovy.com`) on port 443 and keeps it open. Each replica does the same.
Besides that it reaches only: the addresses on its allowlist, Key Vault (to read its
key at start), the container registry (to pull its image), Azure Monitor (to ship
logs), and Microsoft Entra when an allowed address is configured with an identity
scope. The Datadog agent beside it reaches Datadog's intake once Quovy sends a key
(see [Health metrics sent to Datadog](#health-metrics-sent-to-datadog)).

**No ingress.** The container app has no ingress and the Container Apps environment is
internal. The only listener is the `/healthz` probe port (`healthPort`, default `8080`),
which serves nothing else and is used by the Container Apps liveness probe. Every request
from Quovy is a frame on the WebSocket the bridge opened (`http_request`,
`query_request`, `fetch_request`, `tunnel_request`, `secret_read_request`). For a remote
desktop, Quovy sends `tunnel_request`; the bridge checks the address against the
allowlist, opens TCP to the desktop, then opens a second *outbound* WebSocket to
`bridge.quovy.com:443` at the `tunnelPath` named in that request. Quovy never opens a
connection towards the bridge, so no feature needs an inbound firewall rule.

**The allowlist is enforced inside your network.** `BRIDGE_ALLOWED_ORIGINS` is set by
the template from the addresses you give it, and the bridge refuses any address that
is not on it, whatever Quovy asks for. Changing the list means redeploying the
template or editing the container app in your subscription; Quovy cannot change it.

**Remote Desktop bytes are copied, not read.** For a Windows machine on the allowlist
(`rdp://host[:port]`), the bridge opens a TCP connection to that machine and copies
bytes between it and Quovy. The Remote Desktop protocol's own encryption runs end to
end between Quovy's agent sandbox and the Windows machine; the bridge sees ciphertext.

**Database passwords stay in your network.** When a MySQL address needs a login, it is
given to the bridge in `BRIDGE_DATABASE_CREDENTIALS`, read from the bridge's Key Vault
in your subscription. Quovy sends queries; the bridge adds the credentials and the
password never leaves your network. `./bridgectl.py set-database-credentials` stores
them (see [Credentials](#credentials)).

The Key Vault's public endpoint is enabled by default (see below), so the bridge's
call to read its key goes to Key Vault's public address over TLS, authenticated by
the managed identity; with `keyVaultPrivateEndpoint` it goes to the vault's private
endpoint in your network instead. Logs go to Log Analytics over Azure's own backbone.

## Health metrics sent to Datadog

From installer 0.3.0 every deployment runs the Datadog agent (`gcr.io/datadoghq/agent`,
mirrored by digest into Quovy's registry and imported into yours) as a second container
in the bridge's container app, so Quovy can tell a stopped bridge from one that cannot
reach Quovy. **It sends nothing until Quovy sends the bridge a Datadog key**, which Quovy
does only for the workspaces it chooses; until then it waits and makes no connection.
Deploy with `datadogAgent=false`, or run `./bridgectl.py redeploy --datadog-agent off`,
to run without it. Once it has a key it sends **metrics only**:

- **The bridge's health check.** Every 15 seconds the agent requests
  `http://localhost:<healthPort>/healthz` (8080 by default) inside the container app and reports
  `network.http.can_connect`, `network.http.cant_connect` and
  `network.http.response_time`, and the service check `http.can_connect`, tagged
  `url:http://localhost:<healthPort>/healthz` and `instance:bridge_healthz` (Datadog normalises the hyphen). The response body
  (a status line that can name a TLS or proxy error) is not sent.
- **The agent's own health:** `datadog.agent.running`, `datadog.agent.started` and the
  agent's internal `datadog.*` counters (payloads sent, retries, check run times).
- **Host metadata** for the host it reports as: the host name (the bridge's Key Vault
  name, such as `quovy-bridge-abc123xyz`), the agent version and the operating system
  of the container. `DD_ENABLE_GOHAI=false` and `DD_INVENTORIES_ENABLED=false` keep
  out the hardware, network-interface and configuration inventory the agent otherwise
  sends.
- **Tags** on all of it: `env:prod`, `deployment-model:bridge`, `component:bridge`, and
  `workspace:<id>` and `bridge:<id>`, Quovy's public ids for your workspace and bridge,
  read from the bridge key.

It sends **no log lines** (`DD_LOGS_ENABLED=false`), **no traces**
(`DD_APM_ENABLED=false`), **no process or container lists**
(`DD_PROCESS_AGENT_ENABLED=false`, the two `DD_PROCESS_CONFIG_*_COLLECTION_ENABLED`
switches and `DD_PROCESS_CONFIG_PROCESS_DISCOVERY_ENABLED=false`), **no service discovery** (`DD_DISCOVERY_ENABLED=false`; with Quovy's key the
agent also removes system-probe's service, so it never starts), **no orchestrator data** (`DD_ORCHESTRATOR_EXPLORER_ENABLED=false`),
**no agent telemetry to Datadog** (`DD_AGENT_TELEMETRY_ENABLED=false`) and accepts **no
remote configuration** (`DD_REMOTE_CONFIGURATION_ENABLED=false`).
Its check directory (`DD_CONFD_PATH`) holds only the health check, so none of the
agent's default host checks run. It has no access to the bridge's traffic, its
allowlist or its credentials: the two containers share the network namespace, the app's
managed identity, which the agent does not use, and the `datadog-keys` directory, which
holds only the Datadog key, site and tags.

The agent reaches Datadog's intake for its site on 443 (`datadoghq.com` by default: it
posts to `<version>-app.agent.datadoghq.com`, for agent 7.84.6
`7-84-6-app.agent.datadoghq.com`, and validates its key at `api.datadoghq.com`). Each
time it starts it also checks that it can reach other Datadog intake hosts, such as
`dbm-metrics-intake.datadoghq.com`, and sends them nothing. It keeps a few minutes of
metrics in memory and sends them, with their original timestamps, once it can reach the
intake again.

**Where its key comes from.** By default Quovy sends the key, with the site, in the
message that accepts the bridge's connection, inside the TLS connection the bridge key
authenticates. Bridge 0.9.0 writes the key, the site and the workspace and bridge tags as
files readable only by their owner (mode 0600, in a directory with mode 0700) in the
`datadog-keys` volume, which exists only in memory on the replica and is mounted by these
two containers alone; the agent reads them through its `file.text` secret backend and picks
up a new key within a minute. The bridge never logs the key, and deletes the files when
Quovy stops sending one. Anyone who can read the container app's files can read that key,
so Quovy sends it only to workspaces it lists, and can revoke it in Datadog. Alternatively,
store your own Datadog key with `./bridgectl.py set-datadog-key`: it becomes a Key Vault
secret, `quovy-bridge-datadog-api-key`, attached as a secret reference like the bridge key,
and the agent uses it instead of Quovy's. `./bridgectl.py set-datadog-key --remove` takes
that agent out again; then delete the secret and revoke the key.

## What Quovy can and cannot make the bridge do

Over its WebSocket, Quovy can ask the bridge for three kinds of work, and nothing else:

1. **An HTTP request, with any method, headers and body Quovy chooses,** to an
   `https://host[/path]` address on the allowlist, with the path restricted to the one
   given, if any. The bridge relays the request as sent (it drops only `host`,
   `content-length` and `connection`) and returns the response. Before sending, it
   attaches the credentials you configured for that origin in
   `BRIDGE_UPSTREAM_HEADERS`, and, when Quovy asks for identity sign-in, a bearer
   token from the bridge's managed identity. The bridge mints that token for the
   scope you map to the origin in `BRIDGE_AZURE_IDENTITY_SCOPES`, or, with no
   mapping, for Azure Storage when the host ends in `.file.core.windows.net`,
   `.blob.core.windows.net` or `.dfs.core.windows.net`, and for Microsoft Graph when
   the host is `graph.microsoft.com`. This is how the bridge reads Azure Files.
2. **A SQL statement** against a `mysql://host:port/database` address on the
   allowlist, signed in with the credentials you configured in the bridge or with the
   bridge's identity. The bridge refuses a statement that does not begin with
   `SELECT`, `WITH`, `SHOW`, `DESCRIBE` or `EXPLAIN`, or that writes to a file.
3. **A remote desktop session** to an `rdp://host[:port]` address on the allowlist,
   carried as described above.

**Read-only is a property of the roles and accounts you grant, not of the bridge.**
An HTTP request can be a `POST`, `PUT` or `DELETE`, carrying the header credential
or identity token you configured for that origin, so what Quovy can change at an
allowed address is exactly what that credential or identity is allowed to change.
The same holds for the database user: the bridge's statement check is a guard, not a
permission boundary. Grant the bridge identity and every configured account the
least privilege the integration needs. In particular, **allowlisting
`graph.microsoft.com` hands Quovy a Microsoft Graph token carrying every application
permission the bridge identity holds**; allow it only with an identity that holds
nothing beyond the Graph permissions you mean Quovy to use.

Quovy cannot: reach an address that is not on the allowlist; open anything inbound;
change the allowlist, the image or the replica count; read the bridge key out of Key
Vault; run commands in the container; or use the bridge's managed identity beyond the
roles you grant it. The bridge's code is published in readable, unminified form in the
image, so your review can confirm this.

A bridge is also governed from the Quovy side. Removing it, turning off private
bridges for the workspace, or rotating its key ends its connection and any open remote
desktop session once its key stops working (for a rotation, after the 24-hour window
by default), because the key is rechecked on every keepalive.

## Credentials

### The bridge key

**The bridge key** (`qbr_…`) is stored in exactly one place: the secret
`quovy-bridge-key` in the Key Vault this package creates, in your subscription. Quovy
keeps only its SHA-256 hash, and shows the key once, when the bridge is created or
rotated. The container app reads it from Key Vault through the bridge's managed
identity, which holds `Key Vault Secrets User` on that vault and nothing else.

**From the wizard.** You paste the key into a masked password field. The portal passes
it to the template as the `@secure()` parameter `bridgeKey`, and the template's only
use of it is the value of that Key Vault secret. Azure does not keep a secure
parameter's value: "the value of the parameter isn't saved to the deployment history
and isn't logged" ([Azure Resource Manager data
types](https://learn.microsoft.com/azure/azure-resource-manager/templates/data-types#secure-strings-and-objects)).
Quovy confirmed this on a test deployment (2026-10-28). With a sentinel value as the
key, the deployment history (`az deployment group show`, which records the parameter
as `{"type": "SecureString"}` with no value), the deployment operations, `az deployment
group export`, `az group export` and the Activity Log contained no trace of it. The
template never puts the key in a tag, an output, an environment variable or the
container app; the app gets a Key Vault reference. A test enforces this.

Two cautions remain. The value would be logged if a deployment set
`debugSetting.detailLevel` to include request content; the wizard and
`az deployment group create` do not, and you should not. And a deployment from the
command line must not pass `bridgeKey=…` as an argument, where it lands in shell
history: deploy without it and run `set-key`, as the CLI appendix in
[README.md](README.md#appendix-install-with-the-azure-cli) does.

**A redeploy never replays the key.** `bridgeKey` defaults to empty, the secret is
written only when it is not, and the deployment history holds no value to copy.
`bridgectl.py redeploy` therefore re-runs the template without a key and with
`keyStored=true` from the installation's tag, which keeps the stored secret attached
without touching it. Quovy shows a key only once, so a redeploy that overwrote it would
strand you; this design cannot.

**From `bridgectl.py set-key`** (a bridge deployed without its key, or recovery):
it reads the key without terminal echo and sends it straight to Azure Resource Manager
over TLS. It is never written to disk and never placed on a command line where another
local process could read it. Do not enable shell tracing while running `bridgectl.py`.
A bridge deployed without a key is parked, running no replica and holding no key
reference, until `set-key` stores the key and starts it. If a redeploy by hand leaves
the key detached, `set-key --reuse` re-attaches it; the stored value is not re-entered.

**Windows and application logins used by agents** (the accounts an agent signs in
with on a remote desktop, and the credentials behind an integration) are stored in
Quovy's own vault today, not in yours. Reading them from your Key Vault through the
bridge is being built: `bridgectl.py store-login` and `grant-secret` already write the
password to a vault of yours and grant the bridge identity `Key Vault Secrets User` on
that one secret, and `allow add kv://vault/secret` lets the bridge read it, but Quovy
does not use such a login yet and bridge 0.7.0 does not read it. Until both ship,
assume Quovy holds these logins. `store-login` reads the password without terminal
echo and sends it straight to Azure Resource Manager, like `set-key`; it is never on a
command line or in a file. Under `--all-secrets` the bridge identity can read every
secret in the vault and only the allowlist narrows what it reads, so prefer the
per-secret grant, or a vault that holds nothing but these logins.

**Database credentials** (`BRIDGE_DATABASE_CREDENTIALS`) and **upstream headers**
(`BRIDGE_UPSTREAM_HEADERS`), when you configure them, live only in your subscription.
Neither is ever a plain environment value: a plain value is returned to anyone with
the Reader role on the resource group by `az containerapp show`, while a secret's value
needs the `listSecrets` action, which Reader lacks.

For a MySQL server, run `./bridgectl.py set-database-credentials mysql://host[:port]`.
It reads the user and password at hidden prompts and writes them, merged with the
servers already held, to the Key Vault as secret `quovy-bridge-database-credentials`
through Azure Resource Manager (never on a command line, in a file or in deployment
history). It then attaches that secret to the container app as a Key Vault reference
read by the bridge identity. Writing it needs the same rights as `set-key`; `--remove`
drops a server. `status` lists the servers, never the values, and `redeploy` keeps the
reference attached. Earlier secret versions stay in Key Vault until you delete them.
Give the bridge a user that can only `SELECT` (see the README).

Upstream headers are a JSON object keyed by address, for example
`{"https://ims.internal.example.com":{"authorization":"Bearer …"}}`, and bridgectl does
not set them yet. Write the object to a file only you can read, then:

```bash
az containerapp secret set --name <baseName> --resource-group rg-private-bridge \
  --secrets "upstream-headers=$(cat upstream-headers.json)"
az containerapp update --name <baseName> --resource-group rg-private-bridge \
  --set-env-vars BRIDGE_UPSTREAM_HEADERS=secretref:upstream-headers
```

The `update` creates a new revision, which restarts the bridge and ends any open remote
desktop session. The secret value is briefly on that process's command line; run it
from your own workstation or Cloud Shell. A `redeploy` drops a header set this way, so
set it again afterwards.

## Key Vault network posture

By default the Key Vault is created with public network access enabled,
`defaultAction: Allow`, and RBAC authorization. It holds the secrets listed in the table
above. One role covers the whole vault, for the bridge identity; the import identity's two
roles are scoped to its own secrets. With the default, the vault is protected by RBAC
alone: only principals you assign a Key Vault role can read its secrets, and the vault's
own audit shows every attempt.

Set `keyVaultPrivateEndpoint` to close the public endpoint: the template then sets
public network access to disabled and the default action to deny, and creates a
private endpoint in a second, undelegated subnet of your network plus a
`privatelink.vaultcore.azure.net` private DNS zone linked to it. The Container Apps
platform resolves the secret reference from inside the environment's network, so the
read of the key goes through that endpoint. The same option satisfies the built-in
policies that deny vaults with a public endpoint (see CHECKLIST.md).

Soft delete keeps a deleted vault, and the key in it, recoverable for 7 days, and the
vault name stays taken meanwhile. Purge protection is off by default so that
`bridgectl.py uninstall` can purge the vault, which destroys the key at once and frees
the name for a reinstall into the same resource group. Set `enablePurgeProtection` when
policy requires it; it cannot be turned off again, nobody can purge the vault, and a
reinstall with the same `baseName` into the same resource group waits out the 7 days.

## Supply chain

*Applies from release v0.1.0.*

The bridge image is built and published once by Quovy, then deployed by SHA-256
digest. You do not build it, so no deployment depends on package repositories or
download endpoints being reachable or unchanged. The image contains the bridge's
JavaScript in readable, unminified form, the Node.js runtime it needs, and a
third-party notices file; it runs as a non-root user.

**Where the image lives.** Quovy's CI builds the image once, copies its digest unchanged
into Quovy's Azure Container Registry `quovybridge.azurecr.io`, repository `quovy-bridge`,
and signs it there. That is the only reference the release notes give and the only place
the signature lives; a GitHub Container Registry copy may follow under the same digest.
The registry serves pulls without signing in, and the bridge pulls its pinned digest from
there by default, so no Quovy credential is involved in running it. For your own registry
instead, you copy the release with a pull token Quovy issues to you alone: it is bound to a scope
map that grants `content/read` on the release repositories `quovy-bridge`,
`quovy-bridge-import` and `datadog-agent`, nothing else in the registry and no listing
or write, it expires, and Quovy revokes it per customer. Treat its password as a
credential: paste it at `bridgectl.py import-image`'s hidden prompt or read it into a
shell variable, never type it on a command line that lands in history. `az acr import`
itself accepts the password only as an argument, so it is briefly visible in that
process's argument list on the machine running it; run the import from your own
workstation or Cloud Shell, not a shared host.

Each release of this installer pins one digest in `infra/main.parameters.json`, and
the GitHub release notes list the bridge version, the digest, the signing identity and
the image's software bill of materials (SBOM, CycloneDX).

**Verify the signature before deploying.** The image is signed with Sigstore keyless
signing by the GitHub Actions workflow that built it, so there is no signing key to
obtain. `cosign` reads the signature from the registry holding the image, under the
tag `sha256-<hex>.sig` next to the digest. `bridgectl.py install` runs the check for you.
With [cosign](https://github.com/sigstore/cosign) installed:

```bash
# Against Quovy's registry, which needs no sign-in:
cosign verify quovybridge.azurecr.io/quovy-bridge@sha256:<digest from the release notes> \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-identity '<signing identity from the release notes>'
```

With your own registry, `az acr import` of a digest does not copy the signature tag: import
the `.sig` and `.att` tags alongside the digest (the three commands in
[README.md](README.md#import-the-image-into-your-registry)) and verify your copy:

```bash
# Against your registry, after importing the digest and the .sig/.att tags
# (without signing cosign in, the registry answers UNAUTHORIZED; az acr login
# alone needs a running Docker daemon, which Cloud Shell does not have):
az acr login --name <your registry> --expose-token --query accessToken -o tsv |
  cosign login <your registry>.azurecr.io --username 00000000-0000-0000-0000-000000000000 --password-stdin
cosign verify <your registry>.azurecr.io/quovy-bridge@sha256:<digest from the release notes> \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-identity '<signing identity from the release notes>'
```

The signing identity is the URL of the workflow file that built the image; the
release notes print it exactly, so you can require it rather than accept any signer.
`cosign verify` prints the signature's certificate and the transparency-log entry.

**Your own registry (opt-in).** For a tenant that may not pull from outside, the install
imports the digest into an Azure Container Registry you own, then deploys with that reference
as `containerImage` **and** the registry's resource ID as `containerRegistryResourceId`.
`bridgectl.py install --registry` does the import and bakes both values into the wizard it
creates, so the wizard does not ask for them; `bridgectl.py import-image` does the
import alone, for the CLI path (the digest under its version tag, so an
untagged-manifest retention policy on your registry cannot purge it, plus the cosign
signature and attestation tags beside it), runs `cosign verify` against your copy whenever
an identity is known (`--signing-identity`, else the one `releases.json` lists for that
digest), and prints both values. Without `cosign` on the PATH it fetches the pinned build, and when it cannot, it stops instead
of importing silently unverified; `--skip-signature` goes ahead and prints that the copy was not checked.
For a digest with no known identity it prints that the copy is unverified, with the command
to check it. Deploy
by digest regardless; the equivalent Azure CLI commands, with the password read from a
hidden prompt, are in [README.md](README.md#import-the-image-into-your-registry).

The second parameter grants the bridge identity `AcrPull` on that registry and adds
the matching `registries` entry to the container app; without it, creation fails with
an unauthorized pull, because Container Apps resolves the image when the app is
created. The bytes are identical; the digest proves it.

**Why the bridge never pulls with a token.** Container Apps pulls the image on every new
replica, revision and restart, including liveness-probe restarts. A pull token on that path
could expire or be revoked and stop the bridge from restarting, so the template never gives
the container app one: it pulls from Quovy's registry anonymously, or from yours with its own
identity, and a pull token is used only to copy releases into yours. Pulling from Quovy's
registry does make that registry, and your firewall's route to it
([docs/design/contract.md](docs/design/contract.md#egress)), a dependency of every restart;
importing into your own registry removes it.

**The release import job.** With a pull token, the job `<baseName>-import` replaces the
manual import. Its image is built and signed by Quovy's CI, pinned by digest in each
installer release like the bridge image, and copied with its signature at deployment;
the job never imports or runs a replacement for itself, so the identity it verifies
releases against changes only when you deploy a new installer release. Each run reads
the tag `stable` in Quovy's `quovy-bridge` repository (the token cannot list tags, so
Quovy moves that one tag when it publishes a release), runs `cosign verify` on that
digest in Quovy's registry against the pinned identities and imports only what
verifies. Releases are signed by the workflow identity
`https://github.com/Quovy/quovy/.github/workflows/bridge-image.yml@refs/heads/main`
(bridge 0.11.3 and later, the releases `releases.json` lists). From installer v0.7.3 (job
image 0.1.4) the job accepts only that identity. The job in installers v0.7.1 and v0.7.2
(job images 0.1.2 and 0.1.3) accepts it and the identity of bridge 0.11.2 and older, which
was signed under the source repository's previous GitHub owner. The job in installers
v0.4.0 to v0.7.0 (job image 0.1.1) accepts only the older one, so it refuses current releases
until you deploy installer v0.7.1 or later. The job runs as its own identity, never the bridge's:
it can read the token secret and write its status secret, but not the bridge key or
any other secret; it can import into and read your registry; and only with
`autoUpgrade` can it update the bridge's container app, the same change `upgrade`
makes. Its password stays inside the job's container: `az acr import` takes it as an
argument there, and every line the job logs has it removed. Quovy moving `stable` to a
signed digest is a release reaching your registry; with `autoUpgrade` it is also that
release running, so leave `autoUpgrade` off where a person must approve each change.
The job runs in the bridge's Container Apps environment, so the bridge subnet needs outbound
HTTPS to `quovybridge.azurecr.io`, its layers on `*.blob.core.windows.net` and
`tuf-repo-cdn.sigstore.dev`, the `cosign verify` trust root
([docs/design/contract.md](docs/design/contract.md#egress)).

## Audit

**In your subscription.** The bridge writes structured log lines to stdout, which
Container Apps sends to `<baseName>-logs` or to the existing Log Analytics / Microsoft
Sentinel workspace named by `logAnalyticsWorkspaceResourceId` (table
`ContainerAppConsoleLogs`, plus `ContainerAppSystemLogs`, through diagnostic setting
`quovy-bridge-logs`; retention `logRetentionDays`, default 90 for a workspace the template
creates). The bridge's Key Vault sends `AuditEvent` logs to the same workspace through
diagnostic setting `quovy-bridge-vault-logs`, recording each secret read and write. Both
diagnostic settings bind by workspace resource ID only; the template never calls
`listKeys()` and never reads a workspace shared key. `bridgectl.py status` shows the last
20 bridge log lines and `bridgectl.py logs` the raw lines. What they contain:

- `bridge.query`: the database address, **the full text of the SQL statement**, the
  row count or the refusal reason, and the duration. Parameter values are not logged.
- `bridge.fetch`: the method, origin and **path of every file or object served** (the
  query string is dropped, since it may carry a SAS token), whether the request was
  signed by the bridge identity, the status and bytes.
- `bridge.request`: the origin and status of every other HTTP call; no path, headers
  or body.
- `bridge.tunnel`, `bridge.tunnel.opened`, `bridge.tunnel.closed`: **the address of
  every desktop reached**, the outcome, bytes each way, duration and which side
  closed.
- `bridge.connected`, `bridge.disconnected`, `bridge.refused`, `bridge.reconnecting`
  and `bridge.tls.untrusted`: the connection to Quovy.

Table names, column names and file paths in these lines can be sensitive in your
environment. Classify the workspace accordingly, restrict who holds Log Analytics
Reader on it, and set `logRetentionDays` to your retention policy.

Every deployment, role assignment, `set-key`
update and replica change is an ordinary Azure Resource Manager operation and appears
in the Azure Activity Log.

**Microsoft Sentinel.** The package supports two complementary feeds into Microsoft
Sentinel:

1. **Azure Monitor diagnostic logs.** Route the Container Apps and Key Vault diagnostic
   logs above directly into your Sentinel workspace via `logAnalyticsWorkspaceResourceId`
   (no `<baseName>-logs` workspace created; no workspace shared keys).
2. **Structured Quovy audit batches (`QuovyBridgeAudit_CL`).** On bridge `0.11.7` or later,
   the bridge can push high-level Quovy audit events (actor and `OnBehalfOfEmail` identity,
   `ClientIp`, `AgentRunId`, and target/share/path/operation/status including policy-denied
   calls; see [infra/sentinel/README.md](infra/sentinel/README.md) for the full 21-column
   schema) to a custom Analytics table `QuovyBridgeAudit_CL` through the Azure Monitor Logs
   Ingestion API and a Data Collection Rule (DCR) you own. Your SOC team deploys the
   standalone template `infra/sentinel/sentinel-dcr.bicep` (documented with the KQL hunting
   pack in [infra/sentinel/README.md](infra/sentinel/README.md)) and supplies its outputs at
   install (`sentinelLogsEndpoint`, `sentinelDcrImmutableId`, optional `sentinelStreamName`,
   `sentinelDcrResourceId`) or afterward with `bridgectl.py sentinel set`.

Security properties of Sentinel DCR ingestion:

- **Zero shared keys or Entra client secrets.** The bridge authenticates to Azure Monitor
  with its user-assigned managed identity (`<baseName>-identity`), minting short-lived
  Entra ID tokens for `https://monitor.azure.com/.default`. No shared key, workspace key
  or client secret is created, stored or transmitted.
- **Least-privilege RBAC.** The bridge identity receives only `Monitoring Metrics
  Publisher` scoped strictly to the single DCR (assigned by `sentinel-access.bicep` when
  `sentinelDcrResourceId` is set, by `bridgectl.py sentinel set --dcr-resource-id`, or by
  the SOC team's `infra/sentinel/sentinel-dcr.bicep` via `bridgeIdentityPrincipalId`). It
  cannot read, query or modify data in the Sentinel workspace.
- **No extra public egress.** Ingestion traffic uses the existing `AzureMonitor` service
  tag over HTTPS (port 443), or stays on your private network through an Azure Monitor
  Private Link Scope (AMPLS) Data Collection Endpoint (`dataCollectionEndpointId` in
  `sentinel-dcr.bicep`).
- **End-to-end correlation.** SOC analysts can correlate `QuovyBridgeAudit_CL` with
  `ContainerAppConsoleLogs`, Key Vault `AuditEvent` (`AzureDiagnostics`), Azure Storage
  `StorageFileLogs` and VNet Flow Logs (`NTANetAnalytics`) in the same Sentinel workspace
  using the KQL queries in [infra/sentinel/README.md](infra/sentinel/README.md).

Log Analytics alone is not a tamper-evident archive. Apply your own Azure Monitor or
SIEM retention and access controls where logs are compliance evidence.

**In Quovy.** The workspace audit trail records each remote desktop session as
`bridge.remote_desktop_session` (desk address, agent, thread, start, duration, bytes
each way, which side closed it) and each key rotation as `bridge.key_rotated`. Both
are shown on the bridge's Activity tab in Settings → Private bridges.

## What Quovy receives, where it is processed, retention, contact

Everything the bridge carries for an allowed address is relayed to Quovy's platform:
the status, kept headers and body of every HTTP response, the rows of every SQL
result, the bytes of every file served from Azure Files, and the remote desktop
stream (as ciphertext the bridge cannot read, decrypted in Quovy's agent sandbox).
Quovy processes that data to run the agent that asked for it. Of the bridge's
configuration, Quovy holds the key's SHA-256 hash and what the bridge announces when
it connects (its version and allowlist, shown in Settings → Private bridges);
database passwords and upstream headers never leave your subscription.

- **Region.** Quovy processes bridge traffic in `<CONFIRM: cloud provider and
  region(s) where the Quovy API and agent sandboxes run>`.
- **Retention.** Relayed response bodies, query results and file bytes are kept for
  `<CONFIRM: retention period for relayed data, and whether it is stored at all
  beyond the agent run>`; the remote desktop stream is `<CONFIRM: recorded or not,
  and for how long>`; the audit events named under [Audit](#audit) are kept for `<CONFIRM: audit
  retention>`.
- **Subprocessors.** `<CONFIRM: subprocessors that can see relayed data, such as the
  model provider and the hosting provider, with a link to the subprocessor list>`.
- **Security contact.** Report a vulnerability in this installer or in the bridge to
  security@quovy.com, not in a public issue. Quovy acknowledges a report within 5
  business days.

## Known limitations

- **The wizard is for the first install.** A redeploy from the wizard asks for the key
  again and writes it as a new secret version. Make later changes with `bridgectl.py`,
  whose `redeploy` keeps the stored key.
- **Key rotation restarts the bridge.** Storing the new key with `set-key` (or
  `rotate`) starts a new revision, so the replicas restart on it. By default Quovy
  keeps accepting the replaced key for 24 hours, so running `set-key` within that
  window avoids an outage. The Quovy admin who rotates the key can untick
  that window for a key that may be exposed; the old key then stops at once and the
  bridge is offline until `set-key` runs. Only the key just replaced is honoured: a
  second rotation ends the first one's window.
- **Single region, single zone.** Replicas run in one Container Apps environment in
  one region, created with `zoneRedundant: false`. Losing that zone or region loses
  the bridge until it is redeployed elsewhere.
- **Key Vault public endpoint by default.** Unless `keyVaultPrivateEndpoint` is set,
  the vault's public network access is enabled and gated by RBAC, as described above.
- **Custom CA travels as an app secret.** A private certificate authority given in
  `customCaCertificate` is stored as the Container Apps secret `custom-ca` and
  mounted as a file, because Container Apps has no other file mount without a storage
  account. It is a public certificate chain, not a key, but it appears in the app's
  secret list and in the deployment history.
- **Database support is MySQL with a read-only statement guard.** Other engines are
  not carried; the statement check is a guard, and the database user's grants are the
  permission boundary.
- **A VNet-integrated environment** adds Azure-managed networking resources and their
  cost, and the Consumption profile's quotas apply.
