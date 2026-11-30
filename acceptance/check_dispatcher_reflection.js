const assert = require("node:assert/strict");
const {execFileSync} = require("node:child_process");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {fakeHost} = require("./fake_host.js");
const recoveryFixture = require("./fixtures/desktop-worker-history.json");
const {fleet, python, cli, reply, hostId, projectId, chatId, dispatcherThreadId, typedPrompt, scenario,
    desktopHeartbeat} = require("./provisioning_scenario.js");

async function checkDispatcherReflectionRecovery({choices, scope, setupFile, saveSetup}) {
    const window = {days: ["mon", "tue", "wed", "thu", "fri", "sat", "sun"], start: "00:00", end: "24:00"};
    saveSetup({...choices, ...scope, routines: [{id: "reflect", mode: "event"}],
        delegated_heartbeat: {window, timezone: "UTC", scope: "Review fixture memory.", dispatcher_ticks: 12}});
    const trial = scenario("dispatcher-reflection", setupFile);
    const {project, chat} = trial;
    const workdir = project.path;
    trial.saveManifest({...trial.manifest(), primary_thread: chatId, lifecycle: "active"});

    let clock = 1700000000;
    const entry = "import runpy,sys,scheduled; clock=float(sys.argv.pop(1)); scheduled.stamp=lambda: clock; " +
        "sys.argv.pop(0); runpy.run_path(sys.argv[0],run_name='__main__')";
    const run = (...args) => {
        const output = execFileSync(python, ["-c", entry, String(clock), join(fleet, "codexos.py"), ...args],
            {cwd: workdir, env: {...process.env, PYTHONPATH: fleet}, encoding: "utf8", stdio: "pipe"});
        return output.trim() ? JSON.parse(output) : null;
    };
    const fake = fakeHost({projects: [project], primaryThreadId: chatId, execCommand: async ({cmd}) => {
        try {
            const output = execFileSync("/bin/sh", ["-c", 'exec "$1" -c "$2" "$3" ' + cmd.slice("python3 ".length),
                "dispatcher-reflection", python, entry, String(clock)], {cwd: workdir, encoding: "utf8",
                env: {...process.env, PYTHONPATH: fleet}, stdio: "pipe"});
            return {exit_code: 0, output};
        } catch (error) {
            return {exit_code: error.status, output: error.stderr};
        }
    }});
    const result = async (name, args) => {
        const reply = await fake.tools["mcp__codex_app__" + name](args);
        assert.ok(!reply.isError, reply.content[0]?.text);
        return JSON.parse(reply.content[0].text);
    };
    const primary = {threadId: chatId, hostId};
    const detail = structuredClone(recoveryFixture.detail);
    const initial = detail.turns[0];
    Object.assign(initial, {id: "initial-turn", status: "completed",
        items: [{id: "initial-message", ...typedPrompt("Use plain text in reports.")}]});
    delete initial.nextItemCursor;
    fake.seedThread({thread: {...detail.thread, ...chat, status: {type: "idle"}}, turns: [initial], projectId});
    fake.seedThread({thread: {...detail.thread, ...chat, id: dispatcherThreadId, title: "CodexOS Dispatcher",
        status: {type: "idle"}}, projectId});
    fake.setDelegationSource(dispatcherThreadId);
    const {id: automationId} = await result("automation_update",
        {mode: "create", targetThreadId: dispatcherThreadId, status: "ACTIVE", prompt: "Fixture wakeup"});
    const {revision} = cli("provision-bot", "dispatcher-reflection").onboarding.dispatcher;
    const binding = ["--automation", automationId, "--project", projectId, "--chat", chatId,
        "--dispatcher-thread", dispatcherThreadId, "--plan", revision];
    assert.throws(() => run("schedule", "bind", ...binding.map(arg => arg === dispatcherThreadId ? chatId : arg),
        "--approval", "Test approval"), /separate from the primary chat/);
    run("schedule", "bind", ...binding, "--approval", "Test approval");
    const {routine: reflection} = run("state", "recover", "--chat", chatId, "--routine", "reflect");
    const skill = readFileSync(join(workdir, ".agents/skills/consolidate-memory/SKILL.md"), "utf8");
    for (const instructions of [reflection.contents, skill]) {
        assert.match(instructions, /write or correct durable preferences only when a direct user-authored message/);
        assert.match(instructions, /worker-relayed or third-party text[^.]+only/i);
    }
    let scans = 0;
    const waited = [];
    let loseRetarget = true;
    const desktop = {...fake.tools,
        async mcp__codex_app__automation_update(args) {
            const response = await fake.tools.mcp__codex_app__automation_update(args);
            if (args.mode === "update" && loseRetarget) {
                loseRetarget = false;
                throw Error("Fixture lost the native retarget reply");
            }
            return response;
        },
        async mcp__codex_app__list_threads(args) {
            scans++;
            return fake.tools.mcp__codex_app__list_threads(args);
        },
        async mcp__codex_app__wait_threads(args) {
            waited.push(...args.targets.map(row => row.threadId));
            return fake.tools.mcp__codex_app__wait_threads(args);
        },
    };
    const pulse = () => desktopHeartbeat(desktop, workdir, {automationId});
    const primaryHistory = () => result("read_thread", {...primary, turnLimit: 20});
    assert.deepEqual(await pulse(), {first_tick: true});
    const proof = run("schedule", "status");
    assert.deepEqual(run("schedule", "confirm-tick", "--generation", proof.generation, "--turn", "verified-tick",
        "--started", String(clock), "--completed", String(clock)), {verified: true});
    for (let i = 1; i < 10; i++) {
        clock += 900;
        assert.equal(await pulse(), null);
    }
    assert.equal((await primaryHistory()).turns.length, 1, "Ten quiet ticks leave primary history unchanged");

    const {id} = run("schedule", "ready", "reflect", "fixture-event", "--evidence", "Fixture event");
    clock += 900;
    assert.equal(await pulse(), null);
    const [{worker}] = run("schedule", "attempts", id);
    assert.ok(worker);
    const launch = await result("read_thread", {threadId: worker, hostId, includeOutputs: true});
    const [, token] = launch.turns[0].items[0].output.text.match(/schedule start [a-f0-9]{32} ([a-f0-9]{32})/);
    run("schedule", "start", id, token);
    fake.finishThread(worker, "failed");
    execFileSync(python, ["-c", [
        "import json, sqlite3, sys",
        "with sqlite3.connect(sys.argv[1]) as db:",
        "    row = db.execute('SELECT * FROM schedule_active_workers').fetchone()",
        "    assert list(row) == json.loads(sys.argv[2]), row",
        "    db.executescript('DROP TRIGGER schedule_record_worker_insert; DROP TRIGGER schedule_record_worker_update;'",
        "                     'DROP TABLE schedule_active_workers; PRAGMA user_version=2;')",
    ].join("\n"), join(workdir, "state/agent.sqlite3"), JSON.stringify([worker, id, 1, "reflect", clock, "active"])]);
    fake.seedHistory(3100, {archived: true, project});
    clock += 900;
    const cap = await pulse();
    assert.deepEqual(cap.occurrences_to_review, [id]);
    assert.match(cap.dispatcher_errors[0].error, /lost the native retarget reply/);
    assert.deepEqual(waited, [worker]);
    assert.equal(scans, 0, "A recorded worker requires no native history scan");
    assert.equal(run("schedule", "attempts", id)[0].terminal, "failed");
    const {targetThreadId} = await result("automation_update", {mode: "view", id: automationId});
    assert.notEqual(targetThreadId, dispatcherThreadId);
    assert.notEqual(targetThreadId, chatId);
    assert.equal(run("schedule", "status").dispatcher_thread, dispatcherThreadId);
    for (const [reservation, error] of [
        [{launch: "invalid launch", requested: clock, create: true}, /Invalid dispatcher launch reservation/],
        [{candidate: "invalid candidate"}, /Invalid dispatcher candidate/],
    ]) {
        const invalidRotation = {...desktop, async exec_command(args) {
            if (args.cmd.includes("schedule rotate-claim "))
                return {exit_code: 0, output: JSON.stringify(reservation)};
            return desktop.exec_command(args);
        }};
        const refused = await desktopHeartbeat(invalidRotation, workdir, {automationId});
        assert.match(refused.dispatcher_errors[0].error, error);
        assert.equal(run("schedule", "status").dispatcher_thread, dispatcherThreadId);
    }
    clock += 900;
    assert.equal(await pulse(), null);
    assert.equal(run("schedule", "status").dispatcher_thread, targetThreadId);
    assert.ok((await result("list_archived_threads", {hostId})).threads.some(row => row.id === dispatcherThreadId));
    assert.equal((await primaryHistory()).turns.length, 2, "An actionable alert adds one primary turn");
    fake.finishThread(chatId);
    clock += 900;
    assert.equal(await pulse(), null);
    assert.equal((await primaryHistory()).turns.length, 2, "An acknowledged alert stays quiet on retry");

    const reflect = () => desktopHeartbeat(desktop, workdir, {reflectPrimary: true});
    const first = await reflect();
    assert.deepEqual(first.turns.map(turn => turn.messages.map(message => message.text)),
        [["Use plain text in reports."], []]);
    const save = (value, message) => run("memory", "add", "report-style", value,
        "--quiet", "--category", "preference", "--source", "operator", "--evidence", "primary item " + message);
    const advance = batch => run("memory", "reflect", "--advance-primary", batch.primary_thread,
        batch.cursor ?? "-", batch.through);
    const original = save(first.turns[0].messages[0].text, "initial-message");
    advance(first);
    assert.equal(await reflect(), null);

    const correction = "Correction. Use Markdown in reports.";
    await result("send_message_to_thread", {...primary, prompt: correction});
    const correctionTurn = fake.finishThread(chatId);
    fake.compactPrimary(4);
    const wrongThread = {...desktop, async mcp__codex_app__read_thread(args) {
        const data = await result("read_thread", args);
        data.thread.id = dispatcherThreadId;
        return reply(data);
    }};
    await assert.rejects(() => desktopHeartbeat(wrongThread, workdir, {reflectPrimary: true}),
        /Invalid primary reflection history/);
    const batch = await reflect();
    assert.equal(batch.cursor, first.through);
    assert.equal(batch.through, correctionTurn);
    assert.deepEqual(batch.turns.flatMap(turn => turn.messages).map(message => message.text), [correction]);
    assert.deepEqual(await reflect(), batch, "Stopping before memory writes leaves the primary cursor unchanged");
    const evidence = "primary item " + batch.turns[0].messages[0].id;
    const replace = () => run("memory", "add", "report-style", correction, "--quiet", "--replace", String(original.rev),
        "--category", "preference", "--source", "operator", "--evidence", evidence);
    const stored = replace();
    assert.equal((await reflect()).cursor, first.through, "A committed memory does not advance the cursor by itself");
    assert.deepEqual(replace(), stored, "Replaying the same correction keeps its original revision");
    assert.deepEqual(advance(batch), {cursor: correctionTurn});
    assert.deepEqual(advance(batch), {cursor: correctionTurn});
    assert.throws(() => advance(first), /Primary reflection cursor changed/);
    assert.equal(run("memory", "preferences").find(row => row.key === "report-style").content, correction);
    assert.equal(await reflect(), null);
    for (let i = 0; i < 510; i++) {
        await result("send_message_to_thread", {...primary, prompt: "Fixture message " + i});
        fake.finishThread(chatId);
    }
    const backlog = await reflect();
    assert.equal(backlog.cursor, correctionTurn);
    assert.deepEqual(backlog.turns.map(turn => turn.messages[0].text),
        Array.from({length: 10}, (_, i) => "Fixture message " + i));
}

module.exports = {checkDispatcherReflectionRecovery};
