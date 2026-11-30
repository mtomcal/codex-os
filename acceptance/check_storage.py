"""Exercise SQLite readers and fleet paths through separate CLI processes."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class StorageTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name).resolve() / "fleet with spaces"
        self.cli("init")
        self.chief = self.home / "bots/chief-of-staff"
        self.specialist = self.home / "bots/eval-monitor"
        self.agent = self.chief / "state/agent.sqlite3"
        self.mailbox = self.home / "shared/state/mailbox.sqlite"

    def cli(self, *args, cwd=ROOT, script=ROOT / "codexos.py", location="--home", configured=False):
        argv = [sys.executable, str(script)]
        if location:
            argv.extend([location, str(self.home)])
        env = dict(os.environ)
        env.pop("CODEXOS_HOME", None)
        if configured:
            env["CODEXOS_HOME"] = str(self.home)
        proc = subprocess.run([*argv, *args], cwd=cwd, capture_output=True, text=True,
                              timeout=5, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        return proc.stdout

    def test_external_workspace_and_legacy_root(self):
        for folder in ("bots", "shared", "work", "results"):
            self.assertTrue((self.home / folder).is_dir())
        for bot in (self.chief, self.specialist):
            self.assertNotIn(ROOT, bot.parents)
            for ancestor in bot.parents:
                self.assertNotEqual((ancestor / "AGENTS.md").resolve(), ROOT / "AGENTS.md")
        self.assertTrue((self.chief / "AGENTS.md").is_file())
        result = json.loads(self.cli("status", cwd=self.specialist,
                                     script="../../codexos.py", location=None))
        self.assertEqual(result["bot"], "eval-monitor")
        self.assertEqual(result["database"], str(self.specialist / "state/agent.sqlite3"))
        self.assertEqual(json.loads(self.cli("status", location=None, configured=True))["bot"], "chief-of-staff")
        self.assertEqual(json.loads(self.cli("status", location="--root"))["database"], str(self.agent))

    def test_schedule_hashes_the_adapter_at_the_bot_entry_point(self):
        setup = self.chief / "state/setup.json"
        setup.write_text(json.dumps({
            "audience": "Operator", "trigger": "Fixture event", "result": "Fixture report",
            "approval": "Fixture setup", "delegated_heartbeat": {
                "timezone": "UTC", "scope": "Read fixture evidence",
                "window": {"days": ["mon"], "start": "00:00", "end": "24:00"},
            },
            "routines": [{"id": "arrival", "mode": "event"}],
        }))
        self.cli("create-bot", "schedule-test", "--name", "Schedule Test",
                 "--mission", "Review a fixture", "--setup", str(setup))
        bot = self.home / "bots/schedule-test"
        (bot / "routines/arrival.md").write_text("Read the fixture evidence.\n")

        def proposal():
            return json.loads(self.cli("provision-bot", "schedule-test"))["onboarding"]["dispatcher"]["revision"]

        approved = proposal()
        adapter = self.home / "heartbeat.js"
        edited = adapter.with_suffix(".new")
        edited.write_bytes(adapter.read_bytes() + b"\n// Fixture revision\n")
        edited.replace(adapter)
        self.assertRegex(proposal(), r"^[a-f0-9]{64}$")
        self.assertNotEqual(proposal(), approved)

    def seed_databases(self):
        self.cli("memory", "add", "format", "Use plain text", "--category", "preference",
                 "--source", "operator", "--evidence", "fixture decision")
        self.cli("mailbox", "assign", "eval-monitor", "sample", "Review a fixture")

    def test_readers_finish_before_writers_release_the_lock(self):
        self.seed_databases()
        with closing(sqlite3.connect(self.agent)) as agent, closing(sqlite3.connect(self.mailbox)) as mailbox:
            for db in (agent, mailbox):
                self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
                db.execute("BEGIN IMMEDIATE")
            agent.execute("UPDATE ledger_memory SET content='uncommitted'")
            mailbox.execute("UPDATE assignments SET objective='uncommitted'")
            self.assertIn("Use plain text", self.cli("memory", "preferences"))
            self.assertEqual(json.loads(self.cli("memory", "list"))[0]["content"], "Use plain text")
            self.assertIn("Use plain text", self.cli("memory", "index"))
            self.assertEqual(json.loads(self.cli("briefing"))["period"], "day")
            self.assertEqual(json.loads(self.cli("mailbox", "list"))[0]["objective"], "Review a fixture")

    def test_migration_preserves_existing_state(self):
        self.seed_databases()
        for path in (self.agent, self.mailbox):
            with closing(sqlite3.connect(path)) as db:
                db.execute("PRAGMA journal_mode = DELETE")
                db.execute("PRAGMA user_version = 0")
        self.assertIn("Use plain text", self.cli("memory", "preferences"))
        self.assertEqual(json.loads(self.cli("mailbox", "list"))[0]["key"], "sample")
        for path in (self.agent, self.mailbox):
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
