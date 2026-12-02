"""The release import job: status and set-pull-token."""

import datetime

from . import azure, discovery, images, prompts, release_catalog, vault
from .constants import (
    ARM,
    CONTAINERAPP_API_VERSION,
    DIGEST_RE,
    EXPIRY_RE,
    IMPORT_CONTAINER_NAME,
    IMPORT_JOB_SUFFIX,
    IMPORT_REPOSITORY,
    IMPORT_STATE_SECRET_NAME,
    PULL_TOKEN_SECRET_NAME,
    TOKEN_WARN_DAYS,
    WORKLOAD_TAG,
)
from .errors import fail, read_section


def import_job(subscription, record):
    """The release import job the template creates beside the bridge, or None."""
    args = [
        "containerapp",
        "job",
        "show",
        *azure.subscription_args(subscription),
        "--resource-group",
        record["resourceGroup"],
        "--name",
        record["name"] + IMPORT_JOB_SUFFIX,
        "--only-show-errors",
        "--output",
        "json",
    ]
    output = azure.az_lookup(args)
    if not output:
        return None
    job = azure.parse_json(output, args)
    return job if (job.get("tags") or {}).get("workload") == WORKLOAD_TAG else None


def job_container(job):
    containers = job["properties"]["template"]["containers"]
    return next((c for c in containers if c.get("name") == IMPORT_CONTAINER_NAME), containers[0])


def job_env(job, name):
    return next((e.get("value", "") for e in job_container(job).get("env") or [] if e.get("name") == name), "")


def release_import_digest(version):
    """This installer release's job image digest from the local releases.json, or None."""
    digest = release_catalog.image_digest((release_catalog.local_release(version) or {}).get("importImage", ""))
    return digest if DIGEST_RE.match(digest) else None


def refuse_direct_pull(record):
    """An install pulling from Quovy's registry has no copy for the import job to make."""
    if release_catalog.in_source_registry(record["image"]):
        fail(
            f"The bridge image comes from {release_catalog.login_server(record['image'])}; the import job copies releases "
            "into your own Azure Container Registry. This bridge pulls from Quovy's registry, so there is nothing for "
            "the job to do: 'bridgectl.py upgrade' moves it to a new release."
        )


def local_release_import_image(record):
    """This release's job image in the bridge's registry, where the deployment copies it."""
    refuse_direct_pull(record)
    version = release_catalog.own_version()
    digest = release_import_digest(version)
    if digest is None:
        fail(
            f"releases.json in this copy names no release import job image for installer {version}; it ships from 0.4.0. "
            "Run this from the release zip of installer 0.4.0 or later."
        )
    registry = release_catalog.login_server(record["image"])
    if not release_catalog.in_azure_registry(registry):
        fail(
            f"The bridge image comes from {registry}; the import job copies releases into your own Azure Container "
            "Registry, and this is not one. Import the release into your own registry with 'bridgectl.py import-image' "
            "and redeploy with it."
        )
    return f"{registry}/{IMPORT_REPOSITORY}@{digest}"


def read_pull_token(name=None, expiry=None, prompt=None):
    """Token name, password and expiry date as Quovy sent them; the password at a hidden prompt."""
    name = images.read_token_name(name)
    expiry = (expiry or prompts.ask_line("Pull token expiry date Quovy sent (YYYY-MM-DD): ", "--token-expires")).strip()
    if not EXPIRY_RE.match(expiry):
        fail(f"'{expiry}' is not a date as YYYY-MM-DD. Copy the expiry date from Quovy's message.")
    password = images.read_token_password(prompt)
    return name, password, expiry


def expiry_epoch(expiry):
    return int(datetime.datetime.strptime(expiry, "%Y-%m-%d").replace(tzinfo=datetime.UTC).timestamp())


def import_secrets(subscription, record):
    """The vault name, the pull token's metadata (None when absent) and the last run's state tags."""
    vault_name = discovery.vault_for(subscription, record)
    token = azure.access_token(subscription)
    pull = vault.secret_metadata(token, record, vault_name, PULL_TOKEN_SECRET_NAME)
    state = vault.secret_metadata(token, record, vault_name, IMPORT_STATE_SECRET_NAME)
    return vault_name, pull, (state or {}).get("tags") or {}


def token_line(job, vault_name, pull):
    expires = ((pull or {}).get("properties", {}).get("attributes") or {}).get("exp")
    if pull is None:
        return f"no {PULL_TOKEN_SECRET_NAME} in {vault_name}: store one with 'bridgectl.py set-pull-token'"
    if expires is None:
        return f"token {job_env(job, 'PULL_TOKEN_NAME')} has no expiry set; set it with 'bridgectl.py set-pull-token'"
    when = datetime.datetime.fromtimestamp(expires, datetime.UTC)
    days = (when - datetime.datetime.now(datetime.UTC)).days
    note = "EXPIRED: ask Quovy for a new token" if days < 0 else (
        f"expires in {days} days: ask Quovy for a new token" if days < TOKEN_WARN_DAYS else f"{days} days left"
    )
    return f"token {job_env(job, 'PULL_TOKEN_NAME')} expires {when:%Y-%m-%d} ({note})"


