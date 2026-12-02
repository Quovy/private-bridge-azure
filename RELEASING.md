# Releasing the installer

Maintainer checklist. One installer release pins one bridge image digest; the
monorepo and this repository change in lockstep so that what Quovy advertises as the
bridge image is what the installer deploys.

## 1. Build and publish the bridge image (monorepo)

- [ ] Merge the bridge change to `main` in the Quovy monorepo. Its image workflow
      (`bridge-image.yml`) builds the image once, scans it, pushes it to Quovy's
      internal registry, copies the same digest to `quovybridge.azurecr.io/quovy-bridge`
      (tags: the bridge version and `sha-<commit>`), then signs it there with cosign
      (keyless, the workflow's own identity) and attaches the SBOM as a CycloneDX
      attestation. Until the Quovy packages App exists, that ACR reference
      is the only one customers get, and the signature lives only there. Once
      `ghcr.io/quovy/quovy-bridge` is published, it carries the same digest with a
      separate signature.
- [ ] Copy the digest from the workflow's job summary and confirm `cosign verify`
      passes against `quovybridge.azurecr.io/quovy-bridge@<digest>` with the signing
      identity. Check it without signing in: `quovybridge.azurecr.io` serves every repository
      anonymously, and customers pull and verify from there by default.

The signature and attestation are written in cosign's tag format
(`--new-bundle-format=false`): `sha256-<hex>.sig` and `sha256-<hex>.att` beside the
digest. Customers who opt into their own registry copy the image with `az acr import`, which
copies manifests and tags but not OCI referrers. cosign 3's default format stores the signature as a referrer,
so it would not come across and the customer's copy could not be verified.
`bridgectl.py import-image` imports both tags by name. Keep this format until
`az acr import` copies referrers.

## 2. The release PR

The same bridge version and digest go into this repository's files here and into the
monorepo's `apps/web/src/features/bridges/bridge-image.ts`, which the release opens a PR
for once it is published (step 3).

- [ ] **This repository**, one PR:
  - `VERSION`: the new installer version (the tag without `v`).
  - `infra/main.parameters.json`: `containerImage` pinned to the digest, as
    `quovybridge.azurecr.io/quovy-bridge@sha256:<hex>`. `scripts/package-release.sh`
    refuses a tag or any other non-digest value, and the form default checked by
    `tests/uidefinition_test.py` must match it.
  - `releases.json`: append `{ "version": "<installer version>", "bridge": "<bridge
    version>", "image": "quovybridge.azurecr.io/quovy-bridge@sha256:<hex>", "signingIdentity":
    "<identity>" }`.
    `image` is the ACR reference until `ghcr.io/quovy/quovy-bridge` exists; the
    release notes print it as the reference to import and verify.
    The signing identity is the certificate identity of the workflow that signed this
    digest, as `cosign verify --certificate-identity` expects it: the one step 1's
    `cosign verify` passed with:
    `https://github.com/Quovy/quovy/.github/workflows/bridge-image.yml@refs/heads/main`, the only
    identity `releases.json` lists (bridge 0.11.3 and later; releases signed under the source
    repository's previous GitHub owner were dropped from it before the repository went public).
    Never change an existing entry's identity. The release workflow fails if the entry for
    `VERSION` is missing, lacks any of those fields, names another identity (`BRIDGE_SIGNING_IDENTITY` in
    `scripts/release_notes.py`), or carries a different digest from
    `main.parameters.json`; `bridgectl.py upgrade` reads this file at the tag and
    verifies against the entry it upgrades to.
    Release import jobs before 0.1.2 (installer v0.7.0 and earlier) do not accept that
    identity, so they skip every listed release until the installation deploys installer
    v0.7.1 or later.
    The bridge version must be 0.7.0 or later: the template's liveness probe is on by
    default (`healthPort` 8080) and an older bridge serves no `/healthz`, so it would
    restart about every two minutes. `tests/template_test.py` fails when the entry for
    `VERSION` names an older bridge.
  - The Datadog agent, when the release moves it: read the agent's linux/amd64 digest
    from Datadog's index for the version,

    ```bash
    docker buildx imagetools inspect --raw gcr.io/datadoghq/agent:<agent version> \
      | jq -r '.manifests[] | select(.platform.os == "linux" and .platform.architecture == "amd64") | .digest'
    ```

    mirror it with
    `az acr import -n quovybridge --source gcr.io/datadoghq/agent@sha256:<hex> --image datadog-agent:<agent version>`,
    set `datadogAgentImage` in `infra/main.parameters.json` to
    `quovybridge.azurecr.io/datadog-agent@sha256:<hex>`, and give the `releases.json`
    entry `"agent": "<agent version>"`, `"agentImage"` with that same reference and
    `"agentSource": "gcr.io/datadoghq/agent@sha256:<hex>"`. `az acr import` keeps the
    digest, so both carry the same hex; the release workflow fails when they differ or
    when `agentImage` differs from `datadogAgentImage`, and prints both in the release
    notes. `bridgectl.py set-datadog-key` and `upgrade` read `agentImage`. Every release
    entry carries them, unchanged when the agent does not move.
    Datadog publishes no signature for the agent image: for 7.84.6, `cosign tree` and
    `oras discover` find no signature, attestation or referrer at `gcr.io/datadoghq/agent`,
    `docker.io/datadog/agent` or `public.ecr.aws/datadog/agent` (checked 2026-10-28), and
    Datadog's image signing (datadoghq.com/blog/container-image-signing) is internal. The
    digest pin is the verification. When the agent moves, run `cosign tree` on the
    source digest again and add a `cosign verify` here if a signature has appeared.
  - The release import job image (installer 0.4.0 on): set `importJobImage` in
    `infra/main.parameters.json` to the digest the monorepo's `bridge-import-image.yml`
    printed in its job summary, as `quovybridge.azurecr.io/quovy-bridge-import@sha256:<hex>`,
    the form's `importJobImage` default to the same value, and give the `releases.json`
    entry `"importImage"` with that reference (`bridgectl.py install` presets the wizard
    from it). `scripts/package-release.sh` refuses a release without it. Confirm
    `cosign verify` passes for it against
    `https://github.com/Quovy/quovy/.github/workflows/bridge-import-image.yml@refs/heads/main` (job
    0.1.3 on; `signingIdentity` names the bridge image's signer, not this one), and that
    the scope map `quovy-bridge-pull` grants `repositories/quovy-bridge-import/content/read`
    (the scope map and pull tokens serve only customers with their own registry; the job runs
    only there).
    The job follows the tag `stable` on `quovy-bridge`, which `bridge-image.yml` moves
    when it signs a new bridge version: a bridge release reaches every installation with a
    token within the hour, before any installer release names it.
  - `CHANGELOG.md`, if the change is visible to admins.
  - `README.md`: the Deploy to Azure button (`scripts/deploy-url.sh v<version>` prints
    it) and the `git clone --branch` line pinned to the new tag. `tests/readme_test.py`
    fails when they name different tags, `main`, or a tag after `VERSION`, and, once
    `releases.json`'s newest entry is `VERSION` (the release PR), any tag but `v<VERSION>`.
- [ ] Admins install with `bridgectl.py install`, which reads the `releases.json` entry for
      `VERSION` and creates Template Spec version `VERSION` from `infra/main.json` and
      `infra/createUiDefinition.json` converted to Form view (`template_spec.form_view`). A form
      change must stay convertible: `tests/bridgectl_template_spec_test.py` (`FormViewTest`) checks that the
      converted form references only its own elements and feeds every template parameter.
      Before tagging, run `install` against a test resource group and open the printed link
      once, so the portal renders the new form.
- [ ] The release PR's CI runs `scripts/release_notes.py --check` (any PR that changes `VERSION`), the checks the release workflow repeats at tag time.
- [ ] `scripts/validate.sh` green locally, CI green, merged to `main`.

## 3. Tag and release

- [ ] Tag the merge commit and push the tag:

  ```bash
  git tag v$(tr -d '[:space:]' < VERSION) && git push origin v$(tr -d '[:space:]' < VERSION)
  ```

- [ ] `.github/workflows/release.yml` first refuses a tag on a commit that is not on `main`
      or has no passing CI run on `main`; its error says what to do (delete the tag and tag the
      merge commit, or wait for CI and re-run the job). It then checks `VERSION` against the tag, packages the
      zip (refusing a non-digest image), writes the release notes from
      `.github/release-notes.md.tmpl` (bridge version, digest, the `releases.json`
      image reference, signing identity and `cosign verify` command, signature and
      SBOM attestation tags, upgrade note) and creates the GitHub release with the zip and its `.sha256`.
- [ ] Read the generated notes on the release page. They are what SECURITY.md tells
      customers to verify against.
- [ ] Review and merge the monorepo PR the release opened. The `Monorepo PR` workflow
      (`monorepo-pr.yml`), once the release run succeeds, sets `INSTALLER_VERSION` in
      `bridge-image.ts` to the tag without the `v` and `BRIDGE_IMAGE` to the `releases.json`
      image for it (`scripts/monorepo_bump.py`), as quovy-bot with `QUOVY_BOT_PRIVATE_KEY` from
      the main-only `quovy-bot` environment. The web app serves the zip `INSTALLER_VERSION` names from
      `apps/web/public/downloads`, so the same commit adds the release's published
      `quovy-private-bridge-v<version>.zip` and `.zip.sha256`, refusing a zip that does not match its
      checksum, and deletes the previous version's two files (`scripts/monorepo_changes.py`); a monorepo
      without that directory gets it as a first add, and one holding
      any other installer version is refused. It opens none when the file already names both and
      the directory already holds that zip. The PR comes on every release, even one that keeps the
      digest. The guide also repeats what the release's CHECKLIST and form pin, which the job
      leaves alone: when the release changes the cosign download in `CHECKLIST.md` or the
      `quovyApiUrl` default in `infra/createUiDefinition.json`, add the same change to
      `COSIGN_VERSION` and `COSIGN_LINUX_AMD64_SHA256` or `INSTALLER_DEFAULT_API_URL` on that PR.
      If it fails, re-run its run (or dispatch it on main with the tag), or make the bump by hand on a
      monorepo branch, in one commit:

      ```bash
      python3 scripts/monorepo_bump.py <version> <monorepo>/apps/web/src/features/bridges/bridge-image.ts
      cd <monorepo>/apps/web/public/downloads
      gh release download v<version> -R Quovy/private-bridge-azure \
        -p 'quovy-private-bridge-v<version>.zip' -p 'quovy-private-bridge-v<version>.zip.sha256'
      shasum -a 256 -c quovy-private-bridge-v<version>.zip.sha256
      git rm quovy-private-bridge-v<previous>.zip quovy-private-bridge-v<previous>.zip.sha256
      git add quovy-private-bridge-v<version>.zip quovy-private-bridge-v<version>.zip.sha256 \
        ../../src/features/bridges/bridge-image.ts
      git commit -m 'chore: point the Azure install guide at bridge installer v<version>'
      ```

      The directory must then hold only the `<version>` pair: the web app's test fails on any other
      installer file.

## 4. First release from the public repository

- [ ] The last job step checks that `infra/main.json` and
      `infra/createUiDefinition.json` are served from `raw.githubusercontent.com` at
      the tag, which the portal's Deploy to Azure button needs. It is a warning while
      the repository is private; remove `continue-on-error` from that step in the
      first release after the repository is made public.

## Rolling back

Point `releases.json` and `main.parameters.json` here, and `BRIDGE_IMAGE` in the
monorepo, back at the previous digest in a new release; never move an existing tag.
Customers upgrade to it the normal way.
