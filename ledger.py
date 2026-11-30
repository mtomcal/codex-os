"""Transactional work, follow-ups and private memory for one bot."""
import argparse
import json
import re
from datetime import datetime, timezone

import permission_plan
import receipt_store


WORK = {
    "proposed": {"ready", "parked", "unknown"},
    "ready": {"running", "waiting", "blocked", "parked", "unknown"},
    "running": {"completed", "failed", "waiting", "blocked", "parked", "unknown"},
    "waiting": {"running", "ready", "blocked", "parked", "unknown"},
    "blocked": {"ready", "running", "waiting", "parked", "unknown"},
    "parked": {"ready", "proposed"},
    "unknown": {"proposed", "ready", "running", "waiting", "blocked", "parked"},
    "completed": set(),
    "failed": {"ready", "parked"},
}
COMMIT = {
    "open": {"in-progress", "waiting", "blocked", "completed", "cancelled", "parked"},
    "in-progress": {"open", "waiting", "blocked", "completed", "cancelled", "parked"},
    "waiting": {"open", "in-progress", "blocked", "completed", "cancelled", "parked"},
    "blocked": {"open", "in-progress", "waiting", "completed", "cancelled", "parked"},
    "parked": {"open", "cancelled"},
    "completed": set(),
    "cancelled": set(),
}
STATES = {"workload": WORK, "commitment": COMMIT}
INITIAL = {"workload": "proposed", "commitment": "open"}
SEARCH_CATEGORIES = ("fact", "lesson", "decision", "episode")
WORKING_MEMORY_BYTES = 2048


def now():
    return int(datetime.now(timezone.utc).timestamp())


def instant(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.utcoffset() is None:
            raise ValueError
        return int(parsed.timestamp())
    except (ValueError, OverflowError) as exc:
        raise argparse.ArgumentTypeError("use ISO 8601 with a UTC offset") from exc


def identifier(value):
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,79}", value):
        raise argparse.ArgumentTypeError("use a lowercase ID of 1 to 80 letters, digits, dots, underscores or hyphens")
    return value


def prose(value):
    if not value.strip() or len(value) > 4096:
        raise argparse.ArgumentTypeError("enter 1 to 4096 characters")
    return value.strip()


def install(db):
    db.execute("CREATE TABLE IF NOT EXISTS primary_thread_cursor (thread TEXT PRIMARY KEY, turn TEXT NOT NULL)")
    statements = [
        """CREATE TABLE IF NOT EXISTS ledger_items(
            kind TEXT, id TEXT, title TEXT NOT NULL, objective TEXT NOT NULL, owner TEXT NOT NULL,
            project TEXT, agent TEXT, source TEXT, criteria TEXT NOT NULL, state TEXT NOT NULL,
            origin TEXT, workload TEXT, dependency TEXT, blocker TEXT, milestone TEXT,
            next_action TEXT NOT NULL, human INTEGER NOT NULL DEFAULT 0,
            created INTEGER NOT NULL, updated INTEGER NOT NULL, due INTEGER, review INTEGER,
            revision INTEGER NOT NULL DEFAULT 1, reviewed INTEGER, reminded INTEGER,
            evidence TEXT, PRIMARY KEY(kind,id))""",
        """CREATE TABLE IF NOT EXISTS ledger_history(
            seq INTEGER PRIMARY KEY, kind TEXT, id TEXT, revision INTEGER, at INTEGER,
            state TEXT, evidence TEXT, UNIQUE(kind,id,revision))""",
        """CREATE TABLE IF NOT EXISTS ledger_memory(
            key TEXT, rev INTEGER, content TEXT, category TEXT, source TEXT,
            evidence TEXT, observed INTEGER, verified INTEGER, confidence TEXT,
            expires INTEGER, status TEXT, supersedes INTEGER,
            PRIMARY KEY(key,rev))""",
        """CREATE TABLE IF NOT EXISTS ledger_feedback(
            id TEXT PRIMARY KEY, subject TEXT NOT NULL, outcome TEXT NOT NULL,
            evidence TEXT NOT NULL, created INTEGER NOT NULL, reflected INTEGER)""",
    ]
    for statement in statements:
        db.execute(statement)
    permission_plan.install(db)
    if "pinned" not in {column[1] for column in db.execute("PRAGMA table_info(ledger_memory)")}:
        db.execute("ALTER TABLE ledger_memory ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='ledger_memory_fts'").fetchone():
        return

    db.execute("CREATE VIRTUAL TABLE ledger_memory_fts USING fts5(key, content)")
    categories = ", ".join(f"'{category}'" for category in SEARCH_CATEGORIES)
    db.execute(f"""INSERT INTO ledger_memory_fts(rowid,key,content)
        SELECT rowid,key,content FROM ledger_memory WHERE category IN ({categories})""")
    insert = f"""INSERT INTO ledger_memory_fts(rowid,key,content)
        SELECT new.rowid,new.key,new.content WHERE new.category IN ({categories});"""
    delete = "DELETE FROM ledger_memory_fts WHERE rowid=old.rowid;"
    for event, body in (("insert", insert), ("update", f"{delete} {insert}"), ("delete", delete)):
        db.execute(f"""CREATE TRIGGER ledger_memory_fts_{event} AFTER {event} ON ledger_memory
            BEGIN {body} END""")


