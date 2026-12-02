"""cosign: find or fetch it, sign it in to a registry, and verify a release's signature."""

import base64
import contextlib
import functools
import hashlib
import http.client
import json
import os
import platform
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path

from . import azure, release_catalog
from .constants import (
    ACR_TOKEN_USERNAME,
    COSIGN_CACHE_DIR,
    COSIGN_INSTALL_URL,
    COSIGN_RELEASE_URL,
    COSIGN_SHA256,
    COSIGN_TIMEOUT_SECONDS,
    COSIGN_VERSION,
)
from .errors import BridgectlError, fail


def cosign_platform():
    """This machine as cosign's release names it; a COSIGN_SHA256 key when there is a pinned build."""
    arch = {"x86_64": "amd64", "amd64": "amd64", "arm64": "arm64", "aarch64": "arm64"}.get(platform.machine().lower())
    return f"{platform.system().lower()}-{arch}"


def cosign_cache_dir():
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / COSIGN_CACHE_DIR


@functools.cache
def cosign_path():
    """The cosign to run: the one on PATH, else the pinned release, fetched once into the cache.

    Cached per process: a failure raises, so it is not. Tests clear it.
    """
    found = shutil.which("cosign")
    if found:
        return found
    key = cosign_platform()
    if key not in COSIGN_SHA256:
        fail(
            f"cosign is not on PATH and bridgectl has no pinned build for {platform.system()} {platform.machine()}. "
            f"Install cosign ({COSIGN_INSTALL_URL})."
        )
    path = cosign_cache_dir() / f"cosign-{COSIGN_VERSION}-{key}"
    try:
        if path.is_file():
            with path.open("rb") as handle:
                cached = hashlib.file_digest(handle, "sha256").hexdigest()
            if cached == COSIGN_SHA256[key]:
                path.chmod(0o755)  # a copy left without its exec bit (a kill mid-fetch) is still the pinned release
                return str(path)
        return fetch_cosign(key, path)
    except OSError as error:
        fail(
            f"cosign is not on PATH and its cache {path.parent} cannot be used: {error}. Make that directory writable, "
            f"or install cosign ({COSIGN_INSTALL_URL}), then run the command again."
        )


