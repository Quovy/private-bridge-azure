"""Azure access. Tests replace run_az and arm_request; nothing else talks to Azure."""

import contextlib
import http.client
import json
import os
import re
import signal
import subprocess
import time
import urllib.error
import urllib.request

from .constants import (
    ARM,
    ARM_ATTEMPTS,
    ARM_TRANSIENT_STATUSES,
    AZ_LONG_COMMANDS,
    AZ_LONG_TIMEOUT_SECONDS,
    AZ_READ_TIMEOUT_SECONDS,
    AZ_TIMEOUT_SECONDS,
)
from .errors import BridgectlError, fail

# az says a resource does not exist in these words; a subscription it cannot find is a wrong selection, not an absence.
NOT_FOUND_RE = re.compile(r"NotFound\b|\(404\)|not found|could not be found|manifest.unknown", re.IGNORECASE)
NO_SUBSCRIPTION_RE = re.compile(r"SubscriptionNotFound|subscription\b.{0,80}\b(could not be|not) found", re.IGNORECASE)
# "The Resource 'x' under resource group 'g' was not found" is a missing resource in a group that exists.
NO_GROUP_RE = re.compile(r"ResourceGroupNotFound|(?<!under )resource group\b.{0,80}\b(could not be|not) found", re.IGNORECASE)
READ_VERBS = {"show", "list", "list-metadata", "get-access-token", "query", "what-if", "logs", "login"}
AZ_CHECKS = (
    "Check that 'az account show' answers with the right subscription (run 'az login' if it does not), "
    "and that the containerapp extension is installed ('az extension add -n containerapp')"
)

ARM_NEXT_STEPS = {
    401: "Your az sign-in has expired: run 'az login', then run the command again.",
    403: "Your account lacks the permission Azure names above: ask for it (Contributor on the resource group covers bridgectl), then run the command again.",
    404: "Azure has no such resource: check the names you passed and that 'az account show' names the right subscription.",
    409: "Another change to it is still in progress: wait a minute, then run the command again.",
    429: "Azure is throttling requests: wait a minute, then run the command again.",
}

# The last change sent to Azure (recorded before it is sent), which the entry point names when an unexpected
# error stops a command.
last_change = None


def record_change(text):
    global last_change
    last_change = text


def az_command(args):
    """The command words of an az call, without its flags: 'containerapp job show'."""
    words = []
    for arg in args:
        if arg.startswith("-"):
            break
        words.append(arg)
    return "az " + " ".join(words)


def is_change(args):
    return not READ_VERBS & set(az_command(args).split())


def run_process(command, timeout, capture=True, env=None):
    """subprocess.run with a time limit, and Ctrl-C, that stop the whole process group.

    az's launcher (Homebrew, Debian) starts python without exec, so killing only the child would
    leave az running a deployment or deletion after bridgectl said it stopped.
    """
    pipe = subprocess.PIPE if capture else None
    with subprocess.Popen(
        command, text=True, stdin=subprocess.DEVNULL, stdout=pipe, stderr=pipe, env=env, start_new_session=True
    ) as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except BaseException:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            raise
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def run_az(args, allow_failure=False):
    """Run `az` with the given arguments and return its stdout."""
    command, change = az_command(args), is_change(args)
    timeout = AZ_LONG_TIMEOUT_SECONDS if command in AZ_LONG_COMMANDS else AZ_TIMEOUT_SECONDS if change else AZ_READ_TIMEOUT_SECONDS
    if change:
        record_change(command)
    try:
        result = run_process(["az", *args], timeout)
    except FileNotFoundError:
        fail(
            "The Azure CLI ('az') is not installed or not on PATH. Install it from "
            "https://learn.microsoft.com/cli/azure/install-azure-cli and run 'az login'."
        )
    except subprocess.TimeoutExpired:
        applied = " It may have applied: check before you change anything by hand." if change else ""
        fail(
            f"'{command}' did not finish within {timeout // 60} minutes and was stopped.{applied} "
            f"{AZ_CHECKS}, check your network, then run the command again."
        )
    if allow_failure:
        if result.returncode:
            return (result.stderr.strip() or result.stdout.strip()), False
        return result.stdout.strip(), True
    if result.returncode:
        fail(az_failure(args, result.stderr.strip() or result.stdout.strip()))
    return result.stdout.strip()


def az_failure(args, detail):
    """What failed, what az said (its first lines) and what to check, for an az call that failed."""
    lines = (detail or "(no detail from az)").splitlines()
    shown = "\n".join(lines[:8]) + ("\n..." if len(lines) > 8 else "")
    return f"Command failed: {az_command(args)}\n{shown}\nFix what az reports above. {AZ_CHECKS}; then run the command again."


