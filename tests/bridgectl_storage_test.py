"""Unit tests for bridgectl_lib/storage.py with every Azure call stubbed."""

import unittest

from bridgectl_fakes import (
    ACCOUNT_ID,
    AZ_DENIED,
    FakeAzure,
    arg_after,
    az_call,
    container_app,
    fake_azure,
    run_main,
)
from bridgectl_names import bridgectl


class GrantStorageTest(unittest.TestCase):
    def test_container_grant_is_scoped_to_the_container(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake):
            output = run_main(["grant-storage", "--account", "contosofiles", "--container", "claims"])
        create = az_call(fake, "role", "assignment", "create")
        self.assertEqual(arg_after(create, "--role"), "Storage Blob Data Reader")
        self.assertEqual(arg_after(create, "--scope"), f"{ACCOUNT_ID}/blobServices/default/containers/claims")
        self.assertEqual(arg_after(create, "--assignee-object-id"), "principal-id")
        self.assertEqual(arg_after(create, "--assignee-principal-type"), "ServicePrincipal")
        self.assertFalse(any(c[:2] == ["identity", "show"] for c in fake.az_calls), "principal id comes from the list output")
        self.assertIn("on container claims only", output)

    def test_share_grant_falls_back_to_the_account_and_says_why(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake):
            output = run_main(["grant-storage", "--account", "contosofiles", "--share", "inbox"])
        create = az_call(fake, "role", "assignment", "create")
        # FileREST with an OAuth token is refused (403) for the SMB role; only the privileged role reads.
        self.assertEqual(arg_after(create, "--role"), "Storage File Data Privileged Reader")
        self.assertEqual(arg_after(create, "--scope"), ACCOUNT_ID)
        self.assertIn("single file share", output)
        self.assertIn("bypasses the share's NTFS ACLs", output)
        self.assertNotIn("Upgraded", output)

    def test_share_grant_upgrades_an_smb_role_grant(self):
        fake = FakeAzure([container_app()])
        fake.role_assignments = {"Storage File Data SMB Share Reader": ["/assignment/smb"]}
        with fake_azure(fake):
            output = run_main(["grant-storage", "--account", "contosofiles", "--share", "inbox"])
        creates = [c for c in fake.az_calls if c[:3] == ["role", "assignment", "create"]]
        self.assertEqual([arg_after(c, "--role") for c in creates], ["Storage File Data Privileged Reader"])
        self.assertFalse(any(c[:3] == ["role", "assignment", "delete"] for c in fake.az_calls), "the old grant is the customer's to remove")
        self.assertIn("Upgraded: the bridge identity held only 'Storage File Data SMB Share Reader'", output)
        self.assertIn(f"az role assignment delete --assignee principal-id --role 'Storage File Data SMB Share Reader' --scope {ACCOUNT_ID}", output)

    def test_share_grant_with_privileged_role_changes_nothing(self):
        fake = FakeAzure([container_app()])
        fake.role_assignments = {
            "Storage File Data SMB Share Reader": ["/assignment/smb"],
            "Storage File Data Privileged Reader": ["/assignment/privileged"],
        }
        with fake_azure(fake):
            output = run_main(["grant-storage", "--account", "contosofiles", "--share", "inbox"])
        self.assertIn("already holds 'Storage File Data Privileged Reader'", output)
        self.assertFalse(any(c[:3] == ["role", "assignment", "create"] for c in fake.az_calls))

    def test_existing_assignment_is_left_alone(self):
        fake = FakeAzure([container_app()])
        fake.role_assignments = ["/assignment/1"]
        with fake_azure(fake):
            output = run_main(["grant-storage", "--account", "contosofiles", "--container", "claims"])
        self.assertIn("already holds", output)
        self.assertFalse(any(c[:3] == ["role", "assignment", "create"] for c in fake.az_calls))

    def test_exactly_one_target_is_required(self):
        fake = FakeAzure([container_app()])
        for argv in (["--share", "a", "--container", "b"], []):
            with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
                run_main(["grant-storage", "--account", "contosofiles", *argv])
            self.assertIn("exactly one of --share", str(caught.exception))
        self.assertEqual(fake.az_calls, [])

    def test_write_grants_the_contributor_role_on_the_account_and_says_it_is_account_wide(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake):
            output = run_main(["grant-storage", "--account", "contosofiles", "--share", "inbox", "--write"])
        creates = [c for c in fake.az_calls if c[:3] == ["role", "assignment", "create"]]
        # Writing over REST with a managed identity needs the privileged contributor role; Azure has no share scope.
        self.assertEqual([arg_after(c, "--role") for c in creates], ["Storage File Data Privileged Contributor"])
        self.assertEqual(arg_after(creates[0], "--scope"), ACCOUNT_ID)
        self.assertIn("read, write and delete every file in every share of contosofiles", output)
        self.assertIn("path policy in Quovy, not by Azure", output)
        self.assertNotIn("The role is read-only", output)

    def test_write_grant_already_held_changes_nothing(self):
        fake = FakeAzure([container_app()])
        fake.role_assignments = {"Storage File Data Privileged Contributor": ["/assignment/contributor"]}
        with fake_azure(fake):
            output = run_main(["grant-storage", "--account", "contosofiles", "--share", "inbox", "--write"])
        self.assertIn("already holds 'Storage File Data Privileged Contributor'", output)
        self.assertFalse(any(c[:3] == ["role", "assignment", "create"] for c in fake.az_calls))

    def test_reader_grant_does_not_count_as_write_access(self):
        fake = FakeAzure([container_app()])
        fake.role_assignments = {"Storage File Data Privileged Reader": ["/assignment/reader"]}
        with fake_azure(fake):
            run_main(["grant-storage", "--account", "contosofiles", "--share", "inbox", "--write"])
        creates = [c for c in fake.az_calls if c[:3] == ["role", "assignment", "create"]]
        self.assertEqual([arg_after(c, "--role") for c in creates], ["Storage File Data Privileged Contributor"])

    def test_write_is_refused_for_a_blob_container_before_touching_azure(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["grant-storage", "--account", "contosofiles", "--container", "claims", "--write"])
        self.assertIn("--write applies to a file share only", str(caught.exception))
        self.assertEqual(fake.az_calls, [])

    def test_an_account_az_cannot_read_shows_why_instead_of_calling_it_missing(self):
        fake = FakeAzure([container_app(key_stored=True)])
        fake.storage_account = (AZ_DENIED, False)
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["grant-storage", "--account", "contosofiles", "--container", "claims"])
        self.assertIn("AuthorizationFailed", str(caught.exception))
        self.assertNotIn("No storage account named", str(caught.exception))

    def test_unknown_account_is_explained(self):
        fake = FakeAzure([container_app()])
        fake.storage_account = None
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["grant-storage", "--account", "nosuch", "--container", "claims"])
        self.assertIn("No storage account named 'nosuch'", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
