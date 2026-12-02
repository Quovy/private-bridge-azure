"""The one error type every command raises to stop with a message."""

class BridgectlError(Exception):
    """next_step is a generic hint the entry point prints after the message; a caller that knows better replaces it."""

    exit_code = 1

    def __init__(self, message, status=None, next_step=None):
        super().__init__(message)
        self.status = status
        self.next_step = next_step


class UsageError(BridgectlError):
    """A value the command cannot use as given; exits with argparse's usage-error code."""

    exit_code = 2


def fail(message):
    raise BridgectlError(message)


def read_section(what, read):
    """(read(), None), or (None, the unreadable line) when it stops with a BridgectlError."""
    try:
        return read(), None
    except BridgectlError as error:
        return None, unreadable(what, error)


def unreadable(what, error):
    """One line for a section of a report that could not be read, so the rest of it still prints."""
    # Two lines: an az failure names the command on the first and az's reason on the second.
    lines = [line.strip() for line in str(error).splitlines() if line.strip()][:2]
    cause = "; ".join(lines) or type(error).__name__
    return f"could not read {what} ({cause}); run the command again, and check 'az account show' if it repeats"
