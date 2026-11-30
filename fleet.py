"""Local bot projects. The set of published bot manifests is the fleet registry."""

import errno
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile

import briefing_gate
import dispatch
import ledger
import monitor
import scheduled
import storage


RUNTIME = Path(__file__).resolve().parent
MAILBOX = Path("shared/state/mailbox.sqlite")
MAILBOX_SCHEMA_VERSION = 1
CHIEF = "chief-of-staff"
DEFAULT_QUIET_MEMORY = "approved"
SEEDS = (
    (CHIEF, "Engineering Chief of Staff",
     "Track commitments, engineering workloads, dependencies and decisions. Recommend the next intervention that evidence supports.", None),
    ("eval-monitor", "Evaluation Monitor",
     "Compare measurements from approved evaluation runs. Report regressions, repeated plateaus and improvements with the run references.", CHIEF),
)
IDENTIFIER = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
THREAD_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
CADENCE = {
    "heartbeat": "Every 30 minutes during agreed weekday working hours",
    "morning-briefing": "Start of each working day",
    "strategic": "Twice per working day",
    "end-of-day": "End of each working day",
    "reflect": "Daily after the end-of-day review",
    "weekly-review": "Friday near the end of the working day",
}
FOLDERS = ("inbox", "outbox", "state", "reports", "evidence")


def bot_database(bot):
    folder = bot / "state"
    database = folder / "agent.sqlite3"
    if (folder.is_symlink() or database.is_symlink()
            or (database.exists() and not database.is_file())):
        raise ValueError("expected a local bot state directory and database")
    return database


