# Changelog

Installer releases, newest first. Each release pins one bridge image digest; the
release notes on GitHub carry the digest, signing identity and `cosign verify` command.

## v0.9.0

Bridge 0.11.7 (`quovybridge.azurecr.io/quovy-bridge@sha256:b38dd4e5…`). Same Datadog agent 7.84.6
and release import job 0.1.4 digests as v0.8.2.

- Optional `logAnalyticsWorkspaceResourceId` routes Container Apps diagnostics
  (`ContainerAppConsoleLogs`, `ContainerAppSystemLogs`) and Key Vault `AuditEvent` logs
  (`quovy-bridge-vault-logs`) into an existing Log Analytics or Microsoft Sentinel workspace
  without creating `<baseName>-logs`, calling `listKeys()`, or deleting the external workspace on
  `uninstall`. `bridgectl.py logs` now resolves workspaces by full resource ID (`--ids`), fixing
  cross-subscription workspace lookups.
- Standalone `infra/sentinel/sentinel-dcr.bicep` (with `infra/sentinel/README.md` and KQL hunting
  pack) deploys the `QuovyBridgeAudit_CL` Analytics table, a Direct Data Collection Rule (or an
  optional AMPLS Data Collection Endpoint for Private Link ingestion), and optional
  `Monitoring Metrics Publisher` role assignment for the bridge's managed identity.
- Optional wizard and template parameters (`sentinelLogsEndpoint`, `sentinelDcrImmutableId`,
  `sentinelStreamName`, `sentinelDcrResourceId`) configure structured Quovy audit batch upload at
  install; `bridgectl.py sentinel set|status|clear` manages the same settings and DCR role
  assignment after install, and `redeploy` preserves them.

Upgrade: `bridgectl.py upgrade` moves a running bridge to bridge 0.11.7. Download the zip from
`https://github.com/Quovy/private-bridge-azure/releases/latest` and check its hash to use the
updated commands.

## v0.8.2

Bridge 0.11.6 (`quovybridge.azurecr.io/quovy-bridge@sha256:2feb72f6…`). Same Datadog agent 7.84.6
and release import job 0.1.4 digests as v0.8.1.

- A bridge can now be installed and run with an empty allowlist: tick **Add addresses later with
  bridgectl** in the wizard (or leave `allowedAddresses` at its `[]` default from the CLI). Bridge
  0.11.6 connects to Quovy idle and refuses every request until you add targets with
  `bridgectl.py connect` or `bridgectl.py allow add`.
- `bridgectl.py allow remove` of the last allowed address no longer needs `--yes` on bridge 0.11.6
  or later, and leaves the bridge connected idle; older bridges still require `--yes` because an
  empty allowlist prevents them from starting.
- `tools/connect_targets.py` now ends with `Next: connect each target to the bridge with
  'bridgectl.py connect <type> -g <group>'` (carrying `--subscription` when passed), instead of
  pointing only at `bridgectl.py allow add`.

Upgrade: `bridgectl.py upgrade` moves a running bridge to bridge 0.11.6. Download the zip from
`https://github.com/Quovy/private-bridge-azure/releases/latest` and check its hash to use the
updated commands.

## v0.8.1

Fixes after v0.8.0. Same bridge 0.11.3, Datadog agent 7.84.6 and release import job 0.1.4
digests as v0.8.0.

- When `upgrade` cannot read GitHub, its error points at the newest release zip on
  `https://github.com/Quovy/private-bridge-azure/releases/latest` for `--releases-file`, and no
  longer says the repository is private or that Quovy sends the zip.
- `install` refuses a resource group that already runs a bridge and names `upgrade` and `redeploy`.
  Before, it picked another free /27 and replaced that version's wizard while the bridge kept its
  subnet.
- `uninstall` ends with the `az ts delete` line for the install wizard it keeps, and its last line
  agrees with the guide's order: "If you have not already, remove the bridge in Quovy".
- `smb-login` with the login it already holds changes nothing, so the bridge does not restart.
  `store-login` and `grant-secret` no longer suggest `allow add` for a secret that holds a file
  server password.

