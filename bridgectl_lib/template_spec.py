"""install: check the release (importing it only into a registry you name) and store the Template Spec wizard."""

import copy
import json
import re
import tempfile
import urllib.parse
from pathlib import Path

from . import (
    azure,
    constants,
    datadog_sidecar,
    discovery,
    images,
    preflight_check,
    release_catalog,
    release_import,
    signatures,
    subnets,
)
from .constants import (
    AGENT_REPOSITORY,
    FORM_VIEW_SCHEMA,
    IMAGE_REPOSITORY,
    IMPORT_REPOSITORY,
    NETWORK_CHOICE_ELEMENTS,
    PORTAL_SPEC_URL,
    PRESET_ELEMENTS,
    PRESET_PARAMETERS,
    PULL_TOKEN_ELEMENTS,
    SOURCE_REGISTRY,
    TEMPLATE_SPEC_NAME,
)
from .errors import fail


def form_view(form, pull_token=True, network=None):
    """infra/createUiDefinition.json as the Form view a Template Spec takes.

    A Template Spec form uses the Form view schema: Basics is an ordinary step
    that holds a ResourceScope, and outputs sit under outputs.parameters. The
    elements are the same, so the public form stays the one source. Without
    pull_token (no registry to import into) the token questions are left out.
    `network` is install's (virtual network id, bridge subnet, vault subnet): the network questions
    are left out, since spec_template presets them, and the subnets start at what install chose.
    """
    dropped = {
        *PRESET_ELEMENTS,
        *PRESET_PARAMETERS,
        *(() if pull_token else PULL_TOKEN_ELEMENTS),
        *(NETWORK_CHOICE_ELEMENTS if network else ()),
    }
    parameters = form["parameters"]
    scope = {
        "name": "resourceScope",
        "type": "Microsoft.Common.ResourceScope",
        "location": {"resourceTypes": parameters["config"]["basics"]["location"]["resourceTypes"]},
    }
    steps = [{"name": "basics", "label": "Basics", "elements": [scope, *parameters["basics"]]}]
    for step in parameters["steps"]:
        steps.append(dict(step, elements=[e for e in step["elements"] if e["name"] not in dropped]))
    outputs = {name: value for name, value in parameters["outputs"].items() if name not in dropped}
    outputs["location"] = "[steps('basics').resourceScope.location.name]"
    if network:
        preset_network(steps, outputs, network)
    text = json.dumps({"steps": steps, "outputs": outputs})
    text = re.sub(r"basics\('([A-Za-z]+)'\)", r"steps('basics').\1", text)
    converted = json.loads(text)
    return {
        "$schema": FORM_VIEW_SCHEMA,
        "view": {
            "kind": "Form",
            "properties": {"title": "Quovy Private Bridge", "steps": converted["steps"]},
            "outputs": {
                "parameters": converted["outputs"],
                "kind": "ResourceGroup",
                "location": "[steps('basics').resourceScope.location.name]",
                "resourceGroupId": "[steps('basics').resourceScope.resourceGroup.id]",
            },
        },
    }


def preset_network(steps, outputs, network):
    """Name install's network on the Network step and start both subnets at what it chose."""
    vnet_id, bridge_subnet, vault_subnet = network
    parts = vnet_id.split("/")
    vnet_name, vnet_group = parts[-1], parts[parts.index("resourceGroups") + 1]
    info = (
        f"bridgectl.py install chose the virtual network {vnet_name} (resource group {vnet_group}) and "
        "the free /27 below, and checked them with preflight. For another network, run install again with --vnet."
    )
    presets = {
        "networkInfo": {"options": {"icon": "Info", "text": info}},
        "bridgeSubnetPrefix": {"defaultValue": bridge_subnet},
        "keyVaultSubnetPrefix": {"defaultValue": vault_subnet},
    }
    # The unticked-Advanced fallback is the element's own default; it moves with the element.
    vault_default = next(e for s in steps for e in s["elements"] if e["name"] == "keyVaultSubnetPrefix")["defaultValue"]
    outputs["keyVaultSubnetPrefix"] = outputs["keyVaultSubnetPrefix"].replace(f"'{vault_default}'", f"'{vault_subnet}'")
    for step in steps:
        step["elements"] = [dict(e, **presets.get(e["name"], {})) for e in step["elements"]]


def spec_template(template, image, registry_id, agent_image=None, job_image=None, network=None):
    """The release template with the images to deploy, and the chosen network, as its defaults.

    registry_id is '' when the bridge pulls from Quovy's registry. Without an agent image the wizard turns the
    agent off rather than fail the deployment. The job image is copied by the deployment itself when the admin
    gives a pull token.
    `network` is (virtual network id, bridge subnet prefix, vault subnet prefix) when install chose them.
    """
    template = copy.deepcopy(template)
    template["parameters"]["containerImage"]["defaultValue"] = image
    template["parameters"]["containerRegistryResourceId"]["defaultValue"] = registry_id
    if network:
        vnet_id, bridge_subnet, vault_subnet = network
        template["parameters"]["networkMode"]["defaultValue"] = "existing"
        template["parameters"]["virtualNetworkResourceId"]["defaultValue"] = vnet_id
        template["parameters"]["bridgeSubnetPrefix"]["defaultValue"] = bridge_subnet
        template["parameters"]["keyVaultSubnetPrefix"]["defaultValue"] = vault_subnet
    if job_image:
        template["parameters"]["importJobImage"]["defaultValue"] = job_image
    if agent_image:
        template["parameters"]["datadogAgentImage"]["defaultValue"] = agent_image
    else:
        template["parameters"]["datadogAgent"]["defaultValue"] = False
    return template


