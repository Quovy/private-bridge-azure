"""Terminal prompts that also work with stdin piped in."""

import getpass
import sys

from . import placeholders
from .errors import fail


def stdin_is_terminal():
    return sys.stdin.isatty()


def ask_line(question, flag):
    # Without a terminal, input() would take the piped token password as this answer.
    if not stdin_is_terminal():
        fail(f"There is no terminal to ask '{question.strip()}' at; pass {flag}.")
    answer = input(question).strip()
    placeholders.refuse([(flag, answer)])
    return answer


def confirm(expected, prompt):
    if stdin_is_terminal():
        if input(prompt).strip() != expected:
            fail("Cancelled. Nothing was changed.")
        return
    # input() without a terminal raises EOFError on an empty stdin.
    if sys.stdin.readline().strip() != expected:
        fail(
            f"Cancelled. Nothing was changed. There is no terminal to type '{expected}' at, and stdin did "
            f"not hold it. Pipe it in: echo {expected} | python3 bridgectl.py {' '.join(sys.argv[1:])}"
        )


def hidden(question):
    if stdin_is_terminal():
        return getpass.getpass(question)
    # getpass without a terminal fails with termios.error, then EOFError on an empty stdin.
    line = sys.stdin.readline()
    if not line:
        fail(
            f"There is no terminal to answer '{question.strip()}' at, and nothing came on stdin. Nothing was "
            f"changed. Pipe it in, one line per hidden prompt: <command that prints it> | python3 bridgectl.py "
            f"{' '.join(sys.argv[1:])}"
        )
    return line.rstrip("\r\n")


def choose(question, options, flag):
    """A numbered choice between several candidates; returns the chosen index."""
    if not stdin_is_terminal():
        fail(f"There is no terminal to choose {question} at; pass {flag}.")
    print(f"\nMore than one {question} was found:")
    for number, option in enumerate(options, start=1):
        print(f"  {number}. {option}")
    while True:
        answer = input(f"Number of the {question} to use (1-{len(options)}): ").strip()
        if answer.isdigit() and 1 <= int(answer) <= len(options):
            return int(answer) - 1
        print(f"Enter a number between 1 and {len(options)}.")
