"""Require focused tests to detect semantic faults in disposable module copies."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
MUTATIONS = (
    (
        "receipt-skip-pending-write-cleanup", "receipt_store.py",
        "            os.unlink(pending, dir_fd=archive)\n        except FileNotFoundError:",
        "            pass\n        except FileNotFoundError:",
        "ReceiptProperties.test_archive_recovers_pending_write_and_is_idempotent",
        "test_ledger.LedgerCommands.test_state_and_independent_completion_evidence",
    ),
    (
        "receipt-release-overwrites-newer-hot", "receipt_store.py",
        '                raise ValueError(f"release interrupted; newer hot file exists and {pending} is retained")',
        "                os.replace(pending, self.filename, src_dir_fd=archive, dst_dir_fd=hot)\n                return",
        "ReceiptProperties.test_release_recovers_after_restart_without_overwriting_hot",
        "test_ledger.LedgerCommands.test_wrong_missing_and_symlink_receipts_preserve_state",
    ),
    (
        "schedule-enqueue-replaces-existing-identity", "scheduled.py",
        "INSERT OR IGNORE INTO schedule_occurrences",
        "INSERT OR REPLACE INTO schedule_occurrences",
        "ScheduleProperties.test_enqueue_binds_identity_and_keeps_existing_plan_and_state",
        None,
    ),
    (
        "schedule-tick-keeps-stale-revision", "scheduled.py",
        "WHERE plan<>? AND state='ready'",
        "WHERE plan<>? AND state='ready' AND 0",
        "ScheduleProperties.test_tick_rebinds_events_expires_stale_work_and_limits_launches",
        None,
    ),
    (
        "memory-search-includes-inactive", "ledger.py",
        "WHERE ledger_memory_fts MATCH :query AND m.status='active'",
        "WHERE ledger_memory_fts MATCH :query",
        "MemoryProperties.test_search_and_preferences_follow_dispute_resolution_and_expiry",
        "test_ledger.LedgerCommands.test_search_returns_only_active_revisions",
    ),
    (
        "working-memory-ignores-byte-budget", "ledger.py",
        " > WORKING_MEMORY_BYTES:",
        " > WORKING_MEMORY_BYTES * 100:",
        "MemoryProperties.test_working_memory_shares_byte_budget_across_categories",
        "test_ledger.LedgerCommands.test_disputed_preference_keeps_operator_revision_until_resolved",
    ),
)


class CoreMutations(unittest.TestCase):
    def run_isolated(self, tests, mutation=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for path in ROOT.glob("*.py"):
                shutil.copyfile(path, root / path.name)
            for name in ("test_core_properties.py", "test_ledger.py"):
                shutil.copyfile(ROOT / "tests" / name, root / name)
            if mutation is not None:
                name, filename, old, new, *_ = mutation
                module = root / filename
                source = module.read_text(encoding="utf-8")
                self.assertEqual(source.count(old), 1, f"{name} must match exactly one source fragment")
                mutated = source.replace(old, new, 1)
                compile(mutated, filename, "exec")
                module.write_text(mutated, encoding="utf-8")
            return subprocess.run([sys.executable, "-E", "-B", "-m", "unittest", "-v", *tests],
                                  cwd=root, capture_output=True, text=True, timeout=30)

    def test_core_domain_mutants_are_killed(self):
        tests = {
            test for *_, property_test, unit_test in MUTATIONS
            for test in (f"test_core_properties.{property_test}", unit_test) if test
        }
        baseline = self.run_isolated(sorted(tests))
        self.assertEqual(baseline.returncode, 0, baseline.stdout + baseline.stderr)
        for mutation in MUTATIONS:
            name, _, _, _, property_test, unit_test = mutation
            with self.subTest(mutant=name):
                tests = [f"test_core_properties.{property_test}"]
                if unit_test:
                    tests.append(unit_test)
                run = self.run_isolated(tests, mutation)
                output = run.stdout + run.stderr
                self.assertEqual(run.returncode, 1, f"{name} survived or the test process failed\n{output}")
                case, method = property_test.split(".")
                self.assertIn(f"FAIL: {method} (test_core_properties.{case}.{method})", output,
                              f"{name} did not fail its designated property\n{output}")
                self.assertNotIn("\nERROR:", output, f"{name} caused an unexpected test error\n{output}")