def install_release(args):
    """(installer version, digest, bridge version, signing identity, agent (digest, version) or None)."""
    version = release_catalog.own_version()
    release_catalog.parse_version(version)
    if args.digest:
        if not args.tag:
            fail("--digest needs --tag, the bridge version Quovy sent with it, such as 0.7.0.")
        tag = args.tag.strip()
        release_catalog.parse_version(tag)
        return version, images.checked_digest(args.digest), tag, args.signing_identity, None
    entry = release_catalog.local_release(version)
    if entry is None:
        fail(
            f"releases.json in this copy has no entry for installer {version}. Pass --digest and "
            "--tag with the image digest and bridge version Quovy sent you."
        )
    agent = (datadog_sidecar.release_agent_digest(entry), entry.get("agent", "")) if entry.get("agentImage") else None
    return version, release_catalog.release_digest(entry), entry.get("bridge", ""), args.signing_identity or entry.get("signingIdentity"), agent


def group_location(subscription, resource_group):
    output = azure.az_lookup(
        [
            "group",
            "show",
            *azure.subscription_args(subscription),
            "--name",
            resource_group,
            "--query",
            "location",
            "--only-show-errors",
            "--output",
            "tsv",
        ]
    )
    if not (output or "").strip():
        fail(
            f"Resource group {resource_group} does not exist or you cannot read it. Create it in the "
            f"region of the network the bridge will use, then run install again:\n"
            f"  az group create --name {resource_group} --location <region>"
        )
    return output.strip()


def create_template_spec(subscription, resource_group, location, version, template, form, description):
    """Store the template and its form in the resource group; returns the version id."""
    with tempfile.TemporaryDirectory() as directory:
        template_path = Path(directory) / "main.json"
        form_path = Path(directory) / "uiFormDefinition.json"
        template_path.write_text(json.dumps(template, indent=2) + "\n")
        form_path.write_text(json.dumps(form, indent=2) + "\n")
        output, ok = azure.run_az(
            [
                "ts",
                "create",
                *azure.subscription_args(subscription),
                "--resource-group",
                resource_group,
                "--location",
                location,
                "--name",
                TEMPLATE_SPEC_NAME,
                "--version",
                version,
                "--template-file",
                str(template_path),
                "--ui-form-definition",
                str(form_path),
                "--description",
                "Quovy Private Bridge installer",
                "--version-description",
                description,
                "--yes",
                "--query",
                "id",
                "--only-show-errors",
                "--output",
                "tsv",
            ],
            allow_failure=True,
        )
    if not ok or not output.strip():
        detail = output.strip() or "(no detail from az)"
        hint = (
            "Creating a Template Spec needs Microsoft.Resources/templateSpecs/write and "
            f"templateSpecs/versions/write on {resource_group} (Contributor has both). "
        )
        fail(f"'az ts create' failed. {hint}\n{detail}")
    return output.strip()


def other_spec_versions(subscription, resource_group, version):
    """Older wizard versions still in the group; the portal offers every one."""
    args = [
        "ts",
        "list",
        *azure.subscription_args(subscription),
        "--resource-group",
        resource_group,
        "--name",
        TEMPLATE_SPEC_NAME,
        "--query",
        "[].name",
        "--only-show-errors",
        "--output",
        "json",
    ]
    output = azure.az_lookup(args)
    return sorted(v for v in azure.parse_json(output or "[]", args) if v != version)


def resolve_install_target(args):
    """Fill the group, network and subnet a flag did not give; returns ((vnet, bridge, vault), location).

    Each missing value is the only candidate, a numbered choice, or an error naming the flag. The network
    is chosen in the group's region, since the bridge subnet is created there.
    """
    if not args.resource_group:
        args.resource_group = discovery.pick_resource_group(args.subscription)
    location = group_location(args.subscription, args.resource_group)
    refuse_installed_group(args.subscription, args.resource_group)
    if not args.vnet:
        args.vnet = discovery.pick_virtual_network(args.subscription, location)
    bridge_subnet, vault_subnet = subnets.allocate(args.vnet, args.subnet)
    chosen = "given" if args.subnet else "the first free /27"
    print(f"Bridge subnet {bridge_subnet} ({chosen}); Key Vault subnet {vault_subnet} if its private endpoint is turned on.")
    return (args.vnet, bridge_subnet, vault_subnet), location


