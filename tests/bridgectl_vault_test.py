"""Unit tests for bridgectl_lib/vault.py with every Azure call stubbed."""

import unittest
from unittest import mock

from bridgectl_fakes import SUBSCRIPTION
from bridgectl_names import bridgectl

from bridgectl_lib import azure

RECORD = {"subscriptionId": SUBSCRIPTION, "resourceGroup": "rg-bridge"}
VERSIONED = {"properties": {"secretUriWithVersion": "https://quovy-bridge-abc123.vault.azure.net/secrets/s/v123"}}


class StoreSecretTest(unittest.TestCase):
    def store(self, response):
        with mock.patch.object(azure, "arm_request", return_value=response) as request:
            version = bridgectl.store_secret(
                "token", RECORD, "quovy-bridge-abc123", "quovy-bridge-datadog-api-key", "secret-value", "Datadog API key",
                "bridgectl.py set-datadog-key --reuse",
            )
        return version, request

    def test_it_puts_the_value_in_the_installation_vault_and_returns_the_new_version(self):
        version, request = self.store(VERSIONED)
        self.assertEqual(version, "v123")
        request.assert_called_once_with(
            "token",
            "PUT",
            bridgectl.secret_url(RECORD, "quovy-bridge-abc123", "quovy-bridge-datadog-api-key"),
            bridgectl.store_secret_body("secret-value", "Datadog API key"),
        )

    def test_the_url_names_the_secret_in_the_record_resource_group(self):
        _, request = self.store(VERSIONED)
        url = request.call_args.args[2]
        self.assertIn(f"/subscriptions/{SUBSCRIPTION}/resourceGroups/rg-bridge/providers/Microsoft.KeyVault/vaults/quovy-bridge-abc123/secrets/quovy-bridge-datadog-api-key?", url)

    def test_the_secret_carries_the_workload_tag_so_uninstall_and_status_find_it(self):
        _, request = self.store(VERSIONED)
        self.assertEqual(request.call_args.args[3]["tags"], {"workload": bridgectl.WORKLOAD_TAG})

    def test_a_put_answered_without_a_version_names_the_command_that_re_attaches_it(self):
        # The value is stored; the admin re-attaches it with --reuse rather than pasting it again.
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.store({"properties": {}})
        self.assertIn("Run 'bridgectl.py set-datadog-key --reuse' to attach it", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
