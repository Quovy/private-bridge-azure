"""import-image: copy a release digest and its cosign signatures into the customer's registry."""

import sys

from . import azure, prompts, release_catalog, signatures
from .constants import (
    AGENT_REPOSITORY,
    DIGEST_RE,
    IMAGE_REPOSITORY,
    PULL_TOKEN_NAME_RE,
    SOURCE_REGISTRY,
)
from .errors import BridgectlError, fail


def registry_info(subscription, registry):
    """Login server and resource id of the customer's registry, or why it cannot be used."""
    args = [
        "acr",
        "show",
        *azure.subscription_args(subscription),
        "--name",
        registry,
        "--query",
        "{loginServer:loginServer,id:id}",
        "--only-show-errors",
        "--output",
        "json",
    ]
    output = azure.az_lookup(args)
    if not output:
        fail(
            f"No container registry named {registry!r} is visible in the current "
            "subscription. Pass the registry's name (not its login server), check "
            "'az account show', and confirm you have Contributor on the registry."
        )
    info = azure.parse_json(output, args)
    if not info.get("loginServer") or not info.get("id"):
        fail(f"Azure returned no login server for registry {registry!r}; re-run 'az acr show --name {registry}'.")
    return info


def read_token_name(name=None):
    """The pull token name as Quovy sent it: the flag's value, else asked for."""
    name = (name or prompts.ask_line("Pull token name Quovy sent: ", "--token-name")).strip()
    if not PULL_TOKEN_NAME_RE.match(name):
        fail(f"'{name}' is not a pull token name: 5 to 50 letters, digits and hyphens. Copy it from Quovy's message and pass it with --token-name.")
    return name


def read_token_password(prompt=None):
    prompt = prompt or prompts.hidden
    password = prompt("Paste the pull token password Quovy issued (input is hidden): ").strip()
    if not password:
        fail("No token password was entered. Quovy shows it once, when the token is issued; ask for a new one if it is lost.")
    return password


def import_image(subscription, registry, digest, tag, token_name, password):
    """Copy one release into the customer's registry: the digest under its
    version tag, plus the cosign signature and attestation tags beside it.

    Importing by digest alone copies only the manifest: cosign stores the
    signature as the tag sha256-<hex>.sig (and attestations as .att) in the same
    repository, and an untagged manifest is what registry retention purges.

    `az acr import` takes the password only as an argument, so it is briefly
    visible in this process's argv on the machine running bridgectl. Run it
    from your own workstation or Cloud Shell, not a shared host.
    """
    signature = ":" + cosign_tag(digest)
    attestation = ":" + cosign_tag(digest, "att")
    plan = [(f"@{digest}", f":{tag}", True), (signature, signature, True), (attestation, attestation, False)]
    for source_ref, target_ref, required in plan:
        missing = import_one(subscription, registry, source_ref, target_ref, token_name, password)
        if missing and required:
            fail(
                f"{SOURCE_REGISTRY}/{IMAGE_REPOSITORY}{source_ref} does not exist. Copy the digest "
                "exactly from the image entry of releases.json in the release zip; a release whose signature tag is missing "
                "was not published by Quovy's pipeline."
            )
        if missing:
            print(f"(no attestation tag {source_ref[1:]} in Quovy's registry; the signature alone is enough to verify)")


def import_one(subscription, registry, source_ref, target_ref, token_name, password, repository=IMAGE_REPOSITORY):
    """Import one reference; returns True when the source does not exist."""
    source = f"{SOURCE_REGISTRY}/{repository}{source_ref}"
    output, ok = azure.run_az(
        [
            "acr",
            "import",
            *azure.subscription_args(subscription),
            "--name",
            registry,
            "--source",
            source,
            "--image",
            f"{repository}{target_ref}",
            "--username",
            token_name,
            "--password",
            password,
            "--only-show-errors",
            "--output",
            "none",
        ],
        allow_failure=True,
    )
    if ok:
        return False
    detail = output.strip()
    lowered = detail.lower()
    # Checked first: the message names the digest, whose hex can contain "401" or "404".
    if "already exists" in lowered:
        return False
    if "unauthorized" in lowered or "(401)" in lowered or "authentication required" in lowered:
        fail(
            f"{SOURCE_REGISTRY} refused the pull token {token_name!r}. Tokens expire and "
            "are issued per customer; check the name, that the password was pasted "
            "whole, and ask Quovy for a new token if this one has lapsed."
        )
    if ("manifest" in lowered and "not found" in lowered) or "manifest_unknown" in lowered or "(404)" in lowered:
        return True
    fail(
        f"'az acr import' into {registry} failed:\n{detail or '(no detail from az)'}\nFix what az reports above "
        f"(you need Contributor on {registry}), then run the command again: an import that already landed is skipped."
    )


def reference_present(subscription, registry, reference):
    args = [
        "acr",
        "manifest",
        "show",
        *azure.subscription_args(subscription),
        "--registry",
        registry,
        "--name",
        reference,
        "--only-show-errors",
        "--output",
        "none",
    ]
    return azure.az_lookup(args) is not None


def manifest_present(subscription, registry, digest, repository=IMAGE_REPOSITORY):
    return reference_present(subscription, registry, f"{repository}@{digest}")


