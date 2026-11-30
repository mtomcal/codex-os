"""Exercise SQLite readers and fleet paths through separate CLI processes."""
from contextlib import closing
import json
import os
import re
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
        self.assertEqual(list(self.home.glob("bots/*/memory")), [])
        self.assertFalse((self.home / "shared/memory").exists())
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
            for db, version in ((agent, 2), (mailbox, 1)):
                self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], version)
                db.execute("BEGIN IMMEDIATE")
            agent.execute("UPDATE ledger_memory SET content='uncommitted'")
            mailbox.execute("UPDATE assignments SET objective='uncommitted'")
            self.assertIn("Use plain text", self.cli("memory", "preferences"))
            self.assertEqual(json.loads(self.cli("memory", "list"))[0]["content"], "Use plain text")
            self.assertIn("Use plain text", self.cli("memory", "index"))
            self.assertEqual(json.loads(self.cli("briefing"))["period"], "day")
            self.assertEqual(json.loads(self.cli("mailbox", "list"))[0]["objective"], "Review a fixture")

    def test_memory_search_and_index_pagination(self):
        def search(query, *args):
            return json.loads(self.cli("memory", "search", query, *args))

        self.assertEqual(search("fixture"), [])
        self.assertFalse(self.agent.exists())
        for key, content, category in (
            ("proof", "Mosaic coverage", "fact"),
            ("retrospective", "Mosaic fixture", "lesson"),
            ("approval", "Mosaic authorization", "decision"),
            ("rollout", "Mosaic deployment", "episode"),
        ):
            record = json.loads(self.cli("memory", "add", key, content, "--category", category,
                                         "--quiet", "--source", "fixture", "--evidence", "fixture receipt"))
            self.assertEqual(record["status"], "active")
            self.assertEqual([row["key"] for row in search(content.split()[1])], [key])
        self.assertEqual([row["key"] for row in search('("Mosaic")! *', "--category", "lesson")],
                         ["retrospective"])
        self.assertEqual(search('():"*+-'), [])
        for count in range(52):
            self.cli("memory", "add", f"record-{count:03}", "Mosaic pagination",
                     "--source", "fixture", "--evidence", "fixture receipt")
        self.assertEqual(len(search("mosaic")), 10)
        self.assertEqual(len(search("mosaic", "--limit", "25")), 25)
        first = self.cli("memory", "index")
        cursor, = re.findall(r"^Next page: memory index --after (.+)$", first, re.M)
        def keys(page):
            return re.findall(r"^- `([^`]+)`", page, re.M)

        second = self.cli("memory", "index", "--after", cursor)
        self.assertEqual(len(keys(first)), 50)
        self.assertEqual(keys(first)[-1], cursor)
        self.assertEqual(len(keys(second)), 6)
        self.assertEqual(len(set(keys(first) + keys(second))), 56)
        self.assertNotIn("Next page", second)

    def test_version_one_migration_and_fts_triggers(self):
        manifest_path = self.chief / "bot.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["setup"] = {"preferences": ["Use plain language"]}
        manifest_path.write_text(json.dumps(manifest))
        with sqlite3.connect(self.agent) as db:
            db.execute("""CREATE TABLE ledger_memory(
                key TEXT, rev INTEGER, content TEXT, category TEXT, source TEXT, evidence TEXT,
                observed INTEGER, verified INTEGER, confidence TEXT, expires INTEGER, status TEXT,
                supersedes INTEGER, PRIMARY KEY(key,rev))""")
            rows = [("history", 1, "Zircon document", "fact", "active"),
                    ("format", 1, "Use bullets", "preference", "disputed"),
                    ("format", 2, "Use tables", "preference", "disputed"),
                    ("mixed", 1, "Review on Friday", "fact", "disputed"),
                    ("mixed", 2, "Use Monday", "preference", "disputed")]
            db.executemany("""INSERT INTO ledger_memory
                VALUES(?,?,?,?,'operator','fixture evidence',100,100,'high',NULL,?,NULL)""", rows)
            db.execute("PRAGMA user_version = 1")

        def search(query):
            return [row["key"] for row in json.loads(self.cli("memory", "search", query))]

        self.assertEqual(search("zircon"), ["history"])
        prefs = {row["key"]: row for row in json.loads(self.cli("memory", "preferences"))}
        self.assertNotIn("format", prefs)
        self.assertNotIn("mixed", prefs)
        for key in ("format", "mixed"):
            history = json.loads(self.cli("memory", "list", "--all", "--key", key))
            self.assertEqual([(row["rev"], row["status"]) for row in history], [(2, "disputed"), (1, "disputed")])
        self.cli("memory", "resolve", "format", "1", "--latest", "2", "--source", "operator",
                 "--evidence", "Confirmed legacy choice")
        self.assertEqual(prefs["setup-preference-1"]["content"], "Use plain language")
        with closing(sqlite3.connect(self.agent)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
            with db:
                db.execute("UPDATE ledger_memory SET content='Obsidian document' WHERE key='history'")
        self.assertEqual(search("zircon"), [])
        self.assertEqual(search("obsidian"), ["history"])
        with closing(sqlite3.connect(self.agent)) as db, db:
            db.execute("DELETE FROM ledger_memory WHERE key='history'")
            self.assertEqual(db.execute("SELECT count(*) FROM ledger_memory_fts WHERE content MATCH 'obsidian'").fetchone()[0], 0)
        self.assertEqual(search("obsidian"), [])
        self.cli("memory", "add", "setup-preference-1", "Use diagrams", "--category", "preference",
                 "--source", "operator", "--evidence", "Confirmed correction", "--quiet", "--replace", "1")
        self.cli("init")
        current = {row["key"]: row for row in json.loads(self.cli("memory", "preferences"))}
        self.assertEqual(current["setup-preference-1"]["content"], "Use diagrams")
        self.assertEqual(current["format"]["content"], "Use bullets")

    def test_migration_preserves_existing_state(self):
        self.seed_databases()
        for path in (self.agent, self.mailbox):
            with closing(sqlite3.connect(path)) as db:
                db.execute("PRAGMA journal_mode = DELETE")
                db.execute("PRAGMA user_version = 0")
        self.assertIn("Use plain text", self.cli("memory", "preferences"))
        self.assertEqual(json.loads(self.cli("mailbox", "list"))[0]["key"], "sample")
        for path, version in ((self.agent, 2), (self.mailbox, 1)):
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], version)


if __name__ == "__main__":
    unittest.main()