def import_setup_preferences(db, preferences):
    for index, content in enumerate(preferences, 1):
        key = f"setup-preference-{index}"
        db.execute("""INSERT INTO ledger_memory(key,rev,content,category,source,evidence,observed,
            verified,confidence,status) SELECT ?,1,?,'preference','operator','bot.json',0,0,'high','active'
            WHERE NOT EXISTS (SELECT 1 FROM ledger_memory WHERE key=? OR
            (category='preference' AND source='operator' AND content=?))""", (key, content, key, content))


def bounded_limit(value, maximum):
    limit = int(value)
    if not 1 <= limit <= maximum:
        raise argparse.ArgumentTypeError(f"enter a limit from 1 to {maximum}")
    return limit


def commands(subparsers):
    for kind, states in STATES.items():
        actions = subparsers.add_parser(kind, help=f"Maintain the {kind} registry").add_subparsers(dest="action", required=True)
        actions.add_parser("list", help="Show up to 50 records, including parked and closed work")
        actions.add_parser("show").add_argument("id", type=identifier)
        if kind == "workload":
            permissions = actions.add_parser("permissions", help="Review or record a workload's permission plan")
            permissions.add_argument("id", type=identifier)
            permissions.add_argument("--plan", metavar="JSON")
            permissions.add_argument("--decisions", metavar="JSON")
        add = actions.add_parser("add")
        change = actions.add_parser("update")
        for op in (add, change):
            op.add_argument("id", type=identifier)
            for field in ("title", "objective", "owner", "criteria", "next-action"):
                op.add_argument("--" + field, type=prose, required=(op is add))
            for field in ("origin", "blocker", "milestone", "project", "agent"):
                op.add_argument("--" + field, type=prose)
            op.add_argument("--source", type=identifier, help="Local monitor source ID")
            op.add_argument("--workload", type=identifier, help="Associated workload ID")
            op.add_argument("--dependency", type=identifier, help="Wait until this workload completes")
            op.add_argument("--review", type=instant, help="Suppress review until this time")
            op.add_argument("--due", type=instant)
            op.add_argument("--human", choices=("yes", "no"))
        change.add_argument("--revision", type=int, required=True)
        change.add_argument("--state", choices=states)
        change.add_argument("--clear", action="append", choices=("review", "due", "dependency", "blocker", "workload", "source"), default=[])
        change.add_argument("--receipt", type=identifier, help="Verified run result filename directly under evidence/")
    subparsers.add_parser("strategic", help="Review up to three eligible items")
    evidence = subparsers.add_parser("evidence", help="Archive or retrieve accepted receipt bytes").add_subparsers(
        dest="action", required=True)
    for action in ("archive", "resolve"):
        entry = evidence.add_parser(action)
        entry.add_argument("kind", choices=STATES)
        entry.add_argument("id", type=identifier)
        entry.add_argument("revision", type=int, help="Ledger outcome revision")
        if action == "archive":
            entry.add_argument("--release-hot", action="store_true",
                               help="Release the original hot file after reviewing provenance and pins")
    memory = subparsers.add_parser("memory", help="Maintain source-attributed private knowledge").add_subparsers(dest="action", required=True)
    memory.add_parser("preferences", help="Read current operator preferences at startup")
    index = memory.add_parser("index", help="Print a page of active private records")
    index.add_argument("--limit", type=lambda value: bounded_limit(value, 50), default=50)
    index.add_argument("--after", type=identifier, help="Continue after the last key on the previous page")
    search = memory.add_parser("search", help="Search active long-term memory by literal terms")
    search.add_argument("query")
    search.add_argument("--category", choices=SEARCH_CATEGORIES)
    search.add_argument("--limit", type=lambda value: bounded_limit(value, 25), default=10)
    ls = memory.add_parser("list")
    ls.add_argument("--all", action="store_true", help="Include archived history")
    ls.add_argument("--key", type=identifier)
    add = memory.add_parser("add")
    add.add_argument("key", type=identifier, help="Stable topic or fact ID")
    add.add_argument("content", type=prose)
    add.add_argument("--source", type=prose, required=True)
    add.add_argument("--evidence", type=prose, required=True)
    add.add_argument("--category", choices=(*SEARCH_CATEGORIES, "preference"), default="fact")
    add.add_argument("--confidence", choices=("low", "medium", "high"), default="medium")
    add.add_argument("--expires", type=instant)
    add.add_argument("--pin", action="store_true", help="Include a high-confidence fact in working memory")
    add.add_argument("--replace", type=int, metavar="REV",
                     help="With --quiet, replace the latest reviewed revision in one write")
    resolve = memory.add_parser("resolve", help="Select the supported version of a fact after evidence review")
    resolve.add_argument("key", type=identifier)
    resolve.add_argument("rev", type=int)
    resolve.add_argument("--latest", type=int, required=True, help="Latest known revision for optimistic concurrency")
    resolve.add_argument("--source", type=prose, required=True)
    resolve.add_argument("--evidence", type=prose, required=True, help="Evidence used to resolve the contradiction")
    for operation in (add, resolve):
        operation.add_argument("--quiet", action="store_true", help="Capture during an ordinary turn when enabled in the manifest")
    fb = subparsers.add_parser("feedback")
    fb.add_argument("id", type=identifier)
    fb.add_argument("--subject", type=prose, required=True)
    fb.add_argument("--outcome", type=prose, required=True)
    fb.add_argument("--evidence", type=prose, required=True)
    for reflect_parser in (subparsers.add_parser("reflect"), memory.add_parser("reflect")):
        action = reflect_parser.add_mutually_exclusive_group()
        action.add_argument("--ack", nargs="+", type=identifier, metavar="ID",
                            help="Acknowledge feedback after saving extracted memories")
        action.add_argument("--primary", action="store_true", help="Read the primary thread and reflection cursor")
        action.add_argument("--advance-primary", nargs=3, metavar=("THREAD", "PREVIOUS", "TURN"),
                            help="Advance the primary cursor after saving extracted memories")


