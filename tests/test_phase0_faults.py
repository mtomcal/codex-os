"""Exercise storage and delivery gaps through the fleet CLI."""
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from phase0_faults import ABORTED_AFTER_READ, CLI_TIMEOUT, abort_after_cli_read, hold_writer, read_without_busy_wait

ROOT = Path(__file__).resolve().parents[1]
CHAT = "11111111-1111-4111-8111-111111111111"


class DisposableFleet(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for module in ROOT.glob("*.py"):
            shutil.copy(module, self.root)
        shutil.copytree(ROOT / "templates", self.root / "templates")
        self.chief = self.root / "bots" / "chief-of-staff"
        self.specialist = self.root / "bots" / "eval-monitor"
        self.cli("init", cwd=self.root)

    def argv(self, *args):
        return [sys.executable, str(self.root / "codexos.py"), "--home", str(self.root), *args]

    def run_cli(self, *args, cwd=None):
        return subprocess.run(self.argv(*args), cwd=cwd or self.chief, capture_output=True,
                              text=True, timeout=CLI_TIMEOUT)

    def cli(self, *args, cwd=None):
        result = self.run_cli(*args, cwd=cwd)
        self.assertEqual(result.returncode, 0, result.stderr)
        return self.payload(result)

    @staticmethod
    def payload(result):
        return json.loads(result.stdout) if result.stdout else None

    def preference(self, value, evidence):
        return self.cli("memory", "add", "report-format", value, "--category", "preference",
                        "--source", "operator", "--evidence", evidence)

    def assign_mail(self):
        return self.cli("mailbox", "assign", "eval-monitor", "review-report", "Check the report")

    def abort_and_retry(self, command, field, identifier, expected, cwd):
        aborted = abort_after_cli_read(self.argv(command), cwd=cwd)
        self.assertEqual(aborted.returncode, ABORTED_AFTER_READ, aborted.stderr)
        first = self.payload(aborted)[field]
        self.assertEqual([row[identifier] for row in first], [expected])
        repeated = (self.cli(command, cwd=cwd) or {}).get(field, [])
        return first, repeated


class Phase1ReadContention(DisposableFleet):
    def setUp(self):
        super().setUp()
        self.preference("Plain text", "Initial preference")
        self.assign_mail()
        self.committed = [self.cli("memory", "preferences"), self.cli("mailbox", "list", cwd=self.specialist)]
        agent_db = self.chief / "state" / "agent.sqlite3"
        mailbox_db = self.root / "shared" / "state" / "mailbox.sqlite"
        with hold_writer(agent_db) as agent, hold_writer(mailbox_db) as mailbox:
            agent.execute("UPDATE ledger_memory SET content='Uncommitted preference'")
            mailbox.execute("UPDATE assignments SET objective='Uncommitted assignment'")
            self.busy_codes = []
            for database in (agent_db, mailbox_db):
                with closing(sqlite3.connect(database, timeout=0)) as contender:
                    with self.assertRaises(sqlite3.OperationalError) as busy:
                        contender.execute("BEGIN IMMEDIATE")
                    self.busy_codes.append(busy.exception.sqlite_errorcode)
            self.preference_read = read_without_busy_wait(self.argv("memory", "preferences"), cwd=self.chief)
            self.mailbox_read = read_without_busy_wait(self.argv("mailbox", "list"), cwd=self.specialist)

    def test_reproduces_sqlite_busy_for_competing_writers(self):
        self.assertEqual(self.busy_codes, [sqlite3.SQLITE_BUSY, sqlite3.SQLITE_BUSY])
        self.assertEqual(
            [self.cli("memory", "preferences"), self.cli("mailbox", "list", cwd=self.specialist)], self.committed,
        )

    def test_phase1_reads_committed_records_while_writers_hold_transactions(self):
        self.assertEqual(
            [(result.returncode, self.payload(result)) for result in (self.preference_read, self.mailbox_read)],
            [(0, rows) for rows in self.committed],
        )


class Phase2PreferenceConflict(DisposableFleet):
    def setUp(self):
        super().setUp()
        manifest = self.chief / "bot.json"
        manifest.write_text(json.dumps({**json.loads(manifest.read_text()), "primary_thread": CHAT}))
        self.preference("Plain text", "Initial preference")
        self.assertEqual(self.cli("memory", "preferences")[0]["content"], "Plain text")
        self.preference("Rich text", "Conflicting preference")
        self.history = self.cli("memory", "list", "--key", "report-format")
        self.assertEqual([(row["rev"], row["content"]) for row in self.history],
                         [(2, "Rich text"), (1, "Plain text")])
        self.recalled = self.cli("memory", "preferences")
        self.recovered = self.cli("state", "recover", "--chat", CHAT)["working_memory"]["preferences"]

    def test_phase2_unresolved_conflict_preserves_the_previous_preference(self):
        self.assertEqual(
            [[(row["key"], row["rev"], row["content"]) for row in rows]
             for rows in (self.recalled, self.recovered)],
            [[("report-format", 1, "Plain text")], [("report-format", 1, "Plain text")]],
        )


class Phase3ReflectionCrash(DisposableFleet):
    def setUp(self):
        super().setUp()
        self.cli("feedback", "review-feedback", "--subject", "Report", "--outcome", "Keep concise",
                 "--evidence", "Fixture review")
        self.first, self.repeated = self.abort_and_retry(
            "reflect", "feedback_for_review", "id", "review-feedback", self.chief,
        )

    def test_phase3_reflect_redelivers_unacknowledged_feedback_after_crash(self):
        self.assertEqual(self.repeated, self.first)
        for _ in range(2):
            self.assertEqual(self.cli("memory", "reflect", "--ack", "review-feedback"),
                             {"acknowledged": ["review-feedback"]})
        self.assertIsNone(self.cli("reflect"))


class Phase3MailboxCrash(DisposableFleet):
    def setUp(self):
        super().setUp()
        assignment = self.assign_mail()
        self.first, self.repeated = self.abort_and_retry(
            "heartbeat", "mailbox", "key", "review-report", self.specialist,
        )
        self.assertEqual(self.cli("mailbox", "list", cwd=self.specialist), [assignment])

    def test_phase3_heartbeat_redelivers_unacknowledged_mail_after_crash(self):
        self.assertEqual(self.repeated, self.first)
        denied = self.run_cli("heartbeat", "--ack", "review-report", cwd=self.chief)
        self.assertNotEqual(denied.returncode, 0)
        self.cli("mailbox", "report", "review-report", "Verified result", cwd=self.specialist)
        self.assertEqual(self.cli("heartbeat", cwd=self.specialist)["mailbox"], self.first)
        for _ in range(2):
            self.assertEqual(self.cli("heartbeat", "--ack", "review-report", cwd=self.specialist),
                             {"acknowledged": ["review-report"]})
        self.assertIsNone(self.cli("heartbeat", cwd=self.specialist))
        self.assertEqual(self.cli("heartbeat")["mailbox"][0]["evidence"], "Verified result")
        self.cli("heartbeat", "--ack", "review-report")
        self.assertIsNone(self.cli("heartbeat"))
