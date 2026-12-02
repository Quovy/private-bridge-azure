"""Unit tests for bridgectl_lib/discovery.py with every Azure call stubbed."""

import unittest

from bridgectl_fakes import (
    IMAGE_A,
    FakeAzure,
    container_app,
    fake_azure,
    patched_container,
    patches,
    run_main,
)
from bridgectl_names import bridgectl


class DiscoveryTest(unittest.TestCase):
    def test_finds_install_by_tag(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake):
            output = run_main(["list"])
        self.assertIn("rg-bridge", output)
        self.assertIn("not stored", output)
        self.assertIn("sha256:" + "a" * 64, output)

    def test_no_install_explains(self):
        fake = FakeAzure([])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["status"])
        self.assertIn("az account", str(caught.exception))

    def test_two_installs_need_resource_group(self):
        apps = [container_app("rg-one"), container_app("rg-two")]
        fake = FakeAzure(apps, vaults=["quovy-bridge-one", "quovy-bridge-two"])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["set-key"])
        self.assertIn("--resource-group", str(caught.exception))
        self.assertEqual(fake.requests, [])
        with fake_azure(fake):
            run_main(["set-key", "--resource-group", "RG-TWO"])
        self.assertIn("/resourceGroups/rg-two/", fake.requests[0][1])
        self.assertIn("/vaults/quovy-bridge-two/", fake.requests[0][1])

    def test_resource_group_filter_with_no_match(self):
        fake = FakeAzure([container_app("rg-one")])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["list", "-g", "rg-missing"])
        self.assertIn("rg-missing", str(caught.exception))


class ContainerNameTest(unittest.TestCase):
    def test_container_not_named_quovy_bridge_is_refused(self):
        app = container_app()
        app["properties"]["template"]["containers"][0]["name"] = "runner"
        fake = FakeAzure([app])
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            run_main(["list"])
        self.assertIn("quovy-bridge", str(caught.exception))
        self.assertIn("runner", str(caught.exception))

    def test_patch_removes_the_parked_command(self):
        # JSON merge patch keeps keys it does not mention, so the sleep command
        # has to be absent from the restated container, not merely unchanged.
        fake = FakeAzure([container_app()])
        with fake_azure(fake):
            run_main(["set-key"])
        container = patched_container(fake)
        self.assertNotIn("command", container)
        self.assertEqual(container["image"], IMAGE_A)

    def test_patch_clears_the_parked_scale_rule(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake):
            run_main(["set-key"])
        scale = patches(fake)[0][2]["properties"]["template"]["scale"]
        self.assertEqual(scale, {"minReplicas": 2, "maxReplicas": 2, "rules": []})

    def test_patch_restates_container_named_quovy_bridge(self):
        fake = FakeAzure([container_app()])
        with fake_azure(fake):
            run_main(["set-key"])
        containers = patches(fake)[0][2]["properties"]["template"]["containers"]
        self.assertEqual([c["name"] for c in containers], ["quovy-bridge"])


if __name__ == "__main__":
    unittest.main()