def item(db, kind, key):
    row = db.execute("SELECT * FROM ledger_items WHERE kind=? AND id=?", (kind, key)).fetchone()
    if row is None:
        raise ValueError(f"unknown {kind} {key}")
    return dict(row)


def inventory(db, kind):
    return [dict(r) for r in db.execute(
        "SELECT * FROM ledger_items WHERE kind=? ORDER BY updated DESC,id LIMIT 50", (kind,))]


def with_observation(db, record):
    if record["source"]:
        row = db.execute("""SELECT revision,observed,latest,baseline,outcome FROM monitor_sources
                            WHERE id=? AND revision IS NOT NULL""", (record["source"],)).fetchone()
        if row:
            record["observation"] = dict(row)
            for key in ("latest", "baseline"):
                if row[key] is not None:
                    record["observation"][key] = json.loads(row[key])
    return record


def registry(db, args, bot):
    kind = args.command
    if args.action == "list":
        return inventory(db, kind)
    if args.action == "show":
        record = with_observation(db, item(db, kind, args.id))
        return permission_plan.annotate(db, kind, args.id, record) if kind == "workload" else record
    if args.action == "permissions":
        current = item(db, kind, args.id)
        if args.plan is not None:
            permission_plan.add(db, kind, args.id, args.plan,
                                allow_new=current["state"] not in {"running", "completed"})
        if args.decisions is not None:
            permission_plan.decide(db, kind, args.id, args.decisions)
        return permission_plan.read(db, kind, args.id)
    fields = ("title", "objective", "owner", "criteria", "origin", "project", "agent", "source", "workload",
              "dependency", "blocker", "milestone", "next_action", "due", "review", "human")
    values = {key: getattr(args, key) for key in fields if getattr(args, key) is not None}
    if "human" in values:
        values["human"] = int(values["human"] == "yes")
    if args.action == "update":
        if set(values).intersection(args.clear):
            raise ValueError("a field cannot be both set and cleared")
        values.update(dict.fromkeys(args.clear))
    if values.get("source"):
        if not db.execute("SELECT 1 FROM monitor_sources WHERE id=?", (values["source"],)).fetchone():
            raise ValueError("register the approved monitor source first")
    for field in ("workload", "dependency"):
        if values.get(field):
            item(db, "workload", values[field])
    if values.get("dependency") and kind == "workload":
        cursor = values["dependency"]
        while cursor:
            if cursor == args.id:
                raise ValueError("cyclic workload dependency")
            cursor = item(db, "workload", cursor)["dependency"]
    stamp = now()
    if args.action == "add":
        if db.execute("SELECT 1 FROM ledger_items WHERE kind=? AND id=?", (kind, args.id)).fetchone():
            raise ValueError(f"{kind} {args.id} already exists")
        values.update(kind=kind, id=args.id, state=INITIAL[kind], created=stamp, updated=stamp)
        columns = ",".join(values)
        binds = ",".join("?" for _ in values)
        db.execute(f"INSERT INTO ledger_items({columns}) VALUES({binds})", tuple(values.values()))
    else:
        current = item(db, kind, args.id)
        if current["revision"] != args.revision:
            raise ValueError(f"revision conflict; read {kind} {args.id} again")
        if args.state and args.state != current["state"]:
            if args.state not in STATES[kind][current["state"]]:
                raise ValueError(f"invalid transition from {current['state']} to {args.state}")
            if kind == "workload" and args.state == "running":
                status = permission_plan.read(db, kind, args.id)["status"]
                if status != "ready":
                    raise ValueError(f"Required workload permissions are {status}")
            values["state"] = args.state
            if args.state in ("completed", "failed"):
                if "criteria" in values and values["criteria"] != current["criteria"]:
                    raise ValueError("update criteria separately before recording an outcome")
                values["evidence"] = receipt_store.accept(bot, args.receipt, current, args.state)
        elif args.receipt:
            raise ValueError("receipt requires a transition to completed or failed")
        if current["state"] in ("completed", "failed") and "criteria" in values:
            raise ValueError("preserve the criteria used by the recorded outcome")
        if all(current[key] == value for key, value in values.items()):
            return current
        if "due" in values and current["due"] != values["due"]:
            values["reminded"] = None
        values.update(updated=stamp, revision=args.revision + 1, reviewed=None)
        columns = ",".join(f"{key}=?" for key in values)
        db.execute(f"UPDATE ledger_items SET {columns} WHERE kind=? AND id=?", (*values.values(), kind, args.id))
    result = item(db, kind, args.id)
    db.execute("INSERT INTO ledger_history(kind,id,revision,at,state,evidence) VALUES(?,?,?,?,?,?)",
               (kind, args.id, result["revision"], stamp, result["state"], result["evidence"]))
    return result


