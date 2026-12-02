"""Refuse a value left as a placeholder from the instructions, before anything reaches Azure."""

from .errors import UsageError

# Bare names the in-app install page printed before it wrapped placeholders in angle brackets.
LEGACY_NAMES = frozenset({"VNET_RESOURCE_ID", "SUBNET_CIDR", "REGISTRY_NAME", "RESOURCE_GROUP", "REGION"})


def is_placeholder(value):
    text = value.strip()
    return (len(text) > 2 and text.startswith("<") and text.endswith(">")) or text in LEGACY_NAMES


def refuse(pairs):
    """Stop naming every (option, value) pair whose value is a placeholder."""
    found = [
        f"{name}: '{value}' is a placeholder from the instructions; replace it with your value."
        for name, value in pairs
        if isinstance(value, str) and is_placeholder(value)
    ]
    if found:
        raise UsageError("\n".join(found))


def option_name(action):
    longs = [option for option in action.option_strings if option.startswith("--")]
    return (longs or action.option_strings or [action.dest])[0]


def refuse_in_args(subparser, args):
    refuse((option_name(action), getattr(args, action.dest, None)) for action in subparser._actions)
