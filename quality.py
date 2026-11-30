"""Check Git-tracked paths and source files for quality violations."""
import ast
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import stat
import subprocess
import unicodedata


TRACKER_ID = re.compile(r"(?<![\w$])[A-Z]{2}[A-Z0-9]*-[0-9]+(?![\w$])", re.ASCII)
PLANNING_ID = re.compile(
    r"(?<![\w$])(?:(?:slice|milestone|phase|sprint|epic|wave|fix|ticket|issue|jira)"
    r"[-_ \t]*[sm]?|[sm])[0-9]+[a-z]?(?:-[0-9]+)?(?![\w$])",
    re.ASCII | re.IGNORECASE,
)
SPEC_NAME = re.compile(
    r"(?:ansi|ecma|es|http|iec|ieee|iso|nist|rfc|sha|tls|utf|wcag)-[0-9]+",
    re.ASCII | re.IGNORECASE,
)
IDENTIFIER_CATEGORIES = {"Lu", "Ll", "Lt", "Lm", "Lo", "Nl", "Mn", "Mc", "Nd", "Pc"}
IDENTIFIER_EXTRAS = frozenset("\u00b7\u0387\u1369\u136a\u136b\u136c\u136d\u136e\u136f"
                             "\u1370\u1371\u19da\u200c\u200d\u2118\u212e\u309b\u309c\u30fb\uff65")
CASE_FOLDS = {"ſ": "s", "K": "k"}
CONTROL_BYTE = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
MAX_SOURCE_LINES = 1000
MAX_COMPLEXITY = 60
SOURCE_SUFFIXES = {".py", ".js", ".sh"}
PYTHON_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
PYTHON_DECISIONS = (ast.If, ast.IfExp, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.match_case)
SKIP_CONTENTS = {"quality.py", "tests/test_quality.py"}


# Exact paths take precedence over directory rules, which end in a slash.
DOMAINS = {
    "CLI": (("codexos.py",), ("Dispatch", "Fleet", "Ledger", "Monitoring", "Release", "Scheduling", "Storage")),
    "Dispatch": (("dispatch.py", "dispatch-worker.js"), ("Permissions",)),
    "Fleet": (("fleet.py", "provision-bot.js"), ("Dispatch", "Ledger", "Monitoring", "Scheduling", "Storage")),
    "Ledger": (("ledger.py",), ("Permissions", "Storage")),
    "Storage": (("storage.py", "receipt_store.py"), ()),
    "Monitoring": (("monitor.py", "heartbeat.js"), ("Ledger",)),
    "Scheduling": (("scheduled.py", "briefing_gate.py"), ("Ledger",)),
    "Permissions": (("permission_plan.py",), ()),
    "Release": (("release.py",), ("Acceptance", "Storage")),
    "Acceptance": (("acceptance/",), ()),
    "Tests": (("tests/",), ("Dispatch", "Fleet", "Ledger", "Monitoring", "Quality", "Scheduling", "Storage")),
    "Quality": (("quality.py", "acceptance/source_complexity.js"), ()),
}


def _boundary_character(char: str) -> str:
    if char in CASE_FOLDS:
        return CASE_FOLDS[char]
    if char in IDENTIFIER_EXTRAS or (
        char != "\u2e2f" and unicodedata.category(char) in IDENTIFIER_CATEGORIES
    ):
        return "$"
    return "."


def find_non_durable_ids(text: str) -> list[str]:
    """Return matching IDs in source order, preferring planning IDs at the same offset."""
    # Preserve offsets and let the regex backtrack against Unicode-aware boundaries.
    searchable = text if text.isascii() else "".join(
        char if char.isascii() else _boundary_character(char) for char in text
    )
    matches = {}
    for pattern in (TRACKER_ID, PLANNING_ID):
        for match in pattern.finditer(searchable):
            matches[match.start()] = text[match.start():match.end()]
    return [matches[offset] for offset in sorted(matches) if not SPEC_NAME.fullmatch(matches[offset])]