def summary(db):
    result = {}
    for kind in STATES:
        result[kind + "s"] = [dict(r) for r in db.execute("""
            SELECT id,title,owner,state,next_action,due,human,revision,dependency,blocker,source
            FROM ledger_items WHERE kind=? AND state NOT IN ('completed','parked','cancelled','failed')
            ORDER BY human DESC,due IS NULL,due,updated,id LIMIT 20""", (kind,))]
    return result


def recent(db, since):
    records = db.execute("""
        SELECT h.kind,h.id,i.title,h.at,h.state,h.evidence FROM ledger_history h
        JOIN ledger_items i USING(kind,id)
        WHERE h.state IN ('completed','failed') AND h.evidence IS NOT NULL AND h.at>=?
        AND EXISTS (SELECT 1 FROM ledger_history prev WHERE prev.kind=h.kind AND prev.id=h.id
                    AND prev.revision=h.revision-1 AND prev.state!=h.state)
        ORDER BY h.at DESC,h.seq DESC LIMIT 20""", (since,))
    return [dict(dict(row), evidence=json.loads(row["evidence"])) for row in records]


def due(db):
    stamp = now()
    rows = [dict(r) for r in db.execute("""
        SELECT id,title,due,next_action FROM ledger_items WHERE kind='commitment'
        AND state NOT IN ('completed','parked','cancelled') AND due<=?
        AND reminded IS NOT due AND (review IS NULL OR review<=?)
        AND NOT (state='waiting' AND EXISTS (SELECT 1 FROM ledger_items d
                 WHERE d.kind='workload' AND d.id=ledger_items.dependency AND d.state='completed'))
        ORDER BY due,id LIMIT 10""", (stamp, stamp))]
    for row in rows:
        db.execute("UPDATE ledger_items SET reminded=due WHERE kind='commitment' AND id=?", (row["id"],))
    return rows