def not_found(output):
    output = output or ""
    return bool(NOT_FOUND_RE.search(output)) and not NO_SUBSCRIPTION_RE.search(output)


def az_lookup(args):
    """stdout of an az show command, or None when az says the resource does not exist.

    Any other failure (signed out, no permission, network, a missing extension) stops with az's
    message: taking it for an absence would send the caller down the wrong branch.
    """
    output, ok = run_az(args, allow_failure=True)
    if ok:
        return output
    # A missing group is an absence only when the group is what was looked up.
    if not_found(output) and (az_command(args) == "az group show" or not NO_GROUP_RE.search(output)):
        return None
    fail(az_failure(args, output))


def parse_json(output, args):
    try:
        return json.loads(output)
    except json.JSONDecodeError:
        fail(
            f"'{az_command(args)}' printed output that is not JSON:\n{output[:300]}\n"
            "Update the Azure CLI ('az upgrade'), then run the command again."
        )


def az_json(*args):
    output = run_az([*args, "--only-show-errors", "--output", "json"])
    return parse_json(output, args) if output else None


def subscription_args(subscription):
    return ("--subscription", subscription) if subscription else ()


def access_token(subscription):
    return run_az(
        [
            "account",
            "get-access-token",
            *subscription_args(subscription),
            "--resource",
            f"{ARM}/",
            "--query",
            "accessToken",
            "--output",
            "tsv",
            "--only-show-errors",
        ]
    )


def arm_request(token, method, url, body=None):
    """One Azure Resource Manager call over TLS.

    Used for the bridge key so the value never appears on a command line, in a
    file, or in deployment history, and for the container app update so the
    whole change lands as one revision.
    """
    data = json.dumps(body, separators=(",", ":")).encode() if body is not None else None
    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method=method,
    )
    # At most ARM_ATTEMPTS requests, one timeout retry among them, and a wait of at most 60 s between two.
    path = url.split("?")[0]
    timed_out_once = False
    for attempt in range(ARM_ATTEMPTS):
        last = attempt == ARM_ATTEMPTS - 1
        if method != "GET" and not path.endswith("/listSecrets"):
            record_change(f"{method} {path.removeprefix(ARM)}")
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                raw = response.read()
            return json.loads(raw or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            applied = "" if method == "GET" else " The change was accepted, so it applied."
            fail(f"Azure Resource Manager answered the {method} with a body that is not JSON.{applied} Run the command again.")
        except urllib.error.HTTPError as error:
            raw = error.read().decode(errors="replace")
            # A write refused with 429 was not processed; one that hit a 5xx may have applied.
            retry = error.code == 429 or (method == "GET" and error.code in ARM_TRANSIENT_STATUSES)
            if retry and not last:
                time.sleep(retry_after_seconds(error))
                continue
            raise BridgectlError(
                f"Azure rejected the {method} request ({error.code}): {raw}",
                status=error.code,
                next_step=arm_next_step(error.code, method, raw),
            )
        except (OSError, http.client.HTTPException) as error:
            dropped = isinstance(error, (ConnectionError, http.client.HTTPException))
            if not timed_out(error) and not dropped:
                fail(
                    f"HTTPS request to Azure Resource Manager failed: {getattr(error, 'reason', error)}. "
                    "Check your network (and proxy) reaches https://management.azure.com, then run the command again."
                )
            if method == "GET" and not timed_out_once and not last:
                timed_out_once = True
                continue
            reason = "did not answer within 120 seconds" if timed_out(error) else "dropped the connection"
            if method == "GET":
                twice = ", twice" if timed_out_once else ""
                fail(f"Azure Resource Manager {reason}{twice}. Run the command again.")
            fail(
                f"Azure Resource Manager {reason} on the {method}, so the change may "
                "have applied. Run the command again: it is safe to repeat."
            )


def arm_next_step(status, method, detail=""):
    if status == 409 and "deleted" in detail.lower():
        return (
            "A deleted secret of that name is kept for recovery: recover it ('az keyvault secret recover') or purge it "
            "('az keyvault secret purge'), then run the command again."
        )
    if status in ARM_NEXT_STEPS:
        return ARM_NEXT_STEPS[status]
    if status >= 500:
        applied = ", and the change may have applied: check 'bridgectl.py status'" if method != "GET" else ": wait a minute"
        return f"A fault on Azure's side{applied}, then run the command again."
    return "Fix what Azure reports above, then run the command again."


def retry_after_seconds(error):
    value = ((error.headers or {}).get("Retry-After") or "").strip()
    return min(int(value), 60) if value.isdigit() else 5


def timed_out(error):
    # A read timeout raises TimeoutError itself; a connect timeout wraps it in URLError.
    return isinstance(error, TimeoutError) or isinstance(getattr(error, "reason", None), TimeoutError)
