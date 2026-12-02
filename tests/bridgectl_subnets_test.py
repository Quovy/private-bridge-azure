"""The subnet allocator: the first free /27 and /28 inside an existing virtual network."""

import unittest
from unittest import mock

from bridgectl_fakes import VNET_ID, FakeAzure, fake_azure
from bridgectl_names import bridgectl

from bridgectl_lib import prompts, subnets


def network(address_prefixes, used):
    return {"addressSpace": {"addressPrefixes": address_prefixes}, "subnets": [{"addressPrefix": prefix} for prefix in used]}


class FreeRangesTest(unittest.TestCase):
    def test_an_empty_network_starts_at_its_first_address(self):
        self.assertEqual(subnets.free_ranges(["10.0.0.0/16"], [], [27, 28]), ["10.0.0.0/27", "10.0.0.32/28"])

    def test_existing_24s_are_skipped_whole(self):
        # The customer's networks usually hold /24 subnets from the start; the bridge goes after them.
        used = ["10.0.0.0/24", "10.0.1.0/24", "10.0.2.0/24"]
        self.assertEqual(subnets.free_ranges(["10.0.0.0/16"], used, [27, 28]), ["10.0.3.0/27", "10.0.3.32/28"])

    def test_a_gap_between_subnets_is_used_when_it_fits(self):
        used = ["10.0.0.0/24", "10.0.1.64/26", "10.0.2.0/24"]
        self.assertEqual(subnets.free_ranges(["10.0.0.0/16"], used, [27, 28]), ["10.0.1.0/27", "10.0.1.32/28"])

    def test_a_gap_too_small_for_the_27_still_takes_the_28(self):
        used = ["10.0.0.0/24", "10.0.1.16/28", "10.0.1.32/27", "10.0.1.64/26", "10.0.1.128/25"]
        self.assertEqual(subnets.free_ranges(["10.0.0.0/16"], used, [27, 28]), ["10.0.2.0/27", "10.0.1.0/28"])

    def test_the_second_address_prefix_is_used_when_the_first_is_full(self):
        used = ["10.0.0.0/24"]
        self.assertEqual(subnets.free_ranges(["10.0.0.0/24", "10.0.8.0/24"], used, [27, 28]), ["10.0.8.0/27", "10.0.8.32/28"])

    def test_a_full_address_space_has_no_range(self):
        self.assertIsNone(subnets.free_ranges(["10.0.0.0/24"], ["10.0.0.0/25", "10.0.0.128/25"], [27, 28]))

    def test_room_for_the_27_but_not_the_28_has_no_range(self):
        self.assertIsNone(subnets.free_ranges(["10.0.0.0/27"], [], [27, 28]))

    def test_ipv6_prefixes_are_left_alone(self):
        self.assertEqual(subnets.free_ranges(["fd00::/56", "10.0.0.0/24"], ["fd00::/64"], [27]), ["10.0.0.0/27"])

    def test_a_space_smaller_than_the_prefix_is_skipped(self):
        self.assertEqual(subnets.free_ranges(["10.0.0.0/28", "10.0.1.0/27"], [], [27]), ["10.0.1.0/27"])


class AllocateTest(unittest.TestCase):
    def allocate(self, vnet, bridge_subnet=None):
        fake = FakeAzure()
        fake.vnet = vnet
        with fake_azure(fake):
            return subnets.allocate(VNET_ID, bridge_subnet), fake

    def test_reads_the_network_by_id_and_picks_both_ranges(self):
        picks, fake = self.allocate(network(["10.0.0.0/16"], ["10.0.0.0/24"]))
        self.assertEqual(picks, ["10.0.1.0/27", "10.0.1.32/28"])
        self.assertEqual(fake.az_calls[0][:5], ["network", "vnet", "show", "--ids", VNET_ID])

    def test_a_given_bridge_subnet_is_kept_and_excluded_from_the_vault_pick(self):
        picks, _ = self.allocate(network(["10.0.0.0/16"], ["10.0.0.0/24"]), "10.0.1.0/27")
        self.assertEqual(picks, ["10.0.1.0/27", "10.0.1.32/28"])

    def test_subnets_with_several_prefixes_count_each_one(self):
        vnet = {"addressSpace": {"addressPrefixes": ["10.0.0.0/23"]}, "subnets": [{"addressPrefixes": ["10.0.0.0/24", "10.0.1.0/25"]}]}
        picks, _ = self.allocate(vnet)
        self.assertEqual(picks, ["10.0.1.128/27", "10.0.1.160/28"])

    def test_no_room_names_the_space_and_the_way_out(self):
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.allocate(network(["10.0.0.0/24"], ["10.0.0.0/24"]))
        message = str(caught.exception)
        self.assertIn(f"No free /27 and /28 are left in {VNET_ID}", message)
        self.assertIn("address space 10.0.0.0/24; 1 subnets", message)
        self.assertIn("Add an address range to the network, or pass --vnet", message)

    def test_an_unreadable_network_names_the_listing_command(self):
        with self.assertRaises(bridgectl.BridgectlError) as caught:
            self.allocate(None)
        self.assertIn(f"Could not read the virtual network {VNET_ID}", str(caught.exception))
        self.assertIn("az network vnet list", str(caught.exception))

    def test_a_malformed_subnet_fails_before_the_network_is_read(self):
        fake = FakeAzure()
        with fake_azure(fake), self.assertRaises(bridgectl.BridgectlError) as caught:
            subnets.allocate(VNET_ID, "10.0.250.0/x")
        self.assertEqual(str(caught.exception), "--subnet 10.0.250.0/x is not an address range such as 10.0.250.0/27.")
        self.assertEqual(fake.az_calls, [])


class ChooseTest(unittest.TestCase):
    def test_without_a_terminal_names_the_flag(self):
        with mock.patch.object(prompts, "stdin_is_terminal", return_value=False), self.assertRaises(bridgectl.BridgectlError) as caught:
            prompts.choose("resource group", ["a", "b"], "--resource-group")
        self.assertEqual(str(caught.exception), "There is no terminal to choose resource group at; pass --resource-group.")

    def test_a_bad_answer_is_asked_again(self):
        with mock.patch.object(prompts, "stdin_is_terminal", return_value=True), mock.patch(
            "builtins.input", side_effect=["0", "three", "3"]
        ) as asked, mock.patch("builtins.print"):
            self.assertEqual(prompts.choose("registry", ["a", "b", "c"], "--registry"), 2)
        self.assertEqual(asked.call_count, 3)
        self.assertEqual(asked.call_args.args[0], "Number of the registry to use (1-3): ")


if __name__ == "__main__":
    unittest.main()