def strategic(db):
    stamp = now()
    rows = [dict(r) for r in db.execute("""
        SELECT a.kind,a.id,a.title,a.state,a.next_action,a.due,a.blocker,a.revision
        FROM ledger_items a LEFT JOIN ledger_items d ON d.kind='workload' AND d.id=a.dependency
        WHERE a.state NOT IN ('parked','completed','cancelled','failed')
        AND (a.review IS NULL OR a.review<=?)
        AND (a.dependency IS NULL OR d.state='completed')
        AND (a.state!='waiting' OR a.review IS NOT NULL OR a.dependency IS NOT NULL)
        AND (a.state NOT IN ('in-progress','running') OR a.review IS NOT NULL OR a.due<=? OR a.updated<=?)
        AND (a.reviewed IS NULL OR (a.dependency IS NOT NULL AND a.reviewed<d.updated))
        ORDER BY a.human DESC,a.due IS NULL,a.due,a.updated,a.kind,a.id LIMIT 3""",
        (stamp, stamp, stamp - 86400))]
    for row in rows:
        db.execute("UPDATE ledger_items SET reviewed=? WHERE kind=? AND id=?", (stamp, row["kind"], row["id"]))
    return rows or None


def preferences(db):
    rows = db.execute("""SELECT active.key,active.content,active.source,active.evidence,active.rev,
        EXISTS(SELECT 1 FROM ledger_memory AS pending WHERE pending.key=active.key
               AND pending.status='disputed' AND (pending.expires IS NULL OR pending.expires>:now)) AS conflict
        FROM ledger_memory AS active WHERE active.category='preference' AND active.source='operator'
        AND active.status='active' AND (active.expires IS NULL OR active.expires>:now)
        ORDER BY active.verified DESC,active.key LIMIT 100""", {"now": now()})
    result = []
    for row in rows:
        record = dict(row)
        if record.pop("conflict"):
            record["pending_conflict"] = True
        result.append(record)
    return result


