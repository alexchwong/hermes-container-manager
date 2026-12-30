"""ADP-AC10 checks the shipped main interface and its command entry points."""
import ast
from pathlib import Path
import re
import runpy
import unittest


ROOT = Path(__file__).resolve().parents[1]
OLD_PAGE = {"hcm/index.html", "hcm/app.js", "hcm/style.css", "hcm/assignments.js"}
PRIVATE_INPUT = {
    ("hcm/privilege.py", "run"): {
        "input('Press Enter to close this window.')",
        "input(f'Absolute path to backup key {key_id} (Enter cancels): ')",
        "input('Absolute path to the trusted portable ZIP: ')",
        "input('New private ZIP destination (absolute path): ')",
        "input('New private ZIP destination (absolute path, Enter cancels): ')",
    },
    ("hcm/managed_service.py", "assignment_input"): {"getpass(prompt)"},
    ("hcm/managed_service.py", "ask_token"): {"assignment_input('Dedicated vendor API token: ')"},
    ("hcm/managed_service.py", "pair_helper"): {"getpass('Windows helper pairing code: ')"},
}
PIPE_READ = {
    "hcm/agents.py": "__import__('sys').stdin.readline()",
    "hcm/cloud_boundary.py": r'if sys.stdin.readline() != "go\n": raise SystemExit(1)',
}
WINDOWS_INPUT = {
    "if ([Console]::ReadKey($true).KeyChar -notin @('Y','y')) { throw 'Cancelled.' }",
    "if ([Console]::ReadKey($true).KeyChar -notin @('D','d')) { throw 'Cancelled.' }",
    "if ([Console]::In.ReadLine() -cne 'yes') { Write-Host 'Nothing was confirmed. Close the programs you do not recognise and open this window again.'; return }",
    "if ([Console]::KeyAvailable -and [Console]::ReadKey($true).KeyChar -in @('y', 'Y')) {",
    "[void][Console]::In.ReadLine()",
    "[void](Read-Host 'Press Enter to close this window')",
}
TTY_READ = re.compile(r"""(?:\b(?:input|getpass)\s*\(|\.stdin\s*\.\s*read(?:line|lines)?\s*\()""")
APPROVAL = r"\b(?:approval(?:Word|Text)|confirmation(?:Word|Text)?|typed(?:Word|Approval|Confirmation)?|answer)\b"
JS_WORD = r"""['"](?:approve|confirm|delete|disable|reviewed|remove|restore|migrate|recheck|yes|cancel)['"]"""
JS_FIELD = (
    r"(?:"
    + APPROVAL
    + r"|\.value(?:\s*\.\s*(?:trim|toLowerCase|toUpperCase)\(\))*)"
)
JS_COMPARE = re.compile(rf"{JS_FIELD}\s*[!=]==?\s*{JS_WORD}|{JS_WORD}\s*[!=]==?\s*{JS_FIELD}", re.IGNORECASE)


JS_APPROVAL_CHECK = re.compile(
    r"""\.value(?:\s*\.\s*(?:trim|toLowerCase|toUpperCase)\(\))*\s*[!=]==?\s*(?:phrase|pending\.name)\b"""
    r"""|\b(?:phrase|pending\.name)\s*[!=]==?\s*[\w.]+\.value\b"""
    r"""|\b(?:if|while)\s*\([^\n]*\bconsent\s*&&\s*!\s*[\w.]+\.checked"""
)


class PythonGates(ast.NodeVisitor):
    def __init__(self, filename):
        self.filename = filename
        self.function = ""
        self.gates = []

    def visit_FunctionDef(self, node):
        outer, self.function = self.function, node.name
        self.generic_visit(node)
        self.function = outer

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Call(self, node):
        name = ast.unparse(node.func)
        if (name.rsplit(".", 1)[-1] in {"input", "getpass", "assignment_input"}
                or re.fullmatch(r"(?:sys\.)?stdin\.(?:read|readline|readlines)", name)):
            if ast.unparse(node) not in PRIVATE_INPUT.get((self.filename, self.function), ()):
                self.gates.append(node.lineno)
        if (name in {"open", "io.open", "builtins.open"} and node.args
                and isinstance(node.args[0], ast.Constant) and node.args[0].value == "/dev/tty"):
            mode = node.args[1] if len(node.args) > 1 else next(
                (kw.value for kw in node.keywords if kw.arg == "mode"), ast.Constant("r"))
            if not isinstance(mode, ast.Constant) or mode.value not in {"w", "a", "wb", "ab"}:
                self.gates.append(node.lineno)
        self.generic_visit(node)

    def visit_Compare(self, node):
        operands = [node.left, *node.comparators]
        if any(
            (isinstance(part, ast.Call) and isinstance(part.func, ast.Attribute)
             and part.func.attr == "get" and part.args and isinstance(part.args[0], ast.Constant)
             and part.args[0].value == "confirmation")
            or (isinstance(part, ast.Subscript) and isinstance(part.slice, ast.Constant)
                and part.slice.value == "confirmation")
            for part in operands
        ):
            self.gates.append(node.lineno)
        if (any(isinstance(part, ast.Constant) and isinstance(part.value, str)
                and re.fullmatch(JS_WORD, repr(part.value), re.IGNORECASE) for part in operands)
                and any(re.search(APPROVAL, ast.unparse(part), re.IGNORECASE) for part in operands
                        if not isinstance(part, ast.Constant))):
            self.gates.append(node.lineno)
        self.generic_visit(node)

    def visit_Constant(self, node):
        if isinstance(node.value, str) and "\n" in node.value:
            text = node.value
            pipe = PIPE_READ.get(self.filename)
            if pipe is not None:
                text = text.replace(pipe, "", 1)
            if TTY_READ.search(text):
                self.gates.append(node.lineno)