def release_import_state(subscription, record):
    """Status lines; a part that cannot be read becomes a line saying so, and the other parts still print."""
    job, problem = read_section("the release import job", lambda: import_job(subscription, record))
    if problem:
        return [problem]
    if job is None:
        if release_catalog.in_source_registry(record["image"]):
            return ["not needed: the bridge pulls from Quovy's registry, so 'bridgectl.py upgrade' is all a new release takes"]
        return ["off: no pull token stored, so new releases are imported by hand (import-image, then upgrade)"]
    mode = (
        "imports each release and moves the bridge onto it"
        if job_env(job, "AUTO_UPGRADE") == "true"
        else "imports each release; 'bridgectl.py upgrade' moves the bridge"
    )
    lines = [f"job {job['name']}, hourly: {mode}"]
    secrets, problem = read_section("the pull token and last run in Key Vault", lambda: import_secrets(subscription, record))
    state = None
    if problem:
        lines.append(problem)
    else:
        vault_name, pull, state = secrets
        lines.append(token_line(job, vault_name, pull))
    if (state or {}).get("result"):
        release = " ".join(x for x in (state.get("version"), (state.get("digest") or "")[:19]) if x)
        failures = f", {state['failures']} failure(s)" if state.get("failures") not in (None, "", "0") else ""
        lines.append(f"last run {state.get('at', '?')}: {state['result']} {release}{failures}")
        if state.get("message"):
            lines.append(f"  {state['message']}")
    executions, problem = read_section(
        "the job's executions",
        lambda: azure.az_json(
            "containerapp",
            "job",
            "execution",
            "list",
            *azure.subscription_args(subscription),
            "--resource-group",
            record["resourceGroup"],
            "--name",
            job["name"],
            "--query",
            "[0].{status:properties.status,start:properties.startTime}",
        ),
    )
    if problem:
        lines.append(problem)
    elif executions:
        lines.append(f"latest execution {executions.get('status', '?')} at {executions.get('start', '?')}")
    elif state == {}:
        lines.append("no run yet: the job runs at 17 minutes past each hour")
    return lines


def cmd_set_pull_token(args):
    record = discovery.installation(args.subscription, args.resource_group)
    job = import_job(args.subscription, record)
    if job is None:
        refuse_direct_pull(record)
        fail(
            f"{record['name']} has no release import job, so nothing would read the token. Add the job with "
            "'bridgectl.py redeploy --pull-token', which stores the token and imports the release."
        )
    name, password, expiry = read_pull_token(args.token_name, args.token_expires)
    vault_name = discovery.vault_for(args.subscription, record)
    token = azure.access_token(args.subscription)
    body = vault.store_secret_body(password, f"Quovy registry pull token {name}")
    body["properties"]["attributes"] = {"exp": expiry_epoch(expiry)}
    retry = vault.rerun(record, args.subscription, f"set-pull-token --token-name {name} --token-expires {expiry}")
    response = azure.arm_request(token, "PUT", vault.secret_url(record, vault_name, PULL_TOKEN_SECRET_NAME), body)
    del body, password
    version = vault.secret_version(response, retry=retry)
    finish = f"{retry} (it asks for the password again; storing it twice is harmless)"
    with vault.after_stored(f"Pull token {name}", vault_name, version, finish):
        # A new token is a fresh start: a release that failed MAX_FAILURES times is retried.
        azure.arm_request(
            token,
            "PUT",
            vault.secret_url(record, vault_name, IMPORT_STATE_SECRET_NAME),
            vault.store_secret_body("{}", "Quovy release import state"),
        )
        # Read again before the PATCH: the job's hourly run or another admin may have changed it while the prompts waited.
        if job_env(job, "PULL_TOKEN_NAME") != name and (job := import_job(args.subscription, record)) is None:
            fail(f"The release import job was removed while this ran; add it back with {vault.rerun(record, args.subscription, 'redeploy --pull-token')}.")
        if job_env(job, "PULL_TOKEN_NAME") != name:
            container = job_container(job)
            env = [dict(e, value=name) if e.get("name") == "PULL_TOKEN_NAME" else e for e in container.get("env") or []]
            containers = [
                discovery.writable_container(dict(c, env=env) if c is container else c)
                for c in job["properties"]["template"]["containers"]
            ]
            azure.arm_request(
                token,
                "PATCH",
                f"{ARM}{job['id']}?api-version={CONTAINERAPP_API_VERSION}",
                {"properties": {"template": {"containers": containers}}},
            )
            print(f"The job {job['name']} now signs in as {name}.")
    print(f"Stored pull token {name} (expires {expiry}) in Key Vault {vault_name} as {PULL_TOKEN_SECRET_NAME}.")
    print("The job uses it from its next run, at 17 minutes past the hour; check it with 'bridgectl.py status'.")