def working_memory(db):
    work = summary(db)
    fields = ("id", "title", "state", "next_action")
    for records in work.values():
        records[:] = [{field: row[field] for field in fields} for row in records]
    facts = [dict(row) for row in db.execute("""SELECT key,content,source,evidence,rev FROM ledger_memory
        WHERE category='fact' AND pinned=1 AND confidence='high' AND status='active'
        AND (expires IS NULL OR expires>?) ORDER BY verified DESC,key LIMIT 20""", (now(),))]
    candidates = {"preferences": preferences(db), **work, "pinned_facts": facts}
    result = {category: [] for category in candidates}

    # Take turns across categories so a long list of preferences cannot crowd out work and pins.
    for index in range(max(map(len, candidates.values()))):
        for category, records in candidates.items():
            if index >= len(records):
                continue
            selected = result[category]
            selected.append(records[index])
            # Include the additional indentation when serialized inside the recovery object.
            encoded = json.dumps(result, indent=2, ensure_ascii=False)
            if len(encoded.encode("utf-8")) + 2 * encoded.count("\n") > WORKING_MEMORY_BYTES:
                selected.pop()
    return result


def memory_search(db, query, category, limit):
    # Quote every word so MATCH treats FTS5 operators as search terms.
    terms = dict.fromkeys(re.findall(r"[^\W_]+", query))
    if not terms:
        return []
    if len(terms) > 32:
        raise ValueError("Search accepts up to 32 distinct words")
    if db is None:
        return []
    literal = " AND ".join(f'"{term}"' for term in terms)
    return [dict(row) for row in db.execute("""SELECT m.* FROM ledger_memory_fts
        JOIN ledger_memory AS m ON m.rowid=ledger_memory_fts.rowid
        WHERE ledger_memory_fts MATCH :query AND m.status='active'
        AND (m.expires IS NULL OR m.expires>:now) AND (:category IS NULL OR m.category=:category)
        ORDER BY bm25(ledger_memory_fts, 2.0, 1.0) *
            (1.0 + 0.25 / (1.0 + max(0, :now-coalesce(m.verified,0)) / :recency_window)),
            m.verified DESC,m.key,m.rev DESC LIMIT :limit""",
        {"query": literal, "category": category, "limit": limit, "now": now(),
         "recency_window": 30 * 86400.0})]


def markdown_text(value):
    compact = re.sub(r"[\x00-\x1f\x7f-\x9f]", "", " ".join(value.split()))
    return re.sub(r"([\\`*_[\]<>~&])", r"\\\1", compact)


def memory_reference(value):
    if re.fullmatch(r"(?:https?://|codex://)[a-zA-Z0-9./?=_%&+#:@~-]+", value):
        return f"<{value}>"
    if re.fullmatch(r"(?:evidence|memory|inbox|reports)(?:/[a-zA-Z0-9_.-]+)+", value):
        if not {".", ".."}.intersection(value.split("/")):
            return f"[{value}](<{value}>)"
    return markdown_text(value)


def memory_index(db=None, *, limit, after):
    lines = ["# Active private memory"]
    records = [] if db is None else list(db.execute("""SELECT key,rev,content,source,evidence
        FROM ledger_memory WHERE status='active' AND (expires IS NULL OR expires>?)
        AND (? IS NULL OR key>?) ORDER BY key,rev DESC LIMIT ?""", (now(), after, after, limit+1)))
    for key, revision, content, source, evidence in records[:limit]:
        lines.extend(("", f"- `{key}` (revision {revision}) {markdown_text(content)}",
                      f"  Source {memory_reference(source)} · Evidence {memory_reference(evidence)}"))
    if not records:
        lines.extend(("", "No active records."))
    if len(records) > limit:
        lines.extend(("", f"Next page: memory index --after {records[limit-1]['key']}"))
    return "\n".join(lines)


