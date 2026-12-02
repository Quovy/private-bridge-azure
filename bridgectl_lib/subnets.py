"""Free address ranges for the bridge and vault subnets inside an existing virtual network."""

import ipaddress

from . import azure
from .errors import fail

BRIDGE_PREFIX_LENGTH = 27
VAULT_PREFIX_LENGTH = 28


def read_network(vnet_id):
    """The network's address space and the ranges its subnets already hold, as az returns them."""
    network = azure.az_json("network", "vnet", "show", "--ids", vnet_id)
    if not network:
        fail(f"Could not read the virtual network {vnet_id}. Check the id with 'az network vnet list --output table'.")
    used = []
    for subnet in network.get("subnets") or []:
        used += subnet.get("addressPrefixes") or ([subnet["addressPrefix"]] if subnet.get("addressPrefix") else [])
    return (network.get("addressSpace") or {}).get("addressPrefixes") or [], used


def free_ranges(address_prefixes, used, prefix_lengths):
    """The first free range of each length, in order, overlapping no used range and no earlier pick.

    Returns None when the address space has no room for one of them.
    """
    taken = [ipaddress.ip_network(prefix) for prefix in used]
    picks = []
    for prefix_length in prefix_lengths:
        pick = first_free(address_prefixes, taken + picks, prefix_length)
        if pick is None:
            return None
        picks.append(pick)
    return [str(pick) for pick in picks]


def first_free(address_prefixes, taken, prefix_length):
    spans = sorted((int(t.network_address), int(t.broadcast_address)) for t in taken if t.version == 4)
    step = 2 ** (32 - prefix_length)
    for prefix in address_prefixes:
        space = ipaddress.ip_network(prefix, strict=False)
        if space.version != 4 or space.prefixlen > prefix_length:
            continue
        cursor, end = int(space.network_address), int(space.broadcast_address)
        while cursor + step - 1 <= end:
            hit = next(((low, high) for low, high in spans if low <= cursor + step - 1 and high >= cursor), None)
            if hit is None:
                return ipaddress.ip_network((cursor, prefix_length))
            # Skip to the first block of this size after the taken range.
            cursor = (hit[1] // step + 1) * step
    return None


def allocate(vnet_id, bridge_subnet=None):
    """The bridge /27 (unless given) and the vault /28 inside the network, both free today."""
    if bridge_subnet:
        try:
            ipaddress.ip_network(bridge_subnet)
        except ValueError:
            fail(f"--subnet {bridge_subnet} is not an address range such as 10.0.250.0/{BRIDGE_PREFIX_LENGTH}.")
    address_prefixes, used = read_network(vnet_id)
    given = [bridge_subnet] if bridge_subnet else []
    lengths = [BRIDGE_PREFIX_LENGTH, VAULT_PREFIX_LENGTH][len(given) :]
    picks = free_ranges(address_prefixes, used + given, lengths)
    if picks is None:
        fail(
            f"No free /{BRIDGE_PREFIX_LENGTH} and /{VAULT_PREFIX_LENGTH} are left in {vnet_id} "
            f"(address space {', '.join(address_prefixes) or 'none'}; {len(used)} subnets). Add an address "
            "range to the network, or pass --vnet with a network that has room."
        )
    return given + picks