def unexpected_gates(filename, source):
    if filename.endswith(".py"):
        detector = PythonGates(filename)
        detector.visit(ast.parse(source))
        return detector.gates
    if filename.endswith(".js"):
        matches = [*JS_COMPARE.finditer(source), *JS_APPROVAL_CHECK.finditer(source), *re.finditer(r"\b(?:confirm|prompt)\s*\(", source)]
        return [source.count("\n", 0, match.start()) + 1 for match in matches]
    if filename.endswith(".ps1"):
        return [number for number, line in enumerate(source.splitlines(), 1)
                if re.search(r"Read-Host|\[Console\]::(?:In\.)?Read(?:Key|Line)\(", line, re.I)
                and line.strip() not in WINDOWS_INPUT]
    if filename == "hermes-config-manager":
        return [number for number, line in enumerate(source.splitlines(), 1)
                if re.search(r"(?:^|[;&|])\s*read\s", line)]
    return []


class ApprovalGateTest(unittest.TestCase):
    def test_shipped_main_entry_has_only_specified_interactive_reads(self):
        files = runpy.run_path(str(ROOT / "tools/build-zip.py"))["MANIFEST"]
        unexpected = {}
        for name in files:
            if name in OLD_PAGE or name.endswith(".png"):
                continue
            lines = unexpected_gates(name, (ROOT / name).read_text())
            if lines:
                unexpected[name] = lines
        self.assertEqual(unexpected, {})

    def test_reintroduced_word_is_detected(self):
        self.assertTrue(unexpected_gates("hcm/managed_service.py", "if input('Type approve: ') != 'approve': pass"))
        self.assertTrue(unexpected_gates("hcm/server.py", "if request.get('confirmation') != 'reviewed': pass"))
        self.assertTrue(unexpected_gates("hcm/manager.js", "if (box.value.trim().toUpperCase() !== 'DELETE') return;"))

    def test_baseline_gate_forms_are_detected(self):
        examples = {
            "hcm/managed_service.py": [
                'with open("/dev/tty", "w") as out, open("/dev/tty", encoding="utf-8") as terminal:\n    choice = terminal.readline()',
                'answer = getpass("Trusted SHA-256: ")',
                'if input("Type approve: ") != "approve": pass',
            ],
            "hcm/server.py": [
                'if request.get("confirmation") != "cloud-online": pass',
                'if request.get("confirmation") != "REVIEWED": pass',
                'if request.get("confirmation") != confirmation: pass',
            ],
            "hcm/manager.js": [
                'if (pending.request.action === "delete" && dialog.querySelector("input").value !== pending.name) throw Error();',
                'if ((phrase && input.value !== phrase) || (consent && !input.checked)) throw Error();',
                'if (window.confirm("Remove unused packages?")) submit();',
            ],
        }
        for filename, forms in examples.items():
            for form in forms:
                with self.subTest(filename=filename, form=form):
                    self.assertTrue(unexpected_gates(filename, form))

    def test_nonapproval_fields_and_terminal_output_are_allowed(self):
        self.assertFalse(unexpected_gates("hcm/manager.js", "if (select.value !== name) return;"))
        self.assertFalse(unexpected_gates("hcm/managed_service.py",
                                         'with open("/dev/tty", "w") as terminal:\n    print("message", file=terminal)'))

    def test_data_pipe_kept_input_and_normal_wording_are_allowed(self):
        self.assertFalse(unexpected_gates("hcm/cloud_boundary.py", 'MESSAGE = r"""\n' + PIPE_READ["hcm/cloud_boundary.py"] + '\n"""'))
        self.assertFalse(unexpected_gates("hcm/managed_service.py",
                                         "def pair_helper():\n    return getpass('Windows helper pairing code: ')"))
        self.assertFalse(unexpected_gates("hcm/manager.js", 'notice("Read the confirmation");'))