def quiet_memory_approved(manifest):
    return (manifest.get("memory") or {}).get("quiet") == "approved"


def memory(db, args, bot):
    replacement = getattr(args, "replace", None)
    quiet = getattr(args, "quiet", False)
    if replacement is not None and not quiet:
        raise ValueError("Replacing reviewed memory requires --quiet")
    if args.action == "add" and args.pin and (args.category != "fact" or args.confidence != "high"):
        raise ValueError("Pinning requires a high-confidence fact")
    if quiet:
        manifest = json.loads((bot / "bot.json").read_text(encoding="utf-8"))
        if not quiet_memory_approved(manifest):
            raise ValueError("Quiet memory requires memory.quiet to be approved in bot.json")
    if args.action == "preferences":
        return preferences(db)
    if args.action == "index":
        return memory_index(db, limit=args.limit, after=args.after)
    if args.action == "search":
        return memory_search(db, args.query, args.category, args.limit)
    if args.action == "list":
        return [dict(r) for r in db.execute("""SELECT * FROM ledger_memory
            WHERE (? OR status!='archived') AND (? IS NULL OR key=?) ORDER BY key,rev DESC LIMIT 100""",
            (args.all, args.key, args.key))]
    latest = db.execute("SELECT COALESCE(MAX(rev),0) FROM ledger_memory WHERE key=?", (args.key,)).fetchone()[0]
    stamp = now()
    if args.action == "resolve":
        if args.latest != latest:
            raise ValueError("memory revision conflict; inspect current versions")
        selected = db.execute("SELECT * FROM ledger_memory WHERE key=? AND rev=? AND status!='archived'",
                              (args.key, args.rev)).fetchone()
        if not selected:
            raise ValueError("no current memory at that revision")
        if selected["expires"] is not None and selected["expires"] <= stamp:
            raise ValueError("selected memory has expired")
        db.execute("UPDATE ledger_memory SET status='archived' WHERE key=?", (args.key,))
        data = dict(selected)
        data.update(rev=latest+1, verified=stamp, status="active", supersedes=args.rev,
                    source=args.source, evidence=args.evidence)
    else:
        current = list(db.execute("SELECT * FROM ledger_memory WHERE key=? AND status!='archived'", (args.key,)))
        for row in current:
            if replacement is not None and not (
                row["status"] == "active" and row["supersedes"] == replacement and row["rev"] == latest
            ):
                continue
            if (row["content"], row["category"], row["source"], row["evidence"], row["confidence"],
                    row["expires"], row["pinned"]) == (
                    args.content, args.category, args.source, args.evidence, args.confidence, args.expires, args.pin):
                return dict(row)
        if replacement is not None:
            if replacement != latest or not current:
                raise ValueError("memory revision conflict; inspect current versions")
            supersedes = latest
            archived = current
            conflict = False
            incumbent = None
        else:
            incumbent = next((row for row in current if row["status"] == "active"
                              and row["category"] == "preference"), None)
            archived = [row for row in current if row["content"] == args.content]
            if incumbent is not None:
                conflict = (incumbent["content"] != args.content or args.category != "preference"
                            or (incumbent["source"] == "operator" and args.source != "operator"))
                if conflict:
                    archived = []
            else:
                conflict = any(row["content"] != args.content for row in current)
            supersedes = max((row["rev"] for row in archived), default=None)
        for row in archived:
            db.execute("UPDATE ledger_memory SET status='archived' WHERE key=? AND rev=?", (args.key, row["rev"]))
        if conflict and incumbent is None:
            db.execute("UPDATE ledger_memory SET status='disputed' WHERE key=? AND status!='archived'", (args.key,))
        data = dict(key=args.key, rev=latest+1, content=args.content, category=args.category, source=args.source,
                    evidence=args.evidence, observed=stamp, verified=stamp, confidence=args.confidence,
                    expires=args.expires, status="disputed" if conflict else "active",
                    supersedes=supersedes, pinned=int(args.pin))
    db.execute("""INSERT INTO ledger_memory(key,rev,content,category,source,evidence,observed,verified,
               confidence,expires,status,supersedes,pinned) VALUES(:key,:rev,:content,:category,:source,:evidence,
               :observed,:verified,:confidence,:expires,:status,:supersedes,:pinned)""", data)
    return data


