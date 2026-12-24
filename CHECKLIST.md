# First-run checklist

Work top to bottom. The bridge connects when the wizard's deployment in step 4
finishes. Every command below is run from the unpacked release zip
or a clone at the release tag, in Cloud Shell or a workstation with Python 3.12 or newer, with
`az login` done and `az account show` naming the subscription you deploy into. The
[appendix](#appendix-install-with-the-azure-cli) has the same install without the
wizard.

## 1. Before you start

- [ ] Choose the subscription, resource group and region for the bridge. The region
      must be the one your virtual network is in. Plan one bridge per resource group,
      and give bridges that share a virtual network distinct name prefixes
      (`baseName`): the subnet is named `<baseName>-subnet` in that network.
- [ ] Find a free /27 inside the network where your internal systems live, for
      example `10.0.250.0/27`. The template creates the subnet, so it must not exist
      yet. Nothing else may use that range.
- [ ] Confirm that subnet will be able to reach every address you will allow: the
      internal API hosts, the MySQL servers, the Windows machines on port 3389.
      Check network security groups and route tables on the way.
- [ ] Confirm outbound HTTPS (port 443) from that subnet to:
  - the Quovy bridge host, `bridge.quovy.com`;
  - the registry the image comes from: Quovy's `quovybridge.azurecr.io` and its image
    layers on `*.blob.core.windows.net`, or your own registry if you import the image
    (see [SECURITY.md](SECURITY.md#supply-chain));
  - the Datadog intake for your site (for example `*.datadoghq.com`) while the Datadog
    agent runs, which it does by default;
  - the Azure endpoints Container Apps needs: Microsoft Entra ID (`login.microsoftonline.com`),
    Key Vault, Azure Monitor (which also covers optional Microsoft Sentinel DCR ingestion
    through the `AzureMonitor` service tag or an AMPLS Private Link endpoint, with zero
    extra public IPs) and the
    [platform's own dependencies](https://learn.microsoft.com/azure/container-apps/networking).

  [docs/design/contract.md](docs/design/contract.md#egress) lists every destination, with the
  service tags for a network security group of your own; the template creates none.
- [ ] If outbound traffic goes through a proxy, note its address; it goes in the
      `httpsProxy` field (for example `http://proxy.internal.example.com:3128`).
- [ ] If a firewall decrypts TLS, the bridge must trust the firewall's certificate
      authority. Export its PEM certificate chain and paste it in the `customCaCertificate`
      field (Advanced step); the template mounts it at `/etc/quovy/ca.pem` and sets
      `NODE_EXTRA_CA_CERTS`. The chain is stored as a Container Apps secret named
      `custom-ca` (the only file mount without a storage account), so it shows in the
      app's secret list; it holds no private key.
- [ ] Decide whether your firewall or the Quovy workspace IP allowlist needs one
      fixed outbound address. If so, plan to tick `staticEgressIp`; the address is
      shown in the deployment outputs. Without it the bridge still reaches the
      internet, but from Azure-owned addresses that change without notice (more than
      one can appear within minutes), so an IP allowlist needs `staticEgressIp`.
      Neither choice depends on when your network was created: Azure's private-subnet
      default does not apply to the bridge subnet, which is delegated to Container
      Apps.
- [ ] Confirm the roles of the person deploying:
  - Owner on the target resource group, or Contributor plus Role Based Access
    Control Administrator (the template assigns a Key Vault role, and more with your own registry or a pull token);
  - Network Contributor on the existing virtual network, because the bridge subnet
    is created in that network's resource group;
  - only with your own registry: the right to create a role assignment on it, and
    Contributor on it for the image import;
  - Contributor on the target resource group also covers the Template Spec that
    `bridgectl.py install` stores the wizard in (`Microsoft.Resources/templateSpecs/write`).
- [ ] Register the resource providers the template uses. Registration is
      subscription-wide, idempotent, and takes a few minutes the first time:

  ```bash
  for ns in Microsoft.App Microsoft.OperationalInsights Microsoft.KeyVault \
            Microsoft.ManagedIdentity Microsoft.Network; do
    az provider register --namespace "$ns" --wait
  done
  ```

- [ ] Check Azure Policy on the subscription and its management group. By default the
      template creates a Key Vault with public network access enabled and without purge
      protection ([SECURITY.md](SECURITY.md#key-vault-network-posture) says why). A
      `Deny` assignment of any of these built-in policies stops the vault step, after
      the subnet has already been created. Each has an installer option that satisfies
      it; when you leave the option off, ask for a policy exemption on the bridge's
      resource group before deploying:
  - *Azure Key Vault should disable public network access* and *Azure Key Vault
    should have firewall enabled*: satisfied by `keyVaultPrivateEndpoint` (public
    network access disabled, default action deny); exemption needed when it is off.
  - *Azure Key Vault should use private link*: satisfied by `keyVaultPrivateEndpoint`;
    exemption needed when it is off.
  - *Key vaults should have deletion protection enabled*: satisfied by
    `enablePurgeProtection`; exemption needed when it is off.
- [ ] If you tick `keyVaultPrivateEndpoint`, reserve a second unused range in the network
      for the vault endpoint (`keyVaultSubnetPrefix`, /28 or larger; default
      `10.0.250.32/28`, right after the default bridge subnet). The template also creates
      a `privatelink.vaultcore.azure.net` private DNS zone in the bridge's resource group
      and links it to the network; a network that already has a zone of that name linked
      (a hub-and-spoke with central DNS, for example) cannot take a second link, so leave
      the option off there and ask for the exemption instead. The person deploying needs
      Network Contributor on the network for this subnet too.
- [ ] If you tick `enablePurgeProtection`, know that it cannot be turned off again. After
      an uninstall the vault stays, recoverable and unpurgeable, for 7 days, and a
      reinstall with the same `baseName` into the same subscription and resource group
      derives the same vault name and fails until that window has passed.

- [ ] `install` (step 3) runs the pre-flight for an existing network itself and stops on a failure. To run
  it on its own first, from the unpacked release zip (or a clone at the release tag):
  - existing network: `./bridgectl.py preflight -g <resource group> --vnet <network resource id> --subnet <free /27>` (add `--location <region>` to deploy somewhere other than the network's region)
  - new network, only for the [Azure CLI install](#appendix-install-with-the-azure-cli) (the wizard `install` stores always uses an existing network): `./bridgectl.py preflight -g <resource group> --vnet-prefix <address space, e.g. 10.0.0.0/16> --location <region> --subnet <a /27 inside it>`

  It checks the providers, the /27 (and, with `--parameters my-parameters.json` turning on
  `keyVaultPrivateEndpoint`, the vault /28), the region, a `what-if` against the template, a soft-deleted Key Vault from an earlier install that would block the vault name, and your right to create the installer's Template Spec in the group, and prints the fix under each failed line. The resource group must exist first: `az group create --name <resource group> --location <region>`. It runs `scripts/preflight.sh` from the same directory, which you can also call directly.
- [ ] By default the bridge pulls its image from `quovybridge.azurecr.io` and you need no
      registry. Only if your tenant may not pull from outside: have an Azure Container
      Registry of your own to hold the bridge image (the Basic
      SKU is enough: `az acr create --name <registry> --resource-group <rg> --sku Basic`),
      and the pull token (name and password) Quovy issued you for `quovybridge.azurecr.io`.
      The token reads Quovy's release repositories only and expires; ask Quovy for a new
      one if it has lapsed. Keep its expiry date too: the wizard asks for it. The
      template grants the bridge identity `AcrPull` on the whole registry, so prefer a
      registry that holds only the bridge image.
- [ ] With your own registry, to have new releases imported for you ([README](README.md#new-releases)), the
      deployment runs a deployment script: check that no Azure Policy denies a storage
      account with shared key access or a container instance in the resource group, and
      that `Microsoft.ContainerInstance` and `Microsoft.Storage` are registered. If
      either is denied, deploy without the token and import by hand.
- [ ] Write down the allowed addresses in the bridge's grammar:
      `https://host[/path]` for a server, `mysql://host:port/database` for a database,
      `rdp://host[:port]` for a Windows machine (port 3389 when omitted),
      `smb://server/share[/folder]` for a Windows file share, `kv://vault/secret` for a
      login kept in your Key Vault, and
      `https://<account>.file.core.windows.net/<share>` for an Azure file share. For
      example `https://ims.internal.example.com` and `rdp://desk-01.internal.example.com`.
- [ ] Optional (Microsoft Sentinel): if you route Azure Monitor diagnostic logs
      (`ContainerAppConsoleLogs`, `ContainerAppSystemLogs`, Key Vault `AuditEvent`) into an
      existing Log Analytics or Microsoft Sentinel workspace, note its ARM resource ID for
      `logAnalyticsWorkspaceResourceId`. If your SOC team also wants structured Quovy audit
      events in `QuovyBridgeAudit_CL` (bridge `0.11.7+`, installer `v0.9.0+`), have them deploy
      `infra/sentinel/sentinel-dcr.bicep`
      ([infra/sentinel/README.md](infra/sentinel/README.md)) and hand you its
      `sentinelLogsEndpoint`, `sentinelDcrImmutableId` and (if the bridge installer should
      assign `Monitoring Metrics Publisher`) `sentinelDcrResourceId` outputs.

## 2. In Quovy

- [ ] A workspace admin opens **Settings → Private bridges** and creates the bridge.
- [ ] Quovy shows the bridge key once. It starts with `qbr_`. Copy it; you paste it into
      the wizard in step 4. If someone else runs step 4, hand it over through your
      approved secret manager, never by email or chat.

## 3. Get the release and store the wizard

- [ ] Get `quovy-private-bridge.zip` and its `.sha256` from the latest GitHub release
      (`https://github.com/Quovy/private-bridge-azure/releases/latest/download/quovy-private-bridge.zip`,
      add `.sha256` for the hash file; the Quovy app's install page links the same zip), verify, and unpack:

  ```bash
  # Linux without shasum: sha256sum -c in place of shasum -a 256 -c
  shasum -a 256 -c quovy-private-bridge.zip.sha256 &&
    unzip quovy-private-bridge.zip && cd quovy-private-bridge-v*/
  ```

- [ ] <a id="signing"></a>Nothing to install for the signature check. `install`,
      `import-image` and `upgrade` verify the image signature with `cosign`, and when
      `cosign` is not on your PATH (Cloud Shell does not include it) they download the
      pinned `cosign` v3.1.4 for your platform, check its sha256 against the one built
      into bridgectl before running it, and keep it in `~/.cache/quovy-bridge` (or
      `$XDG_CACHE_HOME/quovy-bridge`), printing one line that says so. Quovy's registry
      serves the release without signing in. For a copy in your own registry they sign
      `cosign` in to it with your Azure identity (`az acr login --expose-token`,
      through a private temporary Docker config that is removed afterwards), so an
      authentication error means that identity cannot read the registry (it needs
      AcrPull). A re-run that finds the digest but not its signature tag imports again
      and says which piece was missing. To check a copy yourself, run the `cosign verify`
      command from [SECURITY.md](SECURITY.md#supply-chain). `--skip-signature` goes ahead
      without the check and prints that the copy was not verified.
- [ ] Store the wizard in the bridge's resource group, from your own workstation or
      Cloud Shell:

  ```bash
  python3 bridgectl.py install
  ```

  It asks for the resource group and the virtual network (one in the group's region): the
  only candidate is used and named, several are a numbered choice, and `-g` and `--vnet` set
  them for a script (without a terminal, a missing one fails naming the flag). The bridge
  subnet is the first free /27 in the network, or `--subnet`; it prints both it and the /28 a
  Key Vault private endpoint would take. It then runs the pre-flight ([step 1](#1-before-you-start)) and stops on a
  failure, verifies the release's image in `quovybridge.azurecr.io` with `cosign`, creates the
  Template Spec `quovy-private-bridge` in the group, version = the installer version, with
  that image filled in, and prints the wizard's link. Nothing is imported and no pull token
  is asked for.

  With your own registry, add `--registry <your registry name>`: `install` then imports the
  release's image digest from `quovybridge.azurecr.io` into it with the pull token (it asks
  for the token name and, hidden, the password; a re-run once the image is there asks for
  neither), with its cosign signature, verifies the copy, and fills in your copy.

## 4. Run the wizard

- [ ] Open the link `install` printed, signed in to the Azure portal (or **Template
      specs → quovy-private-bridge → Deploy**).
- [ ] **Basics:** your subscription and the resource group from step 3 (the link does
      not preselect it; pick it from the list); paste the bridge key from step 2
      (masked); leave **Replicas** at 2 unless you need more. Tick **Show advanced
      settings** only if step 1 called for a proxy, a private certificate authority, a
      fixed outbound IP, the Key Vault private endpoint or purge protection, or you have a
      pull token (your own registry); unticked, all of those keep their defaults.
- [ ] **Network:** already filled in with the network `install` chose and the free /27 it
      found, both checked by preflight. Leave them; for another network, run `install` again
      with `--vnet`.
- [ ] **What the bridge may reach:** one row per allowed address from step 1. The grey
      `https://ims.internal.example.com` in the first row is a placeholder, not a value.
- [ ] **Advanced** (shown only with **Show advanced settings** ticked): change only what
      step 1 called for: the proxy and its bypass list, the private certificate authority,
      the fixed outbound IP, the Key Vault private endpoint and its /28, purge protection. Leave **Health check port** at `8080`
      (bridge 0.7.0 or later). Change the **Name prefix** only when another bridge in
      the same group or network uses `quovy-bridge`.
- [ ] **Advanced, release import** (only with your own registry: without `--registry`,
      `install` leaves these questions out of the wizard): tick **I have a pull token from Quovy** and paste
      the token name, password and expiry date Quovy sent you. Leave **Move the
      bridge onto each new release automatically** off unless you want the bridge to
      restart onto each release on its own; `bridgectl.py upgrade` does it when you choose.
- [ ] **Review + create**, then **Create**. Expect 10 to 20 minutes; the Container Apps
      environment is what takes the time. (Rehearsals, 2026-10-28, new network: 15m46s
      and 17m16s to a finished deployment, both replicas connected to Quovy within a
      minute after.) The deployment writes the key to the Key Vault,
      attaches it and starts the replicas. Neither the review page nor the deployment's
      history in Azure shows the key ([SECURITY.md](SECURITY.md#the-bridge-key)).
- [ ] If the deployment fails partway (a policy denial on the Key Vault is the usual
      cause), fix the cause and deploy from the wizard again with the same answers: the
      template is incremental and reuses what already exists. If you abandon the install
      instead, the subnet it created in **your** network's resource group is not removed
      with the bridge's group; delete it by hand once nothing uses it (the vault subnet
      too, with `keyVaultPrivateEndpoint`; see [Removal](#removal)):

  ```bash
  az network vnet subnet delete --vnet-name <network> --resource-group <network-rg> --name <baseName>-subnet
  ```

## 5. Check

- [ ] In Quovy, **Settings → Private bridges** lists the bridge as connected with the
      number of replicas you chose and the allowed addresses, usually within a minute of
      the deployment finishing.
- [ ] From Azure:

  ```bash
  ./bridgectl.py status -g <resource group>
  ```

  Expect `State` to read `running on the stored key with 2 replica(s)`, `Health` naming the
  liveness probe on port 8080, running replicas in state `Running` with a restart count
  that stays put, `Datadog` naming the agent that reports with the key Quovy sends, and
  `bridge.connected` among the log lines. With a pull token, `Release import` names the job
  `<baseName>-import`, the token's expiry and, after the first run at 17 minutes past the
  hour, `last run ...: current` (or `imported`). The log lines need the
  `log-analytics` Azure CLI extension (`az extension add --name log-analytics`; its "no
  stable version, preview versions allowed" warning is expected) and can take a few
  minutes to appear.
- [ ] A bridge running here but not connected there usually cannot reach
      `bridge.quovy.com` on port 443 from the subnet, or holds a key Quovy has since
      replaced (or that was mistyped: rotate it in Quovy and run
      `./bridgectl.py rotate`). The log lines from `status` say which.

## Maintenance

Use `bridgectl.py` for every change; the portal and `az containerapp update` can
detach the stored key or drift from what the template deployed.

Do not redeploy from the wizard: use `./bridgectl.py redeploy`. **Any redeploy by
hand must pass `keyStored=true` (or the key again in `bridgeKey`).** With neither, a
redeploy re-parks a running bridge:
the container gets the parking command back, scale goes to zero and the `bridge-key`
secret reference is dropped. `bridgectl.py redeploy` reads it from the installation's
tag for you; if you ever redeploy by hand, set it every time. `what-if` shows the
damage beforehand as a Modify of the container app's `template.containers[0].command`
and `scale`.
A deployment also replaces each bridge resource's tags with the template's:
`bridgectl.py redeploy` puts back the tags you added, a redeploy by hand drops them.
On a network the template created (`networkMode=new`), a redeploy leaves a subnet you added
(such as `connect_targets.py`'s `private-endpoints`) in place, but `what-if` still lists it
under the virtual network's `properties.subnets` as a Delete. That one line is `what-if`
modelling the network from the template alone and is not a stop; a Delete of a subnet
resource itself (`.../subnets/<name>`) still is. `bridgectl.py redeploy` says the same under its
`what-if` output.

- **Change the allowed addresses:** `./bridgectl.py allow add <address>` or
  `allow remove <address>`; `allow list` shows the current list. An address is
  `https://host[:port][/path]` (or `http://`), `mysql://host[:port][/database]`, `rdp://host[:port]`,
  `smb://server[:port]/share[/folder]` or `kv://vault/secret` (a login in your Key Vault; bridge 0.7.0 and older refuse to start
  with one, so `allow add` refuses it unless `releases.json` shows the installed release
  reads Key Vault, or you pass `--yes`).
  Each change is one new revision, so a running bridge restarts and any open remote
  desktop session ends. On bridge 0.11.6 or later (confirmed by `releases.json`), removing
  the last address leaves the bridge connected idle with no targets; on older or unlisted
  images it needs `--yes`, because an empty allowlist refuses to start.
- **Call an API protected by Microsoft Entra ID:** allow its server, then
  `./bridgectl.py identity-scope add https://<host> --scope api://<application id>/.default`
  (`identity-scope list` shows them, `identity-scope remove <origin>` drops one). In Entra,
  assign the bridge identity (`<baseName>-identity`) an app role of the API's app registration.
  Each change restarts the bridge, like `allow`.
- **Add a connection after install:** `./bridgectl.py connect <type>` (`https`, `entra-api`, `rdp`, `azure-files`,
  `windows-share`, `mysql`, `key-vault-login`) runs the commands that connection needs in order;
  `--dry-run` prints them and changes nothing. `./bridgectl.py connections` lists what is configured.
- **Upgrade the bridge image:** a bridge that pulls from Quovy's registry needs no import.
  With your own registry and the release import job, the digest is already in
  your registry once `status` says `imported`; without the job, import the newer release's
  digest (`./bridgectl.py import-image`, which verifies the signature with `cosign`).
  Then `./bridgectl.py upgrade` (or `--version X.Y.Z`). `upgrade` reads the
  release list from GitHub, since it looks for releases newer than your zip, and prints
  the URL it read. Zips up to v0.7.3 read it from an earlier, private repository, which fails: run `upgrade` from the newest
  release zip, or pass an older zip `--releases-file` with the newest zip's `releases.json`. Only
  the images change (the bridge's, and the Datadog agent's when the release moves it); the liveness probe stays as it is, and `upgrade` refuses a
  release older than bridge 0.7.0 while the probe is on.
- **Renew the pull token:** before it expires (`status` and the job's log warn from 7
  days before), get a new token from Quovy and run `./bridgectl.py set-pull-token`. It
  stores the token with its expiry, resets the job's failure count, and the next hourly
  run uses it. A token added to an installation without the job:
  `./bridgectl.py redeploy --pull-token`.
- **Turn the liveness probe on or off:** `./bridgectl.py redeploy --health-port 8080`
  once the bridge runs 0.7.0 or later (an installation from before installer 0.2.0
  has none), or `--health-port 0` before moving to an older image. Without the flag,
  `redeploy` keeps the installation's current setting.
- **Rotate the key:** rotate it in Quovy (Settings → Private bridges), then run
  `./bridgectl.py rotate` and paste the new key. By default Quovy keeps accepting the
  old key for 24 hours (the bridge page shows "Previous key works until"), so the
  bridge stays connected if you run `rotate` within that window. If the key may be
  exposed, untick "Keep the current key working for 24 hours": the old key stops at
  once and the bridge is offline until `rotate` finishes
  ([SECURITY.md](SECURITY.md#known-limitations)).
- **Read logs:** `./bridgectl.py logs --since 1h` prints the raw lines from the
  running replica, or from Log Analytics when no replica runs (those arrive a few
  minutes late). `status` shows the last 20 `bridge.*` lines and says in words whether
  the bridge is parked or running. The lines include the full text of every SQL
  statement, the path of every file served and the address of every desktop reached
  ([SECURITY.md](SECURITY.md#audit)); restrict who can read the workspace accordingly.
- **Connect a MySQL database by password:** on the MySQL server, create a user that
  can only read, from the bridge subnet:
  `CREATE USER 'quovy_reader'@'10.0.250.0/255.255.255.224' IDENTIFIED BY '<password>' REQUIRE SSL;`
  then `GRANT SELECT ON <database>.* TO 'quovy_reader'@'10.0.250.0/255.255.255.224';`
  (no other privilege). Run `./bridgectl.py set-database-credentials mysql://<host>:<port>`
  and enter that user and password at the hidden prompts, then
  `./bridgectl.py allow add mysql://<host>:<port>/<database>`. The credentials go to the
  Key Vault as `quovy-bridge-database-credentials` and the bridge restarts on them;
  `status` lists the servers it holds credentials for. Run the command again for each
  server, or with `--remove` to drop one. `redeploy` keeps them attached. In Quovy,
  choose **Password held by the bridge** for that database.
- **Bridge health in Datadog (on by default from installer 0.3.0):** the metrics-only
  agent ([SECURITY.md](SECURITY.md#health-metrics-sent-to-datadog) lists what it sends)
  runs beside the bridge and waits for the Datadog key Quovy sends the bridge when it
  connects; there is nothing to do. `install` imports the agent image with the bridge,
  `upgrade` moves both, and `./bridgectl.py redeploy --datadog-agent off` turns it off (`on`
  turns it back on, or adds it to an installation from before 0.3.0 once the agent image
  is in your registry: `import-image --agent-digest sha256:<agentImage digest> --agent-tag
  <agent>` with the values from this release's `releases.json` entry). To report to your
  own Datadog org instead, run `./bridgectl.py set-datadog-key` from the unpacked zip
  and paste an API key from that org at the hidden
  prompt (add `--site`, such as `datadoghq.eu`, outside the US1 site). It goes to the Key
  Vault as `quovy-bridge-datadog-api-key` and the agent uses it instead of Quovy's on a
  new revision; `status` shows where it reports. To rotate it, run `set-datadog-key`
  again (the agent restarts on it), then revoke the old key; `--remove` takes that agent
  out. On Quovy's key, Quovy runs the three monitors in
  `monitoring/bridge-agent-monitors.json` (agent silent for 20 minutes, `/healthz` failing
  while the agent reports, replicas restarting) and is alerted itself. To be alerted in
  your own org, create the same three there: post each object to the Datadog monitor
  API, or paste one object at a time into Monitors → New Monitor → Import.
- **Give an API a header:** put the value in a Container Apps secret and reference it
  from the environment variable, never as a plain value
  ([SECURITY.md](SECURITY.md#credentials) has the commands). `set-key` and `rotate`
  restate secrets from `listSecrets`, so such a secret keeps its value.
- **Serve Azure Files or blob storage:** `./bridgectl.py grant-storage --account <name>
  --share <share>` or `--container <container>` grants the bridge identity a
  read-only role at the narrowest scope Azure allows: `Storage File Data Privileged
  Reader` on the whole account for a file share, `Storage Blob Data Reader` on the
  container itself for blobs. The bridge reads shares over the REST API with its
  managed identity, which Azure allows only with the privileged role; that role
  bypasses the shares' NTFS ACLs, so the bridge can read every file in every share of
  the account. A grant made by an earlier bridgectl (`Storage File Data SMB Share
  Reader`, which gets a 403 over REST) is upgraded when you run it again; otherwise
  running it again changes nothing. For Quovy to write files to the share too, run it
  with `--write`, which grants `Storage File Data Privileged Contributor` on the whole
  account instead: it can read, write and delete every file in every share of the
  account, and the paths Quovy writes to are limited by the integration's path policy
  in Quovy, not by Azure. Then allow the share with
  `./bridgectl.py allow add https://<account>.file.core.windows.net/<share>` (or the
  account without the share, to allow all of its shares). In Quovy, open **Settings →
  Integrations → Azure Files**, click **Add file share**, enter the storage account
  name and the share name and pick the bridge; **Test a tool** on the share's page
  checks it end to end. An agent can use the share only once it has access: open the
  agent under **Build → Agents**, then **Integrations → Add access**, and start a new
  thread so the agent picks up the new tools.
- **Keep a desk login in your Key Vault:** once your bridge release and Quovy support it
  (see the README), run `./bridgectl.py store-login --vault <vault> --secret <name>` and
  enter the password at the hidden prompt, then `./bridgectl.py allow add
  kv://<vault>/<name>`. `store-login` grants the bridge identity `Key Vault Secrets User`
  on that one secret; for a secret stored another way, run `./bridgectl.py grant-secret
  --vault <vault> --secret <name>`. The vault must use Azure role-based access control.
  Allow a few minutes for the grant; `status` shows whether each `kv://` address has one.
- **Connect or manage Microsoft Sentinel audit export (bridge `0.11.7+`):** once your SOC
  team has deployed `infra/sentinel/sentinel-dcr.bicep`
  ([infra/sentinel/README.md](infra/sentinel/README.md)), configure or inspect DCR ingestion
  with `./bridgectl.py sentinel set --endpoint <sentinelLogsEndpoint> --dcr-id
  <sentinelDcrImmutableId> --dcr-resource-id <sentinelDcrResourceId>` and
  `./bridgectl.py sentinel status --dcr-resource-id <sentinelDcrResourceId>` (or remove it
  with `./bridgectl.py sentinel clear --dcr-resource-id <sentinelDcrResourceId>`). Pass
  `--dcr-resource-id` when you want bridgectl to grant or remove `Monitoring Metrics
  Publisher` on the DCR; omit it if your SOC team manages that role assignment in
  `sentinel-dcr.bicep`. Ingestion uses the bridge's managed identity with zero shared keys
  ([SECURITY.md](SECURITY.md#audit)).
- **Change the network, registry or another template parameter:**
  `./bridgectl.py redeploy` re-runs the release template with the parameters of your
  last successful deployment and `keyStored` taken from the installation, shows a
  `what-if`, and deploys after you type `yes`. If a deploy made outside bridgectl ever
  leaves the key detached (`list` shows `stored, detached`), run
  `./bridgectl.py set-key --reuse`.
- **Remove the bridge:** `./bridgectl.py uninstall` lists everything tagged
  `workload=quovy-private-bridge` plus the bridge and vault subnets, asks you to type the
  resource group name, deletes them in dependency order, and reminds you to remove the
  bridge in Quovy. It first deletes every role assignment the bridge and import
  identities hold, including AcrPull and the importer role on your registry in another
  resource group; one it may not delete is listed with its
  `az role assignment delete --ids` command. It refuses while other container apps run in the bridge environment,
  and keeps a network the template created once it holds subnets of your own (such as
  private endpoints for your targets), deleting only the bridge's subnets from it.
  In a network the template created, `connect_targets.py`'s `private-endpoints` subnet counts
  as the bridge's while it holds only the bridge's endpoints; in a network of yours it is named
  with its delete command, not deleted, since the tool reuses a subnet of that name. If it
  stops partway it lists what it already deleted: run `./bridgectl.py uninstall -g <resource group>`
  again. That re-run finds the bridge subnets in your network from the environment, or from the
  deployment history once the environment is gone; anything it cannot find it lists for you to
  remove instead of saying `Done`. It then purges the Key Vault, since a soft-deleted vault keeps its name and
  blocks a reinstall into a resource group with the same name. With
  `enablePurgeProtection` it cannot, and says so: the name stays taken for 7 days. If
  the purge is refused, run the purge command under "Removal" as someone with Contributor
  or Owner on the subscription (Key Vault Contributor does not carry the purge right).

## Appendix: install with the Azure CLI

Instead of steps 3 and 4, for automation or where Template Specs are not allowed. The
key stays out of every file: the bridge is deployed parked and `set-key` starts it.

### Get the release and import the image

- [ ] Get, verify and unpack the release zip as in [step 3](#3-get-the-release-and-store-the-wizard).
- [ ] Pulling from Quovy's registry, skip to [Deploy](#deploy) after checking the signature
      ([SECURITY.md](SECURITY.md#supply-chain)); the rest of this section is for your own registry.

- [ ] Copy the image digest from the release notes and verify its signature
      ([SECURITY.md](SECURITY.md#supply-chain)).
- [ ] Import the digest into your registry with the pull token, from your own
      workstation or Cloud Shell:

  ```bash
  ./bridgectl.py import-image --registry <your registry name> --digest sha256:<digest> \
    --tag <bridge version> --signing-identity '<signing identity from the release notes>'
  ```

  It asks for the token name and the token password (hidden), imports the digest under
  its version tag together with its cosign signature, verifies the copy with `cosign`
  ([fetched and signed in for you](#signing); `--skip-signature` skips the check), then
  prints the `containerImage` and `containerRegistryResourceId` values for the next step.
  Running `import-image` again for the same digest is
  safe: it imports again only when the digest or its signature tag is missing, and says
  which.
- [ ] An import by digest alone would copy only the manifest, which is why
      `import-image` also imports the version tag (so a retention policy does not
      purge the untagged manifest) and the signature tags `sha256-<hex>.sig` and
      `sha256-<hex>.att`; the equivalent `az acr import` commands are in
      [README.md](README.md#import-the-image-into-your-registry). Deploy by digest
      regardless.

### Deploy

- [ ] Write `my-parameters.json` from the example in
      [README.md](README.md#deploy-from-the-zip): your network's resource ID, the
      free /27 and the allowed addresses; with your own registry, also the two registry
      values `import-image` printed.
- [ ] Check the bridge version you imported (the `--tag`). The template's liveness
      probe (`healthPort`, default `8080`) needs bridge 0.7.0 or later; for an older
      image add `"healthPort": { "value": 0 }`, or the bridge fails the probe and
      restarts about every two minutes ([README.md](README.md#health-check)).
- [ ] Preview the deployment from the compiled template in the zip, in the resource
      group you created before the pre-flight:

  ```bash
  az deployment group what-if \
    --resource-group rg-private-bridge \
    --template-file infra/main.json \
    --parameters @my-parameters.json
  ```

- [ ] Read the `what-if` output. Pulling from Quovy's registry, with your network in
      another resource group, expect `8 to create, 1 to ignore`; two more to create with
      `staticEgressIp` (the NAT gateway and its public IP). The only resource outside the new
      resource group that it lists is the new subnet in your network. The `1 to ignore`,
      marked `*`, is your network, which the template reads but does not change.
      With your network in the bridge's resource group the subnet is in that group too, and
      every other resource already there is also listed to ignore: after `install` stored the
      wizard, the Template Spec and its version make it `8 to create, 3 to ignore`.
      With your own registry, the `AcrPull` role assignment on it adds `1 unsupported` (what-if
      cannot evaluate a role assignment before the identity exists, and says so in a
      `Diagnostics` block; that is not a failure) and the registry one more `to ignore`.
      A new network (`networkMode=new`) adds the network to create and drops it from the
      ignored; `keyVaultPrivateEndpoint` adds five to create (the vault subnet, the endpoint, its DNS zone, the
      zone link and the zone group).
      Anything marked Modify or Delete on a resource you already own is a stop.
- [ ] Deploy:

  ```bash
  az deployment group create \
    --resource-group rg-private-bridge \
    --template-file infra/main.json \
    --parameters @my-parameters.json
  ```

  Expect 10 to 20 minutes with no progress output; the Container Apps environment is
  what takes the time.

- [ ] If the first deployment fails partway (a policy denial on the Key Vault is the
      usual cause), a retry with the same parameters needs no cleanup: the template is
      incremental and reuses what already exists. If you abandon the install instead,
      the subnet it created in **your** network's resource group is not removed with
      the new resource group; delete it by hand once nothing uses it (the vault subnet
      too, with `keyVaultPrivateEndpoint`; see [Removal](#removal)):

  ```bash
  az group delete --name rg-private-bridge
  az network vnet subnet delete --vnet-name <network> --resource-group <network-rg> --name <baseName>-subnet
  ```

- [ ] **Every later redeploy must set `keyStored` to `true`.** With the default
      `false`, a redeploy re-parks a running bridge and drops the key reference. See
      [Maintenance](#maintenance).

### Store the key

- [ ] Confirm what was deployed:

  ```bash
  ./bridgectl.py list
  ```

  The bridge should show key `not stored` and the `REPLICAS` column ending in
  `want 2)`, the count you deployed with. For the first five minutes after the
  deployment one parked replica can still be running; it scales to zero once the
  cooldown passes. `status` shows the same.

- [ ] Paste the key from step 2 at the hidden prompt:

  ```bash
  ./bridgectl.py set-key
  ```

  It writes the key to the Key Vault, attaches it to the container app and starts
  the bridge with the replica count you deployed with. The key never goes on a
  command line. If one subscription holds several bridges, add
  `--resource-group rg-private-bridge`.

- [ ] Then check as in [step 5](#5-check).

## Removal

- [ ] Delete the role assignments **while the identities still exist**. Deleting
      an identity first leaves assignments that show "Identity not found" and can
      only be removed by id. This deletes every assignment either identity holds in the
      subscription: the template's (README, [What gets created](README.md#what-gets-created);
      up to six with a pull token) and those `grant-storage`, `grant-secret` and
      `store-login` added. The import identity exists only with a pull token:

  ```bash
  for identity in <baseName>-identity <baseName>-import-identity; do
    principal="$(az identity show --name "$identity" --resource-group rg-private-bridge --query principalId --output tsv)" || continue
    for id in $(az role assignment list --assignee "$principal" --all --query '[].id' --output tsv); do
      az role assignment delete --ids "$id"
    done
  done
  ```

- [ ] Delete the resource group. It also removes the installer's Template Spec, which
      `uninstall` leaves in place for a reinstall:

  ```bash
  az group delete --name rg-private-bridge
  ```

  It can sit in `Deleting` for 30 minutes or more: the environment's delegated subnet
  is released only after the environment is gone, and when your network is in the
  same resource group the delete waits on it. If it stalls with only the network
  left, run the subnet delete in the next step and the group delete completes.

  The Container Apps environment also owns a platform-managed resource group in your
  subscription whose name starts with `ME_` and names the environment. Azure creates
  and removes it with the environment; do not delete it by hand.

- [ ] With `networkMode=existing` and the network in another resource group, the
      bridge subnet lives there and is not deleted with the bridge's group. Delete it once the environment is gone:

  ```bash
  az network vnet subnet delete --vnet-name <network> --resource-group <network-rg> --name <baseName>-subnet
  # with keyVaultPrivateEndpoint, once its private endpoint is gone
  az network vnet subnet delete --vnet-name <network> --resource-group <network-rg> --name <baseName>-vault-subnet
  ```

- [ ] Confirm no assignment for the bridge or import identity remains on your registry. One
      left behind lists its principal as "Identity not found"; delete it with
      `az role assignment delete --ids <assignment id>`:

  ```bash
  az role assignment list --scope <registry-resource-id> --output table
  ```

- [ ] Deleting the resource group leaves the Key Vault, and the key in it, soft-deleted
      and recoverable for 7 days. Its name stays taken meanwhile: a reinstall into a
      resource group with the same name derives the same vault name and fails with
      "A vault with the same name already exists in deleted state" (`preflight` flags
      it first). Purge it, which needs `Microsoft.KeyVault/locations/deletedVaults/purge/action`
      on the subscription (Contributor or Owner there, or a custom role with that
      action; Key Vault Contributor excludes it). With
      `enablePurgeProtection` nobody can purge it; wait out the 7 days or reinstall with
      a different `baseName`:

  ```bash
  az keyvault list-deleted --resource-type vault --query "[].{name:name, location:properties.location}" --output table
  az keyvault purge --name <vault-name> --location <region>
  ```

- [ ] Then remove the bridge in Quovy (Settings → Private bridges) so it stops showing as
      offline, as `uninstall` says when it finishes. Quovy blocks removal while integrations
      still depend on it.