def _tracked_paths(root: Path):
    tracked = subprocess.run(
        ["git", "ls-files", "--cached", "--deduplicate", "-z"],
        cwd=root, check=True, capture_output=True,
    ).stdout
    for file in sorted(map(os.fsdecode, filter(None, tracked.split(b"\0")))):
        path = root / file
        segments = file.split("/")
        if {".git", "node_modules"}.intersection(segments):
            continue
        try:
            mode = path.lstat().st_mode
        except (FileNotFoundError, NotADirectoryError):
            continue
        yield file, path, mode


def check_non_durable_ids(root: Path) -> list[str]:
    """Report non-durable IDs in the working copies of files listed in Git's index."""
    diagnostics = []
    for file, path, mode in _tracked_paths(root):
        for segment in file.split("/"):
            for identifier in find_non_durable_ids(segment):
                diagnostics.append(f"{file}: non-durable ID in path: {identifier}")

        if file in SKIP_CONTENTS or not stat.S_ISREG(mode) or path.suffix.lower() == ".pdf":
            continue
        data = path.read_bytes()
        if data.startswith(b"%PDF-") or CONTROL_BYTE.search(data):
            continue
        try:
            source = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(re.split(r"\r\n?|\n", source), 1):
            for identifier in find_non_durable_ids(line):
                diagnostics.append(f"{file}:{number}: non-durable ID: {identifier}")
    return diagnostics


def _tracked_sources(root: Path):
    for file, path, mode in _tracked_paths(root):
        if stat.S_ISREG(mode) and path.suffix in SOURCE_SUFFIXES:
            yield file, path


def check_source_file_sizes(root: Path) -> list[str]:
    """Report tracked source files above the line cap."""
    diagnostics = []
    for file, path in _tracked_sources(root):
        with path.open(encoding="utf-8", errors="surrogateescape") as source:
            lines = sum(1 for _ in source)
        if lines > MAX_SOURCE_LINES:
            diagnostics.append(f"{file} has {lines} lines (max {MAX_SOURCE_LINES})")
    return diagnostics


def _python_functions(path: Path):
    tree = ast.parse(path.read_bytes(), filename=str(path))

    def decisions(node):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, PYTHON_FUNCTIONS):
                continue
            if isinstance(child, PYTHON_DECISIONS):
                yield 1
            elif isinstance(child, ast.BoolOp):
                yield len(child.values) - 1
            elif isinstance(child, ast.comprehension):
                yield 1 + len(child.ifs)
            yield from decisions(child)

    for node in ast.walk(tree):
        if isinstance(node, PYTHON_FUNCTIONS):
            yield {"line": node.lineno, "name": getattr(node, "name", "lambda"), "score": 1 + sum(decisions(node))}


def _complexity_results(root: Path):
    results = []
    javascript = []
    for file, path in _tracked_sources(root):
        if path.suffix == ".py":
            try:
                results.append({"file": file, "functions": list(_python_functions(path))})
            except SyntaxError as error:
                results.append({"file": file, "error": f"{error.msg} (line {error.lineno})"})
        elif path.suffix == ".js":
            try:
                javascript.append({"file": file, "source": path.read_text(encoding="utf-8")})
            except UnicodeDecodeError:
                results.append({"file": file, "error": "source is not UTF-8"})
    if javascript:
        checker = Path(__file__).resolve().parent / "acceptance/source_complexity.js"
        result = subprocess.run(
            ["node", "--expose-internals", str(checker)], cwd=root, check=True,
            input=json.dumps(javascript), capture_output=True, text=True, encoding="utf-8",
        )
        results.extend(json.loads(result.stdout))
    return sorted(results, key=lambda result: result["file"])


def check_cyclomatic_complexity(root: Path) -> list[str]:
    """Report tracked functions above the complexity ceiling and sources that fail to parse."""
    return _complexity_diagnostics(_complexity_results(root))