def install_bot(db, manifest):
    for module in (ledger, monitor, dispatch, scheduled, briefing_gate):
        module.install(db)
    install(db)
    ledger.import_setup_preferences(db, (manifest.get("setup") or {}).get("preferences", []))


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS bot_provisioning (
        bot TEXT PRIMARY KEY, candidate TEXT, verified INTEGER NOT NULL DEFAULT 0)""")
    db.execute("""CREATE TABLE IF NOT EXISTS bot_baseline_proofs (
        bot TEXT NOT NULL, routine TEXT NOT NULL, path TEXT NOT NULL, chat TEXT NOT NULL,
        project TEXT NOT NULL, revision TEXT NOT NULL, turn TEXT NOT NULL,
        PRIMARY KEY (bot,routine))""")
    db.execute("CREATE TABLE IF NOT EXISTS mailbox_seen (key TEXT PRIMARY KEY)")


def install_mailbox(db):
    db.execute("""CREATE TABLE IF NOT EXISTS assignments (
        key TEXT PRIMARY KEY, sender TEXT NOT NULL, recipient TEXT NOT NULL,
        objective TEXT NOT NULL, evidence TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        reported_at TEXT)""")


def commands(subparsers):
    create = subparsers.add_parser("create-bot", help="Prepare an inactive specialist project")
    create.add_argument("id", help="Lowercase identifier, e.g. delivery-tracker")
    create.add_argument("--name", required=True)
    create.add_argument("--mission", required=True)
    create.add_argument("--setup", type=Path, help="Confirmed setup JSON (see docs/fleet.md)")
    provision = subparsers.add_parser("provision-bot", help="Record local state for desktop bot provisioning")
    provision.add_argument("id")
    operations = provision.add_mutually_exclusive_group()
    operations.add_argument("--reserve", action="store_true")
    operations.add_argument("--remember", metavar="CHAT_ID")
    operations.add_argument("--activate", metavar="VERIFIED_CHAT_ID")
    operations.add_argument("--confirm-baseline", nargs=5,
                            metavar=("CHAT", "PROJECT", "ROUTINE", "REVISION", "TURN"),
                            help="Record a baseline verified by the desktop provisioner")
    subparsers.add_parser("fleet-list", help="List local project definitions")
    mail = subparsers.add_parser("mailbox", help="Exchange bounded assignments and evidence")
    actions = mail.add_subparsers(dest="mail_action", required=True)
    listing = actions.add_parser("list")
    listing.add_argument("--offset", type=int, default=0, help="Skip older result pages in steps of 100")
    assign = actions.add_parser("assign")
    assign.add_argument("to")
    assign.add_argument("key")
    assign.add_argument("objective")
    report = actions.add_parser("report")
    report.add_argument("key")
    report.add_argument("evidence")


def _validate_id(identifier):
    if len(identifier) > 64 or not IDENTIFIER.fullmatch(identifier):
        raise ValueError("Use a bot ID of up to 64 lowercase letters, digits or internal hyphens, starting with a letter")


def _record(directory):
    if directory.is_symlink():
        raise ValueError(f"Bot project must be a local directory: {directory}")
    try:
        record = json.loads((directory / "bot.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Cannot read the bot manifest in {directory}") from exc
    if not isinstance(record, dict) or record.get("id") != directory.name:
        raise ValueError(f"Bot ID does not match the project directory: {directory}")
    return record


def _line(value, field):
    if not isinstance(value, str) or not value.strip() or len(value) > 500 or len(value.splitlines()) != 1:
        raise ValueError(f"Setup {field} needs a single nonempty line of up to 500 characters")
    return value.strip()


def _routine_plan(value, *, delegated=False):
    if not isinstance(value, list) or len(value) > 20:
        raise ValueError("Setup routines needs an array of up to 20 entries")
    plan = {}
    modes = ("manual", "scheduled", "event") if delegated else ("manual", "scheduled")
    timing_key = "timing" if delegated else "schedule"
    for entry in value:
        if not isinstance(entry, dict) or entry.keys() - {"id", "mode", "skills", timing_key}:
            raise ValueError("Use the routine fields documented in docs/fleet.md")
        identifier = entry.get("id")
        mode = entry.get("mode")
        if not isinstance(identifier, str):
            raise ValueError("A routine needs an ID")
        _validate_id(identifier)
        if identifier in plan or mode not in modes:
            raise ValueError("Routines need unique IDs and a mode supported by the heartbeat plan")
        default_skills = {"heartbeat": ["heartbeat"], "reflect": ["consolidate-memory"]}
        skills = entry.get("skills", [])
        if not isinstance(skills, list) or len(skills) > 20 or any(not isinstance(skill, str) for skill in skills):
            raise ValueError("Routine skills needs an array of up to 20 skill IDs")
        for skill in skills:
            _validate_id(skill)
        skills = sorted(set(skills + default_skills.get(identifier, [])))
        if len(skills) > 20:
            raise ValueError("Routine skills can include up to 20 IDs including built-in skills")
        routine = {"id": identifier, "mode": mode, "skills": skills}
        if delegated and identifier == "heartbeat":
            raise ValueError("The delegated heartbeat is the dispatcher. List its workloads in routines")
        if mode == "scheduled":
            validator = scheduled.timing if delegated else _schedule
            routine[timing_key] = validator(entry.get(timing_key))
        elif timing_key in entry:
            raise ValueError("Timing is only available for scheduled routines")
        plan[identifier] = routine
    return list(plan.values())


def _schedule(value):
    fields = ("cadence", "window", "timezone")
    if not isinstance(value, dict) or value.keys() != set(fields):
        raise ValueError("Setup schedule must contain cadence, window and timezone")
    return {field: _line(value[field], field) for field in fields}


def _setup(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    fields = {"audience", "voice", "trigger", "result", "preferences", "approval",
              "approved_sources", "capabilities", "quiet_memory", "heartbeat", "routines", "delegated_heartbeat"}
    if not isinstance(data, dict) or data.keys() - fields:
        raise ValueError("Use the setup fields documented in docs/fleet.md")

    setup = {field: _line(data.get(field), field) for field in ("trigger", "result", "approval")}
    for field in ("audience", "voice"):
        if field in data:
            setup[field] = _line(data[field], field)
    if "audience" not in setup and "voice" not in setup:
        raise ValueError("Setup needs an audience or a voice")

    if "heartbeat" in data:
        heartbeat = data["heartbeat"]
        if heartbeat is not None and (not isinstance(heartbeat, dict) or
                                      heartbeat.keys() != {"cadence", "window", "timezone"}):
            raise ValueError("Setup heartbeat must be null or contain cadence, window and timezone")
        setup["heartbeat"] = None if heartbeat is None else _schedule(heartbeat)
    delegated = "delegated_heartbeat" in data
    if delegated:
        if "heartbeat" in data:
            raise ValueError("Choose one heartbeat configuration")
        setup["delegated_heartbeat"] = scheduled.plan_config(data["delegated_heartbeat"])
    if "routines" in data:
        setup["routines"] = _routine_plan(data["routines"], delegated=delegated)
        planned_heartbeat = next((routine for routine in setup["routines"] if routine["id"] == "heartbeat"), {})
        if "heartbeat" in setup and setup["heartbeat"] != planned_heartbeat.get("schedule"):
            raise ValueError("Setup heartbeat must agree with the scheduled heartbeat in routines")

    if delegated and not any(routine["mode"] != "manual" for routine in setup.get("routines", [])):
        raise ValueError("A delegated heartbeat needs scheduled or event-driven work")

    def lines(field):
        values = data.get(field, [])
        if not isinstance(values, list) or len(values) > 20:
            raise ValueError(f"Setup {field} needs an array of up to 20 entries")
        return [_line(value, field) for value in values]

    setup["preferences"] = lines("preferences")
    choices = {"setup": setup, "approved_sources": lines("approved_sources"),
               "capabilities": lines("capabilities")}
    if "quiet_memory" in data:
        quiet = data["quiet_memory"]
        if quiet not in ("approved", "denied", "unspecified"):
            raise ValueError("Setup quiet_memory must be approved, denied or unspecified")
        choices["quiet_memory"] = quiet
    return choices


def _create(root, identifier, name, mission, parent, *, setup=None, bootstrap=False):
    _validate_id(identifier)
    if not name.strip() or not mission.strip():
        raise ValueError("A bot needs a name and a mission")
    bots = root / "bots"
    bots.mkdir(exist_ok=True)
    if bots.is_symlink():
        raise ValueError("The fleet bots directory must not be a symlink")
    target = bots / identifier

    def existing():
        record = _record(target)
        if not bootstrap and (record["name"], record["mission"], record["parent"]) != (name, mission, parent):
            raise ValueError(f"The identifier {identifier} already belongs to a different definition")
        if setup is not None:
            recorded = {field: record.get(field) for field in ("setup", "approved_sources", "capabilities")}
            recorded_setup = recorded.get("setup")
            if isinstance(recorded_setup, dict) and "delegated_heartbeat" in recorded_setup:
                recorded["setup"] = {**recorded_setup,
                    "delegated_heartbeat": scheduled.plan_config(recorded_setup["delegated_heartbeat"])}
            if "quiet_memory" in setup:
                recorded["quiet_memory"] = (record.get("memory") or {}).get("quiet")
            if recorded != setup:
                raise ValueError(f"The identifier {identifier} already belongs to a different setup")
        return record

    if target.exists() or target.is_symlink():
        return existing()
    routines = list(CADENCE) if identifier == CHIEF else ["heartbeat", "reflect"]
    proposed_cadence = {key: CADENCE[key] for key in routines}
    if setup is not None and "heartbeat" in setup["setup"]:
        heartbeat = setup["setup"]["heartbeat"]
        if heartbeat is None:
            del proposed_cadence["heartbeat"]
        else:
            proposed_cadence["heartbeat"] = heartbeat["cadence"]
    if setup is not None and "routines" in setup["setup"]:
        proposed_cadence = {
            entry["id"]: entry.get("schedule", {}).get("cadence")
            for entry in setup["setup"]["routines"]
        }
        routines = list(proposed_cadence)
    manifest = {
        "version": 1, "model": "gpt-6.2-sol", "id": identifier, "name": name, "mission": mission,
        "parent": parent, "lifecycle": "proposed", "primary_thread": None, "dispatcher_thread": None,
        "completion_authorization": None,
        "memory": {"private": "SQLite ledger", "shared": "reviewed references only",
                   "quiet": DEFAULT_QUIET_MEMORY},
        "approved_sources": [], "capabilities": ["read approved local evidence", "write project reports"],
        "max_delegation_depth": int(identifier == CHIEF or (setup is not None and
                                    "delegated_heartbeat" in setup["setup"])),
        "escalation": ["access denied", "verified regression", "decision required"],
        "routines": [{"id": key, "proposed_cadence": cadence, "file": f"routines/{key}.md"}
                     for key, cadence in proposed_cadence.items()],
    }
    if setup is not None:
        manifest.update({field: setup[field] for field in ("setup", "approved_sources", "capabilities")})
        if "quiet_memory" in setup:
            manifest["memory"]["quiet"] = setup["quiet_memory"]
    with tempfile.TemporaryDirectory(dir=bots, prefix=".draft-") as scratch:
        draft = Path(scratch) / "project"
        shutil.copytree(RUNTIME / "templates" / "persistent-bot", draft)
        if identifier != CHIEF:
            for skill in ("create-bot", "strategic-initiative"):
                shutil.rmtree(draft / ".agents" / "skills" / skill)
            for routine in set(CADENCE) - set(routines):
                (draft / "routines" / f"{routine}.md").unlink()
        for folder in FOLDERS:
            (draft / folder).mkdir(parents=True, exist_ok=True)
        (draft / "bot.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        if (manifest.get("setup") or {}).get("preferences"):
            storage.install_schema(bot_database(draft), lambda db: install_bot(db, manifest))
        try:
            draft.rename(target)
        except OSError as exc:
            if exc.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                raise
            return existing()
    return manifest


def bootstrap(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root != RUNTIME:
        for name in ("codexos.py", "heartbeat.js", "dispatch-worker.js", "provision-bot.js", "docs"):
            link = root / name
            target = RUNTIME / name
            try:
                link.symlink_to(target, target_is_directory=name == "docs")
            except FileExistsError:
                if link.resolve() != target:
                    raise ValueError(f"The fleet path {name} already exists. Choose a separate fleet directory")
    for folder in ("work", "results"):
        (root / folder).mkdir(exist_ok=True)
    for folder in ("workloads", "tasks", "events", "reports", "state"):
        (root / "shared" / folder).mkdir(parents=True, exist_ok=True)
    seeds = [_create(root, *seed, bootstrap=True) for seed in SEEDS]
    for project in (root / "bots").iterdir():
        if project.is_symlink() or not (project / "bot.json").is_file():
            continue
        for folder in FOLDERS:
            (project / folder).mkdir(parents=True, exist_ok=True)
        manifest = _record(project)
        database = bot_database(project)
        if database.exists() or (manifest.get("setup") or {}).get("preferences"):
            storage.install_schema(database, lambda db: install_bot(db, manifest))
        for name in ("MEMORY.md", "USER.md"):
            if not (project / name).exists():
                contents = (RUNTIME / "templates" / "persistent-bot" / name).read_bytes()
                try:
                    with (project / name).open("xb") as target:
                        target.write(contents)
                except FileExistsError:
                    pass
    return seeds


def run(db, args, root, bot):
    if args.command == "mailbox":
        return _mailbox(args, root, bot)
    if args.command == "fleet-list":
        return [_record(p) for p in sorted((root / "bots").iterdir())
                if p.is_dir() and IDENTIFIER.fullmatch(p.name)]
    if args.command == "create-bot":
        if bot != root / "bots" / CHIEF:
            raise ValueError("Create a specialist from the Chief of Staff project")
        setup = _setup(args.setup) if args.setup is not None else None
        return _create(root, args.id, args.name, args.mission, CHIEF, setup=setup)
    raise ValueError(f"Unknown fleet command: {args.command}")


def _onboarding(project, chief, bot, thread):
    setup = bot.get("setup")
    if not isinstance(setup, dict):
        return None
    evidence_file = f"state/{bot['id']}-onboarding.json"
    evidence_path = chief / evidence_file
    try:
        evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        evidence = {}
    except (OSError, ValueError):
        return {"issue": f"Repair the onboarding evidence in {evidence_file}, then resume."}
    if not isinstance(evidence, dict):
        return {"issue": f"Repair the onboarding evidence in {evidence_file}, then resume."}

    if "routines" in setup:
        plan = setup["routines"]
    elif isinstance(evidence.get("plan"), dict) and "approval" in evidence["plan"]:
        try:
            _line(evidence["plan"]["approval"], "routine plan approval")
            plan = evidence["plan"].get("routines")
        except ValueError:
            plan = None
    else:
        return {"issue": f"Confirm the routine plan and record it in {evidence_file}, then resume."}
    try:
        plan = _routine_plan(plan, delegated="delegated_heartbeat" in setup)
    except ValueError as exc:
        return {"issue": f"Correct the saved routine plan ({exc}), then resume."}

    if "heartbeat" in setup:
        heartbeat = next((entry.get("schedule") for entry in plan if entry["id"] == "heartbeat"), None)
        if setup["heartbeat"] != heartbeat:
            return {"issue": "Reconcile the saved routine plan with the approved heartbeat, then resume."}

    entries = bot.get("routines")
    if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        return {"issue": "Restore the approved routine entries in bot.json, then resume."}
    reviews = evidence.get("reviews")
    if (not isinstance(reviews, dict) or evidence.get("main_chat") != thread
            or evidence.get("project") != str(project)):
        reviews = {}
    for routine in plan:
        identifier = routine["id"]
        filename = f"routines/{identifier}.md"
        cadence = routine.get("schedule", {}).get("cadence")
        matching = [entry for entry in entries if entry.get("id") == identifier]
        if (len(matching) != 1 or matching[0].get("file") != filename
                or (cadence is not None and matching[0].get("proposed_cadence") != cadence)):
            return {"issue": f"Restore the approved {identifier} entry in bot.json, then resume."}
        paths = [filename, *(f".agents/skills/{skill}/SKILL.md" for skill in routine["skills"])]
        digest = hashlib.sha256(json.dumps([routine, matching[0]], sort_keys=True).encode())
        for name in paths:
            path = project / name
            try:
                content = path.read_bytes() if path.resolve() == path and path.is_file() else b""
            except OSError:
                content = b""
            if not content.strip():
                return {"issue": f"Restore the approved file {name}, then resume."}
            digest.update(hashlib.sha256(content).digest())
        routine["file"] = filename
        routine["revision"] = digest.hexdigest()
        review = reviews.get(identifier)
        routine["review"] = review if isinstance(review, dict) and review.get("revision") == routine["revision"] else {}
    result = {"routines": plan, "evidence_file": evidence_file}
    if "delegated_heartbeat" in setup:
        try:
            config = scheduled.plan(project, bot)
        except ValueError as exc:
            return {"issue": str(exc)}
        result["dispatcher"] = {key: config[key] for key in ("minutes", "window", "timezone", "revision")}
        review = reviews.get("dispatcher")
        result["dispatcher"]["review"] = review if isinstance(review, dict) else {}
    return result


def _baseline_proofs(db, args, onboarding, project, primary, verified):
    if args.confirm_baseline is None and (not verified or not onboarding or "issue" in onboarding):
        return
    routines = (onboarding or {}).get("routines", [])
    if args.confirm_baseline is not None:
        chat, project_id, name, revision, turn = args.confirm_baseline
        if not verified or chat != primary or not project_id.strip() or not turn.strip() or not any(
            routine["id"] == name and routine["revision"] == revision
            and routine["review"].get("manual_turn") == turn
            and isinstance(routine["review"].get("manual_review"), str)
            and routine["review"]["manual_review"].strip()
            for routine in routines
        ):
            raise ValueError("Baseline proof must match the verified primary chat and current routine review")
        db.execute("INSERT OR REPLACE INTO bot_baseline_proofs VALUES (?,?,?,?,?,?,?)",
                   (args.id, name, str(project), chat, project_id, revision, turn))
    proofs = {row["routine"]: row for row in db.execute(
        "SELECT routine,project,revision,turn FROM bot_baseline_proofs WHERE bot=? AND path=? AND chat=?",
        (args.id, str(project), primary))}
    for routine in routines:
        proof = proofs.get(routine["id"])
        if proof and (proof["revision"], proof["turn"]) == (routine["revision"], routine["review"].get("manual_turn")):
            routine["verified_baseline_project"] = proof["project"]


def provision(db, args, root, chief):
    if chief != root / "bots" / CHIEF:
        raise ValueError("Provision specialists from the Chief of Staff project")
    _validate_id(args.id)
    project = chief.parent / args.id
    bot = _record(project)
    if bot.get("parent") != CHIEF or bot.get("lifecycle") not in {"proposed", "active"}:
        raise ValueError("Select a proposed or active specialist belonging to this chief")

    attempt = db.execute("SELECT candidate, verified FROM bot_provisioning WHERE bot=?", (args.id,)).fetchone()
    candidate = attempt["candidate"] if attempt else None
    primary = bot.get("primary_thread")
    verified = bool(primary and candidate == primary and attempt["verified"])
    thread = primary or candidate
    launch = False
    if args.reserve and not (attempt or thread) and bot["lifecycle"] == "proposed":
        db.execute("INSERT INTO bot_provisioning (bot) VALUES (?)", (args.id,))
        attempt = True
        launch = True
    if args.remember is not None:
        if not THREAD_ID.fullmatch(args.remember) or (thread and thread != args.remember):
            raise ValueError("The candidate chat ID is invalid or conflicts with the recorded chat")
        db.execute("""INSERT INTO bot_provisioning (bot, candidate) VALUES (?, ?)
            ON CONFLICT (bot) DO UPDATE SET candidate=excluded.candidate""", (args.id, args.remember))
        thread = args.remember
        attempt = True
    if args.activate is not None:
        if not THREAD_ID.fullmatch(args.activate) or args.activate != thread:
            raise ValueError("The verified chat must match the recorded candidate or binding")
        if bot["lifecycle"] == "proposed":
            bot.update(primary_thread=thread, lifecycle="active")
            with tempfile.TemporaryDirectory(dir=project, prefix=".provision-") as scratch:
                manifest = Path(scratch) / "bot.json"
                manifest.write_text(json.dumps(bot, indent=2) + "\n", encoding="utf-8")
                manifest.replace(project / "bot.json")
        db.execute("""INSERT INTO bot_provisioning (bot, candidate, verified) VALUES (?, ?, 1)
            ON CONFLICT (bot) DO UPDATE SET candidate=excluded.candidate, verified=1""", (args.id, thread))
        verified = True
    onboarding = _onboarding(project, chief, bot, thread)
    _baseline_proofs(db, args, onboarding, project, bot.get("primary_thread"),
                     verified and bot["lifecycle"] == "active")
    dispatcher = None
    if onboarding and onboarding.get("dispatcher"):
        database = bot_database(project)
        if database.exists():
            with storage.connect(database, lambda local: install_bot(local, bot)) as local:
                dispatcher = scheduled.dispatcher_thread(local)
    return {"project": str(project), "name": bot["name"], "lifecycle": bot["lifecycle"],
            "primary_thread": bot.get("primary_thread"), "dispatcher_thread": dispatcher,
            "candidate": thread, "verified": verified, "launch": launch,
            "onboarding": onboarding}


def _mailbox(args, root, bot):
    sender = bot.name
    filename = root / MAILBOX
    if args.mail_action == "assign":
        if sender != CHIEF:
            raise ValueError("Only the Chief of Staff assigns specialist work")
        _validate_id(args.to)
        if _record(root / "bots" / args.to).get("parent") != sender:
            raise ValueError("Select a specialist belonging to this chief")
        if not args.objective.strip() or len(args.objective) > 2000:
            raise ValueError("Supply a bounded objective of up to 2000 characters")
    if args.mail_action != "list":
        _validate_id(args.key)
    if args.mail_action == "report" and (not args.evidence.strip() or len(args.evidence) > 4000):
        raise ValueError("Supply a concise evidence reference of up to 4000 characters")

    listing = args.mail_action == "list"
    if listing and not filename.exists():
        return []
    with storage.connect(filename, install_mailbox, write=not listing,
                         version=MAILBOX_SCHEMA_VERSION) as connection:
        if listing:
            rows = connection.execute("""SELECT * FROM assignments WHERE sender=? OR recipient=?
                ORDER BY created_at DESC, key LIMIT 100 OFFSET ?""", (sender, sender, max(0, args.offset)))
            return [dict(row) for row in rows]

        if args.mail_action == "assign":
            connection.execute("""INSERT INTO assignments(key,sender,recipient,objective)
                VALUES (?,?,?,?) ON CONFLICT(key) DO NOTHING""",
                               (args.key, sender, args.to, args.objective))
        row = connection.execute("SELECT * FROM assignments WHERE key=?", (args.key,)).fetchone()
        if args.mail_action == "assign":
            if (row["sender"], row["recipient"], row["objective"]) != (sender, args.to, args.objective):
                raise ValueError("This assignment key is already in use")
        else:
            if row is None or row["recipient"] != sender:
                raise ValueError("No matching assignment for this specialist")
            if row["evidence"] is not None and row["evidence"] != args.evidence:
                raise ValueError("The assignment already has a different report")
            connection.execute("""UPDATE assignments SET evidence=?, reported_at=CURRENT_TIMESTAMP
                WHERE key=? AND evidence IS NULL""", (args.evidence, args.key))
        return dict(connection.execute("SELECT * FROM assignments WHERE key=?", (args.key,)).fetchone())


def deliveries(db, root, bot, *, ack=None):
    """Read local assignments and replies or acknowledge the selected keys."""
    mailbox = root / MAILBOX
    if not mailbox.is_file():
        if ack is not None:
            raise ValueError("No matching mailbox delivery")
        return []
    with storage.connect(mailbox, install_mailbox, version=MAILBOX_SCHEMA_VERSION):
        db.execute("ATTACH DATABASE ? AS shared_mail", (mailbox.as_uri() + "?mode=ro",))
        eligible = "(recipient=:bot OR (sender=:bot AND evidence IS NOT NULL))"
        if ack is not None:
            keys = sorted(set(ack))
            rows = db.execute(f"""SELECT key FROM shared_mail.assignments WHERE {eligible}
                AND key IN (SELECT value FROM json_each(:keys))""", {"bot": bot.name, "keys": json.dumps(keys)})
            if sorted(row["key"] for row in rows) != keys:
                raise ValueError("No matching mailbox delivery")
            db.executemany("INSERT OR IGNORE INTO mailbox_seen(key) VALUES(?)", ((key,) for key in keys))
            return {"acknowledged": keys}
        return [dict(row) for row in db.execute(f"""SELECT a.key,a.sender,a.recipient,a.objective,
            CASE WHEN recipient=:bot THEN NULL ELSE a.evidence END AS evidence
            FROM shared_mail.assignments a LEFT JOIN mailbox_seen s USING(key)
            WHERE s.key IS NULL AND {eligible} ORDER BY a.rowid LIMIT 5""", {"bot": bot.name})]