Upgrade: the bridge image is unchanged, so a running bridge needs nothing. Download the zip from
`https://github.com/Quovy/private-bridge-azure/releases/latest` and check its hash to use the fixed
commands.

## v0.8.0

The first release from the public repository `Quovy/private-bridge-azure`. Same bridge 0.11.3,
Datadog agent 7.84.6 and release import job 0.1.4 digests as v0.7.3.

- `https://github.com/Quovy/private-bridge-azure/releases/latest/download/quovy-private-bridge.zip`
  (and `.zip.sha256`) serves the release GitHub marks Latest; each release also keeps its
  `quovy-private-bridge-v<version>.zip`. The two zips are byte-identical, wherever the tag is built.
- The Deploy to Azure button works, pinned to this release. `bridgectl.py install` and its Template
  Spec wizard remain the recommended path, since they check the image signature first.
- `upgrade` reads `releases.json` from this repository with no `--releases-file` and no GitHub
  token. From a v0.7.3 or older zip, pass `--releases-file releases.json` from this zip.
- `releases.json` lists v0.7.3 and later only: earlier bridge images were signed under a previous
  source repository owner, and the release gate accepts one bridge signing identity.
- New `identity-scope add|remove|list` sets the Entra scope the bridge requests for an allowed API,
  per origin, after install. `redeploy` keeps the scopes; `allow remove` of an origin's last address
  drops its scope.
- New `connect <type>` (`https`, `entra-api`, `rdp`, `azure-files`, `windows-share`, `mysql`,
  `key-vault-login`) adds one connection after install: it checks every address first, prints the
  existing commands it will run and runs them in order (`--dry-run` only prints). New
  `connections` lists addresses, logins, identity scopes and role grants. Both are tested against
  a simulated Azure CLI only, not yet against a live bridge.
- `bridgectl.py`, `scripts/preflight.sh` and `tools/connect_targets.py` refuse a value left as a
  placeholder from the instructions (`<...>`, `VNET_RESOURCE_ID` and the like) before any `az` call
  or prompt.
- `uninstall --subscription` passes the subscription to every `az resource` call, so it works for
  a bridge in another subscription than the Azure CLI's default.
- `status` gives the real restart delay after the bridge loses Quovy (about 6.5 minutes, not five).
  `install` no longer tells you to run `install` in the middle of its own pre-flight output.

Upgrade: the bridge image is unchanged, so a running bridge needs nothing (`upgrade` says the
bridge already runs this digest). Download the zip above and check its hash to use the new
commands; `bridgectl.py` runs from wherever you unpack it.

## v0.7.3

Bridge 0.11.3 (`quovybridge.azurecr.io/quovy-bridge@sha256:0bbe905d…`): the same bridge as 0.11.2,
no behaviour change, the first signed by
`https://github.com/Quovy/quovy/.github/workflows/bridge-image.yml@refs/heads/main`. Verify it
against that identity; the release notes print the command. Release import job 0.1.4
(`quovybridge.azurecr.io/quovy-bridge-import@sha256:10a8c2dc…`) accepts only bridges signed by that
identity. Same Datadog agent 7.84.6 digest as v0.7.2.

- With your own registry, the release import job on this release imports bridge 0.11.3 and later
  only: it refuses the signature on bridge 0.11.2 and older, so it cannot bring one of those into
  your registry.
- `redeploy` keeps a route table, service endpoints or NAT gateway attached by hand to the bridge
  subnet, and a network security group, route table or service endpoints on the Key Vault subnet,
  instead of detaching them. It stops rather than swap a hand-attached NAT gateway for the
  template's (#114).
