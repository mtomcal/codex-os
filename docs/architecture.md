# How a wakeup works

Codex selects a project and runs its local instructions. The bot calls the fleet CLI once for the requested routine. Each bot owns an inbox, a private SQLite database, a compact memory index, and a reports directory. The fleet registry is the set of published bot manifests. The shared SQLite mailbox contains explicitly assigned work and evidence references.

An approved producer publishes a snapshot under a registered filename. The heartbeat checks a bounded number of sources, validates fields, and compares the normalized report with the last accepted observation. It commits checkpoints, findings, and due reminders in one local transaction. A replay sees the committed state. Overlapping invocations serialize on SQLite's writer lock and time out if another writer cannot finish.

The operational loop reports immediate findings and reminders. A briefing joins monitored measurements to the workloads that reference their source IDs. The strategic loop selects eligible unfinished work and records which revision it reviewed. The reflective loop archives expired records and surfaces feedback for judgment. Codex interprets evidence, writes a concise report when warranted, and ends the turn.

The Chief of Staff can propose a specialist project and put bounded work in its mailbox. The specialist publishes an evidence reference. The chief verifies the outcome before closing a commitment. A mailbox entry or a local manifest change cannot start a Codex project or activate a schedule.

Use local disk for the fleet. Each private database holds its own bot's observations and commitments. Only the mailbox needs coordination between bots. After replacing a chat, the new conversation recovers from the same files. A native routine running against a detached copy needs access to the correct durable project before it can take over monitoring.

## Code ownership

Each tracked Python, JavaScript, or shell source belongs to one domain. A source
can import from its own domain and the domains in the last column. Run
`python3 quality.py` to check ownership, static Python imports, and literal
relative JavaScript `require` calls to tracked source files. Subprocess commands,
native tool calls, and fixture data sit outside the import check.

| Domain | Owns | Does not own | Public interface | Allowed imports |
|---|---|---|---|---|
| CLI | Argument parsing and command routing in `codexos.py` | Domain rules and schemas | `python3 codexos.py` and `codexos.main(argv=None, root=None)` | Dispatch, Fleet, Ledger, Monitoring, Release, Scheduling, Storage |
| Dispatch | Worker launch, handoff, state, and cleanup in `dispatch.py` and `dispatch-worker.js` | Bot provisioning and permission decisions | `dispatch.commands`, `install`, `run`, `pending`, `pending_handoffs`, `cleanup_candidates`, and desktop `dispatchWorker(tools, workdir, options)` | Permissions |
| Fleet | Bot projects, manifests, provisioning, and mailbox in `fleet.py` and `provision-bot.js` | Worker dispatch state and schedule rules | `fleet.commands`, `bootstrap`, `bot_database`, `install_bot`, `run`, `provision`, `deliveries`, and desktop `provisionBot(tools, workdir, id, options)` | Dispatch, Ledger, Monitoring, Scheduling, Storage |
| Ledger | Workloads, commitments, memory, and their schema in `ledger.py` | Observation collection and receipt file access | `ledger.commands`, `install`, `run`, `identifier`, `prose`, `summary`, `due`, `recent`, `import_setup_preferences`, `with_observation`, `working_memory`, `memory_index`, and `memory_search` | Permissions, Storage |
| Storage | SQLite connections, schema installation, and receipt files in `storage.py` and `receipt_store.py` | Domain schemas and release policy | `storage.connect` and `install_schema`. `receipt_store.directory`, `read_file`, `accept`, and `run` | None |
| Monitoring | Source registration, snapshots, findings, and desktop heartbeat in `monitor.py` and `heartbeat.js` | Workload records and schedule rules | `monitor.commands`, `install`, `run`, and desktop `heartbeat(tools, workdir, options)` | Ledger |
| Scheduling | Routine plans, wakeups, schedule state, and briefing delivery in `scheduled.py` and `briefing_gate.py` | Fleet registration and workload records | `scheduled.commands`, `install`, `plan`, `plan_config`, `timing`, `primary_state`, `record_observation`, `dispatcher_thread`, `run`, and `wakeup`. `briefing_gate.install`, `stage`, and `delivered` | Ledger |
| Permissions | Permission changes, decisions, and their schema in `permission_plan.py` | Dispatch state and native permission enforcement | `permission_plan.install`, `read`, `annotate`, `add`, and `decide` | None |
| Release | Published release evidence verification in `release.py` | Acceptance job selection and receipt file access | `release.commands` and `verify(args)` | Acceptance, Storage |
| Acceptance | Acceptance runs, replay, and graders under `acceptance/` except `source_complexity.js` | Runtime behavior and code quality rules | `python3 acceptance/run.py` and `acceptance.run.standard_jobs(out)` | None |
| Tests | Unit and integration tests under `tests/` | Runtime behavior and acceptance job selection | `python3 -m unittest discover -s tests` | Dispatch, Fleet, Ledger, Monitoring, Quality, Scheduling, Storage |
| Quality | Tracked-source checks in `quality.py` and `acceptance/source_complexity.js` | Runtime policy and operational validation | `python3 quality.py` and the `check_*(root: Path) -> list[str]` functions | None |

Release imports `acceptance.run.standard_jobs()` to verify evidence against the
runner's job list. Fleet calls other domains to set up a bot's database and
schedule. Monitoring uses `ledger.identifier()` to validate acknowledgement keys.
The CLI reads manifests through the existing private `fleet._record()` call.
