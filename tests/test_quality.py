"""Check quality diagnostics against Git-tracked files and the real checkout."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from quality import (
    DOMAINS,
    check_cyclomatic_complexity,
    check_non_durable_ids,
    check_source_file_sizes,
    find_non_durable_ids,
)


ROOT = Path(__file__).resolve().parents[1]


class TrackedFixtureTest(unittest.TestCase):
    def tracked_fixture(self, files):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        subprocess.run(["git", "init", "--quiet", "--template="], cwd=root, check=True)
        for file, content in files.items():
            path = root / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
        subprocess.run(["git", "add", "--force", "--", "."], cwd=root, check=True)
        return root


class NonDurableIdsTest(TrackedFixtureTest):
    def test_tracked_paths_report_each_id_including_parent_directories(self):
        root = self.tracked_fixture({
            "formal/phase-1.tla": "",
            "docs/s4/notes-ABC-123.txt": "",
            "proof/notes-m4a.txt": "",
        })
        (root / "untracked-s6a.md").write_text("Sprint 3")

        self.assertEqual(check_non_durable_ids(root), [
            "docs/s4/notes-ABC-123.txt: non-durable ID in path: s4",
            "docs/s4/notes-ABC-123.txt: non-durable ID in path: ABC-123",
            "formal/phase-1.tla: non-durable ID in path: phase-1",
            "proof/notes-m4a.txt: non-durable ID in path: m4a",
        ])

    def test_tracked_text_reports_path_line_and_original_id_in_order(self):
        root = self.tracked_fixture({
            ".agents/skills/verify/SKILL.md": "# Milestone m1\n# Sprint 3",
            "docs/notes.txt": "Overview\r\nphase 2 and issue-42\rJiRa-99\nPhase 3",
            "tests/example.py": "s4, s6a = 0, 1\n# Fix-2",
        })

        self.assertEqual(check_non_durable_ids(root), [
            ".agents/skills/verify/SKILL.md:1: non-durable ID: Milestone m1",
            ".agents/skills/verify/SKILL.md:2: non-durable ID: Sprint 3",
            "docs/notes.txt:2: non-durable ID: phase 2",
            "docs/notes.txt:2: non-durable ID: issue-42",
            "docs/notes.txt:3: non-durable ID: JiRa-99",
            "docs/notes.txt:4: non-durable ID: Phase 3",
            "tests/example.py:1: non-durable ID: s4",
            "tests/example.py:1: non-durable ID: s6a",
            "tests/example.py:2: non-durable ID: Fix-2",
        ])

    def test_lowercase_names_pass_alongside_uppercase_keys_and_planning_labels(self):
        ordinary = ["next-1", "count-1", "col-2", "step-1", "rank-1", "eng-42", "Eng-42", "pr-42"]
        root = self.tracked_fixture({
            **{f"scripts/{name}.txt": "" for name in ordinary},
            "docs/notes.md": " ".join(ordinary) + "\nENG-42 s4 PROJ-123 m4a slice-6a phase-1 FIX-3 PR-42",
            "scripts/math.py": "total = (next-1) + (count-1) + (col-2) + (step-1) + (rank-1)",
        })

        self.assertEqual(check_non_durable_ids(root), [
            "docs/notes.md:2: non-durable ID: ENG-42",
            "docs/notes.md:2: non-durable ID: s4",
            "docs/notes.md:2: non-durable ID: PROJ-123",
            "docs/notes.md:2: non-durable ID: m4a",
            "docs/notes.md:2: non-durable ID: slice-6a",
            "docs/notes.md:2: non-durable ID: phase-1",
            "docs/notes.md:2: non-durable ID: FIX-3",
            "docs/notes.md:2: non-durable ID: PR-42",
        ])

    def test_supported_planning_forms_and_tracker_suffixes(self):
        identifiers = [
            "phase1", "slice_4", "sprint-3", "epic-4", "wave-2", "ticket-7", "milestone-2",
            "milestone 2", "s6b-1", "FIX-3-2", "TEAM7-42", "ſlice-6a",
        ]
        self.assertEqual(find_non_durable_ids(", ".join(identifiers)), identifiers)
        self.assertEqual(find_non_durable_ids("phase1-2a"), ["phase1"])

    def test_technical_names_and_glued_identifiers_pass(self):
        root = self.tracked_fixture({
            "acceptance/cases-v1.json": '{"milestone": "milestone-arrived", "phase": "final_answer"}',
            "docs/RFC-9110.md": (
                "ANSI-1 ECMA-262 ES-2022 HTTP-2 IEC-62304 IEEE-754 ISO-8601 NIST-800 RFC-9110 "
                "SHA-256 TLS-1 UTF-8 WCAG-2\n9e4beabe567328883fc95b2fa05bf8e7f77723ab and v1/v2"
            ),
            "scripts/names.txt": (
                "phase2Value s4value m4a_ xs4 és4 phaseé1 s4\u0301 s4$ $s4 "
                "s4\u200c \u200ds4 éENG-42 ENG-42\u0301"
            ),
        })

        self.assertEqual(check_non_durable_ids(root), [])
        self.assertEqual(find_non_durable_ids("«s4» ²m4a"), ["s4", "m4a"])

    def test_ignored_content_and_dependency_paths(self):
        root = self.tracked_fixture({
            "node_modules/s4/index.js": "s6a",
            "vendor/node_modules/ABC-123/index.js": "s6a",
            "quality.py": "# PROJ-123",
            "tests/test_quality.py": "# m4a",
            "nul.bin": b"s4\0",
            "control.bin": b"phase-1\x01",
            "invalid-utf8.bin": b"phase-1\xff",
            "document.pdf": "s4",
            "document.dat": b"%PDF-1.5\ns4",
        })

        self.assertEqual(check_non_durable_ids(root), [])

    @unittest.skipUnless((ROOT / ".git").exists(), "requires a Git checkout")
    def test_real_checkout_uses_durable_names(self):
        diagnostics = check_non_durable_ids(ROOT)
        self.assertEqual(diagnostics, [], "\n".join(diagnostics))


class SourceQualityTest(TrackedFixtureTest):
    def test_line_cap_reports_tracked_source_paths_and_counts(self):
        root = self.tracked_fixture({
            "scripts/tasks.sh": "# comment\r\n" * 1001,
            "lib/tasks.js": "// comment\n" * 1000 + "// final line",
            "lib/tasks.py": "# comment\n" * 1001,
            "lib/at_limit.py": "\n" * 1000,
            "lib/clean.py": "pass\n",
            "docs/notes.md": "\n" * 1001,
            "vendor/node_modules/tasks.js": "\n" * 1001,
        })
        (root / "untracked.js").write_text("\n" * 1001)

        self.assertEqual(check_source_file_sizes(root), [
            "lib/tasks.js has 1001 lines (max 1000)",
            "lib/tasks.py has 1001 lines (max 1000)",
            "scripts/tasks.sh has 1001 lines (max 1000)",
        ])

    def test_python_complexity_counts_decisions_in_each_function(self):
        branches = "        if a: pass\n"
        source = (
            "def outer(a):\n"
            "    if a: pass\n"
            "    async def review(a, b, c):\n"
            "        if a: pass\n"
            "        value = b if a else c\n"
            "        for item in a: pass\n"
            "        async for item in b: pass\n"
            "        while c: break\n"
            "        try: pass\n"
            "        except ValueError: pass\n"
            "        match a:\n"
            "            case 1: pass\n"
            "            case _: pass\n"
            "        with b: pass\n"
            "        assert c\n"
            "        return [x for x in a if x for y in b if a and b and c]\n"
        )
        root = self.tracked_fixture({
            "clean.py": source.replace("        return", branches * 45 + "        return"),
            "review.py": source.replace("        return", branches * 46 + "        return"),
        })
        (root / "untracked.py").write_text("def untracked(a):\n" + branches * 60)

        self.assertEqual(check_cyclomatic_complexity(root), [
            "review.py:3 review has complexity 61 (max 60)",
        ])

    def test_javascript_complexity_counts_decisions_in_each_function(self):
        branches = "if (a) {}\n"
        source = (
            "function outer(a) {\n"
            "    if (a) {}\n"
            "    function review(a = 1) {\n"
            "        const literal = /if|catch|[?]/; // if (a && b) {}\n"
            "        const text = `if (a) ${a ? 'yes' : 'no'}`;\n"
            "        if (a && b || c) {}\n"
            "        const value = a ?? b;\n"
            "        for (;;) break;\n"
            "        for (const key in a) {}\n"
            "        for (const item of a) {}\n"
            "        while (a) break;\n"
            "        do {} while (a);\n"
            "        try {} catch {}\n"
            "        a?.fetch?.();\n"
            "        a &&= b; b ||= c; c ??= a;\n"
            "        switch (a) { case 1: break; case 2: break; default: break; }\n"
        )
        root = self.tracked_fixture({
            "clean.js": source + branches * 40 + "}\n}\n",
            "module.js": "export " + source + branches * 41 + "}\n}\n",
            "callbacks.js": "run(\n    () => {\n" + branches * 60 + "});\n",
            "common.js": "if (module) return;\n",
            "methods.js": 'const obj = {\n    "verify"() {\n' + branches * 60 + "}};\n",
            "node_modules/ignored.js": "function ignored(a) {\n" + branches * 60 + "}\n",
        })
        (root / "untracked.js").write_text("function untracked(a) {\n" + branches * 60 + "}\n")

        self.assertEqual(check_cyclomatic_complexity(root), [
            "callbacks.js:2 anonymous function has complexity 61 (max 60)",
            "methods.js:2 verify has complexity 61 (max 60)",
            "module.js:3 review has complexity 61 (max 60)",
        ])

    def test_unparseable_tracked_source_fails(self):
        root = self.tracked_fixture({"broken.js": "function {", "broken.py": "def \n"})

        self.assertEqual(check_cyclomatic_complexity(root), [
            "broken.js: cannot measure complexity: Unexpected token (1:9)",
            "broken.py: cannot measure complexity: invalid syntax (line 1)",
        ])

    @unittest.skipUnless((ROOT / ".git").exists(), "requires a Git checkout")
    def test_real_checkout_stays_within_source_limits(self):
        diagnostics = check_source_file_sizes(ROOT) + check_cyclomatic_complexity(ROOT)
        self.assertEqual(diagnostics, [], "\n".join(diagnostics))


class ImportBoundaryTest(TrackedFixtureTest):
    def run_quality(self, files):
        root = self.tracked_fixture({
            "quality.py": (ROOT / "quality.py").read_bytes(),
            "acceptance/source_complexity.js": (ROOT / "acceptance/source_complexity.js").read_bytes(),
            **files,
        })
        (root / "scratch.py").write_text("import dispatch\n")
        return subprocess.run(
            [sys.executable, "quality.py"], cwd=root, capture_output=True, text=True, check=False,
        )

    def test_quality_rejects_forbidden_imports_and_an_unowned_source(self):
        result = self.run_quality({
            "acceptance/check_fixture.js": "require(/* helper */ './source_complexity');\n",
            "acceptance/run.py": "",
            "dispatch.py": "import ledger as work\nfrom acceptance import run\n",
            "dispatch-worker.js": "",
            "heartbeat.js": "const worker = `${require('./dispatch-worker')}`;\n",
            "ledger.py": "",
            "orphan.py": "",
        })

        self.assertEqual(result.returncode, 1, result.stderr)
        for diagnostic in (
            "orphan.py: no domain. Assign this source to one domain in quality.py.",
            "acceptance/check_fixture.js:1: Acceptance cannot import ./source_complexity "
            "(acceptance/source_complexity.js, Quality).",
            "dispatch.py:1: Dispatch cannot import ledger (ledger.py, Ledger).",
            "dispatch.py:2: Dispatch cannot import acceptance.run (acceptance/run.py, Acceptance).",
            "heartbeat.js:1: Monitoring cannot import ./dispatch-worker (dispatch-worker.js, Dispatch).",
            "Use an allowed domain interface",
        ):
            self.assertIn(diagnostic, result.stdout)

    def test_quality_accepts_allowed_imports_and_ignores_non_import_text(self):
        result = self.run_quality({
            "acceptance/run.py": "from lab import prepare\n",
            "acceptance/lab.py": "def prepare(): pass\n",
            "acceptance/fixtures/mock.js": "require('./data.json');\n",
            "acceptance/fixtures/data.json": "{}\n",
            "dispatch.py": "from permission_plan import decide\n",
            "dispatch-worker.js": "",
            "heartbeat.js": (
                "const fs = require('node:fs');\n"
                "// require('./dispatch-worker.js');\n"
                "/* require('./dispatch-worker.js'); */\n"
                'const example = "require(\'./dispatch-worker.js\')";\n'
                "const pattern = /[require('./dispatch-worker')]/;\n"
                "adapter.require('./dispatch-worker.js');\n"
            ),
            "permission_plan.py": "def decide(): pass\n",
            "release.py": "def verify():\n    from acceptance.run import standard_jobs\n",
        })

        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    @unittest.skipUnless((ROOT / ".git").exists(), "requires a Git checkout")
    def test_real_checkout_respects_import_boundaries(self):
        result = subprocess.run(
            [sys.executable, "quality.py"], cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless((ROOT / ".git").exists(), "requires a Git checkout")
    def test_architecture_lists_the_enforced_domain_dependencies(self):
        architecture = (ROOT / "docs/architecture.md").read_text(encoding="utf-8")
        ownership = architecture.split("## Code ownership\n", 1)[1].split("\n## ", 1)[0]
        rows = [line.split("|")[1:-1] for line in ownership.splitlines() if line.startswith("|")]
        self.assertEqual(
            [(row[0].strip(), row[-1].strip()) for row in rows[2:]],
            [(domain, ", ".join(allowed) or "None") for domain, (_, allowed) in DOMAINS.items()],
        )
