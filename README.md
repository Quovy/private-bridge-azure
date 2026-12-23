# Quovy Private Bridge — Azure installer

A Quovy Private Bridge is a small container that runs inside your own network and
dials out to Quovy. It carries Quovy's requests to systems that accept no connection
from the internet: internal HTTP APIs, read-only MySQL databases, Azure Files, and
Windows machines that agents drive over Remote Desktop. It has no ingress, Quovy never
opens a connection towards it, and the bridge refuses any address that is not on the allowlist you give it.

This repository installs a bridge into your Azure subscription as an Azure Container
App with no ingress, a user-assigned managed identity, and a Key Vault that holds the
bridge key. You paste the key into a masked field of the installer wizard; the
deployment writes it to the Key Vault, keeps it out of the deployment history, and
starts the bridge, which is connected when the deployment finishes.

> **Status: preview.** This repository is public so you can read every resource the
> installer creates before you run it; each release's zip is attached to its GitHub release. The bridge pulls its
> signed image straight from Quovy's container registry, `quovybridge.azurecr.io`; you need no registry
> of your own unless your tenant may not pull from outside, in which case you import the release into
> yours with a pull token Quovy issues ([What stays private](#what-stays-private)). One command, from
> the release zip or from a clone at a release tag, checks the image's signature and stores the
> installer wizard in your subscription as a Template Spec; you then deploy from that wizard in the
> Azure portal.

Follow [CHECKLIST.md](CHECKLIST.md) for the full first-run sequence, and read
[SECURITY.md](SECURITY.md) before deploying.
[docs/design/contract.md](docs/design/contract.md) explains what the template and `bridgectl.py` may change, and why.
[The customer guide](https://github.com/Quovy/private-bridge-azure/blob/main/docs/customer-guide/private-bridge-guide.pdf) (PDF) covers how the bridge works, its security controls, install and day-to-day running.

## Install

Three steps: create the bridge in Quovy, run `bridgectl.py install` once, and fill in
the wizard it gives you. [CHECKLIST.md](CHECKLIST.md) has the same sequence with every
check; [SECURITY.md](SECURITY.md#the-bridge-key) says how the key is handled.

### 1. Download and verify the release

Get `quovy-private-bridge.zip` and its `.sha256` file from this repository's latest GitHub release,
`https://github.com/Quovy/private-bridge-azure/releases/latest/download/quovy-private-bridge.zip` (add
`.sha256` for the hash file); the Quovy app's install page links the same zip. Put both in an empty directory and check the hash before unpacking. For Cloud Shell,
download both to your computer and upload them with **Manage files → Upload**:

```bash
# Linux without shasum: sha256sum -c in place of shasum -a 256 -c
shasum -a 256 -c quovy-private-bridge.zip.sha256 &&
  unzip quovy-private-bridge.zip && cd quovy-private-bridge-v*/
```

The release notes list the bridge version, the image digest, the signing identity
and the SBOM. `releases.json` in the zip carries the same digest, which `install`
reads.

You can also clone the repository at the release tag instead of downloading the zip. The zip is
built from the tagged commit, so the clone holds the same `bridgectl.py`, `infra/` and
`releases.json`, and every command below runs from it unchanged. Clone a tag, never
`main`:

```bash
git clone --branch v0.8.2 --depth 1 https://github.com/Quovy/private-bridge-azure.git
cd private-bridge-azure
```

### 2. Store the wizard in your subscription

Check [Requirements](#requirements): the roles, and a free /27 in the network your internal
systems live in (`install`'s wizard adds the bridge to an existing network; for a new network you
peer yourself, use [Deploy from the zip](#deploy-from-the-zip)). Create the resource group the
bridge will live in (in your network's region), then run `install` from the unpacked zip (or the
clone), in Cloud Shell or on a workstation with the Azure CLI and Python 3.12 or newer:

```bash
az group create --name rg-private-bridge --location <region>
python3 bridgectl.py install
```

`install` asks for what it needs: it lists your resource groups and the virtual networks in the
group's region, uses the only one of each (and says so) or offers a numbered choice, and takes
the first free /27 in the network for the bridge subnet (and the first free /28 for the
Key Vault's private endpoint, if you turn that on). The flags `-g`, `--vnet` and `--subnet` set
any of them for a script; without a terminal, a missing one fails naming the flag. A value pasted unfilled
from these instructions (`'<your registry name>'`) stops before anything runs, naming the flag. It then runs the pre-flight checks (providers, the subnet,
the region, a `what-if` against the template, a soft-deleted vault, your right to create the
Template Spec) and stops on a failure, with the fix under each failed line; a missing right to
create the Template Spec is only a warning. `preflight` is also
a standalone command, and the only way to check a new network (`--vnet-prefix 10.0.0.0/16
--location <region> --subnet 10.0.250.0/27`) before a [command-line deployment](#deploy-from-the-zip)
creates it. There is no
signing step for you to run: `install` verifies Quovy's signature on the release's image in
`quovybridge.azurecr.io` with `cosign`, fetching a pinned, checksummed `cosign` into
`~/.cache/quovy-bridge` when none is on your PATH (Cloud Shell has none); the registry serves the
release without signing in.

`install` then creates the Template Spec `quovy-private-bridge` in the resource group, with the
release's image and the network you chose filled in, and prints a link to its wizard. Nothing is
imported and no pull token is needed. Creating the Template Spec needs Contributor on the group;
the pre-flight checks it.

**Your own registry instead (opt-in).** If your tenant may not pull images from outside, pass
`--registry <your registry name>` (an Azure Container Registry you own; create one with
`az acr create --resource-group rg-private-bridge --name <name> --sku Basic`). `install` then
imports the release's digest from `quovybridge.azurecr.io` into it with the pull token Quovy
issued (it asks for the token name and, at a hidden prompt, its password; a re-run with the image
already imported asks for nothing), verifies the copy with `cosign`, signing it in to your
registry with your Azure identity (and stops before asking for the token when `cosign` cannot be
fetched), and fills in your registry's copy and the registry in the wizard.
`--skip-signature` opts out of the check for an install that cannot run `cosign`; it says the
image was not checked and prints the `cosign verify` command to run before you deploy.

### 3. Run the wizard

You need the bridge key: a workspace admin creates the bridge in Quovy (Settings →
Private bridges) and copies the key it shows once. Then open the link `install` printed
(or **Template specs → quovy-private-bridge → Deploy** in the portal) and fill in:

1. **Basics.** Subscription, the resource group from step 2 (the link does not preselect
   it; pick it from the list), the bridge key (masked; it starts with `qbr_`) and the
   number of replicas (default 2). Leave **Show advanced settings** unticked unless step 4
   below applies to you.
2. **Network.** Already filled in: the network `install` chose and checked, and the free /27
   it found. To use another network, run `install` again with `--vnet`.
3. **What the bridge may reach.** One row per address: `https://host[/path]` for a
   server, `mysql://host:port/database` for a database, `rdp://host[:port]` for a
   Windows machine, `smb://server/share[/folder]` for a Windows file share and
   `kv://vault/secret` for a login kept in your Key Vault. Or tick **Add addresses later with
   bridgectl** to install with an empty allowlist (bridge 0.11.6+ connects idle) and add targets
   afterwards with `bridgectl.py connect` or `bridgectl.py allow add`.
4. **Advanced** (only with **Show advanced settings** ticked). Defaults for everything else:
   name prefix, health check port, proxy, private certificate authority, fixed outbound IP, Key
   Vault private endpoint, purge protection, log retention. With your own registry (`install
   --registry`), tick **I have a pull token from Quovy** and paste the token name, password and expiry date Quovy sent you
   to have new releases imported for you ([New releases](#new-releases)).

**Review + create.** The deployment takes 10 to 20 minutes. Cloud Shell may time out
meanwhile; that does not stop the deployment, but a Cloud Shell without mounted storage loses
the unpacked zip (and the fetched `cosign`, which the next command fetches again), so upload and
unpack the zip again before any later `bridgectl.py` command. When it finishes the bridge
runs the replicas you chose and shows as connected in Quovy; `./bridgectl.py status`
shows the same from Azure. To reach a system you did not list in the wizard, add it with
`./bridgectl.py allow add <address>`.

Then use **Test connection** on the integration in Quovy. An error that names the system (for
example, that the bridge's network cannot resolve its hostname) means the bridge answered and the
problem is on your network side, here DNS.

Later changes go through `bridgectl.py`
([After deploying](#after-deploying)), never through this wizard again: a redeploy from
the wizard asks for the key once more.

## New releases

A bridge that pulls from Quovy's registry moves to a new release with `bridgectl.py upgrade`;
there is nothing to import. A release is yours the moment it is published, and you choose when to
upgrade. A bare `upgrade` reads `releases.json` from this repository; from a zip
of v0.7.3 or older, pass `--releases-file releases.json` from the newest zip. The rest of this section
applies only with your own registry.

With your own registry and a pull token in the wizard (or `bridgectl.py redeploy --pull-token`
later), the deployment imports the release itself and a job keeps importing new ones. Without
one, nothing below exists and you import each release by hand (`import-image`, then `upgrade`).

- **At deployment.** A deployment script (`<baseName>-import-release`) runs
  `az acr import` inside Azure for the bridge image, the release import job image and
  the Datadog agent, each by digest, with the bridge's and the job's cosign signature
  tags beside them: the same copy `import-image` makes. The container app is created
  only after it succeeds, from your registry. A refused token (401) or a missing
  signature tag fails the deployment with a message saying which. The token is stored
  in the Key Vault as `quovy-bridge-pull-token`, with its expiry, and never appears in
  deployment history or outputs. Azure removes the script's container, and its log with
  it, once the script succeeds; the images in your registry are the record (`az acr
  repository show-tags -n <registry> --repository quovy-bridge`). A failed run keeps its
  log for an hour, under the deployment script resource in the portal.
- **Every hour after.** The Container Apps job `<baseName>-import` runs at 17 minutes
  past the hour in the bridge environment. It reads the token, looks up the release
  Quovy currently publishes (the tag `stable` on `quovy-bridge` in Quovy's registry),
  verifies its cosign signature against the identity built into the job image, and
  imports the digest with its signature and attestation tags into your registry.
  It logs one line per run (`quovy-bridge-import {...}`) and records the outcome on the
  Key Vault secret `quovy-bridge-import-state`; `bridgectl.py status` shows the
  recorded outcome and the latest run, with the token's expiry. A release that fails three times is skipped until the next one
  or a new token. From 7 days before the token expires the job warns; ask Quovy for a
  new one and store it with `bridgectl.py set-pull-token`.
- **Moving the bridge.** Off by default: the job only imports, and
  `bridgectl.py upgrade` moves the bridge onto the imported digest when you choose.
  With **Move the bridge onto each new release automatically** (`autoUpgrade`, or
  `redeploy --auto-upgrade on`) the job changes the bridge's image after it verifies
  and imports a release, with the same rules as `upgrade`: one update changing only
  the image, refused for a bridge older than 0.7.0 while the liveness probe is on.
  That restarts the bridge and ends any open remote desktop session.
- **What the job can touch.** Its own identity, `<baseName>-import-identity`, holds
  Key Vault Secrets User on `quovy-bridge-pull-token` only, Key Vault Secrets Officer
  on `quovy-bridge-import-state` only, Container Registry Data Importer and Data
  Reader on your registry, and, only with `autoUpgrade`, Container Apps Contributor
  on the bridge's container app. It cannot read the bridge key and never changes its
  own image: a new job image arrives only with an installer release you deploy.
- **Turning it off.** `az containerapp job delete -g <resource group> -n
  <baseName>-import`, then `redeploy` (which then deploys without it). Delete the
  token from the vault if Quovy should not be relied on to revoke it.
- **When the deployment script cannot run.** It needs Azure to create a temporary
  storage account (with shared key access) and container instance in the resource
  group for up to an hour; a policy that denies either, or storage accounts with
  shared keys, fails it. Deploy without a token then, and import by hand
  ([Import the image into your registry](#import-the-image-into-your-registry)); the
  job can still be added later once the images are in your registry.

## Deploy to Azure

[![Deploy to Azure](https://aka.ms/deploytoazurebutton)](https://portal.azure.com/#create/Microsoft.Template/uri/https%3A%2F%2Fraw.githubusercontent.com%2FQuovy%2Fprivate-bridge-azure%2Fv0.8.2%2Finfra%2Fmain.json/createUIDefinitionUri/https%3A%2F%2Fraw.githubusercontent.com%2FQuovy%2Fprivate-bridge-azure%2Fv0.8.2%2Finfra%2FcreateUiDefinition.json)

It is pinned to release `v0.8.2`, never
to `main`: the Azure portal downloads `infra/main.json` and `infra/createUiDefinition.json` from
this repository at that tag.
It skips `install`, so check the signature yourself first ([SECURITY.md](SECURITY.md#supply-chain)),
then click the button and fill in the form:

1. **Basics.** Subscription, resource group, region, the bridge key and the replicas. Tick
   **Show advanced settings** for step 4.
2. **Network.** Pick the virtual network your internal systems live in, and an unused
   /27 inside it for the bridge subnet. Or let the template create a small new network
   that you peer yourself.
3. **What the bridge may reach.** One row per address: `https://host[/path]` for a
   server, `mysql://host:port/database` for a database, `rdp://host[:port]` for a
   Windows machine, `smb://server/share[/folder]` for a Windows file share and
   `kv://vault/secret` for a login kept in your Key Vault. Or tick **Add addresses later with
   bridgectl** to install with an empty allowlist (bridge 0.11.6+ connects idle) and add targets
   afterwards with `bridgectl.py connect` or `bridgectl.py allow add`.
4. **Advanced.** The release's image reference (preset to Quovy's registry; your copy and your
   registry only if you imported it), and an outbound proxy or a fixed outbound IP address if
   you need them.

The button's form shows the image reference and the optional registry under **Advanced**,
since no `install` step fills them in; everything else matches the wizard above.

## What stays private

This repository holds everything that runs in your subscription except the container images.
These stay with Quovy and are never committed here:

- **The image builds.** The bridge image, and the Datadog agent image it can run beside
  it, are built (the bridge, which Quovy signs) or mirrored (the agent, which Datadog
  publishes and Quovy does not sign) by Quovy's pipeline and published to Quovy's registry
  `quovybridge.azurecr.io`, which serves them without signing in; the bridge pulls its
  pinned digest from there. For your own registry instead, Quovy issues an expiring pull token
  scoped to the image repositories, which it can revoke; you import the release digest with it.
  The cosign signature and SBOM attestation sit beside the digest (and are imported with it);
  the release notes name the signing identity ([SECURITY.md](SECURITY.md#supply-chain)).
- **The Datadog API key.** The health agent reports with the key Quovy sends the bridge
  when it connects, or with your own from your Key Vault (`quovy-bridge-datadog-api-key`,
  written by `bridgectl.py set-datadog-key` at a hidden prompt). No key or Datadog
  organisation is configured in this repository.
- **The bridge's source and Quovy's internal runbooks.** How Quovy builds and signs the
  image, issues tokens and operates its side of the connection lives in Quovy's own
  repository. What the bridge sends to Quovy, and what Quovy can make it do, is in
  [SECURITY.md](SECURITY.md).

## After deploying

```bash
./bridgectl.py install         # before deploying: asks for the group and network (or -g, --vnet, --subnet), runs the pre-flight, checks the signature and stores the wizard as a Template Spec (--registry: import into your own registry instead)
./bridgectl.py preflight -g <resource group> --vnet <network resource id> --subnet <free /27>  # the pre-flight on its own: providers, subnet, region, what-if
./bridgectl.py preflight -g <resource group> --vnet-prefix 10.0.0.0/16 --location <region> --subnet 10.0.250.0/27  # the same, for networkMode=new
./bridgectl.py import-image --registry <name> --digest <digest> --tag <bridge version>  # only with your own registry: copy the image into it with Quovy's pull token (--agent-digest, --agent-tag: the Datadog agent too)
./bridgectl.py list            # what is installed, and whether a key is stored
./bridgectl.py set-key         # hidden prompt for the bridge key; stores it and starts a parked bridge (--reuse re-attaches it)
./bridgectl.py status          # parked or running, replicas, image, key state, last 20 bridge log lines
./bridgectl.py logs --since 1h # raw log lines from the running replica, or Log Analytics when none runs
./bridgectl.py allow list      # also: allow add <address>, allow remove <address> [--yes]
./bridgectl.py identity-scope list  # also: identity-scope add <origin> --scope <Application ID URI>/.default, identity-scope remove <origin>
./bridgectl.py upgrade         # move to a release's image digest (--version X.Y.Z, --releases-file for offline)
./bridgectl.py rotate          # store a key rotated in Quovy (today the same as set-key, with a warning)
./bridgectl.py grant-storage --account <name> --share <share> [--write] | --container <container>
./bridgectl.py set-database-credentials mysql://host[:port]  # hidden prompts for a MySQL user and password (--remove drops one)
./bridgectl.py store-login --vault <name> --secret <name>    # hidden prompt for a desk login's password; writes it to your Key Vault and grants it
./bridgectl.py grant-secret --vault <name> --secret <name> | --all-secrets  # Key Vault Secrets User for the bridge identity
./bridgectl.py smb-login smb://server --user <account> --secret kv://<vault>/<secret>  # the account the bridge signs in to a file server with (--remove drops it)
./bridgectl.py connect <type>  # add one connection after install: runs the commands above it needs, in order (--dry-run prints them)
./bridgectl.py connections     # what the bridge is connected to: addresses, logins, identity scopes, role grants
./bridgectl.py set-datadog-key # optional: hidden prompt for your own Datadog API key, used instead of Quovy's (--reuse, --site, --remove)
./bridgectl.py sentinel status # also: sentinel set --endpoint <url> --dcr-id <id> [--stream <name>] [--dcr-resource-id <id>], sentinel clear [--dcr-resource-id <id>]
./bridgectl.py redeploy        # re-run the release template with the installation's current parameters (--health-port N|0, --datadog-agent on|off, --pull-token, --auto-upgrade on|off)
./bridgectl.py set-pull-token  # hidden prompt for a new pull token from Quovy (a rotation); the release import job uses it from its next run
./bridgectl.py uninstall       # delete everything the template created, after you type the resource group name
```

`allow` validates an address with the bridge's own grammar (`https://host[:port][/path]`,
`mysql://host[:port][/database]`, `rdp://host[:port]`, `smb://server[:port]/share[/folder]`, `kv://vault/secret`)
and rewrites the allowlist in one
container app update; a running bridge restarts, which ends any open remote desktop
session. `upgrade` changes only the image, to the digest `releases.json` pins for the
release, and, with your own registry, refuses until that digest is in it (`import-image` first).
It verifies that digest with `cosign` first and changes nothing if that fails
(`--skip-signature` upgrades without the check and says so).
`redeploy` reads the parameters of the last successful deployment in the resource group,
sets `keyStored` from the installation's tag so a stored key is never detached, keeps the
allowlist and image the bridge runs with (so it never undoes `allow` or `upgrade`), shows a
`what-if`, and deploys after a typed `yes`. It takes `healthPort` from the installation
too, so a redeploy never turns the probe on by itself; `--health-port 8080` turns it on,
`--health-port 0` off. `grant-storage --share` assigns `Storage File Data Privileged
Reader` on the storage account: the bridge reads Azure Files over the REST API with its
managed identity, which Azure allows only with that role. It is read-only, but it
bypasses NTFS ACLs, so the bridge can read every file in every share of the account; use
a storage account that holds only the shares Quovy should see. Run against a bridge
that holds the older `Storage File Data SMB Share Reader` grant, it adds the privileged
role and prints the command to remove the old one. `grant-storage --share --write` assigns
`Storage File Data Privileged Contributor` instead, so Quovy's Azure Files upload tool can
write files. Azure takes it on the whole account only, and it bypasses NTFS ACLs, so the
bridge can read, write and delete every file in every share of the account. Which paths
Quovy writes to is limited by the integration's path policy in Quovy, not by Azure; use a
storage account that holds only the shares Quovy should write to. `uninstall` purges the Key Vault after deleting it: a
soft-deleted vault keeps its name, and the name derives from the subscription, resource
group and `baseName`, so it would block a reinstall into a resource group with the same
name. With `enablePurgeProtection` nobody can purge it, and that reinstall fails until
the 7-day soft-delete window ends. Purging needs
`Microsoft.KeyVault/locations/deletedVaults/purge/action` on the subscription (Contributor
or Owner there, or a custom role with that action; Key Vault Contributor excludes it);
without it `uninstall` prints the purge command for someone who has it. `preflight`
fails when a soft-deleted vault holds the name.

`set-key` is for a bridge deployed without its key (the CLI appendix) and for
recovery. It asks for the key an admin was shown when the bridge was created in Quovy
(Settings → Private bridges), writes it to the Key Vault as secret `quovy-bridge-key`
through Azure Resource Manager, so the key never appears on a command line, in a file,
or in deployment history, attaches the secret to the container app and scales it to
the replica count you deployed with. A bridge installed from the wizard holds the same
secret and reference, so `set-key --reuse`, `rotate` and `redeploy` treat both alike.

### MySQL password sign-in

A MySQL database connected in Quovy with **Password held by the bridge** signs in with
credentials the bridge holds; Quovy never sees them. Create a read-only user for the
bridge on the MySQL server, limited to the bridge subnet (`10.0.250.0/27` here):

```sql
CREATE USER 'quovy_reader'@'10.0.250.0/255.255.255.224' IDENTIFIED BY '<password>' REQUIRE SSL;
GRANT SELECT ON sales.* TO 'quovy_reader'@'10.0.250.0/255.255.255.224';
```

Grant `SELECT` only, on the databases Quovy should read. The bridge's statement check
is a guard; the user's grants are what keeps it read-only. Then give the bridge the
user and allow the database:

```bash
./bridgectl.py set-database-credentials mysql://db.internal.example.com:3306
./bridgectl.py allow add mysql://db.internal.example.com:3306/sales
```

`set-database-credentials` asks for the user and the password at hidden prompts,
writes them to the Key Vault as secret `quovy-bridge-database-credentials` (the JSON
`BRIDGE_DATABASE_CREDENTIALS` holds, keyed by `mysql://host:port`) through Azure
Resource Manager, and attaches it to the container app as a Key Vault reference in one
update, so a running bridge restarts. Credentials are held per server, not per
database. Running it for another server adds that server; running it again for the
same one replaces its user and password; `--remove` drops one. If the update after the
write fails, `set-database-credentials --reuse` attaches what was stored. The template's
`databaseCredentialsStored` parameter keeps the reference attached on a redeploy;
`redeploy` sets it from the installation's tag. `status` lists the servers the bridge
holds credentials for, never the values. The bridge connects with TLS.

### Logins kept in your Key Vault

A Windows or application login can live in a Key Vault of yours instead of in Quovy:
the bridge reads it with its managed identity when an agent signs in. Quovy's side of
this (choosing "Kept in your Key Vault" for a login) is not released yet; bridge 0.7.0 and older refuse to start with a
`kv://` address on the allowlist, so set this up only once your bridge runs a release
that supports it. `allow add kv://…` looks the installed image's digest up in
`releases.json` (the zip's own, else GitHub's for a digest the zip does not list) and refuses unless that release's bridge reads Key Vault, or the digest
is not listed; `--yes` skips the check, `--releases-file` reads a local copy. The vault
must use Azure role-based access control.

```bash
./bridgectl.py store-login --vault kv-contoso --secret desk-claims-01
./bridgectl.py allow add kv://kv-contoso/desk-claims-01
```

`store-login` asks for the password at a hidden prompt, refuses an empty value, a
control character or more than 511 characters (the bridge refuses those), and writes
it to the vault through Azure Resource Manager, so the value never appears on a
command line and no Key Vault data-plane role is needed (it works behind the vault's
private endpoint too). It prints the secret version, then runs the same grant as
`grant-secret --secret`. To grant a secret you stored another way:

```bash
./bridgectl.py grant-secret --vault kv-contoso --secret desk-claims-01
```

`grant-secret` assigns **Key Vault Secrets User** to the bridge identity on that one
secret, the narrowest scope Azure takes. `--all-secrets` assigns it on the whole vault
instead and warns that the bridge can then read every secret in it; the allowlist still
names each secret the bridge may read, one exact name per entry. Running either again
changes nothing. Role assignments take a few minutes to apply, and to the bridge a
missing secret and a missing grant look the same (Key Vault answers 403 to both).
`status` lists each `kv://` address and whether the grant exists, on the secret, the
vault, or inherited from a resource group or subscription above it. `store-login` needs
the right to write secrets through Resource Manager (Key Vault Contributor or
Contributor on the vault); both commands need the right to create role assignments on
it (Owner, User Access Administrator or Role Based Access Control Administrator).

### Windows file shares

Bridge 0.10.0 and later list and read folders on Windows file shares over SMB, directly
or through DFS. An older bridge refuses to start with an `smb://` address, so
`allow add smb://…` checks the installed release the way `allow add kv://…` does. The
bridge signs in to each file server with one account, whose password stays in your Key
Vault:

```bash
./bridgectl.py store-login --vault kv-contoso --secret fs01-password
./bridgectl.py smb-login smb://fs01.corp.example.com --user 'CORP\svc-quovy' --secret kv://kv-contoso/fs01-password
./bridgectl.py allow add smb://fs01.corp.example.com/claims/2026
```

`smb-login` writes `BRIDGE_SMB_CREDENTIALS` with the account name and the secret's
address, never a password, and `redeploy` keeps it. The allowlist names the folders the
bridge may read: a share, or a folder inside it, and everything below it. Never allow
the password secret itself; the bridge refuses to start when Quovy could read a file
server password as a login, and `smb-login` and `allow` refuse it too. The account
signs in with NTLM; the bridge does not support Kerberos yet.

### APIs protected by Microsoft Entra ID

When Quovy calls an allowed server with the bridge's identity, the bridge requests an Entra
token for it with its managed identity. Azure Storage and Microsoft Graph need nothing more.
For your own API, give the bridge its scope, the API's Application ID URI followed by
`/.default`:

```bash
./bridgectl.py allow add https://api.internal.example.com
./bridgectl.py identity-scope add https://api.internal.example.com --scope api://<application id>/.default
```

The scope is per origin (`https://host[:port]`, no path) and applies to every allowed path on
it. Each change is a new revision, so the bridge restarts. `identity-scope add` replaces an
origin's scope, `identity-scope remove` drops it, `identity-scope list` shows them, and
`redeploy` keeps them. `allow remove` of the last address on an origin drops its scope too.
In Entra, assign the bridge's managed identity (`<baseName>-identity`) an app role of the
API's app registration, so the API accepts its token; bridgectl does not create app
registrations or role assignments.

### Add or change a connection after install

`connect <type>` takes the values below as options (or asks for them), prints the steps and
runs them in order; after a failure, fix the cause and run the same `connect` again.
`--dry-run` changes nothing; `--login-stored` grants a password already in your Key Vault;
`--yes` is passed to `allow add`.

| Type | Steps |
|---|---|
| `https` (a website, API or MCP server) | `allow add https://...` |
| `entra-api` (`--scope`) | `allow add https://...`, then `identity-scope add <origin> --scope ...` |
| `rdp` | `allow add rdp://host[:port]` |
| `azure-files` | `grant-storage --share` (`--write` with `--write`), then `allow add https://<account>.file.core.windows.net/<share>` |
| `windows-share` | `store-login` (or `grant-secret`), `smb-login` unless the same login is held, then `allow add smb://...` |
| `mysql` | `set-database-credentials` (not with `--sign-in identity`, which prints the `CREATE AADUSER` line), then `allow add mysql://...` |
| `key-vault-login` | `store-login` (or `grant-secret`), then `allow add kv://...` |

`connections` lists what is set up, including the identity's client id that a MySQL
`AADUSER` or an Entra app role names. Remove a connection with `allow remove` (and
`smb-login --remove` or `set-database-credentials --remove`); role grants stay until
`az role assignment delete`.

### Health check

Bridge 0.7.0 and later serve `GET /healthz` on `BRIDGE_HEALTH_PORT` (the template's
`healthPort`, default `8080`; nothing else listens there and there is no ingress). It
answers 200 while the bridge is connected to Quovy and for five minutes after it starts
or loses the connection, and 503 after that. The container app's liveness probe checks
it every 30 seconds and restarts the container after three failures, so a bridge that
cannot reach Quovy is restarted about six and a half minutes in rather than left
disconnected. The probe is added only when the bridge has its key: a parked container
(deployed without the key) runs a sleep command that serves nothing, so the template
leaves it unprobed and `set-key` adds the probe in the same update that starts it. `status` prints the probe and
each replica's restart count; a count that keeps climbing means the bridge keeps losing
Quovy (its log lines say why) or the image is older than 0.7.0.

**The probe needs bridge 0.7.0 or later.** An older image has no `/healthz`, fails
every probe and is restarted about every two minutes. Deploy it with `healthPort: 0`
(portal: Health check port `0`), or turn the probe off on an installed bridge with
`./bridgectl.py redeploy --health-port 0`; `upgrade` refuses a release older than 0.7.0
while the probe is on.

`status` reads the bridge's log lines from Log Analytics, which needs the
`log-analytics` Azure CLI extension (`az extension add --name log-analytics`). Without
it the rest of the status still prints.

`bridgectl.py` keeps no local state. Every command except `install`, `preflight` and `import-image` finds the installation by querying
Azure for the container app tagged `workload=quovy-private-bridge`, so any
administrator with the right role can run it from Cloud Shell or a workstation with
Python 3.12 or newer and the Azure CLI. When one subscription holds several bridges, add
`--resource-group`.

A minute after the deployment (or `set-key`) finishes, the bridge appears as connected in Settings → Private
bridges in Quovy. If it is running here but not connected there, it usually cannot
reach the Quovy API host on port 443, or holds a key Quovy has since replaced.

### Systems in another network

When a system the bridge must reach lives in a different virtual network (a MySQL server,
a storage account or a Container Apps environment with public access off),
`tools/connect_targets.py` gives the bridge a private endpoint to it instead of peering
the networks. List the targets in a JSON file:

```json
[{"name": "files", "groupId": "file", "dnsZone": "privatelink.file.core.windows.net",
  "resourceId": "/subscriptions/<id>/resourceGroups/rg-data/providers/Microsoft.Storage/storageAccounts/contosofiles"}]
```

```bash
python3 tools/connect_targets.py -g <bridge resource group> --targets targets.local.json \
  --subnet-prefix 10.0.251.0/28    # only the first time: an unused /28 for the endpoints
./bridgectl.py allow add https://contosofiles.file.core.windows.net/claims
```

Allow the share (`/claims`), not the bare storage account: the account alone lets the bridge list and read
every share in it, and a share entry beside it then narrows nothing. `allow list` marks both cases, and
`allow add` refuses a share the account already covers unless `--yes`.

For each target it creates, in the bridge's resource group: a private endpoint in a
`private-endpoints` subnet of the bridge's network, the target's `privatelink.*` zone
linked only to that network, and the record that points the target's name at the
endpoint. Each bridge gets its own endpoints and zones, so several bridges can reach the
same target without their records overwriting each other. Once a connection is approved it
checks that the zone holds the target's record and stops if it doesn't, since without the
record the name resolves to the target's public address, which refuses the bridge. Run it
again to add a target or check one; it creates only what is missing. An endpoint to a
Container Apps environment can take 20 to 30 minutes to create. A target in another tenant, or one you don't
own, shows as awaiting approval until its owner approves the connection.
`--remove` deletes only the endpoints and zones it tagged for that bridge and those
targets. `bridgectl.py uninstall` removes them with the bridge, and in a network the
template created also the `private-endpoints` subnet after them while it holds only this
bridge's endpoints; in a network of yours it names that subnet for you to delete. Name targets with
lowercase letters, digits and hyphens, and keep the file out of version control
(`*.local.json` is ignored).

## Appendix: install with the Azure CLI

The path from before the wizard, for automation or when Template Specs are not allowed.
It deploys the same template from the zip with a parameters file and leaves the key
out of every file: the bridge stays parked until `bridgectl.py set-key` stores the key.

### Import the image into your registry

Only for your own registry; a bridge that pulls from Quovy's registry skips this.

```bash
./bridgectl.py import-image --registry <your registry name> --digest sha256:<digest> \
  --tag <bridge version> --signing-identity '<signing identity from the release notes>'
```

It asks for the token name and, at a hidden prompt, the token password, runs
`az acr import` three times (the digest under its version tag, so untagged-manifest
retention cannot purge it, plus the cosign signature and attestation tags beside it),
confirms the digest now exists in your registry, verifies the copy with `cosign`
against the signing identity (`--signing-identity`, else the one `releases.json` lists
for that digest: the zip's own, else GitHub's), and prints the two parameter values for the next step. With an
identity known it fetches a pinned `cosign` when none is on your PATH, signs it in to your
registry with your Azure identity, and stops when the copy does not verify, unless you pass
`--skip-signature`, which prints that the copy was not checked. A re-run that finds the digest
but not its signature tag imports again and says so. With no identity known it prints that the copy is
unverified and the `cosign verify` command to run; `--require-signature` makes that a
failure too. Run it from your own workstation or Cloud Shell:
the Azure CLI accepts the password only as an argument, so it is briefly visible in
that process's argument list on the machine running it. `install` does the same.

**An import by digest copies one manifest and nothing else.** The cosign signature
is a separate artifact in the source repository, stored under the tag
`sha256-<hex>.sig` (and an attestation, when one is published, under
`sha256-<hex>.att`), so it does not come across with the digest. An untagged manifest
is also what a registry retention policy purges first. `import-image` therefore
imports three things: the digest under the bridge's version tag, the `.sig` tag, and
the `.att` tag. The same with the Azure CLI, reading the password from a hidden prompt
so it never lands in your shell history (`<hex>` is the digest without its `sha256:`
prefix):

```bash
read -rs -p 'Token password: ' ACR_TOKEN_PASSWORD; echo
az acr import --name <your registry name> \
  --source quovybridge.azurecr.io/quovy-bridge@sha256:<hex> \
  --image quovy-bridge:<bridge version from the release notes> \
  --username <token name> --password "$ACR_TOKEN_PASSWORD"
az acr import --name <your registry name> \
  --source quovybridge.azurecr.io/quovy-bridge:sha256-<hex>.sig \
  --image quovy-bridge:sha256-<hex>.sig \
  --username <token name> --password "$ACR_TOKEN_PASSWORD"
az acr import --name <your registry name> \
  --source quovybridge.azurecr.io/quovy-bridge:sha256-<hex>.att \
  --image quovy-bridge:sha256-<hex>.att \
  --username <token name> --password "$ACR_TOKEN_PASSWORD"
unset ACR_TOKEN_PASSWORD
```

The version tag only keeps the manifest from being purged; the digest is unchanged
by the copy. Deploy by digest regardless: `containerImage` is always
`<your registry>.azurecr.io/quovy-bridge@sha256:<hex>`. The `.att` import reports
"not found" when no attestation was published; that is harmless. Alternatively,
verify the signature in Quovy's registry before importing, with `cosign login` and
the token ([SECURITY.md](SECURITY.md#supply-chain)); either way, verify before you
deploy.

### Deploy from the zip

Write a parameters file. This example adds the bridge to an existing network and
allows one internal API and one Windows machine. Every value is a documentation
example; replace them with yours. `containerImage` is the release's digest in Quovy's
registry (`infra/main.parameters.json` carries it); with your own registry, set it and
`containerRegistryResourceId` to the two values `import-image` printed.

```json
{
  "$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#",
  "contentVersion": "1.0.0.0",
  "parameters": {
    "baseName": { "value": "quovy-bridge" },
    "networkMode": { "value": "existing" },
    "virtualNetworkResourceId": {
      "value": "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-network/providers/Microsoft.Network/virtualNetworks/vnet-internal"
    },
    "bridgeSubnetPrefix": { "value": "10.0.250.0/27" },
    "allowedAddresses": {
      "value": [
        "https://ims.internal.example.com",
        "rdp://desk-01.internal.example.com"
      ]
    },
    "replicas": { "value": 2 },
    "containerImage": { "value": "quovybridge.azurecr.io/quovy-bridge@sha256:<digest>" }
  }
}
```

With your own registry, replace the image line with these:

```json
    "containerImage": { "value": "myregistry.azurecr.io/quovy-bridge@sha256:<digest>" },
    "containerRegistryResourceId": {
      "value": "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-registry/providers/Microsoft.ContainerRegistry/registries/myregistry"
    }
```

For a new network that you peer to yours afterwards, replace the two network lines
with these; the template creates `<baseName>-vnet` in the bridge's resource group:

```json
    "networkMode": { "value": "new" },
    "vnetAddressPrefix": { "value": "10.0.0.0/16" },
```

The default `containerImage` and `datadogAgentImage` in `infra/main.parameters.json` are
the release's digests in Quovy's registry, which the bridge pulls without signing in.

The parameters file has no `bridgeKey`: keep the key out of files. This deployment
leaves the bridge parked (no replica) until `./bridgectl.py set-key` stores the key at
a hidden prompt and starts it. A parked deployment has no Datadog health agent, and
`set-key` does not add one: run `./bridgectl.py redeploy --datadog-agent on` after it.

**On every redeploy of an installed bridge, pass `keyStored: true`** (or the key in
`bridgeKey`). With neither, a redeploy over a running bridge re-parks it: the template
restates the container with the parking command, scales it to zero and drops the
`bridge-key` secret reference. `./bridgectl.py redeploy` reads `keyStored` from the
installation's tag for you. If a redeploy did re-park the bridge,
`./bridgectl.py set-key --reuse` re-attaches the stored key.

Plan for **one bridge per resource group**: `bridgectl.py` finds the installation by
tag, and every resource name derives from `baseName`. Bridges that share a virtual
network also need **distinct `baseName` values**, because the subnet is created in
that network as `<baseName>-subnet`.

With your own registry, the `AcrPull` grant is made on the **whole registry**, not on one
repository, so the bridge identity can pull every image in it. Keep the bridge image in a registry of its
own, or in one that holds nothing the bridge should not be able to read.

Preview, then deploy, from the compiled template in the zip:

```bash
az group create --name rg-private-bridge --location <region>

az deployment group what-if \
  --resource-group rg-private-bridge \
  --template-file infra/main.json \
  --parameters @my-parameters.json

az deployment group create \
  --resource-group rg-private-bridge \
  --template-file infra/main.json \
  --parameters @my-parameters.json
```

`what-if` prints exactly what will change before anything is created. Run it. With
`networkMode=existing`, the only resource it lists outside the new resource group is
one subnet in your network; with your own registry, the `AcrPull` role assignment on it appears as
`1 unsupported` with a diagnostic, because what-if cannot evaluate a role assignment
before the identity exists. [CHECKLIST.md](CHECKLIST.md#appendix-install-with-the-azure-cli) reads the output
line by line.

### Store the key

```bash
./bridgectl.py set-key
```

It writes the key to the Key Vault as secret `quovy-bridge-key` through Azure Resource
Manager, attaches it to the container app and scales it to the replica count you
deployed with.

## Microsoft Sentinel

The installer supports two optional feeds into Microsoft Sentinel:

1. **Existing Log Analytics or Sentinel workspace (`logAnalyticsWorkspaceResourceId`).**
   Pass your workspace's ARM resource ID at install (in the wizard's Advanced step or
   `main.parameters.json`) to route Container Apps (`ContainerAppConsoleLogs`,
   `ContainerAppSystemLogs`) and Key Vault (`AuditEvent`, diagnostic setting
   `quovy-bridge-vault-logs`) directly into it. The template skips creating `<baseName>-logs`,
   binds by resource ID only (never calling `listKeys()`), and `uninstall` never deletes an
   external workspace.
2. **Structured Quovy audit batches (`QuovyBridgeAudit_CL`).** On bridge `0.11.7` or later
   (shipping in installer `v0.9.0`), the bridge can upload structured Quovy audit events
   (actor email, `OnBehalfOfEmail`, `ClientIp`, `AgentRunId`, share/path/operation/status
   including policy-denied calls) to a custom Analytics table through the Azure Monitor Logs
   Ingestion API. Your SOC team deploys the standalone template
   [`infra/sentinel/sentinel-dcr.bicep`](infra/sentinel/sentinel-dcr.bicep) — see
   [infra/sentinel/README.md](infra/sentinel/README.md) for deployment steps, AMPLS Private
   Link setup and KQL hunting queries — then passes its outputs at install
   (`sentinelLogsEndpoint`, `sentinelDcrImmutableId`, optional `sentinelStreamName`,
   `sentinelDcrResourceId`) or configures them after install with:

```bash
./bridgectl.py sentinel set \
  --endpoint https://<dcr-host>.monitor.azure.com \
  --dcr-id dcr-<32-hex-chars> \
  --dcr-resource-id <dcr resource id>
./bridgectl.py sentinel status --dcr-resource-id <dcr resource id>
./bridgectl.py sentinel clear --dcr-resource-id <dcr resource id>
```

Ingestion uses the bridge's managed identity (`Monitoring Metrics Publisher` scoped strictly
to the DCR) with zero shared keys or Entra client secrets, over the existing `AzureMonitor`
service tag or an AMPLS Private Link endpoint ([SECURITY.md](SECURITY.md#audit)).

## What gets created

Everything below is created in the resource group you deploy into unless its row says otherwise,
and tagged `workload=quovy-private-bridge` except the subnets, the diagnostic setting, the DNS zone group and the role assignments. Names derive from `baseName`, which defaults to
`quovy-bridge`.

| Resource | Azure type | Name | Details |
| --- | --- | --- | --- |
| Container app | `Microsoft.App/containerApps` | `<baseName>` | No ingress, single revision, 0.25 CPU / 0.5 GiB per container per replica, runs `replicas` (default 2) once it has its key; deployed without one it runs none until `set-key`. The bridge container is named `quovy-bridge`, beside `datadog-agent` while the Datadog agent runs; once it has its key the bridge has a liveness probe on `/healthz` (unless `healthPort` is 0) |
| Container Apps environment | `Microsoft.App/managedEnvironments` | `<baseName>-environment` | Consumption workload profile, internal (no public endpoint), injected into the bridge subnet, logs to the workspace below |
| Managed identity | `Microsoft.ManagedIdentity/userAssignedIdentities` | `<baseName>-identity` | The bridge's identity. Reads the key from Key Vault; grant it storage roles yourself if the bridge serves Azure Files |
| Key Vault | `Microsoft.KeyVault/vaults`, `.../secrets` | `<baseName>-<hash>` (at most 24 chars) | Standard, RBAC authorization, soft delete with 7 day retention, purge protection only with `enablePurgeProtection`, public network access enabled unless `keyVaultPrivateEndpoint`. Holds `quovy-bridge-key`, written by the deployment from the wizard's key field (or by `set-key`); `quovy-bridge-database-credentials` once you run `set-database-credentials`; `quovy-bridge-datadog-api-key` once you run `set-datadog-key`; and with a pull token `quovy-bridge-pull-token` and `quovy-bridge-import-state` |
| Log Analytics workspace | `Microsoft.OperationalInsights/workspaces` | `<baseName>-logs` | `PerGB2018`, retention from `logRetentionDays` (default 90); skipped when `logAnalyticsWorkspaceResourceId` points to an existing Log Analytics or Microsoft Sentinel workspace (`uninstall` never deletes an external workspace). Holds the full text of every SQL statement and the path of every file the bridge serves; see [SECURITY.md](SECURITY.md#audit) before choosing who can read it |
| Diagnostic setting | `Microsoft.Insights/diagnosticSettings` | `quovy-bridge-logs`, `quovy-bridge-vault-logs` | `quovy-bridge-logs` on the Container Apps environment sends `ContainerAppConsoleLogs` and `ContainerAppSystemLogs`, and `quovy-bridge-vault-logs` on `<baseName>-vault` sends Key Vault `AuditEvent` logs, both to `<baseName>-logs` or `logAnalyticsWorkspaceResourceId` |
| Subnet | `Microsoft.Network/virtualNetworks/subnets` | `<baseName>-subnet` | `bridgeSubnetPrefix` (default `10.0.250.0/27`), delegated to `Microsoft.App/environments`. With `networkMode=existing` it is created **in your network's resource group** |
| Virtual network | `Microsoft.Network/virtualNetworks` | `<baseName>-vnet` | Only with `networkMode=new`: `vnetAddressPrefix` (default `10.0.0.0/16`), containing the subnet above. The template writes its subnets as separate resources, so a redeploy leaves a subnet you added (such as `connect_targets.py`'s `private-endpoints`) in place |
| NAT gateway and public IP | `Microsoft.Network/natGateways`, `Microsoft.Network/publicIPAddresses` | `<baseName>-nat`, `<baseName>-egress-ip` | Only with `staticEgressIp=true`: one fixed outbound address, shown in the deployment output `egressIp`. A NAT gateway of your own goes in `natGatewayId` instead |
| Vault subnet | `Microsoft.Network/virtualNetworks/subnets` | `<baseName>-vault-subnet` | Only with `keyVaultPrivateEndpoint=true`: `keyVaultSubnetPrefix` (default `10.0.250.32/28`), not delegated, holds the vault's private endpoint. With `networkMode=existing` it is created **in your network's resource group** |
| Private endpoint | `Microsoft.Network/privateEndpoints`, `.../privateDnsZoneGroups` | `<baseName>-vault-pe` | Only with `keyVaultPrivateEndpoint=true`: the Key Vault (group `vault`) in the vault subnet, with the DNS zone group `default` |
| Private DNS zone and link | `Microsoft.Network/privateDnsZones`, `.../virtualNetworkLinks` | `privatelink.vaultcore.azure.net`, `<baseName>-link` | Only with `keyVaultPrivateEndpoint=true`: resolves the vault to its private address inside the network. A network that already has this zone linked cannot take a second link |
| Release import job | `Microsoft.App/jobs` | `<baseName>-import` | Only with a pull token: hourly, 0.5 CPU / 1 GiB while it runs, in the bridge environment ([New releases](#new-releases)) |
| Import identity | `Microsoft.ManagedIdentity/userAssignedIdentities` | `<baseName>-import-identity` | Only with a pull token: the job's and the deployment script's identity |
| Deployment script | `Microsoft.Resources/deploymentScripts` | `<baseName>-import-release` | Only when the deployment is given a pull token. Azure adds a storage account and container instance for it and removes them when it succeeds; the script resource itself goes after an hour |
| Module deployments | `Microsoft.Resources/deployments` | `<baseName>-network`, `<baseName>-vault-endpoint`, `<baseName>-release-import`, `<baseName>-import-job`, and the nested `bridge-subnet-<hash>`, `registry-access-<hash>` / `registry-import-access-<hash>` and `sentinel-access-<hash>` | How the template runs its modules, not resources you manage or tagged `workload=quovy-private-bridge`. Each leaves a deployment-history entry recording the module's parameters, never a secret. Most land in the resource group you deploy into; `bridge-subnet-<hash>` lands in **your network's resource group** with `networkMode=existing`, the two `registry-*access-<hash>` entries in **your container registry's resource group**, and `sentinel-access-<hash>` in **your Data Collection Rule's resource group** with `sentinelDcrResourceId`. Safe to delete; `uninstall` does not remove them. See [SECURITY.md](SECURITY.md#every-write-this-package-makes-to-your-tenant) |

Role assignments (`Microsoft.Authorization/roleAssignments`):

| Role | Scope | Assigned to |
| --- | --- | --- |
| Key Vault Secrets User | The new Key Vault | `<baseName>-identity` |
| AcrPull | The **whole** registry named by `containerRegistryResourceId` (every repository in it) | `<baseName>-identity`, only when a private registry is configured |
| Monitoring Metrics Publisher | The Data Collection Rule named by `sentinelDcrResourceId` only | `<baseName>-identity`, only when Sentinel DCR ingestion is configured |
| Key Vault Secrets User | The secret `quovy-bridge-pull-token` only | `<baseName>-import-identity`, only with a pull token |
| Key Vault Secrets Officer | The secret `quovy-bridge-import-state` only | `<baseName>-import-identity`, only with a pull token |
| Container Registry Data Importer and Data Reader | The registry named by `containerRegistryResourceId` | `<baseName>-import-identity`, only with a pull token |
| Container Apps Contributor | The bridge's container app only | `<baseName>-import-identity`, only with a pull token and `autoUpgrade` |

The container app's environment: `QUOVY_API_URL`, `BRIDGE_ALLOWED_ORIGINS` (the
allowed addresses, comma-separated), `AZURE_CLIENT_ID` (the identity's client id),
`BRIDGE_AZURE_RESOURCE_ID` (the container app's resource id), and when set, `BRIDGE_AZURE_IDENTITY_SCOPES`, `HTTPS_PROXY`, `NO_PROXY`,
`BRIDGE_SMB_CREDENTIALS` (written by `smb-login`), `NODE_EXTRA_CA_CERTS` (with
`customCaCertificate`), `BRIDGE_HEALTH_PORT` (unless `healthPort` is 0), and when Microsoft
Sentinel DCR ingestion is configured,
`BRIDGE_SENTINEL_ENDPOINT`, `BRIDGE_SENTINEL_DCR_ID` and `BRIDGE_SENTINEL_STREAM`. Once it has its
key: `QUOVY_BRIDGE_KEY` as a reference to the Key Vault secret, `BRIDGE_KEY_VERSION` (when the
deployment wrote the key, or after `set-key`), and
`BRIDGE_DATADOG_DIR` while the Datadog agent runs on Quovy's key (the default, until
`set-datadog-key`). After `set-database-credentials`: `BRIDGE_DATABASE_CREDENTIALS`, also a
Key Vault reference, and `BRIDGE_DATABASE_CREDENTIALS_VERSION`.

Deployment outputs: `containerAppName`, `keyVaultName`, `identityClientId`,
`identityPrincipalId`, `egressIp` (empty unless `staticEgressIp`) and `importJobName`
(empty without a pull token).

The template creates no container registry and has no build step. The image is
published ahead of time and pinned by digest in each release; the bridge pulls it from Quovy's
registry, or from a registry you own when you import it there.

## Requirements

- An Azure subscription with the `Microsoft.App`, `Microsoft.KeyVault`,
  `Microsoft.OperationalInsights`, `Microsoft.ManagedIdentity` and `Microsoft.Network`
  resource providers registered, and no Azure Policy that denies a Key Vault with
  public network access or without purge protection
  ([CHECKLIST.md](CHECKLIST.md#1-before-you-start) names the policies).
- Roles for the person deploying:
  - **Owner** on the target resource group, or **Contributor** plus **Role Based
    Access Control Administrator**. The template assigns Key Vault Secrets User to the
    bridge identity, and Contributor alone cannot create role assignments.
  - With `networkMode=existing`: **Network Contributor** on the virtual network (or its
    resource group), because the bridge subnet is created there.
  - With `containerRegistryResourceId` (your own registry only): the right to create
    a role assignment on that registry, for the `AcrPull` grant, and Contributor on
    it for `import-image`.
- Roles for whoever runs `bridgectl.py install`: **Contributor** on the resource group
  (for the Template Spec), and with `--registry` on your registry (for the import).
- Roles for whoever runs `bridgectl.py set-key`: **Contributor** on the resource group
  is enough. The key is written through Azure Resource Manager, so no data-plane Key
  Vault role is needed.
- Network: a free /27 in a network that can reach every allowed address, and outbound
  HTTPS (port 443) from that subnet to the Quovy bridge host (`bridge.quovy.com`) and to
  the registry the image comes from: `quovybridge.azurecr.io` and its layers on
  `*.blob.core.windows.net`, or your own registry. [docs/design/contract.md](docs/design/contract.md#egress)
  lists every destination for a firewall, with the service tags for a network security group
  of your own. Azure Container Apps also needs its own
  [outbound dependencies](https://learn.microsoft.com/azure/container-apps/networking).
  Container Apps provides that outbound path itself, also in networks whose subnets
  are private by default; without `staticEgressIp` its address is Azure's and
  changes, so a firewall or the Quovy workspace IP allowlist needs `staticEgressIp`,
  or your own NAT gateway named in `natGatewayId`.
  With a pull token, the release import job also needs outbound HTTPS from that subnet
  to `quovybridge.azurecr.io` and its data endpoint (`*.blob.core.windows.net`, where
  registry layers are served) and to Sigstore's `tuf-repo-cdn.sigstore.dev`, which
  `cosign verify` reads its trust root from. It uses `httpsProxy` and `noProxy` like the
  bridge.
- With a pull token in the deployment: the `Microsoft.ContainerInstance` and
  `Microsoft.Storage` resource providers registered, and no policy denying a storage
  account with shared key access or a container instance in the resource group (the
  deployment script's temporary resources, [New releases](#new-releases)).
- Only if your tenant may not pull from outside: an Azure Container Registry you own, to
  hold the imported image (ideally one dedicated to it, since `AcrPull` is granted on the
  whole registry), and the pull token Quovy issued you for `quovybridge.azurecr.io`.
- A bridge created in Quovy by a workspace admin (Settings → Private bridges), and its
  key, which Quovy shows once.
- The bridge image at version 0.7.0 or later for the default liveness probe; with an
  older image, deploy with `healthPort: 0` ([Health check](#health-check)).
- Python 3.12 or newer and the Azure CLI for `bridgectl.py` (Cloud Shell has both; a Mac's
  built-in `/usr/bin/python3` is older); the `log-analytics` extension for the
  log lines in `status`.

## What is not in this release

A live test of `connect` and `connections`: both are tested against a simulated Azure CLI only.
`connect --dry-run` prints the existing commands it would run.
