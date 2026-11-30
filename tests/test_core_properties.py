"""Replay bounded command sequences against core state and recovery invariants."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
import random
import sqlite3
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import ledger
import receipt_store
import scheduled
from test_ledger import LedgerFixture


DEFAULT_SEED = 701953
SEED_VARIABLE = "CODEXOS_PROPERTY_SEED"


class PropertyReplay:
    def rng(self):
        return random.Random(int(os.environ.get(SEED_VARIABLE, DEFAULT_SEED)))

    @contextmanager
    def replay(self, **scenario):
        trace = []
        try:
            yield trace
        except Exception as error:
            seed = os.environ.get(SEED_VARIABLE, DEFAULT_SEED)
            self.fail(f"{SEED_VARIABLE}={seed}, {scenario!r}, command prefix={trace!r}\n{error!r}")


class ReceiptProperties(PropertyReplay, LedgerFixture):
    def setUp(self):
        super().setUp()
        (self.bot / "state").mkdir()
        self.archive = self.bot / "state" / "evidence-archive"
        self.archive.mkdir(mode=0o700)
        self.hot = self.bot / "evidence" / "proof.json"
        self.rng_for_receipts = self.rng()
        self.db.create_function("strftime", 2, lambda fmt, clock: str(self.stamp))

    def accept(self, key, *, failed=False):
        self.add("workload", key)
        for state in ("ready", "running"):
            self.advance("workload", key, state)
        run = f"build-{self.rng_for_receipts.getrandbits(64):016x}"
        payload = json.dumps({"schema": 1, "kind": "workload", "id": key,
                              "run_id": run, "criteria": "suite passes",
                              "result": "failed" if failed else "passed"}).encode()
        self.hot.write_bytes(payload)
        row = self.advance("workload", key, "failed" if failed else "completed",
                           "--receipt", self.hot.name)
        self.assertEqual(json.loads(row["evidence"]), {
            "file": self.hot.name, "sha256": hashlib.sha256(payload).hexdigest(), "run_id": run,
        })
        return payload, str(row["revision"])

    def test_archive_recovers_pending_write_and_is_idempotent(self):
        rng = self.rng()
        for case in range(5):
            with self.replay(case=case) as trace:
                key = f"archive-{case}"
                trace.append(("accept", key))
                payload, revision = self.accept(key)
                digest = hashlib.sha256(payload).hexdigest()
                pending = self.archive / f".write-{digest}"
                stored = self.archive / digest

                trace.append(("archive", "interrupt at publish"))
                rename = os.rename

                def interrupt(source, destination, **kwargs):
                    if destination == digest:
                        self.assertEqual(pending.read_bytes(), payload)
                        self.assertFalse(stored.exists())
                        raise OSError("interrupted publication")
                    return rename(source, destination, **kwargs)

                with patch.object(os, "rename", side_effect=interrupt):
                    with self.assertRaisesRegex(OSError, "interrupted publication"):
                        self.command("evidence", "archive", "workload", key, revision)
                self.assertFalse(stored.exists())
                self.assertEqual(self.hot.read_bytes(), payload)

                trace.append(("restart", "partial pending write"))
                pending.write_bytes(rng.randbytes(rng.randrange(1, 32)))
                args = ("evidence", "archive", "workload", key, revision)
                trace.append(("archive", key))
                outcome = self.command(*args)
                self.assertEqual(stored.read_bytes(), payload)
                self.assertFalse(pending.exists())
                inode = stored.stat().st_ino
                trace.append(("retry archive without hot file", key))
                self.hot.unlink()
                self.assertEqual(self.command(*args), outcome)
                self.assertEqual(stored.stat().st_ino, inode)
                self.assertEqual(self.command("evidence", "resolve", "workload", key, revision), payload)

    def test_store_leaves_unverified_and_unsynced_bytes_unpublished(self):
        with self.replay() as trace:
            trace.append(("accept", "publication"))
            payload, revision = self.accept("publication")
            digest = hashlib.sha256(payload).hexdigest()
            stored = self.archive / digest
            pending = self.archive / f".write-{digest}"
            sync = os.fsync
            open_file = os.open

            def collide(name, flags, *args, **kwargs):
                if name == pending.name:
                    pending.write_bytes(b"other writer")
                return open_file(name, flags, *args, **kwargs)

            def corrupt(fd):
                if pending.exists():
                    pending.write_bytes(b"invalid pending bytes")
                sync(fd)

            for name, patcher, failure in (
                ("exclusive create", patch.object(os, "open", side_effect=collide), FileExistsError),
                ("fsync", patch.object(os, "fsync", side_effect=OSError("write did not sync")), OSError),
                ("verification", patch.object(os, "fsync", side_effect=corrupt), ValueError),
            ):
                trace.append(("archive", "publication", name))
                with patcher, self.assertRaises(failure):
                    self.command("evidence", "archive", "workload", "publication", revision)
                self.assertFalse(stored.exists())
                self.assertEqual(self.hot.read_bytes(), payload)
                if name == "exclusive create":
                    self.assertEqual(pending.read_bytes(), b"other writer")
            trace.append(("retry archive", "publication"))
            self.assertEqual(self.command("evidence", "archive", "workload", "publication", revision)["hot"], "pinned")

    def test_release_recovers_after_restart_without_overwriting_hot(self):
        rng = self.rng()
        for case, replacement in enumerate(rng.sample(["free", "same inode", "newer"], 3)):
            with self.replay(replacement=replacement) as trace:
                key = f"release-{case}"
                payload, revision = self.accept(key)
                digest = hashlib.sha256(payload).hexdigest()
                stage = self.archive / f".release-{digest}-{self.hot.name}"
                self.command("evidence", "archive", "workload", key, revision)
                trace.append(("release", "interrupt after staging"))
                with patch.object(os, "fsync", side_effect=OSError("interrupted release")):
                    with receipt_store.directory(self.archive) as archive:
                        with self.assertRaisesRegex(OSError, "interrupted release"):
                            receipt_store.Receipt(self.db, "workload", key, int(revision)).release(self.bot, archive)
                self.assertEqual(stage.read_bytes(), payload)
                self.assertFalse(self.hot.exists())
                trace.append(("restart and restore", replacement))
                newer = rng.randbytes(24)
                if replacement == "same inode":
                    os.link(stage, self.hot)
                if replacement == "newer":
                    self.hot.write_bytes(newer)
                with receipt_store.directory(self.bot / "state") as state:
                    restored = receipt_store.Receipt(self.db, "workload", key, int(revision))
                    if replacement == "newer":
                        with self.assertRaisesRegex(ValueError, "newer hot file"):
                            restored.restore_staged(self.bot, state)
                        self.assertEqual(self.hot.read_bytes(), newer)
                        self.assertEqual(stage.read_bytes(), payload)
                        self.hot.unlink()
                    restored.restore_staged(self.bot, state)
                    restored.restore_staged(self.bot, state)
                self.assertEqual(self.hot.read_bytes(), payload)
                self.assertFalse(stage.exists())

                for expected in ("different", "released", "absent"):
                    trace.append(("release", expected))
                    if expected != "absent":
                        self.hot.write_bytes(newer if expected == "different" else payload)
                    outcome = self.command("evidence", "archive", "workload", key, revision, "--release-hot")
                    self.assertEqual(outcome["hot"], expected)
                    self.assertFalse(stage.exists())
                    if expected == "different":
                        self.assertEqual(self.hot.read_bytes(), newer)
                    else:
                        self.assertFalse(self.hot.exists())

    def test_release_restores_staged_bytes_when_filename_is_pinned(self):
        rng = self.rng()
        for case, pin in enumerate(rng.sample(["active work", "retryable work", "memory source", "memory evidence"], 4)):
            with self.replay(pin=pin) as trace:
                key = f"pinned-{case}"
                failed = pin.endswith("work")
                payload, revision = self.accept(key, failed=failed)
                trace.append(("archive", key))
                self.command("evidence", "archive", "workload", key, revision)
                if pin == "active work":
                    trace.append(("workload update", key, "ready"))
                    self.advance("workload", key, "ready")
                if not failed:
                    source, evidence = f"evidence/{self.hot.name}", "review"
                    if pin == "memory evidence":
                        source, evidence = evidence, source
                    expiry = datetime.fromtimestamp(self.stamp + 60, timezone.utc).isoformat()
                    args = ("memory", "add", key, "Retain proof", "--source", source,
                            "--evidence", evidence, "--expires", expiry)
                    trace.append(args)
                    self.command(*args)
                stage = self.archive / f".release-{hashlib.sha256(payload).hexdigest()}-{self.hot.name}"
                self.hot.rename(stage)
                trace.append(("archive --release-hot", key, pin))
                args = ("evidence", "archive", "workload", key, revision, "--release-hot")
                with self.assertRaisesRegex(ValueError, "pins this receipt filename"):
                    self.command(*args)
                self.assertEqual(self.hot.read_bytes(), payload)
                self.assertFalse(stage.exists())
                if failed:
                    # Clear this filename's pin before the next independent receipt.
                    if pin == "retryable work":
                        self.advance("workload", key, "ready")
                    self.advance("workload", key, "running")
                    self.hot.write_bytes(payload.replace(b'"failed"', b'"passed"'))
                    self.advance("workload", key, "completed", "--receipt", self.hot.name)
                else:
                    self.stamp += 60
                self.hot.write_bytes(payload)
                trace.append(("archive --release-hot after pin cleared", key))
                self.assertEqual(self.command(*args)["hot"], "released")

    def test_resolve_rejects_digest_and_producer_mismatches(self):
        cases = ["sha256", "run_id"]
        self.rng().shuffle(cases)
        for mismatch in cases:
            with self.replay(mismatch=mismatch) as trace:
                payload, revision = self.accept(f"bound-{mismatch.replace('_', '-')}")
                key = json.loads(payload)["id"]
                reference = {"file": self.hot.name, "sha256": hashlib.sha256(payload).hexdigest(),
                             "run_id": json.loads(payload)["run_id"]}
                reference[mismatch] = "0" * 64 if mismatch == "sha256" else "unrelated-build"
                self.db.execute("UPDATE ledger_history SET evidence=? WHERE id=? AND revision=?",
                                (json.dumps(reference), key, revision))
                trace.append(("resolve", key, revision))
                with self.assertRaisesRegex(ValueError, "SHA-256" if mismatch == "sha256" else "run_id"):
                    self.command("evidence", "resolve", "workload", key, revision)


class ScheduleProperties(PropertyReplay, unittest.TestCase):
    def test_slots_match_existing_wall_minutes_and_first_fold(self):
        rng = self.rng()
        ranges = [
            ("America/New_York", "2026-03-08T00:00:00+00:00"),
            ("America/New_York", "2026-11-01T00:00:00+00:00"),
            ("Australia/Lord_Howe", "2026-10-03T09:00:00+00:00"),
            ("Asia/Kathmandu", "2026-01-10T14:00:00+00:00"),
        ]
        days = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
        for name, start in ranges:
            zone = ZoneInfo(name)
            base = int(datetime.fromisoformat(start).timestamp())
            for case in range(5):
                begin = 30 if case == 0 else rng.randrange(12 * 60)
                end = 240 if case == 0 else rng.randrange(begin + 1, 1441)
                weekdays = ["sun"] if case == 0 else rng.sample(days, rng.randrange(1, 8))
                step = 30 if case == 0 else rng.randrange(5, 95)
                lower = base + (0 if case == 0 else rng.randrange(240) * 60 + 1)
                upper = base + (24 * 60 if case == 0 else rng.randrange(500, 48 * 60)) * 60
                window = {name: f"{minute // 60:02d}:{minute % 60:02d}"
                          for name, minute in (("start", begin), ("end", end))}
                rule = {"window": dict(window, days=weekdays), "every_minutes": step}
                with self.replay(zone=name, case=case) as trace:
                    trace.append(("slots", rule, lower, upper))
                    expected = []
                    for stamp in range((lower + 59) // 60 * 60, upper + 1, 60):
                        local = datetime.fromtimestamp(stamp, zone)
                        minute = local.hour * 60 + local.minute
                        if (days[local.weekday()] in weekdays and not local.fold
                                and begin <= minute < end and (minute - begin) % step == 0):
                            expected.append(stamp)
                    self.assertEqual(list(scheduled.slots(rule, zone, lower, upper)), expected)

    def test_enqueue_binds_identity_and_keeps_existing_plan_and_state(self):
        rng = self.rng()
        with closing(sqlite3.connect(":memory:")) as db, self.replay() as trace:
            db.row_factory = sqlite3.Row
            ledger.install(db)
            scheduled.install(db)
            db.row_factory = None
            expected = {}
            for index in range(30):
                routine = rng.choice(("collect", "review"))
                event = rng.choice((None, "", "event", "other-event"))
                due = 1800000000 + rng.randrange(3)
                revision = f"revision-{index}"
                changed = due + index
                trace.append(("enqueue", revision, routine, due, changed, event))
                identity = hashlib.sha256(json.dumps([routine, due if event is None else event]).encode()).hexdigest()[:32]
                self.assertEqual(scheduled.enqueue(db, revision, routine, due, changed, event=event),
                                 (identity, identity not in expected))
                if identity not in expected:
                    self.assertEqual(db.execute("SELECT state FROM schedule_occurrences WHERE id=?",
                                                (identity,)).fetchone(), ("ready",))
                    db.execute("UPDATE schedule_occurrences SET state='expired' WHERE id=?", (identity,))
                    expected[identity] = (revision, routine, due, event, "expired", changed)
                self.assertEqual({row[0]: row[1:] for row in db.execute(
                    "SELECT id,plan,routine,due,event,state,changed FROM schedule_occurrences"
                )}, expected)
            trace.append(("enqueue", "original", "collect", 1, 1, "replayed"))
            identity, inserted = scheduled.enqueue(db, "original", "collect", 1, 1, event="replayed")
            self.assertTrue(inserted)
            trace.append(("enqueue", "replacement", "collect", 2, 2, "replayed"))
            self.assertEqual(scheduled.enqueue(db, "replacement", "collect", 2, 2, event="replayed"),
                             (identity, False))
            self.assertEqual(db.execute("SELECT plan,due,state FROM schedule_occurrences WHERE id=?",
                                        (identity,)).fetchone(), ("original", 1, "ready"))

    def test_tick_rebinds_events_expires_stale_work_and_limits_launches(self):
        rng = self.rng()
        base = datetime(2026, 1, 5, 9, tzinfo=timezone.utc).timestamp()
        window = {"days": ["mon"], "start": "09:00", "end": "10:00"}
        timing = {"window": {"days": ["mon"], "start": "07:00", "end": "08:00"},
                  "every_minutes": 5}
        binding = {"approved_at": base - 3 * 3600, "project": "project",
                   "chat": "primary", "generation": "binding"}
        plans = [{"id": f"calendar-{index}", "mode": "scheduled", "timing": timing, "file": f"calendar-{index}.md"}
                 for index in range(5)]
        plans.extend({"id": key, "mode": "event", "file": f"{key}.md"} for key in ("events", "launched"))
        for case in range(5):
            rng.shuffle(plans)
            config = {"revision": "current", "catch_up_hours": 2, "timezone": "UTC",
                      "window": window, "routines": plans}
            with closing(sqlite3.connect(":memory:")) as db, self.replay(case=case) as trace:
                db.row_factory = sqlite3.Row
                ledger.install(db)
                scheduled.install(db)

                def enqueue(plan, routine, due, *, event=None, state="ready"):
                    trace.append(("enqueue", plan, routine, due, event, state))
                    key, _ = scheduled.enqueue(db, plan, routine, due, base, event=event)
                    if state != "ready":
                        db.execute("UPDATE schedule_occurrences SET state=? WHERE id=?", (state, key))
                    return key

                def occurrences():
                    return {row["id"]: dict(row) for row in db.execute("SELECT * FROM schedule_occurrences")}

                names = [item["id"] for item in plans if item["mode"] == "scheduled"]
                blocked, reviewing = names[:2]
                stale = enqueue("previous", names[-1], base - 20)
                old = enqueue("current", names[-1], base - 4 * 3600)
                carried = [enqueue("previous", "events", base - 86400, event="first"),
                           enqueue("previous", "events", base - 10, event="second", state="expired")]
                launched = enqueue("previous", "launched", base - 10, event="sent", state="expired")
                db.execute("""INSERT INTO schedule_attempts
                    (id,attempt,token,project,chat,host,launch_requested) VALUES (?,?,?,?,?,?,?)""",
                           (launched, 1, "claim", "project", "primary", "local", base - 5))
                enqueue("current", blocked, base - 19, state=rng.choice(("launching", "started")))
                enqueue("current", reviewing, base - 18, state="review")

                trace.append(("tick", base - 1))
                with patch.object(scheduled.secrets, "token_hex", side_effect=AssertionError("outside window")):
                    self.assertEqual(scheduled.tick(db, config, binding, "dispatcher", base - 1)["work"], [])
                queued = occurrences()
                for key in (stale, old, launched):
                    self.assertEqual(queued[key]["state"], "expired")
                self.assertEqual(queued[launched]["plan"], "previous")
                for key in carried:
                    self.assertEqual((queued[key]["plan"], queued[key]["state"]), ("current", "ready"))
                for routine in names:
                    ready = [row for row in queued.values() if row["routine"] == routine and row["state"] == "ready"]
                    self.assertEqual(len(ready), 3)
                    self.assertEqual(sorted(row["due"] for row in ready),
                                     [base - 7200 + offset * 300 for offset in range(3)])

                candidates = sorted((row["due"], key, row["routine"]) for key, row in queued.items()
                                    if row["plan"] == "current" and row["state"] == "ready" and row["due"] <= base
                                    and row["routine"] not in (blocked, reviewing))
                first_by_routine = {}
                for _, key, routine in candidates:
                    first_by_routine.setdefault(routine, key)
                expected = list(first_by_routine.values())[:2]
                trace.append(("tick", base))
                outcomes = []
                for _ in range(2):
                    db.execute("SAVEPOINT replay_tick")
                    with patch.object(scheduled.secrets, "token_hex",
                                      side_effect=[f"{rng_value:032x}" for rng_value in (case * 2 + 1, case * 2 + 2)]):
                        result = scheduled.tick(db, config, binding, "dispatcher", base)
                    rows = occurrences()
                    self.assertEqual([job["id"] for job in result["work"]], expected)
                    self.assertEqual(sum(row["state"] in {"launching", "started"} for row in rows.values()), 3)
                    for routine in [*names, "events", "launched"]:
                        in_flight = [row for row in rows.values() if row["routine"] == routine
                                     and row["state"] in {"launching", "started", "review"}]
                        self.assertLessEqual(len(in_flight), 1)
                    outcomes.append((result, rows))
                    db.execute("ROLLBACK TO replay_tick")
                    db.execute("RELEASE replay_tick")
                self.assertEqual(*outcomes)

    def test_tick_leaves_future_work_ready_even_with_spare_capacity(self):
        now = datetime(2026, 1, 5, 9, tzinfo=timezone.utc).timestamp()
        binding = {"approved_at": now - 3600, "project": "project",
                   "chat": "primary", "generation": "binding"}
        config = {"revision": "current", "catch_up_hours": 2, "timezone": "UTC",
                  "window": {"days": ["mon"], "start": "09:00", "end": "10:00"},
                  "routines": [{"id": key, "mode": "event", "file": f"{key}.md"}
                               for key in ("due", "future")]}
        with closing(sqlite3.connect(":memory:")) as db, self.replay() as trace:
            db.row_factory = sqlite3.Row
            ledger.install(db)
            scheduled.install(db)
            ids = {}
            for routine, offset in (("future", self.rng().randrange(1, 60)), ("due", 0)):
                trace.append(("enqueue", routine, now + offset, now, "incoming"))
                ids[routine], _ = scheduled.enqueue(
                    db, "current", routine, now + offset, now, event="incoming")
            trace.append(("tick", now))
            with patch.object(scheduled.secrets, "token_hex", return_value="a" * 32):
                jobs = scheduled.tick(db, config, binding, "dispatcher", now)["work"]
            self.assertEqual([job["id"] for job in jobs], [ids["due"]])
            self.assertEqual(dict(db.execute("SELECT id,state FROM schedule_occurrences")),
                             {ids["due"]: "launching", ids["future"]: "ready"})

    def test_daily_briefing_expires_at_local_midnight(self):
        rng = self.rng()
        for zone in ("Asia/Kathmandu", "America/New_York"):
            now = datetime(2026, 11, 1, 9, tzinfo=ZoneInfo(zone)).timestamp()
            midnight = datetime(2026, 11, 1, tzinfo=ZoneInfo(zone)).timestamp()
            cutoff = now - 24 * 3600
            config = {"revision": "current", "catch_up_hours": 24, "timezone": zone, "routines": [
                {"id": "briefing", "timing": {"gate": "daily-briefing"}}, {"id": "calendar"},
            ]}
            binding = {"approved_at": cutoff + 3600 if zone == "Asia/Kathmandu" else cutoff - 60}
            cutoff = max(cutoff, binding["approved_at"])
            with closing(sqlite3.connect(":memory:")) as db, self.replay(zone=zone) as trace:
                db.row_factory = sqlite3.Row
                ledger.install(db)
                scheduled.install(db)
                expected = {}
                offsets = (-rng.randrange(2, 180), -1, 0, 1, rng.randrange(2, 180))
                inputs = [(routine, boundary + offset, event)
                          for routine, boundary in (("briefing", midnight), ("calendar", cutoff))
                          for offset in offsets for event in (None, f"keep-{offset}")]
                rng.shuffle(inputs)
                for routine, due, event in inputs:
                    trace.append(("enqueue", routine, due, event))
                    key, _ = scheduled.enqueue(db, "current", routine, due, now, event=event)
                    bound = midnight if routine == "briefing" else cutoff
                    expected[key] = "expired" if event is None and due < bound else "ready"
                trace.append(("expire calendar work", now))
                self.assertEqual(scheduled.expire_calendar_work(db, config, binding, now),
                                 list(expected.values()).count("expired"))
                self.assertEqual(dict(db.execute("SELECT id,state FROM schedule_occurrences")), expected)
                self.assertEqual(scheduled.expire_calendar_work(db, config, binding, now), 0)


class MemoryProperties(PropertyReplay, LedgerFixture):
    def test_search_and_preferences_follow_dispute_resolution_and_expiry(self):
        rng = self.rng()
        for category in ("fact", "lesson", "decision", "episode", "preference"):
            with self.replay(category=category) as trace:
                start = self.stamp
                key = f"record-{category}"
                keyword = f"marble{rng.randrange(1000000)}{category}"
                contents = [f'{keyword} "north"', f'{keyword} "south"']
                variants = rng.sample(contents, 2)
                expiry = datetime.fromtimestamp(start + 60, timezone.utc).isoformat()
                options = ("--category", category, "--source", "operator", "--evidence", "observed",
                           "--expires", expiry)
                add, search, resolve = ("memory", "add", key), ("memory", "search"), ("memory", "resolve", key)
                trace.append((*add, variants[0], *options))
                incumbent = self.command(*add, variants[0], *options)
                trace.append((*add, variants[0], *options))
                self.assertEqual(self.command(*add, variants[0], *options), incumbent)
                trace.append((*search, keyword))
                self.assertEqual([row["rev"] for row in self.command(*search, keyword)],
                                 [] if category == "preference" else [1])
                self.stamp += 1
                trace.append((*add, variants[1], *options))
                self.assertEqual(self.command(*add, variants[1], *options)["status"], "disputed")
                trace.append((*search, keyword))
                self.assertEqual(self.command(*search, keyword), [])

                history = ("memory", "list", "--all", "--key", key)
                rows = self.command(*history)
                self.assertEqual([(row["rev"], row["status"]) for row in rows],
                                 [(2, "disputed"), (1, "active" if category == "preference" else "disputed")])
                if category == "preference":
                    record, = self.command("memory", "preferences")
                    self.assertEqual((record["rev"], record["content"], record["pending_conflict"]),
                                     (1, variants[0], True))

                choice = str(rng.choice((1, 2)))
                provenance = ("--source", "operator", "--evidence", "confirmed")
                trace.append((*resolve, choice, "--latest", "1", *provenance))
                with self.assertRaisesRegex(ValueError, "revision conflict"):
                    self.command(*resolve, choice, "--latest", "1", *provenance)
                self.assertEqual(self.command(*history), rows)
                trace.append((*resolve, choice, "--latest", "2", *provenance))
                self.command(*resolve, choice, "--latest", "2", *provenance)
                rows = self.command(*history)
                self.assertEqual([(row["rev"], row["status"]) for row in rows],
                                 [(3, "active"), (2, "archived"), (1, "archived")])
                self.assertEqual((rows[0]["supersedes"], rows[0]["content"]),
                                 (int(choice), variants[int(choice) - 1]))

                term = variants[int(choice) - 1].split()[-1]
                query = f"({keyword} {term})*"
                trace.append((*search, query))
                self.assertEqual([row["rev"] for row in self.command(*search, query)],
                                 [] if category == "preference" else [3])
                self.assertEqual(self.command(*search, f"NEAR({keyword} OR *)"), [])
                if category == "preference":
                    record, = self.command("memory", "preferences")
                    self.assertEqual(record["rev"], 3)
                    self.assertNotIn("pending_conflict", record)
                self.stamp = start + 60
                trace.append(("advance clock", self.stamp))
                self.assertEqual(self.command(*search, keyword), [])
                self.assertEqual(self.command("memory", "preferences"), [])
                feedback = ("feedback", key, "--subject", "Retained memory", "--outcome", "reviewed",
                            "--evidence", "operator response")
                trace.extend((feedback, feedback, ("reflect",)))
                self.assertEqual(self.command(*feedback), self.command(*feedback))
                reflection = self.command("reflect")
                self.assertEqual(reflection["archived"], [{"key": key, "rev": 3}])
                self.assertEqual([row["id"] for row in reflection["feedback_for_review"]], [key])
                trace.append(("reflect", "--ack", key))
                self.command("reflect", "--ack", key)
                trace.append(("reflect",))
                self.assertIsNone(self.command("reflect"))

    def test_search_orders_equal_keyword_matches_by_recency_and_key(self):
        rng = self.rng()
        base = self.stamp
        for case in range(4):
            query = f"granite{case}"
            records = [(f"match-{case}-{index}", base + rng.randrange(4) * 86400)
                       for index in range(7)]
            rng.shuffle(records)
            with self.replay(query=query) as trace:
                expiry = base + 4 * 86400
                for key, verified in records:
                    self.stamp = verified
                    args = ("memory", "add", key, f"{query} quarry", "--source", "report",
                            "--evidence", "verified")
                    if key.endswith(("-0", "-1")):
                        args += ("--expires", datetime.fromtimestamp(expiry, timezone.utc).isoformat())
                    trace.append((verified, args))
                    self.command(*args)
                order = [key for key, _ in sorted(records, key=lambda record: (-record[1], record[0]))]
                for self.stamp, expected in (
                    (expiry - 1, order),
                    (expiry, [key for key in order if not key.endswith(("-0", "-1"))]),
                ):
                    trace.append((self.stamp, ("memory", "search", query)))
                    rows = self.command("memory", "search", query)
                    self.assertEqual([row["key"] for row in rows], expected)
                    self.assertEqual(self.command("memory", "search", query), rows)

    def test_working_memory_shares_byte_budget_across_categories(self):
        rng = self.rng()
        payload = "雪éa" * rng.randrange(30, 46)
        with self.replay(payload=payload) as trace:
            keys = [f"item-{index:02d}" for index in range(18)]
            rng.shuffle(keys)
            for key in keys:
                trace.append(("add preference, workload, commitment and pinned fact", key))
                self.command("memory", "add", key, payload, "--category", "preference", "--source",
                             "operator", "--evidence", "confirmed")
                self.command("memory", "add", f"fact-{key}", payload, "--source", "report", "--evidence",
                             "confirmed", "--confidence", "high", "--pin")
                self.add("workload", key, "--title", payload)
                self.add("commitment", key, "--title", payload)

            trace.append(("working_memory",))
            selected = ledger.working_memory(self.db)
            encoded = json.dumps(selected, indent=2, ensure_ascii=False)
            self.assertLessEqual(len(encoded.encode("utf-8")) + 2 * encoded.count("\n"), 2048)
            self.assertEqual(ledger.working_memory(self.db), selected)
            self.assertEqual(set(selected), {"preferences", "workloads", "commitments", "pinned_facts"})
            for category, records in selected.items():
                self.assertTrue(any(payload in record.values() for record in records), category)
                self.assertLess(len(records), len(keys), category)

    def test_work_and_commitment_walks_preserve_revision_on_rejection(self):
        allowed = {
            "workload": {
                "proposed": "ready parked unknown", "ready": "running waiting blocked parked unknown",
                "running": "completed failed waiting blocked parked unknown",
                "waiting": "running ready blocked parked unknown", "blocked": "ready running waiting parked unknown",
                "parked": "ready proposed", "unknown": "proposed ready running waiting blocked parked",
                "completed": "", "failed": "ready parked",
            },
            "commitment": {
                "open": "in-progress waiting blocked completed cancelled parked",
                "in-progress": "open waiting blocked completed cancelled parked",
                "waiting": "open in-progress blocked completed cancelled parked",
                "blocked": "open in-progress waiting completed cancelled parked", "parked": "open cancelled",
                "completed": "", "cancelled": "",
            },
        }
        rng = self.rng()
        for kind, graph in allowed.items():
            for case in range(8):
                with self.replay(kind=kind, case=case) as trace:
                    key = f"change-{case}"
                    trace.append((kind, "add", key))
                    record = self.add(kind, key)
                    revision = 1
                    state = next(iter(graph))
                    self.assertEqual((record["state"], record["revision"]), (state, revision))
                    for _ in range(8):
                        permitted = graph[state].split()
                        target = rng.choice(permitted if permitted and rng.randrange(3) else sorted(graph))
                        args = (kind, "update", key, "--revision", str(revision), "--state", target)
                        if target in ("completed", "failed") and target != state:
                            name = "outcome.json"
                            (self.bot / "evidence" / name).write_text(json.dumps({
                                "schema": 1, "kind": kind, "id": key, "criteria": "suite passes",
                                "result": "passed" if target == "completed" else "failed", "run_id": "build",
                            }))
                            args += ("--receipt", name)
                        trace.append(args)
                        if target in permitted:
                            self.command(*args)
                            state, revision = target, revision + 1
                        elif target == state:
                            self.command(*args)
                        else:
                            with self.assertRaisesRegex(ValueError, "invalid transition"):
                                self.command(*args)
                        actual = self.command(kind, "show", key)
                        self.assertEqual((actual["state"], actual["revision"]), (state, revision))