- SECURITY.md names both bridge signing identities and which release import jobs accept each (#116).

## v0.7.2

Same bridge 0.11.2 and Datadog agent 7.84.6 digests as v0.7.1. Release import job 0.1.3
(`quovybridge.azurecr.io/quovy-bridge-import@sha256:ffe563fb…`), signed by
`https://github.com/Quovy/quovy/.github/workflows/bridge-import-image.yml@refs/heads/main`.

- Behind a TLS-inspecting proxy the release import job now trusts `customCaCertificate`: the
  template mounts the chain into the job at `/etc/quovy/ca.pem` and sets `CUSTOM_CA_FILE`, and job
  0.1.3 adds it to the public roots for its `az`, `curl` and `cosign` calls (#112).
- `networkSecurityGroupId` keeps a network security group on the bridge subnet across
  deployments, and `redeploy` passes the group attached to the subnet now. `redeploy` from v0.7.1
  and earlier zips still detaches a group attached by hand (#111).

## v0.7.1

Bridge 0.11.2 (`quovybridge.azurecr.io/quovy-bridge@sha256:e4d95211…`): the same bridge on the
Node 26 runtime, no behaviour change. Release import job 0.1.2
(`quovybridge.azurecr.io/quovy-bridge-import@sha256:c5858bb2…`), whose signature check also accepts
the image-signing identity Quovy's releases will carry after a planned move of its source repository.
Same Datadog agent 7.84.6 digest as v0.7.0.

- A lookup of a resource that does not exist, in a resource group that does, is read as missing
  again instead of stopping the command. In v0.7.0 this broke `set-pull-token` on a direct-pull
  install and made `status` report "could not read the release import job" for a job that
  install never has (#109).
- `set-pull-token` on a direct-pull install says there is nothing to import and that `upgrade`
  moves it to a new release, instead of pointing at `redeploy --pull-token` (#107).
- Signature checks against Quovy's registry run with an empty Docker config, so a stale saved
  login for `quovybridge.azurecr.io` no longer fails them with a 401. A remaining authentication
  error names the registry and says to run `docker logout quovybridge.azurecr.io` (#106).
- `allow add` refuses an `https://` entry that a broader entry already covers, since it would
  narrow nothing; `--yes` adds it anyway. `allow list` marks covered entries, a bare
  `*.file.core.windows.net` account and entries the bridge would refuse. The README example now
  allows `/<share>`, not the whole storage account (#108).

## v0.7.0

Installer changes only. Same bridge 0.11.0, Datadog agent 7.84.6 and release import job 0.1.1
digests as v0.6.0.

- Every bridgectl failure ends in one `Stopped:` line with the next step and the last change sent
  to Azure, if any. `BRIDGECTL_DEBUG=1` shows the traceback. `docs/design/contract.md#bridgectl`
  lists the rules (#100, #102).
- An `az` failure is no longer read as "not there": only az's own not-found counts as missing.
  A sign-in, permission or subscription error stops with az's first lines (#100).
- `az`, `cosign` and `preflight.sh` time out instead of hanging, and a timeout or Ctrl-C stops
  everything they started (#100).
- `cosign` checks the exact signing identity (`--certificate-identity`), in bridgectl and in
  SECURITY.md (#100).
- `preflight --subscription` naming a subscription other than the selected one stops with the
  `az account set` command instead of checking the wrong subscription (#100).
- When a step fails after a secret was stored in Key Vault, the message names the stored version
  and the command that finishes the job (`set-key`, `set-database-credentials` or
  `set-datadog-key` with `--reuse`, or `grant-secret` after `store-login`).
  `set-database-credentials` no longer loses credentials after a failed attach (#102).
- `status` prints every section it can read and one `could not read …` line for each it cannot
  (#102).
- `status` on a direct-pull install says `upgrade` is all a new release takes, instead of asking
  for a manual import (#104).
- `set-pull-token` no longer fails with a 400 on the release import job (#102).
- `install`, `import-image` and `set-pull-token` check the pull token name before asking for the
  password, so a password pasted at the name prompt stops there (#103).
- `uninstall -g` run again after a partial removal finds the bridge subnets from the environment
  or the last deployment, honours `--subscription`, prints its plan before deleting, and on a
  failed delete says what was already removed and to run it again. A bridge app that lost its
  container is removed with `-g` (#98).
- `tools/connect_targets.py` removes the `private-endpoints` subnet from a template-created
  network once its endpoints are gone; in your own network it names the delete command and
  leaves the subnet (#98).
- `preflight.sh` no longer stops at step 5 on a malformed parameters file, and handles a
  subscription with very many networks (#99).

## v0.6.0

Bridge 0.11.0 (`quovybridge.azurecr.io/quovy-bridge@sha256:6f27a64b…`), which reads
`BRIDGE_AZURE_RESOURCE_ID`. Same Datadog agent 7.84.6 and release import job 0.1.1 digests as
v0.5.2.

- The wizard is shorter. Its Network step is filled in with the network and free /27 `install`
  chose and checked with preflight (the Key Vault /28 too), and no longer asks for a network.
  The Advanced step is hidden behind **Show advanced settings** on Basics; unticked, every
  setting on it deploys its default. A direct-pull install now needs the bridge key, the
  addresses and **Create**.
- The bridge container gets `BRIDGE_AZURE_RESOURCE_ID`, the container app's own resource id.
  A bridge that reads it sends it to Quovy, which links the bridge's page to the Azure portal;
  older bridges ignore it.
- The bridge pulls its image straight from `quovybridge.azurecr.io` by default: `install` asks
  for no registry and no pull token, imports nothing, verifies the release there with `cosign`
  (no sign-in), and presets the wizard with Quovy's image and no registry; the wizard leaves out
  the pull token questions. `install --registry <name>` keeps the import into your own registry,
  for tenants that may not pull from outside. `upgrade` skips the import check for Quovy's
  registry, and `redeploy --pull-token` refuses a bridge with no registry of its own. Existing
  installations with a registry redeploy and upgrade as before.
- `docs/design/contract.md#egress` lists every destination a customer firewall must allow,
  with the service tags for a network security group of your own; the template creates none.
- The customer runs no signing step. When `cosign` is not on the PATH, `install`, `import-image`
  and `upgrade` download the pinned cosign v3.1.4 for linux or macOS (amd64 and arm64), check its
  sha256 against the constant in bridgectl before running it (a mismatch deletes the file and
  fails), and cache it under `~/.cache/quovy-bridge` (or `$XDG_CACHE_HOME`).
- bridgectl signs `cosign` in to an `*.azurecr.io` registry itself, with `az acr login
  --expose-token` and a private temporary Docker config that is removed afterwards. The manual
  `cosign login` pipe is gone from the README and CHECKLIST.
- `install` and `import-image` import the release again when the digest is present but its
  `.sig` tag is not, and say which piece was missing, instead of skipping the import and failing
  verification.
- `install` runs without flags: it asks for the resource group, the virtual network (in the
  group's region) when they are not given, uses the only candidate or offers
  a numbered choice, and fails naming the flag when there is no terminal. The bridge subnet
  defaults to the first free /27 in the network (and the Key Vault subnet to the first free
  /28), computed from the network's address space and subnets; `--subnet` still wins. It runs
  the pre-flight checks before creating the Template Spec and stops on a failure. The wizard
  gets the chosen network and subnets as defaults. `preflight` stays a standalone command.

## v0.5.2

Same bridge 0.10.0, Datadog agent 7.84.6 and release import job 0.1.1 digests as v0.5.1.
This release carries installer and documentation changes only.

- `allow add kv://…`, `set-datadog-key` (without `--version`) and `import-image`'s signing
  identity now look the installed digest up in the zip's own `releases.json` and go to GitHub
  only for a digest it does not list, so they work from a release zip while the repository is
  private. `upgrade` still reads GitHub, since it looks for releases newer than the zip, and
  now prints the URL it read the list from. A missing, invalid or empty `releases.json` in the zip
  now fails naming the file (#83).
- `import-image`, `install` and `upgrade` now require `cosign` to verify the image whenever the
  signing identity is known (`--signing-identity`, or the release's entry in `releases.json`,
  which every release has). Without `cosign` on your PATH they stop and print the command,
  instead of carrying on with an unverified copy. They check for `cosign` first, so none asks for
  the pull token, imports or changes anything before stopping. `--skip-signature` goes ahead and prints that the
  signature was not checked. Cloud Shell does not include `cosign`: CHECKLIST.md now shows how
  to download a pinned, checksummed copy into `~/bin`. For a digest with no known identity the
  commands still go ahead, and now say the copy is unverified. `--require-signature` still
  works, and now only adds a failure for that unknown-identity case. `cosign` reads your
  registry's copy, so sign it in first (README, CHECKLIST.md) (#84).
- The zip now includes `docs/design/contract.md`, the template and `bridgectl.py` contract
  the README links to (#82, #85).
- `scripts/preflight.sh` now ends a passing run with the `./bridgectl.py install` command for
  the group it checked (#86).
- The README now follows a customer install from the zip.
  CHECKLIST.md drops the notes for releases before v0.1.0 (#87).
- `bridgectl.py` writes every Key Vault secret through one code path, with no change in what it
  stores (#80).

## v0.5.1

Same bridge 0.10.0, Datadog agent 7.84.6 and release import job 0.1.1 digests as v0.5.0.
This release carries installer fixes only.

- On a network the template created (`networkMode=new`), the template now writes the bridge
  and vault subnets as separate subnet resources instead of listing them inside the virtual
  network, so `redeploy` leaves a subnet you added alone. It used to fail on one holding
  resources (such as `connect_targets.py`'s `private-endpoints`) and delete an empty one (the
  v0.5.0 known issue, now fixed). Redeploying a v0.5.0 install keeps its bridge subnet as it is,
  and `what-if` no longer predicts a change to it. `what-if` still lists a subnet you added as a
  Delete under the virtual network's `properties.subnets`; `redeploy`'s warning and CHECKLIST.md
  now say that line is not a stop.
- `tools/connect_targets.py --remove` now filters the bridge tag inside the resource query
  instead of passing `--tag` alongside `--resource-group`, which the Azure CLI rejects. Every
  `--remove` run stopped at its first `az` call before this; it now deletes the endpoints and
  zones it tagged for the bridge as documented.

## v0.5.0

Same bridge 0.10.0, Datadog agent 7.84.6 and release import job 0.1.1 digests as v0.4.0.
This release carries installer and documentation fixes only.

- The template takes a `resourceTags` object, keyed by resource name, and unions each resource's
  entry under its own tags (so a customer key never overrides `workload` or the container app's
  `replicas`/`keyStored`/`databaseCredentialsStored`/`datadogApiKeyStored`). `bridgectl.py redeploy`
  reads the tags already on each bridge resource and passes them through it, so a redeploy no longer
  drops a tag you added: the deployment re-applies it itself (no window, and a deny-on-missing-tag
  policy stays satisfied), and `what-if` shows no tag change. The post-deploy tag restore stays as an
  id-keyed backstop, in case a deployed resource's name ever diverges from the name the template keys
  `resourceTags` by. SECURITY.md now says so.
- SECURITY.md and the README now document the `Microsoft.Resources/deployments` entries the
  template leaves in deployment history: the per-module deployments (`<baseName>-network`,
  `<baseName>-vault-endpoint`, `<baseName>-release-import`, `<baseName>-import-job`, and the
  nested `bridge-subnet-<hash>` and `registry-*access-<hash>`), which resource group each
  lands in (the one you deploy into, except `bridge-subnet-<hash>` in your network's group and
  the two `registry-*access-<hash>` in your registry's group), that they record parameters but
  no secret, and that `uninstall` leaves them (safe to delete). `tests/docs_parity_test.py` no
  longer excludes that type, so the parity test now covers it.
- `set-key` on a bridge with no Datadog health agent (one deployed parked from the CLI, where
  the template adds no agent) prints the step that adds it, `redeploy --datadog-agent on` (#71).
- `preflight` checks the vault subnet (`keyVaultSubnetPrefix`, with `keyVaultPrivateEndpoint`)
  in an existing network too: a /28 inside the address space, clear of every subnet and of the
  bridge subnet. It used to check it only for `networkMode=new` (#70).
- Every hidden prompt (`set-key`, `rotate`, `set-datadog-key`, `set-database-credentials`,
  `store-login`, and the pull token password) reads one line from stdin when there is no
  terminal, as `install` already did, so `op read ... | python3 bridgectl.py set-key` works.
  `set-key` used to stop in `getpass` with a traceback before writing anything.
- When `cosign` cannot read your registry copy, `bridgectl.py` and CHECKLIST.md now give a
  sign-in that works without Docker (`az acr login --expose-token` piped to `cosign login`);
  `az acr login` alone needs a running Docker daemon, which Cloud Shell does not have.
- `uninstall`, `preflight`, the README and CHECKLIST.md no longer say Key Vault Contributor
  can purge a soft-deleted vault: its notActions exclude
  `Microsoft.KeyVault/locations/deletedVaults/purge/action`. They now name Contributor or
  Owner on the subscription, or a custom role with that action.
- SECURITY.md, the README and CHECKLIST.md match what the template and `bridgectl.py`
  write: the diagnostic setting, the Key Vault private endpoint resources, the `custom-ca`
  secret, `set-database-credentials` and `smb-login`, all five container app tags, the full
  environment list, and every role assignment to delete on removal (up to six with a pull
  token). The allowed-address help in the template and the wizard now names `http://`,
  `smb://` and `kv://` as well.
- `bridgectl.py uninstall` deletes every role assignment the bridge and import identities
  hold before deleting the identities, including AcrPull and Container Registry Data
  Importer and Data Reader on your registry. They used to stay behind as "Identity not
  found". One it lacks the right to delete is listed with the command that removes it,
  and the rest of the uninstall goes ahead.
- The README, SECURITY.md and CHECKLIST.md no longer say the old bridge key stops working
  the moment Quovy issues a new one: by default Quovy keeps accepting it for 24 hours, so a
  rotation followed by `set-key` within that window keeps the bridge connected.
- `bridgectl.py rotate` now says the same, and that the bridge is offline until `rotate`
  finishes only if "Keep the current key working for 24 hours" was unticked.
- `monitoring/bridge-agent-monitors.json` is now also what Quovy runs in the Datadog org
  bridges report to on Quovy's key; a test pins its hash to the copy Quovy renders, so
  the monitors a customer imports and the ones Quovy runs cannot drift apart.
- Known issue (fixed in v0.5.1): on a network the template created (`networkMode=new`),
  `redeploy` rewrites the virtual network with only the template's subnets, so it fails on a
  subnet you added that holds resources and deletes one that is empty. Do not redeploy such an
  install until the fix ships. An install on an existing network is not affected.

## v0.4.0

- Deploys bridge 0.10.0, pinned by digest to `quovybridge.azurecr.io/quovy-bridge`
  (`sha256:f8c057a78ce11b8e0f2477b5d537da36f444ead9fb28938a1ad3fb38f689ff3b`). It reads
  Windows file shares over SMB and names why a connection failed, such as an untrusted
  certificate, in Quovy's Test connection.
- `bridgectl.py set-key` (and `rotate`) reads the container app again after the key prompt, so an
  image the import job rolled while the prompt was open is kept instead of rolled back.
- `bridgectl.py redeploy` keeps the allowlist and image the bridge runs with. It used to replay
  the last deployment's, undoing every `allow add`/`remove` and `upgrade` (or auto-upgrade) since.
- `bridgectl.py` and `tools/connect_targets.py` need Python 3.12 or newer, which Cloud Shell
  has; on an older Python they exit with a message saying so.
- Windows file shares (bridge 0.10.0): `bridgectl.py allow add smb://server/share[/folder]`
  allows a folder, and `smb-login smb://server --user <account> --secret kv://<vault>/<secret>`
  gives the bridge the account it signs in with; the password stays in your Key Vault.
- The deployment imports the release itself when given the pull token Quovy sent: the
  wizard's **I have a pull token from Quovy** takes the token name, password and expiry
  date. A deployment script copies the bridge, job and agent images by digest, with the
  cosign signature tags, into your registry before the container app is created, and
  fails on a refused token or a missing signature. The token is stored in the Key Vault
  as `quovy-bridge-pull-token` with its expiry, never in deployment history or outputs.
- A Container Apps job, `<baseName>-import`, checks hourly for the release Quovy publishes
  (the `stable` tag), verifies its signature against the identity built into the job's
  image, and imports it. A release that fails three times is skipped; the job warns from
  7 days before the token expires. It runs as its own identity, which can read only the
  token, write only its status secret and import into your registry.
  It tags a release the deployment already imported by digest alone, so registry
  retention cannot purge it as untagged (job image 0.1.1).
- `autoUpgrade` (off by default) lets the job also move the bridge onto each release it
  imports, with `upgrade`'s rules; it then holds Container Apps Contributor on the bridge's
  container app only.
- `bridgectl.py status` shows the job, the token's expiry and the last run's result.
  `set-pull-token` stores a renewed token. `redeploy --pull-token` adds the job to an
  installation, `--auto-upgrade on|off` switches it. `uninstall` deletes the job and the
  deployment script. `import-image` stays for installs without a token.
- `bridgectl.py install`, `import-image`, `redeploy --pull-token` and `set-pull-token` read the
  pull token password from stdin when there is no terminal (`op read … | python3 bridgectl.py
  install … --token-name <name>`) instead of failing with a traceback; the token name and
  expiry then come from flags.
- `import-image` and `install` take `--require-signature`: without cosign, or when cosign
  cannot verify the copy, they fail instead of printing the command.
- A conflict message naming a digest whose hex holds `401` is no longer reported as a
  refused pull token.
- `status` and `logs` find the Log Analytics workspace of a template-made environment (they
  read only the older `log-analytics` destination before), and `status` shows the key's
  Key Vault version after a `redeploy`, which leaves `BRIDGE_KEY_VERSION` unset.
- The template fails with a message when `containerImage` is not in the registry
  `containerRegistryResourceId` names (the bridge could not pull it), and a redeploy of an
  installation made before 0.4.0, which has no `importJobImage`, no longer fails validation.

## v0.3.0

- Deploys bridge 0.9.0, pinned by digest to `quovybridge.azurecr.io/quovy-bridge`
  (`sha256:7a4080023e185463bdcce6a57c2e09211c8d056792c46f703329fa7cc95a488f`, the build the
  `0.9.0` tag resolves to; an earlier 0.9.0 build differs only in the bridge README).
- Every bridge runs the metrics-only Datadog agent (7.84.6) beside it, reporting with the
  key Quovy sends the bridge when it connects. Nobody types a Datadog key at install.
  - The bridge writes the key, site and its workspace and bridge tags to an in-memory
    `datadog-keys` volume both containers mount. The agent waits for the key, reads them
    through its `file.text` secret backend, and picks up a new key without a restart.
  - Quovy sends a key only to the workspaces it chooses; elsewhere the agent waits and
    sends nothing. It costs 0.25 CPU and 0.5Gi per replica either way.
  - `datadogAgent=false`, or `bridgectl.py redeploy --datadog-agent off`, runs the bridge
    without it. A key stored with `set-datadog-key` still takes precedence.
  - The agent no longer probes its environment for Kubernetes or containers
    (`DD_AUTOCONFIG_FROM_ENVIRONMENT=false`) or any cloud metadata endpoint
    (`DD_CLOUD_PROVIDER_METADATA=[]`). The release notes name the `gcr.io/datadoghq/agent`
    digest the mirror was copied from; Datadog publishes no signature to verify.
  - system-probe never starts in the agent that reads Quovy's key. It cannot resolve
    `ENC[site]` and restarted every 2 seconds, logging about 29,000 lines an hour (140 MB
    a day) per replica.
- `bridgectl.py install` imports the agent image with the bridge and presets both in the
  wizard. The wizard shows the agent image beside the bridge image and says the agent runs.
- `bridgectl.py redeploy --datadog-agent on|off`. `set-key` no longer rewrites the tags of
  an agent that reads them from the bridge.
- `grant-storage --share <share> --write` grants `Storage File Data Privileged
  Contributor` on the storage account, so Quovy's Azure Files upload tool can write files.
  The role covers every share of the account; path limits come from Quovy's policy.

## v0.2.1

Same bridge 0.8.0 and agent 7.84.6 digests as v0.2.0.

- `tools/connect_targets.py`, now in the zip: gives the bridge a private endpoint to a
  system in another virtual network (a MySQL server, a storage account, a Container Apps
  environment with public access off) instead of peering the networks, with its own
  `privatelink.*` zone per bridge. README.md, "Systems in another network".
- `uninstall` deletes each resource with the API version the template used. It let the
  Azure CLI pick the newest version, which some regions do not serve yet (a private
  endpoint in eastus2 failed with `NoRegisteredProviderFound`), so uninstall stopped
  halfway. If a delete still fails, the Key Vault it already deleted is purged anyway,
  and the error says to run `uninstall --resource-group <group>` again for the rest.
- A Resource Manager call that gets no answer in 120 seconds no longer ends in a Python
  traceback. A read is retried once; a write stops and says the change may have applied
  and that running the command again is safe.
- `import-image` run again for a digest already in your registry no longer stops with
  "signature tag is missing" when the digest happens to contain `404`.

## v0.2.0

- Deploys bridge 0.8.0, pinned by digest to `quovybridge.azurecr.io/quovy-bridge`
  (signed there with cosign, with its CycloneDX SBOM attestation). Bridge 0.8.0 reads
  desk logins from Key Vault, so the form and `bridgectl.py allow` take `kv://vault/secret`
  addresses from this release on.
- Optional, metrics-only Datadog agent beside the bridge: `bridgectl.py set-datadog-key`
  stores a Datadog API key in the Key Vault and adds the `datadog-agent` container
  (agent 7.84.6, pinned by digest and mirrored to `quovybridge.azurecr.io/datadog-agent`).
  It checks the bridge's `/healthz` and sends that result and its own heartbeat, nothing
  else; SECURITY.md lists exactly what leaves the network. `import-image --agent-digest`,
  `upgrade` and `redeploy` carry it; `monitoring/bridge-agent-monitors.json` holds three
  monitors for the org it reports to. Release entries carry `agent` and `agentImage` from
  this release on.
- `bridgectl.py` writes back only the container fields the 2024-03-01 Container Apps API
  accepts. The `containerapp` Azure CLI extension 1.3.0b5 returns `imageType`, which that
  API rejects, so `set-key`, `rotate`, `allow`, `upgrade` and `set-database-credentials`
  failed with a 400 on a machine with that extension.
- One-wizard install: the portal form takes the bridge key in a masked field.
  The template writes it to the Key Vault as `quovy-bridge-key` from the `@secure()`
  parameter `bridgeKey`, which deployment history does not keep, and starts the replicas,
  so there is no parked stage and no `set-key` on a first install. A deployment without
  the key still parks the bridge for `set-key`.
- `bridgectl.py install`: imports the release digest into your registry and stores the
  wizard as the Template Spec `quovy-private-bridge` in the bridge's resource group, with
  your copy of the image preset, then prints the portal link. It names older versions
  of the spec for deletion. `preflight` warns when you lack the right to create it.
- The form asks for the key, replicas, network and addresses up front; everything else
  sits under Advanced. The public form's image field now requires a digest.

## v0.1.0

First release of the Azure installer for the Quovy Private Bridge.

- Deploys bridge 0.7.0, pinned by digest to `quovybridge.azurecr.io/quovy-bridge`.
  The digest is signed there with cosign (keyless, Quovy's image workflow) and carries
  a CycloneDX SBOM attestation.
- Resource-group template: internal Container Apps environment with no ingress, Key
  Vault (optional private endpoint), user-assigned identity, Log Analytics, an
  existing or new network, an optional static egress IP, and a custom CA chain.
- The bridge stays parked at zero replicas until `bridgectl.py set-key` stores the key.
  Then it runs `replicas` copies with a liveness probe on `/healthz`, which restarts a
  bridge that has lost Quovy for about six minutes.
- `bridgectl.py`: `preflight`, `list`, `status`, `set-key`, `rotate`,
  `set-database-credentials`, `import-image`, `allow`, `logs`, `upgrade`,
  `grant-storage`, `redeploy`, `uninstall`.
