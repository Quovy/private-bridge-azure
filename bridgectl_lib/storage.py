"""grant-storage."""

from . import azure, discovery
from .constants import (
    SMB_SHARE_ROLE,
    STORAGE_ROLES,
)
from .errors import fail


def identity_principal_id(record):
    if not record["identityPrincipalId"]:
        fail(f"The container app {record['name']} has no user-assigned identity. Redeploy the release template.")
    return record["identityPrincipalId"]


def storage_account_id(subscription, account):
    output = azure.az_lookup(
        [
            "storage",
            "account",
            "show",
            *azure.subscription_args(subscription),
            "--name",
            account,
            "--query",
            "id",
            "--only-show-errors",
            "--output",
            "tsv",
        ]
    )
    if not output:
        fail(
            f"No storage account named '{account}' is visible in the current subscription. "
            "Pass the account name (not its URL) and check 'az account show'."
        )
    return output


def cmd_grant_storage(args):
    if bool(args.share) == bool(args.container):
        fail("Pass exactly one of --share <share> (Azure Files) or --container <container> (blob storage).")
    if args.write and not args.share:
        fail("--write applies to a file share only. Pass --share <share> --write.")
    record = discovery.installation(args.subscription, args.resource_group)
    principal = identity_principal_id(record)
    account_id = storage_account_id(args.subscription, args.account)
    if args.container:
        role = STORAGE_ROLES["container"]
        scope = f"{account_id}/blobServices/default/containers/{args.container}"
        note = f"on container {args.container} only"
    else:
        role = STORAGE_ROLES["share_write" if args.write else "share"]
        scope = account_id
        note = (
            f"on the whole account {args.account}: Azure does not take a role assignment on a "
            f"single file share, so this is the narrowest scope that covers share {args.share}"
        )
    if role_assignment_ids(args.subscription, principal, role, scope):
        print(f"The bridge identity already holds '{role}' {note}. Nothing changed.")
        return
    create_role_assignment(args.subscription, principal, role, scope)
    print(f"Granted '{role}' to the bridge identity {note}. Role assignments take a few minutes to apply.")
    if args.write:
        print(
            "The role bypasses the shares' NTFS ACLs and covers the whole account: the bridge can read, "
            f"write and delete every file in every share of {args.account}, whatever the file and folder "
            "permissions say. Which paths Quovy writes to is limited by the integration's path policy in "
            "Quovy, not by Azure. Use a storage account that holds only the shares Quovy should write to."
        )
    elif args.share:
        print(
            "The role is read-only, but it bypasses the share's NTFS ACLs: the bridge can read every "
            f"file in every share of {args.account}, whatever the file and folder permissions say."
        )
    if args.share and role_assignment_ids(args.subscription, principal, SMB_SHARE_ROLE, scope):
        print(
            f"Upgraded: the bridge identity held only '{SMB_SHARE_ROLE}', which covers SMB mounts, not "
            f"the REST calls the bridge makes. It is left in place and the bridge does not use it; remove it with\n"
            f"  az role assignment delete --assignee {principal} --role '{SMB_SHARE_ROLE}' --scope {scope}"
        )


def create_role_assignment(subscription, principal, role, scope):
    azure.run_az(
        [
            "role",
            "assignment",
            "create",
            *azure.subscription_args(subscription),
            "--assignee-object-id",
            principal,
            "--assignee-principal-type",
            "ServicePrincipal",
            "--role",
            role,
            "--scope",
            scope,
            "--only-show-errors",
            "--output",
            "none",
        ]
    )


def role_assignment_ids(subscription, principal, role, scope):
    return azure.az_json(
        "role",
        "assignment",
        "list",
        *azure.subscription_args(subscription),
        "--assignee",
        principal,
        "--role",
        role,
        "--scope",
        scope,
        "--query",
        "[].id",
    ) or []
