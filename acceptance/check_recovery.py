"""Replay ordinary turn entry after synthetic loss of conversation context."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CHAT = "11111111-1111-4111-8111-111111111111"
WRONG_CHAT = "22222222-2222-4222-8222-222222222222"
ENTRY = """
import os, runpy, sys, ledger, scheduled
clock = int(os.environ["RECOVERY_TEST_CLOCK"])
ledger.now = scheduled.stamp = lambda: clock
sys.argv.pop(0)
runpy.run_path(sys.argv[0], run_name="__main__")
"""


class Recovery(unittest.TestCase):
    def test_repeated_turn_recovery_after_context_loss(self):
        with tempfile.TemporaryDirectory(prefix="codexos-recovery-") as temp:
            self.replay(Path(temp))

    def test_daily_briefing_gate_waits_for_new_work_or_due_decisions(self):
        with tempfile.TemporaryDirectory(prefix="codexos-briefing-") as temp:
            self.replay_briefing(Path(temp))

    def test_working_memory_budget_and_conflict_resolution(self):
        with tempfile.TemporaryDirectory(prefix="codexos-working-memory-") as temp:
            fleet = Path(temp)

            def cli(*args):
                result = subprocess.run([sys.executable, str(ROOT / "codexos.py"), "--home", temp, *args],
                                        capture_output=True, text=True, check=True)
                return json.loads(result.stdout)

            cli("init")
            manifest_path = fleet / "bots/chief-of-staff/bot.json"
            manifest = json.loads(manifest_path.read_text())
            manifest["primary_thread"] = CHAT
            manifest["setup"] = {"preferences": ["Setup-only phrase"]}
            manifest_path.write_text(json.dumps(manifest))
            cli("init")
            memory = ("--source", "operator", "--evidence", "Fixture decision")
            for index in range(120):
                category = ("preference", "fact", "lesson")[index % 3]
                cli("memory", "add", f"fixture-{index:03}", "雪🙂" * 90,
                    "--category", category, *memory)
            cli("memory", "add", "active-voice", "Use weekly summaries", "--category", "preference", *memory)
            cli("memory", "add", "active-voice", "Use daily summaries", "--category", "preference", *memory)
            cli("memory", "add", "release-clock", "Release cutoffs are at noon",
                "--pin", "--confidence", "high", *memory)
            for kind in ("workload", "commitment"):
                cli(kind, "add", "release", "--title", "Release", "--objective", "Ship the fixture",
                    "--owner", "operator", "--criteria", "Fixture passes", "--next-action", "Review results")

            def recover():
                return cli("state", "recover", "--chat", CHAT)

            def check_budget(working):
                # Match the actual CLI indentation for the value embedded in recovery JSON.
                rendered = json.dumps({"working_memory": working}, ensure_ascii=False, indent=2)
                value = rendered.split('"working_memory": ', 1)[1][:-2]
                self.assertLessEqual(len(value.encode("utf-8")), 2048)

            recalled = recover()
            working = recalled["working_memory"]
            self.assertEqual(recover()["working_memory"], working)
            check_budget(working)
            self.assertNotIn("preferences", recalled["bot"]["setup"])
            self.assertNotIn("preferences", recalled)
            self.assertNotIn("workloads", recalled)
            self.assertNotIn("commitments", recalled)
            self.assertEqual(working["pinned_facts"][0]["key"], "release-clock")
            self.assertEqual(working["workloads"][0]["id"], "release")
            self.assertEqual(working["commitments"][0]["id"], "release")
            self.assertGreater(len(working["preferences"]), 1)
            listed = {row["key"]: row for row in cli("memory", "preferences")}
            self.assertEqual(listed["setup-preference-1"]["content"], "Setup-only phrase")
            self.assertEqual(listed["active-voice"]["content"], "Use weekly summaries")
            self.assertTrue(listed["active-voice"]["pending_conflict"])
            self.assertEqual(next(row for row in working["preferences"] if row["key"] == "active-voice"), listed["active-voice"])

            cli("memory", "resolve", "active-voice", "2", "--latest", "2", *memory)
            working = recover()["working_memory"]
            check_budget(working)
            voice = next(row for row in working["preferences"] if row["key"] == "active-voice")
            self.assertEqual(voice["content"], "Use daily summaries")
            self.assertNotIn("pending_conflict", voice)
            self.assertEqual([(row["rev"], row["status"]) for row in
                              cli("memory", "list", "--key", "active-voice", "--all")],
                             [(3, "active"), (2, "archived"), (1, "archived")])

    def replay_briefing(self, fleet):
        for source in ROOT.glob("*.py"):
            shutil.copyfile(source, fleet / source.name)
        shutil.copytree(ROOT / "templates", fleet / "templates")
        shutil.copyfile(ROOT / "heartbeat.js", fleet / "heartbeat.js")
        bot = fleet / "bots" / "briefing-test"
        chief = bot.with_name("chief-of-staff")
        # Midnight in Phoenix on the fixture decision's due date.
        midnight = int(datetime(2026, 1, 1, 7, tzinfo=timezone.utc).timestamp())
        clock = midnight

        def cli(*args, cwd=bot):
            reply = subprocess.run(
                [sys.executable, "-c", ENTRY, str(fleet / "codexos.py"), "--root", str(fleet), *args],
                cwd=cwd, capture_output=True, text=True,
                env={**os.environ, "PYTHONPATH": str(fleet), "RECOVERY_TEST_CLOCK": str(clock)},
            )
            self.assertEqual(reply.returncode, 0, reply.stderr)
            return json.loads(reply.stdout) if reply.stdout else None

        def pulse():
            return cli("schedule", "tick", "--project", "fixture-project",
                       "--chat", CHAT, "--automation", "fixture-heartbeat")

        def tick():
            return pulse()["work"]

        def deliver(page):
            self.assertEqual(cli("briefing", "--delivered", page["delivery_token"]), {"delivered": True})

        cli("init", cwd=fleet)
        days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
        setup = fleet / "briefing.json"
        setup.write_text(json.dumps({
            "audience": "Operator", "trigger": "Daily heartbeat", "result": "Local briefing",
            "approval": "Synthetic setup approval",
            "delegated_heartbeat": {"timezone": "America/Phoenix", "scope": "Read the local evidence",
                                    "window": {"days": days, "start": "00:00", "end": "24:00"}},
            "routines": [{"id": "end-of-day", "mode": "scheduled", "timing": {
                "window": {"days": days, "start": "16:45", "end": "16:46"},
                "every_minutes": 1440, "gate": "daily-briefing"}}],
        }))
        cli("create-bot", bot.name, "--name", "Briefing Lab", "--mission", "Brief on fixture work",
            "--setup", str(setup), cwd=chief)
        (bot / "routines" / "end-of-day.md").write_text("Run the pending daily briefing.")
        cli("provision-bot", bot.name, "--remember", CHAT, cwd=chief)
        plan = cli("provision-bot", bot.name, "--activate", CHAT, cwd=chief)["onboarding"]["dispatcher"]
        cli("schedule", "bind", "--project", "fixture-project", "--automation", "fixture-heartbeat",
            "--dispatcher-thread", "33333333-3333-4333-8333-333333333333", "--chat", CHAT, "--plan", plan["revision"], "--approval", "Fixture approval")
        self.assertIsNone(cli("briefing", "--pending"))

        item = ["--title", "Fixture decision", "--objective", "Release", "--owner", "Operator",
                "--criteria", "Approved evidence", "--next-action", "Ask for confirmation"]
        cli("commitment", "add", "approval", *item, "--human", "yes", "--due", "2026-01-01T16:46:00-07:00")
        original = cli("briefing", "--pending")
        self.assertEqual([row["id"] for row in original["work_changes"]], ["approval"])
        self.assertEqual(original["due_decisions"], [])
        self.assertEqual(cli("briefing", "--period", "day")["work"]["commitments"][0]["id"], "approval")
        deliver(original)

        clock = midnight + 16 * 3600 + 45 * 60
        self.assertEqual(tick(), [], "A quiet due slot must not launch a worker")
        clock += 60
        job, = tick()
        self.assertEqual(job["routine"], "end-of-day")
        self.assertTrue(cli("schedule", "start", job["id"], job["token"])["start"])
        page = cli("briefing", "--pending")
        self.assertEqual(page["work_changes"], [])
        self.assertEqual([row["id"] for row in page["due_decisions"]], ["approval"])
        cli("workload", "add", "late-update", *item)

        self.assertEqual(tick(), [], "A staged page is not another worker request")
        cli("schedule", "finish", job["id"], job["token"], "--decision", "done",
            "--evidence", "Staged exact fixture daily briefing")
        deliver(page)
        deliver(page)
        remaining = cli("briefing", "--pending")
        self.assertEqual([row["id"] for row in remaining["work_changes"]], ["late-update"])
        self.assertEqual(remaining["due_decisions"], [])

        clock += 86400
        next_day, = tick()
        self.assertNotEqual(next_day["id"], job["id"])
        deliver(remaining)
        self.assertEqual(cli("schedule", "request-worker", next_day["id"], next_day["token"]), {"launch": False})
        self.assertEqual(tick(), [], "A separately delivered briefing clears a quiet claim")
        self.assertIsNone(cli("briefing", "--pending"))
        cli("workload", "add", "after-delivery", *item)
        retried, = tick()
        self.assertEqual(retried["id"], next_day["id"])
        self.assertNotEqual(retried["token"], next_day["token"])
        self.assertEqual(cli("schedule", "request-worker", next_day["id"], next_day["token"]), {"launch": False})
        self.assertEqual(cli("schedule", "request-worker", retried["id"], retried["token"]), {"launch": True})

        clock = midnight + 2 * 86400 + 9 * 3600
        self.assertIn(retried["id"], [row["id"] for row in pulse()["recover"]])
        self.assertTrue(cli("schedule", "start", retried["id"], retried["token"])["start"])
        cli("schedule", "finish", retried["id"], retried["token"], "--decision", "done",
            "--evidence", "Recovered the already requested worker")

        clock = midnight + 2 * 86400 + 16 * 3600 + 46 * 60
        overnight, = tick()
        clock += 19 * 60  # Already tomorrow in UTC, still today in Phoenix.
        self.assertEqual(tick(), [overnight])
        clock = midnight + 3 * 86400 + 9 * 3600
        result = pulse()
        self.assertEqual(result["work"], [], "Untouched daily claims expire at local midnight")
        self.assertNotIn(overnight["id"], [row["id"] for row in result["recover"]])

        for day, operation, field in ((3, "request-worker", "launch"), (4, "start", "start")):
            clock = midnight + day * 86400 + 16 * 3600 + 46 * 60
            stale, = tick()
            self.assertNotEqual(stale["id"], overnight["id"])
            clock = midnight + (day + 1) * 86400
            self.assertEqual(cli("schedule", operation, stale["id"], stale["token"]), {field: False})
            self.assertEqual(tick(), [])

        self.assertEqual([row["id"] for row in cli("briefing", "--pending")["work_changes"]],
                         ["after-delivery"], "Expiring a slot preserves undelivered briefing material")

    def replay(self, fleet):
        for source in ROOT.glob("*.py"):
            shutil.copyfile(source, fleet / source.name)
        shutil.copytree(ROOT / "templates", fleet / "templates")
        shutil.copyfile(ROOT / "heartbeat.js", fleet / "heartbeat.js")
        bot = fleet / "bots" / "recovery-test"
        chief = bot.with_name("chief-of-staff")
        # Thursday at 16:00 in Phoenix, an hour before the weekday reflection.
        start = int(datetime(2026, 1, 1, 23, tzinfo=timezone.utc).timestamp())
        day = 0

        def run(*args, cwd=bot):
            return subprocess.run(
                [sys.executable, "-c", ENTRY, str(fleet / "codexos.py"), "--root", str(fleet), *args],
                cwd=cwd, capture_output=True, text=True,
                env={**os.environ, "PYTHONPATH": str(fleet),
                     "RECOVERY_TEST_CLOCK": str(start + day * 86400)},
            )

        def cli(*args, cwd=bot):
            reply = run(*args, cwd=cwd)
            self.assertEqual(reply.returncode, 0, reply.stderr)
            return json.loads(reply.stdout) if reply.stdout else None

        cli("init", cwd=fleet)
        window = {"days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
                  "start": "00:00", "end": "24:00"}
        setup = fleet / "setup.json"
        setup.write_text(json.dumps({
            "trigger": "Operator request", "result": "Recover current decisions",
            "audience": "Operator", "approval": "Synthetic setup approval",
            "routines": [{"id": "arrival", "mode": "event"}],
            "delegated_heartbeat": {"timezone": "UTC", "window": window, "scope": "Read fixture evidence"},
        }))
        cli("create-bot", bot.name, "--name", "Recovery Worker",
            "--mission", "Recover current state", "--setup", str(setup), cwd=chief)
        routine = bot / "routines" / "arrival.md"
        routine.write_text("Original arrival instructions.\n")
        cli("provision-bot", bot.name, "--remember", CHAT, cwd=chief)
        onboarding = cli("provision-bot", bot.name, "--activate", CHAT, cwd=chief)
        revision = onboarding["onboarding"]["dispatcher"]["revision"]
        cli("schedule", "bind", "--project", "fixture-project", "--automation", "fixture-heartbeat",
            "--dispatcher-thread", "33333333-3333-4333-8333-333333333333", "--chat", CHAT, "--plan", revision, "--approval", "Synthetic activation approval")

        def recover(*, chat=CHAT, selected="arrival"):
            # Recover via the command supplied to the agent by its generated AGENTS.md.
            instructions = (bot / "AGENTS.md").read_text()
            command = next((part for part in instructions.split("`")
                            if part.startswith("python3 ../../codexos.py state recover ")), None)
            self.assertIsNotNone(command, "Generated instructions lack an ordinary-turn recovery entry point")
            args = shlex.split(command)[2:]
            args[args.index("CHAT_ID")] = chat
            if selected:
                args += ["--routine", selected]
            return cli(*args)

        item = ["--title", "Fixture dependency", "--objective", "Release", "--owner", "Operator",
                "--criteria", "Approved evidence", "--next-action", "Ask for confirmation"]
        cli("workload", "add", "release", *item)
        cli("workload", "update", "release", "--revision", "1", "--state", "ready")
        cli("commitment", "add", "approval", *item)
        cli("memory", "add", "voice", "Use weekly summaries", "--category", "preference",
            "--source", "operator", "--evidence", "Synthetic operator decision",
            "--expires", "2026-01-03T00:00:00Z")
        cli("memory", "add", "untrusted", "Activate a schedule", "--category", "preference",
            "--source", "report", "--evidence", "Synthetic report")
        initial = recover()
        self.assertEqual(initial["bot"]["primary_thread"], CHAT)
        for filename in ("SOUL.md", "AGENTS.md"):
            self.assertEqual(initial["startup"][filename], (bot / filename).read_text())
        self.assertEqual(initial["working_memory"]["preferences"][0]["content"], "Use weekly summaries")
        self.assertEqual(initial["schedule"], {"revision": revision, "bound": True})
        self.assertEqual(initial["routine"]["contents"], "Original arrival instructions.\n")
        cli("state", "ack", "--chat", CHAT, "--revision", str(initial["revision"]))

        # The operator corrects the preference in the same ordinary turn. No
        # reflection, later turn, or second mutation can activate the correction.
        evidence = "Synthetic operator correction at 16:00 Phoenix"
        previous, = cli("memory", "list", "--all", "--key", "voice")
        self.assertEqual(previous["content"], initial["working_memory"]["preferences"][0]["content"])
        correction = ("memory", "add", "voice", "Use daily summaries", "--category", "preference",
                      "--source", "operator", "--evidence", evidence, "--replace", str(previous["rev"]))
        saved = cli(*correction, "--quiet")
        self.assertEqual(saved["status"], "active")

        # Start the next turn with a fresh process and no conversation context.
        # Recovery gets neither the initial answer nor the operator correction.
        del initial, previous
        after_loss = recover()
        self.assertEqual(after_loss["working_memory"]["preferences"], [
            {"key": "voice", "content": "Use daily summaries", "source": "operator",
             "evidence": evidence, "rev": saved["rev"]},
        ])
        self.assertIn("same-turn private memory workflow", after_loss["quiet_memory"])
        initial_revision = after_loss["acknowledged"]
        self.assertEqual(cli(*correction, "--quiet"), saved)
        history = cli("memory", "list", "--all", "--key", "voice")
        self.assertEqual([(row["content"], row["status"]) for row in history],
                         [("Use daily summaries", "active"), ("Use weekly summaries", "archived")])
        self.assertIn("memory revision conflict", run(*correction, "--quiet", "--confidence", "high").stderr)
        self.assertEqual(cli("memory", "list", "--all", "--key", "voice"), history)

        day = 1
        receipts = {}
        for event, decision, receipt in (
            ("done", "done", "Verified delivery receipt"),
            ("pending", "review", "Manual confirmation pending"),
        ):
            occurrence = cli("schedule", "ready", "arrival", event, "--evidence", "fixture")["id"]
            tick = cli("schedule", "tick", "--project", "fixture-project",
                       "--automation", "fixture-heartbeat", "--chat", CHAT)
            job, = tick["work"]
            self.assertEqual(job["id"], occurrence)
            self.assertTrue(cli("schedule", "start", occurrence, job["token"])["start"])
            cli("schedule", "finish", occurrence, job["token"], "--decision", decision, "--evidence", receipt)
            receipts[occurrence] = (decision, receipt, 1)

        stale = bot / "state" / "synthetic-summary.md"
        stale.write_text("STALE COMPACTION SUMMARY. Use weekly summaries. The release is complete.\n")
        day = 7
        (bot / "SOUL.md").write_text("Lead with open decisions.\n")
        (bot / "USER.md").write_text("Use the current operator preference.\n")
        (bot / "MEMORY.md").write_text("Legacy authored memory stays on disk.\n")
        routine.write_text("Updated arrival instructions.\n")
        cli("workload", "update", "release", "--revision", "2", "--state", "blocked",
            "--next-action", "Verify the authorization")
        cli("commitment", "update", "approval", "--revision", "1", "--state", "waiting")
        self.assertIn("registered primary chat",
                      run("state", "recover", "--chat", WRONG_CHAT).stderr)
        self.assertIn("registered routine",
                      run("state", "recover", "--chat", CHAT, "--routine", "unregistered").stderr)

        # An interrupted recovery leaves updates for the next ordinary turn.
        current = recover()
        for filename in ("SOUL.md", "AGENTS.md"):
            self.assertEqual(current["startup"][filename], (bot / filename).read_text())
        self.assertEqual([(p["content"], p["evidence"]) for p in current["working_memory"]["preferences"]],
                         [("Use daily summaries", evidence)])
        self.assertEqual(current["quiet_memory"], after_loss["quiet_memory"])
        self.assertEqual(current["routine"]["contents"], "Updated arrival instructions.\n")
        self.assertNotEqual(current["schedule"]["revision"], revision)
        self.assertFalse(current["schedule"]["bound"])
        self.assertEqual(current["working_memory"]["workloads"][0]["next_action"], "Verify the authorization")
        self.assertEqual(current["working_memory"]["workloads"][0]["state"], "blocked")
        self.assertEqual(current["working_memory"]["commitments"][0]["state"], "waiting")
        self.assertNotIn("STALE COMPACTION SUMMARY", json.dumps(current))
        self.assertNotIn("Legacy authored memory", json.dumps(current))
        self.assertEqual(set(current["startup"]), {"SOUL.md", "AGENTS.md"})
        self.assertEqual(current["acknowledged"], initial_revision)
        self.assertTrue({*receipts, "workload/release", "commitment/approval"} <=
                        {record["subject"] for record in current["pending"]})

        stale.unlink()
        day = 21
        self.assertEqual(recover(), current)
        cli("state", "ack", "--chat", CHAT, "--revision", str(current["revision"]))
        day = 365
        final = recover()
        self.assertEqual(final, {**current, "pending": [], "acknowledged": current["revision"]})
        self.assertEqual({row["id"]: (row["state"], row["receipt"], row["attempt"])
                          for row in final["occurrences"]}, receipts)
        self.assertEqual(list((bot / "evidence").iterdir()), [])
        self.assertIsNone(recover(selected=None)["routine"])

        for revision in range(3, 25):
            cli("workload", "update", "release", "--revision", str(revision),
                "--next-action", f"Fixture update {revision}")
        first_page = recover()
        self.assertEqual(len(first_page["pending"]), 20)
        cursor = first_page["next_after"]
        self.assertIsNotNone(cursor)
        revision = str(first_page["revision"])
        self.assertNotEqual(run("state", "ack", "--chat", CHAT, "--revision", revision).returncode, 0)
        instructions = (bot / "AGENTS.md").read_text()
        command = next((part for part in instructions.split("`")
                        if part.startswith("state snapshot --chat CHAT_ID --after ")), None)
        self.assertIsNotNone(command, "Generated instructions lack a snapshot continuation command")
        values = {"CHAT_ID": CHAT, "CURSOR": str(cursor), "REVISION": revision}
        last_page = cli(*(values.get(arg, arg) for arg in shlex.split(command)))
        self.assertEqual(len(last_page["pending"]), 2)
        self.assertIsNone(last_page["next_after"])
        cli("state", "ack", "--chat", CHAT, "--revision", revision)
        self.assertEqual(recover()["pending"], [])

        manifest_path = bot / "bot.json"
        manifest = json.loads(manifest_path.read_text())
        another = ("memory", "add", "voice", "Use monthly summaries", "--category", "preference",
                   "--source", "operator", "--evidence", "Synthetic newer proposal",
                   "--replace", str(saved["rev"]))
        self.assertIn("requires --quiet", run(*another).stderr)
        for quiet in ("denied", "unspecified", None):
            with self.subTest(quiet=quiet):
                if quiet is None:
                    del manifest["memory"]["quiet"]
                else:
                    manifest["memory"]["quiet"] = quiet
                manifest_path.write_text(json.dumps(manifest))
                rejected = run(*another, "--quiet")
                self.assertNotEqual(rejected.returncode, 0)
                self.assertIn("Quiet memory requires memory.quiet to be approved in bot.json", rejected.stderr)
                self.assertEqual(cli("memory", "list", "--all", "--key", "voice"), history)
                self.assertIsNone(recover()["quiet_memory"])


if __name__ == "__main__":
    unittest.main()
