"""Hidden prompts without a terminal: every secret bridgectl asks for can be piped in."""

import ast
import contextlib
import functools
import getpass
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

from bridgectl_fakes import FakeAzure, container_app, fake_azure, run_main
from bridgectl_names import bridgectl

from bridgectl_lib import prompts

ROOT = Path(__file__).resolve().parents[1]
DATADOG_KEY = "0123456789abcdef" * 2


@contextlib.contextmanager
def no_terminal(stdin_text):
    """No TTY (a `!` shell, a pipe): getpass would fail with termios.error, so it must not be called."""
    with mock.patch.object(prompts, "stdin_is_terminal", return_value=False), mock.patch.object(
        sys, "stdin", io.StringIO(stdin_text)
    ), mock.patch.object(getpass, "getpass", side_effect=AssertionError("getpass called without a terminal")):
        yield


READERS = {
    "set-key": (bridgectl.read_key, "qbr_abc\n", "qbr_abc"),
    "set-datadog-key": (bridgectl.read_datadog_key, DATADOG_KEY + "\n", DATADOG_KEY),
    "set-database-credentials": (
        functools.partial(bridgectl.read_database_login, "mysql://db.internal.example.com:3306"),
        "reader\ns3cret pass\n",
        ("reader", "s3cret pass"),
    ),
    "store-login": (functools.partial(bridgectl.read_login_password, "kv://vault/login"), " spaced pw \n", " spaced pw "),
    "import-image": (bridgectl.read_token_password, "piped-secret\n", "piped-secret"),
}


class HiddenPromptWithoutTerminalTest(unittest.TestCase):
    def test_each_prompt_reads_one_stdin_line_per_answer(self):
        # A password keeps its own spaces; only the line ending is dropped.
        for command, (read, stdin_text, expected) in READERS.items():
            with self.subTest(command=command), no_terminal(stdin_text):
                self.assertEqual(read(), expected)

    def test_each_prompt_names_the_pipe_form_on_an_empty_stdin(self):
        for command, (read, _stdin_text, _expected) in READERS.items():
            with self.subTest(command=command), no_terminal(""), self.assertRaises(bridgectl.BridgectlError) as caught:
                read()
            self.assertIn("no terminal", str(caught.exception))
            self.assertIn("Pipe it in", str(caught.exception))

    def test_set_key_stores_the_piped_key(self):
        # Rehearsal 2026-11-02: set-key under a `!` shell died in getpass before any write.
        fake = FakeAzure([container_app()])
        with fake_azure(fake), no_terminal("qbr_" + "p" * 40 + "\n"):
            run_main(["set-key"])
        method, _url, body = fake.requests[0]
        self.assertEqual(method, "PUT")
        self.assertEqual(body["properties"]["value"], "qbr_" + "p" * 40)


class HiddenPromptGuardTest(unittest.TestCase):
    def test_only_prompts_reads_the_terminal(self):
        # A bare getpass.getpass or input() fails without a terminal; prompts reads stdin instead.
        sources = [*(ROOT / "bridgectl_lib").glob("*.py"), *(ROOT / "tools").glob("*.py"), ROOT / "bridgectl.py"]
        offenders = []
        for path in sorted(sources):
            if path.name == "prompts.py":
                continue
            for node in ast.walk(ast.parse(path.read_text())):
                getpass_import = (isinstance(node, ast.Import) and any(a.name == "getpass" for a in node.names)) or (
                    isinstance(node, ast.ImportFrom) and node.module == "getpass"
                )
                input_call = isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "input"
                if getpass_import or input_call:
                    offenders.append(f"{path.name}:{node.lineno}")
        self.assertEqual(offenders, [], "use prompts.hidden, ask_line or confirm")


if __name__ == "__main__":
    unittest.main()