def cosign_tag(digest, suffix="sig"):
    """The tag cosign stores a digest's signature (.sig) or attestation (.att) under."""
    return f"sha256-{digest.split(':', 1)[1]}.{suffix}"


def missing_piece(subscription, registry, digest):
    """What a complete copy of the release lacks: the digest itself, else its signature tag; None when nothing.

    An import that stopped after the digest leaves a copy cosign cannot verify, so it is imported again.
    The .att tag is not counted: Quovy may publish no attestation, and the signature alone verifies.
    """
    if not manifest_present(subscription, registry, digest):
        return f"{IMAGE_REPOSITORY}@{digest}"
    tag = cosign_tag(digest)
    if not reference_present(subscription, registry, f"{IMAGE_REPOSITORY}:{tag}"):
        return f"the signature tag {IMAGE_REPOSITORY}:{tag}"
    return None


def verify_imported_digest(subscription, registry, digest, repository=IMAGE_REPOSITORY):
    if not manifest_present(subscription, registry, digest, repository):
        fail(
            f"The import reported success but {registry} does not show "
            f"{repository}@{digest}. Run 'az acr manifest list-metadata --registry "
            f"{registry} --name {repository}' to see what is there, then re-run import-image."
        )


def import_agent_image(subscription, registry, digest, tag, token_name, password):
    """Copy Quovy's mirror of the Datadog agent. Quovy does not sign the mirror;
    the digest in releases.json is the one Datadog published."""
    if import_one(subscription, registry, f"@{digest}", f":{tag}", token_name, password, AGENT_REPOSITORY):
        fail(f"{SOURCE_REGISTRY}/{AGENT_REPOSITORY}@{digest} does not exist. Copy agentImage exactly from releases.json.")
    verify_imported_digest(subscription, registry, digest, AGENT_REPOSITORY)


def require_imported(subscription, repository, digest):
    """Refuse a digest your registry lacks; an image pulled from Quovy's registry needs no import."""
    if release_catalog.in_source_registry(repository):
        return
    registry = release_catalog.registry_name(repository)
    name = repository.split("/", 1)[1]
    if not manifest_present(subscription, registry, digest, name):
        flags = (
            f"--digest <bridge digest> --tag <bridge> --agent-digest {digest} --agent-tag <agent>"
            if name == AGENT_REPOSITORY
            else f"--digest {digest}"
        )
        fail(
            f"{repository}@{digest} is not in your registry yet. Import it first:\n"
            f"  bridgectl.py import-image --registry {registry} {flags}"
        )


def listed_signing_identity(digest):
    """signingIdentity of the releases.json entry pinning digest (this copy's, else GitHub's), or None."""
    try:
        release = release_catalog.listed_release(digest)
    except BridgectlError as error:
        print(f"No signing identity from releases.json: {error}", file=sys.stderr)
        return None
    return (release or {}).get("signingIdentity")


def checked_digest(text):
    digest = text.strip()
    if not DIGEST_RE.match(digest):
        fail(
            f"--digest must look like sha256:<64 hex characters>, got {digest!r}. "
            "Copy it from the image entry of releases.json in the release zip."
        )
    return digest


def cmd_import_image(args):
    digest = checked_digest(args.digest)
    tag = args.tag.strip()
    release_catalog.parse_version(tag)
    agent_digest = (args.agent_digest or "").strip()
    if agent_digest and not DIGEST_RE.match(agent_digest):
        fail(f"--agent-digest must look like sha256:<64 hex characters>, got {agent_digest!r}. Copy it from agentImage in releases.json.")
    if bool(agent_digest) != bool(args.agent_tag):
        fail("--agent-digest and --agent-tag go together: the agent version from releases.json tags the digest in your registry.")
    if args.agent_tag:
        release_catalog.parse_version(args.agent_tag.strip())
    info = registry_info(args.subscription, args.registry)
    image = f"{info['loginServer']}/{IMAGE_REPOSITORY}@{digest}"
    identity = args.signing_identity or listed_signing_identity(digest)
    signatures.require_verifiable(image, identity, args.skip_signature, args.require_signature)
    missing = missing_piece(args.subscription, args.registry, digest)
    if missing:
        print(f"{args.registry} lacks {missing}; importing the release.")
    token_name = read_token_name(args.token_name)
    password = read_token_password()
    import_image(args.subscription, args.registry, digest, tag, token_name, password)
    if agent_digest:
        import_agent_image(args.subscription, args.registry, agent_digest, args.agent_tag.strip(), token_name, password)
    del password
    verify_imported_digest(args.subscription, args.registry, digest)
    print(f"Imported {IMAGE_REPOSITORY}@{digest} into {info['loginServer']} as tag {tag}, with its signature.")
    signatures.verify_signature(image, identity, args.skip_signature, args.require_signature, subscription=args.subscription)
    if agent_digest:
        print(f"Imported {AGENT_REPOSITORY}@{agent_digest} into {info['loginServer']} as tag {args.agent_tag.strip()}.")
    print("Put these values in your parameters file:")
    print(f'  "containerImage": {{ "value": "{image}" }},')
    if agent_digest:
        print(f'  "datadogAgentImage": {{ "value": "{info["loginServer"]}/{AGENT_REPOSITORY}@{agent_digest}" }},')
    print(f'  "containerRegistryResourceId": {{ "value": "{info["id"]}" }}')
