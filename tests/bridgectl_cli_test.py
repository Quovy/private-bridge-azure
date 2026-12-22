"""Unit tests for bridgectl_lib/cli.py with every Azure call stubbed."""

import ast
import contextlib
import graphlib
import io
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bridgectl_names import bridgectl

from bridgectl_lib import azure, cli, constants

ROOT = Path(__file__).resolve().parents[1]


class ParserTest(unittest.TestCase):
    def test_every_planned_command_is_wired(self):
        parser = bridgectl.build_parser()
        commands = parser._subparsers._group_actions[0].choices
        self.assertEqual(
            set(commands),
            {"preflight", "install", "list", "status", "set-key", "set-database-credentials", "connect", "connections", "set-datadog-key", "import-image", "allow", "identity-scope", "logs", "upgrade", "rotate", "grant-storage", "grant-secret", "store-login", "smb-login", "redeploy", "set-pull-token", "sentinel", "uninstall"},
        )


class PackageImportTest(unittest.TestCase):
    def test_modules_reach_each_other_through_the_module(self):
        # Tests patch azure.run_az and constants.RELEASES_PATH; a from-import would keep the original.
        for path in sorted((ROOT / "bridgectl_lib").glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text())):
                if not (isinstance(node, ast.ImportFrom) and node.level):
                    continue
                with self.subTest(module=path.name, line=node.lineno):
                    self.assertIn(node.module, (None, "constants", "errors"))
                    if node.module == "constants":
                        paths = [a.name for a in node.names if isinstance(getattr(constants, a.name), Path)]
                        self.assertEqual(paths, [])

    def test_no_module_imports_itself_through_another(self):
        # A cycle imports only because every use is inside a function: one module-level use breaks `import bridgectl`.
        graph = {}
        for path in sorted((ROOT / "bridgectl_lib").glob("*.py")):
            nodes = [n for n in ast.walk(ast.parse(path.read_text())) if isinstance(n, ast.ImportFrom) and n.level]
            graph[path.stem] = {a.name for n in nodes if n.module is None for a in n.names} | {n.module for n in nodes if n.module}
        try:
            graphlib.TopologicalSorter(graph).prepare()
        except graphlib.CycleError as error:
            self.fail(f"bridgectl_lib has an import cycle: {' -> '.join(error.args[1])}")


class SwallowedErrorTest(unittest.TestCase):
    """A failure bridgectl drops silently becomes a wrong answer later, with nothing to say why."""

    BROAD = frozenset({"Exception", "BaseException"})

    def offences(self, tree):
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler):
                names = node.type.elts if isinstance(node.type, ast.Tuple) else [node.type]
                broad = node.type is None or any(isinstance(n, ast.Name) and n.id in self.BROAD for n in names)
                silent = all(isinstance(b, ast.Pass | ast.Continue) or (isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant)) for b in node.body)
                if node.type is None or (broad and silent):
                    yield node.lineno
            suppress = isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "suppress"
            if suppress and any(isinstance(a, ast.Name) and a.id in self.BROAD for a in node.args):
                yield node.lineno

    def test_no_bare_except_and_no_broad_except_that_does_nothing(self):
        files = [ROOT / "bridgectl.py", *sorted((ROOT / "bridgectl_lib").glob("*.py")), *sorted((ROOT / "tools").glob("*.py"))]
        found = {f"{path.relative_to(ROOT)}:{line}" for path in files for line in self.offences(ast.parse(path.read_text()))}
        self.assertEqual(found, set(), "catch the specific error, or let cli.run print it")

    def test_the_check_catches_each_form(self):
        for source in (
            "try:\n    x()\nexcept:\n    raise\n",
            "try:\n    x()\nexcept Exception:\n    pass\n",
            "try:\n    x()\nexcept (ValueError, BaseException):\n    ...\n",
            "with contextlib.suppress(Exception):\n    x()\n",
        ):
            with self.subTest(source=source):
                self.assertTrue(list(self.offences(ast.parse(source))))
        self.assertFalse(list(self.offences(ast.parse("try:\n    x()\nexcept OSError:\n    pass\n"))))


