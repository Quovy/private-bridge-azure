"""releases.json, and the image references its entries pin."""

import http.client
import json
import os
import urllib.error
import urllib.request
from pathlib import Path

from . import constants
from .constants import (
    DIGEST_RE,
    IMAGE_RE,
    IMAGE_REPOSITORY,
    RAW_BASE,
    RELEASES_REPOSITORY,
    SOURCE_REGISTRY,
)
from .errors import BridgectlError, fail


def image_digest(image):
    return image.split("@", 1)[1] if "@" in image else image


def login_server(reference):
    return reference.split("/", 1)[0]


def in_source_registry(reference):
    """Whether an image or repository reference is in Quovy's registry, which serves pulls anonymously."""
    return login_server(reference) == SOURCE_REGISTRY


def in_azure_registry(reference):
    """Whether an image or repository reference is in an Azure Container Registry: yours, or Quovy's own."""
    return login_server(reference).endswith(".azurecr.io")


def registry_name(reference):
    """Registry name from a login server, image or repository reference."""
    return reference.split(".", 1)[0]


# While the repository is private, a customer gets new releases as the zip Quovy sends, not from GitHub.
FROM_ZIP = (
    "from the newest release zip Quovy sent, with --releases-file releases.json (the zip you installed from lists "
    "releases only up to its own)"
)


def zip_first(token):
    tail = "or fix GITHUB_TOKEN" if token else "with access to the repository, set GITHUB_TOKEN instead"
    return f"Run the command {FROM_ZIP}; {tail}."


def fetch_text(url, missing=None):
    """The text at url on GitHub; missing() explains a 404 beyond the private-repository case."""
    headers = {"Accept": "text/plain, application/json"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    fallback = f"or run it {FROM_ZIP}"
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read().decode()
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            if constants.RELEASES_REPOSITORY_PUBLIC:
                cause = (
                    "it refused the GITHUB_TOKEN set here: check it has not expired, or unset it"
                    if token
                    else "that is GitHub's hourly limit for requests without a token: wait, or set GITHUB_TOKEN"
                )
                fail(f"GitHub answered {error.code} for {url}: {cause}. Run the command again, {fallback}.")
            refused = "refused the GITHUB_TOKEN set here: check it has not expired and can read" if token else "needs a token to read"
            fail(
                f"GitHub answered {error.code} for {url}: it {refused} {RELEASES_REPOSITORY} while that repository is "
                f"private (a 403 can also be GitHub's hourly limit for requests without a token). {zip_first(token)}"
            )
        if error.code == 404:
            # Without a token a private repository answers 404 for a release that exists, so that comes first.
            private = not token and not constants.RELEASES_REPOSITORY_PUBLIC
            hints = [f"While {RELEASES_REPOSITORY} is private GitHub answers 404 without GITHUB_TOKEN. {zip_first(token)}"] if private else []
            if missing:
                hints.append(("Otherwise: " if hints else "") + missing())
            fail(" ".join([f"GitHub has nothing at {url}.", *hints] if hints else [f"GitHub has nothing at {url}. Run the command again, {fallback}."]))
        if error.code >= 500:
            fail(f"GitHub answered {error.code} for {url}, a fault on its side. Wait a few minutes and run the command again, {fallback}.")
        fail(f"GitHub answered {error.code} for {url}. Run the command again, {fallback}.")
    except (OSError, http.client.HTTPException) as error:
        fail(f"Could not read {url}: {getattr(error, 'reason', error)}. Check your network reaches GitHub and run the command again, {fallback}.")
    except UnicodeDecodeError:
        fail(f"{url} is not text, so it is not releases.json. Run the command {FROM_ZIP}.")


def missing_version(version, given=True):
    """A 404 for a version's releases.json, with the releases this copy's releases.json lists."""
    try:
        known = f" (this copy knows {', '.join(sorted(r.get('version', '?') for r in local_releases()))})"
    except BridgectlError:
        known = ""
    fix = "check --version" if given else "main's VERSION names an unpublished release; pass --version or --releases-file"
    return f"Installer release {version} is not published{known}: {fix}."


def parse_version(text):
    parts = text.split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        fail(f"'{text}' is not a release version. Use the form X.Y.Z, such as 0.1.0.")
    return tuple(int(part) for part in parts)


def read_releases_file(path):
    try:
        releases = json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError) as error:
        fail(
            f"Could not read {path} as releases.json: {error}. Pass --releases-file the releases.json inside the "
            "newest release zip Quovy sent."
        )
    return checked_releases(releases, path)


def checked_releases(releases, source):
    if not isinstance(releases, list) or not releases or not all(isinstance(r, dict) for r in releases):
        fail(f"releases.json from {source} lists no releases. Use the releases.json inside the newest release zip Quovy sent.")
    return releases


def local_releases():
    """The releases.json shipped beside bridgectl.py: this copy's own release and the earlier Quovy-signed ones."""
    return read_releases_file(constants.RELEASES_PATH)


def own_version():
    return constants.VERSION_PATH.read_text().strip()


def local_release(version):
    """The entry for an installer version in this copy's releases.json, or None."""
    return release_for_version(local_releases(), version)


def load_releases(args):
    """releases.json from --releases-file, else from GitHub at the tag of --version or of main's VERSION."""
    if args.releases_file:
        return read_releases_file(args.releases_file)
    return remote_releases(args.version)


def remote_releases(version=None):
    given = bool(version)
    version = version or fetch_text(f"{RAW_BASE}/main/VERSION").strip()
    parse_version(version)
    url = f"{RAW_BASE}/v{version}/releases.json"
    print(f"Reading releases.json of installer {version} from {url}.")
    try:
        releases = json.loads(fetch_text(url, lambda: missing_version(version, given)))
    except json.JSONDecodeError as error:
        fail(f"{url} is not valid releases.json: {error}. Run the command {FROM_ZIP}.")
    return checked_releases(releases, url)


def releases_listing(digest, releases_file=None):
    """releases.json for a question about digest: --releases-file when given, else this copy's
    file when it lists digest (no network, so it works from a zip), else GitHub's newest."""
    if releases_file:
        return read_releases_file(releases_file)
    local = local_releases()
    if release_for_digest(local, digest) is not None:
        return local
    return remote_releases()


def listed_release(digest, releases_file=None):
    return release_for_digest(releases_listing(digest, releases_file), digest)


def release_for_digest(releases, digest):
    return next((r for r in releases if image_digest(r.get("image", "")) == digest), None)


def release_for_version(releases, version):
    return next((r for r in releases if r.get("version") == version), None)


def pick_release(releases, version):
    if version:
        parse_version(version)
        release = release_for_version(releases, version)
        if release is None:
            known = ", ".join(sorted(r.get("version", "?") for r in releases))
            fail(f"releases.json has no release {version}. It lists: {known}. Pass one of those with --version.")
        return release
    return max(releases, key=lambda r: parse_version(r.get("version", "")))


def release_digest(release):
    image = release.get("image", "")
    digest = image_digest(image)
    if not DIGEST_RE.match(digest):
        fail(f"Release {release.get('version', '?')} pins no digest ('{image}'). Report this to Quovy.")
    return digest


def recognised_repository(image):
    match = IMAGE_RE.match(image)
    if not match:
        fail(
            f"The installed image '{image}' is not a {IMAGE_REPOSITORY} reference in an Azure "
            "Container Registry or ghcr.io, so upgrade cannot tell where to pull from. Redeploy "
            "the release template with containerImage set to your registry's copy."
        )
    return match.group("repository")