def fetch_cosign(key, path):
    """Download the pinned cosign to path; nothing is written, let alone run, unless the sha256 matches."""
    url = f"{COSIGN_RELEASE_URL}cosign-{key}"
    path.unlink(missing_ok=True)
    try:
        with urllib.request.urlopen(url, timeout=120) as response:
            data = response.read()
    except (OSError, http.client.HTTPException) as error:
        fail(
            f"cosign is not on PATH and downloading {url} failed: {error}. Check your network reaches GitHub, or "
            f"install cosign ({COSIGN_INSTALL_URL}), then run the command again."
        )
    digest = hashlib.sha256(data).hexdigest()
    if digest != COSIGN_SHA256[key]:
        fail(
            f"The download of {url} has sha256 {digest}, not the pinned {COSIGN_SHA256[key]}; it was not written and "
            f"nothing ran. Retry, or install cosign yourself ({COSIGN_INSTALL_URL})."
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(0o755)
    print(f"Fetched cosign {COSIGN_VERSION} from {url} into {path} (sha256 matches the pinned checksum).")
    return str(path)


def run_cosign(args, env=None):
    """Run cosign; returns (output, ok). Tests replace this."""
    try:
        result = azure.run_process([cosign_path(), *args], COSIGN_TIMEOUT_SECONDS, env=env)
    except subprocess.TimeoutExpired:
        stopped = (
            f"cosign did not finish within {COSIGN_TIMEOUT_SECONDS // 60} minutes and was stopped. It reads the registry and "
            "the public Sigstore services (rekor.sigstore.dev, fulcio.sigstore.dev): check your network reaches them."
        )
        return stopped, False
    except OSError as error:
        return f"cosign could not be started: {error}", False
    return (result.stdout + result.stderr).strip(), result.returncode == 0


@contextlib.contextmanager
def docker_config(auths):
    """An environment whose DOCKER_CONFIG is a private temporary directory holding only these logins, removed afterwards.

    cosign reads ~/.docker otherwise, and a stale login there for a registry that serves anonymous pulls gets a 401.
    """
    with tempfile.TemporaryDirectory(prefix="bridgectl-cosign-") as directory:
        descriptor = os.open(os.path.join(directory, "config.json"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w") as handle:
            json.dump({"auths": auths}, handle)
        yield {**os.environ, "DOCKER_CONFIG": directory}


@contextlib.contextmanager
def registry_login(subscription, server):
    """An environment whose DOCKER_CONFIG signs cosign in to the registry with the caller's Azure identity.

    The access token goes into a 0600 file in a private temporary directory, removed afterwards; it is never
    on a command line or in output. Plain 'az acr login' needs a Docker daemon, which Cloud Shell lacks.
    """
    name = release_catalog.registry_name(server)
    args = [
        "acr",
        "login",
        *azure.subscription_args(subscription),
        "--name",
        name,
        "--expose-token",
        "--query",
        "accessToken",
        "--output",
        "tsv",
        "--only-show-errors",
    ]
    output, ok = azure.run_az(args, allow_failure=True)
    if not ok:
        fail(f"cosign cannot read {server} without a token: {azure.az_failure(args, output)} Your identity needs AcrPull on the registry.")
    auth = base64.b64encode(f"{ACR_TOKEN_USERNAME}:{output}".encode()).decode()
    with docker_config({server: {"auth": auth}}) as env:
        yield env


def cosign_verify_args(image, identity):
    return [
        "verify",
        image,
        "--certificate-oidc-issuer",
        "https://token.actions.githubusercontent.com",
        "--certificate-identity",
        identity or "<signing identity from the release notes>",
    ]


def cosign_command(image, identity):
    verify, image, *flags = cosign_verify_args(image, identity)
    pairs = [f"  {flags[i]} '{flags[i + 1]}'" for i in range(0, len(flags), 2)]
    return " \\\n".join([f"cosign {verify} {image}", *pairs])


def require_verifiable(image, identity, skip=False, required=False, rerun="the command"):
    """Fail where verify_signature would, before anything slow: callers run it ahead of the token prompt and import.

    That includes fetching cosign when none is on PATH, so a failed download stops before anything changes.
    """
    if required and not identity:
        fail("--require-signature needs the signing identity: pass --signing-identity <identity from the release notes>.")
    if identity and not skip:
        try:
            cosign_path()
        except BridgectlError as error:
            raise BridgectlError(
                f"{error} The signature of {image} cannot be checked without it. Fix that and re-run {rerun}, "
                f"or pass --skip-signature to go ahead without checking. The command it runs is:\n"
                f"{cosign_command(image, identity)}"
            ) from None


def verify_signature(image, identity, skip=False, required=False, rerun="the command", subscription=None):
    """cosign verify against the customer's copy: required whenever the signing identity is known.

    For a copy in your Azure registry, bridgectl signs cosign in itself (registry_login) with the caller's identity;
    Quovy's registry is read anonymously.
    """
    require_verifiable(image, identity, skip, required, rerun)
    if not identity or skip:
        if not identity:
            print(
                f"UNVERIFIED: no signing identity is known for {image}, so its signature was not checked. "
                "Pass --signing-identity <identity from the release notes> to check it here, or run:"
            )
        else:
            print(f"WARNING: --skip-signature was passed, so the signature of {image} was NOT checked. Check it before you deploy:")
        print(cosign_command(image, identity))
        return
    server = release_catalog.login_server(image)
    anonymous = release_catalog.in_source_registry(server)
    azure_registry = release_catalog.in_azure_registry(server) and not anonymous
    if anonymous:
        login = docker_config({})
    elif azure_registry:
        login = registry_login(subscription, server)
    else:
        login = contextlib.nullcontext()
    with login as env:
        output, ok = run_cosign(cosign_verify_args(image, identity), env)
    if not ok:
        if anonymous:
            authentication = (
                f"{server} serves the release without signing in, and bridgectl ran cosign with an empty Docker config, "
                f"so no saved login (yours in ~/.docker included) was sent. An authentication error then means {server} "
                "was not reached directly: check that no proxy or firewall between you and it answers for it (contract.md "
                "Egress lists the hosts). Running the cosign command yourself, sign out of it first with "
                f"'docker logout {server}': a stale login there is refused."
            )
        elif azure_registry:
            authentication = (
                f"bridgectl signed cosign in to {server} with your Azure identity first, so an authentication error "
                "means that identity cannot read the registry (it needs AcrPull)."
            )
        else:
            authentication = f"An authentication error means cosign is not signed in to {server}."
        fail(
            f"cosign could not verify {image}:\n{output}\n{authentication} Fix that and re-run {rerun}. "
            "Any other failure means the copy is not the image Quovy signed; do not deploy it."
        )
    print(f"cosign verified {image} against {identity}.")
