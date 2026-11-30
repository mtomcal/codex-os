#!/usr/bin/env python3
"""Run one bounded operation inside a Codex bot project."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

import briefing_gate
import dispatch
import fleet
import ledger
import monitor
import release
import scheduled
import storage

ROOT = Path(__file__).resolve().parent


def select_bot(root, identifier):
    if identifier is None:
        cwd = Path.cwd().resolve()
        bots = root / "bots"
        identifier = cwd.relative_to(bots).parts[0] if cwd.is_relative_to(bots) and cwd != bots else fleet.CHIEF
    if not fleet.IDENTIFIER.fullmatch(identifier):
        raise ValueError("Invalid bot identifier")
    bot = root / "bots" / identifier
    if bot.resolve() != bot or not (bot / "bot.json").is_file():
        raise ValueError("Unknown bot project. Run init to prepare the initial projects.")
    return bot


def briefing(db, period):
    since = time.time() - (7 if period == "week" else 1) * 86400
    rows = db.execute("""SELECT * FROM monitor_findings WHERE created>=?
        ORDER BY priority='attention' DESC, created DESC, id DESC LIMIT 20""", (since,))
    findings = [dict(dict(row), evidence=json.loads(row["evidence"])) for row in rows]
    outcomes = ledger.recent(db, since)
    work = ledger.summary(db)
    for workload in work["workloads"]:
        ledger.with_observation(db, workload)
    return {"period": period, "findings": findings, "verified_outcomes": outcomes, "work": work}


def recover(db, args, bot):
    def read(filename):
        path = bot / filename
        if path.resolve() != path or not path.is_file():
            raise ValueError(f"Restore the local bot file {filename}")
        return path.read_text(encoding="utf-8")

    if (bot / "bot.json").is_symlink():
        raise ValueError("Restore the local bot file bot.json")
    manifest = fleet._record(bot)
    state = scheduled.primary_state(db, args, manifest, include_work=False)
    startup = {name: read(name) for name in ("SOUL.md", "AGENTS.md")}
    routine = None
    if args.routine:
        filename = f"routines/{args.routine}.md"
        if not any(entry.get("id") == args.routine and entry.get("file") == filename
                   for entry in manifest.get("routines", [])):
            raise ValueError("Use a registered routine")
        routine = {"file": filename, "contents": read(filename)}

    schedule = None
    config = scheduled.plan(bot, manifest)
    if config is not None:
        revision = config["revision"]
        binding = db.execute(
            "SELECT 1 FROM schedule_binding WHERE slot=1 AND plan=? AND chat=?",
            (revision, args.chat),
        ).fetchone()
        schedule = {"revision": revision, "bound": binding is not None}
    quiet_memory = None
    if ledger.quiet_memory_approved(manifest):
        quiet_memory = ("Save durable preferences, verified facts and corrections, and verified lessons as soon as supported "
                        "during the current turn. Follow the same-turn private memory workflow in "
                        ".agents/skills/consolidate-memory/SKILL.md. For projects with the original reflection-only skill, "
                        "use ../../docs/ledger.md#save-private-memory-during-an-ordinary-turn.")
    manifest["dispatcher_thread"] = scheduled.dispatcher_thread(db)
    if "preferences" in (manifest.get("setup") or {}):
        del manifest["setup"]["preferences"]
    return {"bot": manifest, "startup": startup, "working_memory": ledger.working_memory(db),
            "quiet_memory": quiet_memory, "routine": routine, "schedule": schedule, **state}


def read_only(args):
    command = args.command
    if command in {"status", "source-list", "findings"}:
        return True
    if command == "briefing":
        return not args.pending and args.delivered is None
    if command == "reflect" or (command == "memory" and args.action == "reflect"):
        return args.primary
    if command == "memory":
        return args.action in {"preferences", "list", "index", "search"}
    if command == "evidence":
        return args.action == "resolve"
    if command in ledger.STATES:
        return (args.action in {"list", "show"}
                or (args.action == "permissions" and args.plan is None and args.decisions is None))
    if command == "dispatch":
        return args.dispatch_action in {"list", "show"} or (
            args.dispatch_action == "permissions" and args.decisions is None)
    if command == "schedule":
        return args.operation in {"status", "attempts"}
    if command == "provision-bot":
        return not (args.reserve or args.remember or args.activate or args.confirm_baseline)
    return False


def workspace_home(explicit):
    if explicit is not None:
        return Path(explicit).expanduser().resolve()
    entry = Path(os.path.abspath(__file__))
    if entry.parent != ROOT and entry.is_symlink():
        return entry.parent.resolve()
    configured = os.environ.get("CODEXOS_HOME")
    if configured:
        return Path(configured).expanduser().resolve()
    cwd = Path.cwd().resolve()
    if cwd.is_relative_to(ROOT / "bots"):
        return ROOT
    return (Path.home() / ".codex-os").resolve()


def main(argv=None, root=None):
    parser = argparse.ArgumentParser(description=__doc__)
    location = parser.add_mutually_exclusive_group()
    location.add_argument("--home", type=Path, help="Fleet directory (default: CODEXOS_HOME or ~/.codex-os)")
    location.add_argument("--root", type=Path, help="Use an explicit legacy fleet directory")
    parser.add_argument("--bot", help="Bot project ID (defaults to the current bot, or chief-of-staff)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="Prepare proposed projects and shared directories")
    sub.add_parser("status", help="Check this project's durable state")
    report = sub.add_parser("briefing", help="Read recent evidence and open work")
    report.add_argument("--period", choices=("day", "week"), default="day")
    delivery = report.add_mutually_exclusive_group()
    delivery.add_argument("--pending", action="store_true", help="Stage new work, findings and due decisions for delivery")
    delivery.add_argument("--delivered", metavar="TOKEN", help="Acknowledge the staged daily briefing after delivery")
    for module in (fleet, ledger, monitor, dispatch, scheduled, release):
        module.commands(sub)
    args = parser.parse_args(argv)
    if args.command == "release":
        return release.verify(args)
    root = workspace_home(args.home or args.root or root)
    if args.command == "init":
        return [record["id"] for record in fleet.bootstrap(root)]
    bot = select_bot(root, args.bot)
    if args.command in {"mailbox", "create-bot", "fleet-list"}:
        return fleet.run(None, args, root, bot)
    database = fleet.bot_database(bot)

    def install(db):
        fleet.install_bot(db, fleet._record(bot))

    if args.command == "memory" and not database.exists():
        if args.action == "index":
            return ledger.memory_index(limit=args.limit, after=args.after)
        if args.action == "search":
            return ledger.memory_search(None, args.query, args.category, args.limit)
    if args.command == "state" and args.operation in {"recover", "snapshot"}:
        with storage.connect(database, install) as db:
            result = (recover(db, args, bot) if args.operation == "recover"
                      else scheduled.primary_state(db, args, fleet._record(bot)))
        with storage.connect(database, install, write=True) as db:
            scheduled.record_observation(db, args, result)
        return result
    if args.command == "heartbeat" and not args.operations and args.ack is None:
        manifest = fleet._record(bot)
        if (manifest.get("setup") or {}).get("delegated_heartbeat"):
            with storage.connect(database, install) as db:
                wakeup = scheduled.wakeup(db, bot, manifest)
                messages = fleet.deliveries(db, root, bot)
                if messages:
                    return {**(wakeup or {}), "mailbox": messages}
                return wakeup
    with storage.connect(database, install, write=not read_only(args)) as db:
        return run(db, args, root, bot, database)


def run(db, args, root, bot, database):
    if args.command == "status":
        return {"bot": bot.name, "database": str(database),
                "integrity": db.execute("PRAGMA quick_check").fetchone()[0],
                "sources": db.execute("SELECT count(*) FROM monitor_sources").fetchone()[0]}
    if args.command in {"schedule", "state"}:
        return scheduled.run(db, args, bot)
    if args.command == "dispatch":
        return dispatch.run(db, args, root, bot)
    if args.command == "provision-bot":
        return fleet.provision(db, args, root, bot)
    if args.command == "briefing":
        if args.pending or args.delivered is not None:
            if args.period != "day":
                raise ValueError("Delivery tracking is for the daily briefing")
            if args.delivered is not None:
                return briefing_gate.delivered(db, args.delivered)
            return briefing_gate.stage(db, ledger.now())
        return briefing(db, args.period)
    if args.command == "heartbeat":
        if args.ack is not None:
            return fleet.deliveries(db, root, bot, ack=args.ack)
        findings = monitor.run(db, args, root, bot)
        reminders = ledger.due(db)
        messages = fleet.deliveries(db, root, bot)
        workers = dispatch.pending(db)
        cleanup = dispatch.cleanup_candidates(root, workers)
        handoffs = dispatch.pending_handoffs(db)
        if workers or findings or reminders or messages or handoffs:
            return {"findings": findings or [], "commitments": reminders or [], "mailbox": messages,
                    "workers_to_check": workers, "workers_to_archive": cleanup,
                    "pending_handoffs": handoffs}
        return None
    if args.command in monitor.COMMANDS:
        return monitor.run(db, args, root, bot)
    return ledger.run(db, args, root, bot)


if __name__ == "__main__":
    try:
        result = main()
        if isinstance(result, bytes):
            sys.stdout.buffer.write(result)
        elif isinstance(result, str):
            print(result)
        elif result is not None:
            print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
    except (OSError, ValueError, sqlite3.Error) as exc:
        sys.exit(f"codexos: {exc}")
