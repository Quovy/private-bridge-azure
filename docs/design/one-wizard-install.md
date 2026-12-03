# One-wizard install

**Goal:** an admin creates the bridge in Quovy, copies the key, fills in one portal form with the
key and the few values only they know, and the bridge is connected when the deployment finishes.
No parked stage, no `set-key`, no hand-written parameters file.

Today's path has five hand steps around the template: `preflight`, `import-image` with a pull
token, a parked deployment, `set-key` at a hidden prompt, then `allow` and `grant-storage`. This note
answers the three design questions with evidence, then lists what changes.

## 1. The key as a `@secure()` template parameter

The parked design exists so that the key never lands in a template, deployment history or a
command line (plan of record, Decision Log 2026-10-24). A secure parameter meets the first two
conditions on its own:

> When you set a parameter to a secure string or secure object, the value of the parameter isn't
> saved to the deployment history and isn't logged. However, if you set that secure value to a
> property that isn't expecting a secure value, the value isn't protected. For example, if you set
> a secure string to a tag, that value is stored as plain text.
>
> [Data types in ARM templates](https://learn.microsoft.com/azure/azure-resource-manager/templates/data-types#secure-strings-and-objects)

**Proof (2026-10-28).** A throwaway resource group got a template with `@secure() param bridgeKey`
written to `Microsoft.KeyVault/vaults/secrets` `quovy-bridge-key`, deployed with a random sentinel
value (`qbr_PROBE<16 hex>`). Each command below was searched for the sentinel:

| Surface | Command | Hits |
|---|---|---|
| deployment history | `az deployment group show` | 0; the parameter shows as `{"type": "SecureString"}` with no value |
| deployment operations | `az deployment operation group list` | 0 |
| deployment export | `az deployment group export` | 0 |
| resource group export | `az group export` | 0 |
| activity log | `az monitor activity-log list -g … --offset 1h` | 0 |

The resource group was then deleted and the vault purged.

What still has to hold, and how the template keeps it:

- The value goes only to `vaults/secrets.properties.value`, which expects a secret. It is never in a
  tag, an output, an environment variable or the container app; the app gets a Key Vault reference,
  as `set-key` attaches today. `tests/template_test.py` asserts that `bridgeKey` is read in exactly
  one place.
- The portal form uses a `PasswordBox`, so the value is masked and the portal passes it as the
  secure parameter.
- A deployment's `debugSetting` of `requestContent` would log request bodies. The portal and
  `az deployment group create` do not set it; SECURITY.md says not to.
- The command-line condition is met by the form: an admin never types the key into a shell. A CLI
  deployment should pass it in a parameters file, never as `bridgeKey=…` on the command line.

**Redeploys.** `bridgeKey` defaults to `''`. The secret resource is created only when it is
non-empty. `keyStored` now means "the key is already in the vault"; the template starts the bridge
when `keyStored` is true or a key is given. A redeploy that leaves the key empty therefore keeps the
stored key attached and never writes the secret, so the overwrite-on-redeploy problem of the
reference package does not come back. `bridgectl redeploy` copies the parameters from the last
deployment. History has no value for a secure parameter, so the key is never replayed.
`keyStored` still comes from the installation's tag. The portal's own **Redeploy** button leaves the
password box empty as well.

When a key is given, the template also sets `BRIDGE_KEY_VERSION` to the new secret version, the
same as `set-key` does. A redeploy with a new key therefore rolls a revision instead of leaving
replicas on the old key.

## 2. Image pull: import in the install command, not a registry token in the template

Two shapes were considered.

**A. A per-customer pull token as a secure parameter.** The container app would pull straight
from `quovybridge.azurecr.io`, with a `registries` entry holding username and password (password
in a Container Apps secret). Rejected:

- The token becomes a runtime dependency. Container Apps pulls on every new replica, revision and
  restart, including the liveness-probe restarts. When the token expires or Quovy revokes it, the
  bridge cannot restart and goes offline at the worst moment. Today the token is used once and can
  be short-lived.
- Rotation would need a new token from Quovy before every expiry and a customer-side update of the
  app's registry secret. That is a recurring outage risk on two parties' calendars.
- Quovy's registry would become a production dependency of every customer bridge. The customer's
  egress allowlist would also have to name Quovy's registry permanently, where today it names their
  own registry.
- The 2026-10-27 distribution decision: customers import the digest into their own registry, and
  pulling straight from `quovybridge.azurecr.io` is not supported. Shape A would reverse that.

**B. Import as step zero of the same command that installs the wizard (chosen).** A private
repository cannot use Deploy to Azure, so the admin must run one command anyway to put the
template and form into their subscription (section 3). `bridgectl.py install` does both in that one
command:

1. It imports the release digest from `quovybridge.azurecr.io` into the customer's registry, with
   the pull token at a hidden prompt (the existing `import-image` logic, including the `.sig`/`.att`
   tags and the cosign check). It skips the import when the digest is already there, so a re-run
   needs no token.
2. It creates the Template Spec with `containerImage` and `containerRegistryResourceId` preset to
   the imported copy, so the wizard has no image fields at all.

The bridge then pulls from the customer's registry with its own identity (`AcrPull`, as today). It
needs no Quovy credential at runtime, and an expired token affects only the next upgrade. The cost
is that the customer needs a registry, which is one `az acr create --sku Basic`, already a
prerequisite.

A third shape was dropped without a probe: a `deploymentScripts` resource that runs `az acr import`
inside the deployment. It needs a storage account and container instance in the customer's
subscription, plus outbound access from them. It is the shape enterprise policy most often blocks,
and it still needs the token as a parameter.

> **Note (2026-11-02).** This shape shipped after all, beside B, in installer 0.4.0:
> given a pull token, the deployment runs the deployment script `<baseName>-import-release`
> (`infra/modules/release-import.bicep`) to import the release before creating the app. Without a
> token, `install --registry` or `import-image` does the import, as above. `install` without
> `--registry` now imports nothing: the bridge pulls its pinned digest from `quovybridge.azurecr.io`
> without signing in, and the wizard has no pull token fields (`docs/design/contract.md`, Distribution).

## 3. Distribution without Deploy to Azure: a Template Spec

> **Note (2026-12-03).** The repository is public since 2026-12-02, and from v0.8.0, its first release
> there, the Deploy to Azure button opens the form. `install` still creates the Template Spec, now
> because it presets the network and images.

Deploy to Azure fetches `main.json` and the form from public URLs, so it could not work while the
repository was private. A [Template Spec](https://learn.microsoft.com/azure/azure-resource-manager/templates/template-specs)
stores the template and a portal form inside the customer's own subscription, and the portal
deploys it with the form ([portal forms for template specs](https://learn.microsoft.com/azure/azure-resource-manager/templates/template-specs-create-portal-forms)).

- `az ts create --template-file … --ui-form-definition …` takes a **Form view** definition
  (`uiFormDefinition.schema.json`, `view.kind: Form`), not `createUiDefinition.json`. The two use
  the same element types. Form view differs in three ways: the Basics step is an ordinary step
  holding a `Microsoft.Common.ResourceScope`, outputs sit under `outputs.parameters` next to
  `kind`, `location` and `resourceGroupId`, and `basics('x')` / `location()` become
  `steps('basics').x` / `steps('basics').resourceScope.location.name`. `bridgectl install` converts
  `infra/createUiDefinition.json` mechanically, so the form has one source and the conversion is
  unit-tested. The Deploy to Azure button uses `createUiDefinition.json` unchanged.
- The spec lives in the bridge's resource group, named `quovy-private-bridge`, version = the
  installer `VERSION`. Creating it needs `Microsoft.Resources/templateSpecs/write` and
  `…/versions/write` on that group, which Contributor has. `preflight` checks for them.
- `install` prints the portal link
  `https://portal.azure.com/#create/Microsoft.Template/templateSpecVersionId/<url-encoded version id>`.
  That link opens the form. The spec is also listed under **Template specs** in the portal.
- `uninstall` deletes only resources tagged `workload=quovy-private-bridge`, the bridge's subnets
  and its identities' role assignments. The untagged spec is
  left in place for a reinstall and goes with the resource group; `uninstall` prints its `az ts delete`
  command.

## 4. The form

Up front: the bridge key (password box), the replicas, the network (existing or new, and the free
/27), and the allowed addresses. Everything else moves under **Advanced** with a default: name
prefix, health port, proxy, private CA, identity scopes, static egress IP, Key Vault private
endpoint, purge protection, log retention, Quovy API address, and the stored-database-credentials
question. In the Template Spec form the image and registry fields are removed because `install`
presets them. The public `createUiDefinition.json` keeps them under Advanced.

The key is required in the form, because the portal path is a first install. Updates go through
`bridgectl redeploy`, where the key stays in the vault. A portal redeploy over an installed bridge
can paste the key again, which writes the same value as a new secret version.

## 5. Day 2

Unchanged: `allow`, `grant-storage`, `set-database-credentials`, `rotate`, `upgrade`, `redeploy`,
`uninstall`. `set-key` stays for recovery (`--reuse` after a deploy that detached the key) and for
installs made with the key left empty. A template-written key looks the same to `bridgectl` as one
`set-key` wrote: same vault secret, same app secret `bridge-key`, same env, same tags.

## Rehearsal

From an empty resource group in the test subscription: Quovy creates the bridge, then `bridgectl
install`, then the Template Spec wizard, then "Connected" with two replicas. The run is timed, every
admin step is recorded in CHECKLIST.md, and the bridge is uninstalled afterwards. The results go in
the PR.