def refuse_installed_group(subscription, resource_group):
    """A second wizard would pick another free /27 and replace this version's, though the bridge keeps its subnet."""
    installed = discovery.bridge_apps(subscription, resource_group)
    if installed:
        app = installed[0]
        group = app["resourceGroup"]
        fail(
            f"Resource group {group} already runs the bridge {app['name']}, so install stops: it creates "
            f"the wizard for a new installation. Move this one to a new release with 'bridgectl.py upgrade -g {group}', "
            f"or change its settings with 'bridgectl.py redeploy -g {group}'. For a second bridge, install into "
            "another resource group. Nothing was changed."
        )


def install_continues(registry, identity, skip_signature):
    """The pre-flight footer under install: the steps that follow, in cmd_install's order."""
    steps = ["importing the release"] if registry else []
    if identity and not skip_signature:
        steps.append("verifying the image signature")
    steps.append("storing the wizard")
    rest = f"{', '.join(steps[:-1])}, then {steps[-1]}" if len(steps) > 1 else steps[0]
    return f"\nAll checks passed. Continuing: {rest}."


def cmd_install(args):
    for path in (constants.TEMPLATE_PATH, constants.FORM_PATH, constants.VERSION_PATH, constants.RELEASES_PATH):
        if not path.exists():
            fail(f"{path} is missing. Run this command from the unpacked release zip or a checkout.")
    version, digest, tag, identity, agent = install_release(args)
    network, location = resolve_install_target(args)
    preflight_check.run_preflight(args.resource_group, network[1], vnet=network[0], subscription=args.subscription, from_install=True)
    print(install_continues(args.registry, identity, args.skip_signature))
    info = images.registry_info(args.subscription, args.registry) if args.registry else {"loginServer": SOURCE_REGISTRY, "id": ""}
    image = f"{info['loginServer']}/{IMAGE_REPOSITORY}@{digest}"
    agent_image = f"{info['loginServer']}/{AGENT_REPOSITORY}@{agent[0]}" if agent else None
    signature = (image, identity, args.skip_signature, args.require_signature, "'bridgectl.py install'")
    signatures.require_verifiable(*signature)
    if args.registry:
        import_release(args, info, digest, tag, agent, agent_image, image)
    else:
        print(f"The bridge pulls {image} straight from Quovy's registry; nothing is imported and no pull token is needed.")
    if not agent:
        print("No Datadog agent image comes with this install, so the wizard deploys the bridge without the agent.")
    signatures.verify_signature(*signature, subscription=args.subscription)
    job_digest = release_import.release_import_digest(version) if args.registry else None
    job_image = f"{info['loginServer']}/{IMPORT_REPOSITORY}@{job_digest}" if job_digest else None
    template = spec_template(
        json.loads(constants.TEMPLATE_PATH.read_text()), image, info["id"], agent_image, job_image, network
    )
    form = form_view(json.loads(constants.FORM_PATH.read_text()), pull_token=bool(args.registry), network=network)
    version_id = create_template_spec(
        args.subscription, args.resource_group, location, version, template, form, f"bridge {tag}, {image}"
    )
    print(f"\nCreated Template Spec {TEMPLATE_SPEC_NAME} version {version} in {args.resource_group}.")
    stale = other_spec_versions(args.subscription, args.resource_group, version)
    if stale:
        print(
            f"The portal still offers older wizard version(s) {', '.join(stale)}, which deploy an older image. "
            "Delete them once nothing needs them:"
        )
        for old in stale:
            print(f"  az ts delete --resource-group {args.resource_group} --name {TEMPLATE_SPEC_NAME} --version {old} --yes")
    print("Open the installer wizard (signed in to the Azure portal as someone who may deploy into that group):")
    print(f"  {PORTAL_SPEC_URL}{urllib.parse.quote(version_id, safe='')}")
    print(
        f"Choose resource group {args.resource_group}, paste the bridge key from Quovy, and follow CHECKLIST.md. "
        "The bridge connects when the deployment finishes; check it with 'bridgectl.py status'."
    )


def import_release(args, info, digest, tag, agent, agent_image, image):
    """--registry: copy the release into that registry with the pull token, unless it is already there."""
    bridge_missing = images.missing_piece(args.subscription, args.registry, digest)
    agent_missing = bool(agent) and not images.manifest_present(args.subscription, args.registry, agent[0], AGENT_REPOSITORY)
    if bridge_missing or agent_missing:
        if bridge_missing:
            print(f"{args.registry} lacks {bridge_missing}; importing the release.")
        token_name = images.read_token_name(args.token_name)
        password = images.read_token_password()
        if bridge_missing:
            images.import_image(args.subscription, args.registry, digest, tag, token_name, password)
            images.verify_imported_digest(args.subscription, args.registry, digest)
            print(f"Imported {IMAGE_REPOSITORY}@{digest} into {info['loginServer']} as tag {tag}, with its signature.")
        if agent_missing:
            images.import_agent_image(args.subscription, args.registry, agent[0], agent[1], token_name, password)
            print(f"Imported the Datadog agent {agent[1]} as {agent_image}.")
        del password
    else:
        print(f"{image} is already in {args.registry}; no pull token needed.")