class PythonVersionTest(unittest.TestCase):
    def test_an_older_python_gets_a_message_not_a_traceback(self):
        # A Mac's /usr/bin/python3 is 3.9: the admin should learn what to install, not read a stack trace.
        script = ROOT / "bridgectl.py"
        result = subprocess.run(
            [sys.executable, "-c", f"import runpy, sys; sys.version_info = (3, 9, 6); runpy.run_path({str(script)!r})"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("need Python 3.12 or newer, and this is Python 3.9", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


class EntryPointTest(unittest.TestCase):
    """What a customer sees when a command stops: one 'Stopped:' line with a next step, never a traceback."""

    def run_script(self, script, error, last_change=None, environ=None):
        stderr = io.StringIO()
        main = mock.Mock(side_effect=error)
        with mock.patch.object(cli, "main", main), mock.patch.object(azure, "last_change", last_change), \
                mock.patch.dict(os.environ, environ or {}), mock.patch.object(sys, "argv", [str(script), "status"]), \
                contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as caught:
            runpy.run_path(str(script), run_name="__main__")
        return caught.exception.code, stderr.getvalue()

    def test_an_unexpected_error_prints_one_stopped_line_with_how_to_report_it(self):
        code, stderr = self.run_script(ROOT / "bridgectl.py", KeyError("properties"))
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", stderr)
        self.assertEqual(stderr.count("Stopped:"), 1)
        self.assertIn("KeyError: 'properties'", stderr)
        self.assertIn("No change had been sent to Azure", stderr)
        self.assertIn("BRIDGECTL_DEBUG=1", stderr)

    def test_an_unexpected_error_names_the_last_change_sent(self):
        def change_then_fail(argv):
            azure.record_change("az tag update")
            raise ValueError("bad")

        _, stderr = self.run_script(ROOT / "bridgectl.py", change_then_fail)
        self.assertIn("The last change sent to Azure was az tag update (check whether it completed); nothing after it was sent.", stderr)

    def test_a_change_from_an_earlier_command_is_not_named(self):
        _, stderr = self.run_script(ROOT / "bridgectl.py", ValueError("bad"), last_change="az tag update")
        self.assertIn("No change had been sent to Azure", stderr)

    def test_the_debug_variable_shows_the_traceback_to_report(self):
        with self.assertRaises(KeyError):
            self.run_script(ROOT / "bridgectl.py", KeyError("properties"), environ={"BRIDGECTL_DEBUG": "1"})

    def test_a_bridgectl_error_prints_as_before(self):
        code, stderr = self.run_script(ROOT / "bridgectl.py", bridgectl.BridgectlError("Run set-key first."))
        self.assertEqual((code, stderr), (1, "\nStopped: Run set-key first.\n"))

    def test_a_generic_next_step_prints_after_the_message(self):
        error = bridgectl.BridgectlError("Azure rejected the GET request (401): expired", status=401, next_step="Run 'az login'.")
        code, stderr = self.run_script(ROOT / "bridgectl.py", error)
        self.assertEqual((code, stderr), (1, "\nStopped: Azure rejected the GET request (401): expired\nRun 'az login'.\n"))

    def test_ctrl_c_exits_130(self):
        code, stderr = self.run_script(ROOT / "bridgectl.py", KeyboardInterrupt())
        self.assertEqual((code, stderr), (130, "\nCancelled.\n"))

    def test_connect_targets_stops_the_same_way(self):
        # A target that is not an object fails inside load_targets with an AttributeError, before any az call.
        with tempfile.TemporaryDirectory() as directory:
            targets = Path(directory) / "targets.json"
            targets.write_text("[1]")
            stderr = io.StringIO()
            argv = ["connect_targets.py", "-g", "rg-bridge", "--targets", str(targets)]
            with mock.patch.object(sys, "argv", argv), contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as caught:
                runpy.run_path(str(ROOT / "tools" / "connect_targets.py"), run_name="__main__")
        self.assertEqual(caught.exception.code, 1)
        self.assertNotIn("Traceback", stderr.getvalue())
        self.assertIn("Stopped: an unexpected error stopped the command (AttributeError", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