def _complexity_diagnostics(results) -> list[str]:
    diagnostics = []
    for result in results:
        file = result["file"]
        if "error" in result:
            diagnostics.append(f"{file}: cannot measure complexity: {result['error']}")
            continue
        for function in sorted(result["functions"], key=lambda function: function["line"]):
            if function["score"] > MAX_COMPLEXITY:
                diagnostics.append(
                    f"{file}:{function['line']} {function['name']} has complexity "
                    f"{function['score']} (max {MAX_COMPLEXITY})"
                )
    return diagnostics


def _python_imports(file: str, path: Path, sources: set[str]):
    parent = PurePosixPath(file).parent
    absolute_bases = tuple(dict.fromkeys((parent, PurePosixPath("."))))

    def resolve(stem):
        return next((candidate for candidate in (
            f"{stem}/__init__.py", f"{stem}.py",
        ) if candidate in sources), None)

    for node in ast.walk(ast.parse(path.read_bytes(), filename=file)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                for base in absolute_bases:
                    target = resolve(base / alias.name.replace(".", "/"))
                    if target:
                        yield node.lineno, alias.name, target
                        break
        elif isinstance(node, ast.ImportFrom):
            name = node.module or ""
            if node.level > len(parent.parts):
                continue
            if node.level:
                base = parent.parents[node.level - 2] if node.level > 1 else parent
                bases = (base,)
            else:
                bases = absolute_bases
            label = "." * node.level + name
            for base in bases:
                stem = base / name.replace(".", "/")
                target = resolve(stem) if name else None
                children = [
                    (alias.name, resolve(stem / alias.name))
                    for alias in node.names if alias.name != "*"
                ]
                if target or any(child for _, child in children):
                    if target:
                        yield node.lineno, label, target
                    for child_name, child in children:
                        if child:
                            yield node.lineno, label + ("." if name else "") + child_name, child
                    break


def _javascript_imports(file: str, requires, sources: set[str]):
    for line, module in requires:
        if not module.startswith(("./", "../")):
            continue
        stem = posixpath.normpath(posixpath.join(posixpath.dirname(file), module))
        candidates = (stem, stem + ".js", stem + "/index.js")
        target = next((candidate for candidate in candidates
                       if candidate in sources and candidate.endswith(".js")), None)
        if target:
            yield line, module, target


def _import_boundary_diagnostics(root: Path, results) -> list[str]:
    sources = dict(_tracked_sources(root))
    requires = {result["file"]: result["requires"] for result in results if "requires" in result}
    domains = {}
    diagnostics = []
    for file in sources:
        exact = [domain for domain, (paths, _) in DOMAINS.items() if file in paths]
        owners = exact or [domain for domain, (paths, _) in DOMAINS.items()
                           if any(path.endswith("/") and file.startswith(path) for path in paths)]
        if len(owners) != 1:
            ownership = f"multiple domains ({', '.join(owners)})" if owners else "no domain"
            diagnostics.append(f"{file}: {ownership}. Assign this source to one domain in quality.py.")
        else:
            domains[file] = owners[0]

    tracked = set(sources)
    for file, domain in domains.items():
        path = sources[file]
        if path.suffix == ".py":
            try:
                imports = sorted(set(_python_imports(file, path, tracked)))
            except SyntaxError:
                continue
        elif path.suffix == ".js":
            imports = sorted(set(_javascript_imports(file, requires.get(file, ()), tracked)))
        else:
            continue

        allowed = DOMAINS[domain][1]
        for line, module, target in imports:
            target_domain = domains.get(target)
            if target_domain and target_domain != domain and target_domain not in allowed:
                diagnostics.append(
                    f"{file}:{line}: {domain} cannot import {module} ({target}, {target_domain}). "
                    "Use an allowed domain interface or update quality.py and docs/architecture.md "
                    "if ownership or the dependency rule is wrong."
                )
    return diagnostics


def main() -> int:
    root = Path(__file__).resolve().parent
    results = _complexity_results(root)
    diagnostics = (
        check_non_durable_ids(root)
        + check_source_file_sizes(root)
        + _complexity_diagnostics(results)
        + _import_boundary_diagnostics(root, results)
    )
    for diagnostic in diagnostics:
        print(diagnostic)
    return int(bool(diagnostics))


if __name__ == "__main__":
    raise SystemExit(main())
