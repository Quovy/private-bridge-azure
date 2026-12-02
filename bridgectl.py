#!/usr/bin/env python3
"""Operate a Quovy Private Bridge installed in Azure. Standard library only.

Every command discovers the installation by querying Azure for the container app
tagged workload=quovy-private-bridge. Nothing is cached on this machine, so any
administrator with the right Azure role can run these commands from any Cloud
Shell or workstation.
"""

import sys
from pathlib import Path

if sys.version_info < (3, 12):  # noqa: UP036 (ruff assumes 3.12; this catches the interpreters that are not)
    sys.exit(
        f"The bridge tools need Python 3.12 or newer, and this is Python {sys.version_info[0]}.{sys.version_info[1]}. "
        "Run them in Azure Cloud Shell, or install Python 3.12 and run them with python3.12."
    )

# The package beside this file holds the commands; -P and PYTHONSAFEPATH leave the script's directory off sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bridgectl_lib.azure import (
    az_failure,
    az_json,
    not_found,
    run_az,
    subscription_args,
)
from bridgectl_lib.cli import main, run
from bridgectl_lib.constants import WORKLOAD_TAG
from bridgectl_lib.discovery import installation
from bridgectl_lib.errors import BridgectlError, fail

# tools/connect_targets.py imports these from bridgectl, and its tests patch installation here.
__all__ = [
    "WORKLOAD_TAG", "BridgectlError", "az_failure", "az_json", "fail", "installation", "not_found", "run", "run_az",
    "subscription_args",
]

if __name__ == "__main__":
    sys.exit(run(main))
