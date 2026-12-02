"""upgrade: move the bridge, and its Datadog agent, to a release's digests."""

import re

from . import (
    azure,
    containerapp,
    datadog_sidecar,
    discovery,
    images,
    release_catalog,
    signatures,
)
from .constants import (
    DATADOG_CONTAINER_NAME,
    HEALTH_PATH,
    HEALTH_SINCE_BRIDGE,
)
from .errors import fail


def require_health_support(record, release):
    """Refuse a bridge older than 0.7.0 while the probe is on: it would restart forever."""
    port = containerapp.health_port(record)
    bridge = release.get("bridge", "")
    if port is None or not re.match(r"^\d+\.\d+\.\d+$", bridge):
        return
    if release_catalog.parse_version(bridge) < HEALTH_SINCE_BRIDGE:
        fail(
            f"Release {release.get('version', '?')} runs bridge {bridge}, which has no {HEALTH_PATH}, "
            f"and this installation probes it on port {port}: the platform would restart the bridge "
            "every two minutes. Turn the probe off first with 'bridgectl.py redeploy --health-port 0'."
        )


def cmd_upgrade(args):
    record = discovery.installation(args.subscription, args.resource_group)
    repository = release_catalog.recognised_repository(record["image"])
    release = release_catalog.pick_release(release_catalog.load_releases(args), args.version)
    digest = release_catalog.release_digest(release)
    image = f"{repository}@{digest}"
    print(f"Release {release.get('version', '?')} runs bridge {release.get('bridge', '?')} as {image}")
    if record["image"] == image:
        print("The bridge already runs this digest. Nothing changed.")
        return
    signature = (image, release.get("signingIdentity"), args.skip_signature, args.require_signature, "'bridgectl.py upgrade'; nothing was changed")
    signatures.require_verifiable(*signature)
    require_health_support(record, release)
    if release_catalog.in_azure_registry(repository):
        images.require_imported(args.subscription, repository, digest)
    signatures.verify_signature(*signature, subscription=args.subscription)
    agent = record["agent"]
    agent_image = None
    if agent is not None and release.get("agentImage"):
        candidate = f"{datadog_sidecar.agent_repository(record)}@{datadog_sidecar.release_agent_digest(release)}"
        if candidate != agent["image"]:
            images.require_imported(args.subscription, datadog_sidecar.agent_repository(record), release_catalog.image_digest(candidate))
            agent_image = candidate
            print(f"The Datadog agent moves to {agent_image} in the same revision.")

    def body(fresh):
        body = containerapp.containers_body(fresh, containerapp.restated_container(fresh, {}, image=image))
        if agent_image:
            containers = body["properties"]["template"]["containers"]
            containers[:] = [dict(c, image=agent_image) if c.get("name") == DATADOG_CONTAINER_NAME else c for c in containers]
        return body

    containerapp.patch_container_app(azure.access_token(args.subscription), record, body)
    print(f"Updated {record['name']} from {release_catalog.image_digest(record['image'])} to {digest}.")
    print(containerapp.restart_note(record))