def reflect(db, args, bot):
    if args.ack is not None:
        ids = sorted(set(args.ack))
        keys = json.dumps(ids)
        matches = db.execute("""SELECT count(*) FROM ledger_feedback
            WHERE id IN (SELECT value FROM json_each(?))""", (keys,)).fetchone()[0]
        if matches != len(ids):
            raise ValueError("Unknown feedback ID")
        db.execute("""UPDATE ledger_feedback SET reflected=? WHERE reflected IS NULL
            AND id IN (SELECT value FROM json_each(?))""", (now(), keys))
        return {"acknowledged": ids}
    if args.primary or args.advance_primary is not None:
        primary = json.loads((bot / "bot.json").read_text(encoding="utf-8")).get("primary_thread")
        row = db.execute("SELECT turn FROM primary_thread_cursor WHERE thread=?", (primary,)).fetchone()
        previous = row["turn"] if row else None
        if args.primary:
            return {"primary_thread": primary, "cursor": previous}
        thread, expected, turn = args.advance_primary
        if not primary or thread != primary or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,79}", turn):
            raise ValueError("Use the registered primary thread and a valid turn ID")
        if previous != turn:
            if previous != (None if expected == "-" else expected):
                raise ValueError("Primary reflection cursor changed. Reload the current cursor")
            db.execute("""INSERT INTO primary_thread_cursor(thread,turn) VALUES(?,?)
                ON CONFLICT(thread) DO UPDATE SET turn=excluded.turn""", (thread, turn))
        return {"cursor": turn}
    stamp = now()
    expired = [dict(r) for r in db.execute("""SELECT key,rev FROM ledger_memory WHERE status!='archived'
                           AND expires<=? ORDER BY expires,key,rev LIMIT 20""", (stamp,))]
    for r in expired:
        db.execute("UPDATE ledger_memory SET status='archived' WHERE key=? AND rev=?", (r["key"], r["rev"]))
    feedback = [dict(r) for r in db.execute("""SELECT id,subject,outcome,evidence FROM ledger_feedback
                               WHERE reflected IS NULL ORDER BY created,id LIMIT 10""")]
    if expired or feedback:
        return {"archived": expired, "feedback_for_review": feedback}
    return None


def run(db, args, root, bot):
    if args.command in STATES:
        return registry(db, args, bot)
    if args.command == "strategic":
        return strategic(db)
    if args.command == "evidence":
        return receipt_store.run(db, args, bot)
    if args.command == "memory":
        if args.action != "reflect":
            return memory(db, args, bot)
        return reflect(db, args, bot)
    if args.command == "feedback":
        old = db.execute("SELECT * FROM ledger_feedback WHERE id=?", (args.id,)).fetchone()
        if old:
            if (old["subject"], old["outcome"], old["evidence"]) != (args.subject, args.outcome, args.evidence):
                raise ValueError("feedback ID already used")
        else:
            db.execute("INSERT INTO ledger_feedback VALUES(?,?,?,?,?,NULL)",
                       (args.id, args.subject, args.outcome, args.evidence, now()))
        return {"id": args.id}
    if args.command == "reflect":
        return reflect(db, args, bot)
    raise ValueError("unknown ledger command")
