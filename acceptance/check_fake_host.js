"use strict";

const assert = require("node:assert/strict");
const {test} = require("node:test");
const {fakeHost} = require("./fake_host.js");
const recordedWait = require("./fixtures/desktop-wait-threads.json");
const recordedWorker = require("./fixtures/desktop-worker-history.json");

function payload(result) {
    assert.equal(result.isError, false);
    assert.equal(result.content.length, 1);
    const [item] = result.content;
    assert.equal(item.type, "text");
    assert.equal(typeof item.text, "string");
    return JSON.parse(item.text);
}

const target = ({id, hostId}) => ({threadId: id, hostId});

test("native read replies match the sanitized desktop observations", async () => {
    const {tools, seedThread} = fakeHost();
    const {detail, history, projects} = recordedWorker;
    const [worker] = history.threads;
    seedThread({...detail, projectId: worker.projectId});
    const [poll] = payload(recordedWait).polls;
    seedThread({thread: poll.thread, turns: [{...poll.latestTurn, items: []}], archived: true});

    assert.deepEqual(payload(await tools.mcp__codex_app__list_projects({})), projects);
    const request = {mode: "history", hostId: worker.hostId, limit: 50};
    const listed = payload(await tools.mcp__codex_app__list_threads(request));
    assert.deepEqual(listed, history);
    const read = {...target(detail.thread), turnLimit: 10, itemLimit: 100, includeOutputs: true};
    assert.deepEqual(payload(await tools.mcp__codex_app__read_thread(read)), detail);
    const continuation = {...read, itemCursor: detail.turns[0].id + ":1"};
    assert.deepEqual(payload(await tools.mcp__codex_app__read_thread(continuation)), recordedWorker.itemPage);
    assert.deepEqual(await tools.mcp__codex_app__wait_threads({targets: [target(poll.thread)], timeoutMs: 0}),
        recordedWait);

    listed.nextCursor = false;
    assert.throws(() => assert.deepEqual(listed, history), /nextCursor/);
});

test("native writes persist in subsequent thread and automation reads", async () => {
    const [project] = recordedWorker.projects.projects;
    const {tools} = fakeHost();
    const create = title => tools.mcp__codex_app__create_thread({
        title, prompt: "Initial assignment", target: {type: "project", projectId: project.projectId},
    }).then(payload);
    const first = await create("First fixture worker");
    const second = await create("Second fixture worker");
    assert.notEqual(first.threadId, second.threadId);
    assert.deepEqual(first, {threadId: "00000000-0000-4000-8000-000000000001", hostId: project.hostId});
    const list = {hostId: project.hostId, limit: 1, mode: "history"};
    const active = payload(await tools.mcp__codex_app__list_threads(list));
    assert.equal(active.threads[0].id, second.threadId);
    assert.ok(active.nextCursor);
    const older = payload(await tools.mcp__codex_app__list_threads({...list, cursor: active.nextCursor}));
    assert.equal(older.threads[0].id, first.threadId);
    assert.equal(older.nextCursor, null);

    payload(await tools.mcp__codex_app__send_message_to_thread({...first, prompt: "Follow-up assignment"}));
    const detail = payload(await tools.mcp__codex_app__read_thread({...first, turnLimit: 1}));
    assert.equal(detail.turns[0].items[0].content[0].text, "Follow-up assignment");
    const snapshot = payload(await tools.mcp__codex_app__wait_threads({targets: [first]}));
    assert.equal(snapshot.polls[0].latestTurn.id, detail.turns[0].id);
    assert.equal(snapshot.polls[0].thread.status.type, "active");
    const earlier = payload(await tools.mcp__codex_app__read_thread({...first, cursor: detail.page.nextCursor}));
    assert.equal(earlier.turns[0].items[0].content[0].text, "Initial assignment");

    payload(await tools.mcp__codex_app__set_thread_archived({...first, archived: true}));
    const archived = payload(await tools.mcp__codex_app__list_archived_threads(list));
    assert.deepEqual(archived.threads.map(thread => thread.id), [first.threadId]);
    assert.equal(payload(await tools.mcp__codex_app__list_threads(list)).nextCursor, null);
    assert.equal((await tools.mcp__codex_app__send_message_to_thread({...first, prompt: "Too late"})).isError, true);

    const update = async args => payload(await tools.mcp__codex_app__automation_update(args));
    const settings = {targetThreadId: second.threadId, prompt: "Run heartbeat", status: "ACTIVE"};
    const {id} = await update({mode: "create", ...settings});
    assert.deepEqual(await update({mode: "update", id, status: "PAUSED"}), {...settings, id, status: "PAUSED"});
    assert.deepEqual(await update({mode: "delete", id}), {id});
    assert.equal((await tools.mcp__codex_app__automation_update({mode: "view", id})).isError, true);
});

test("compaction truncates the primary summary and preserves its read_thread history", async () => {
    const {detail} = recordedWorker;
    const {thread} = detail;
    const primary = target(thread);
    const {tools, seedThread, compactPrimary} = fakeHost({primaryThreadId: primary.threadId});
    seedThread({...detail, projectId: recordedWorker.history.threads[0].projectId});
    const read = () => tools.mcp__codex_app__read_thread({...primary, includeOutputs: true}).then(payload);
    const before = await read();
    compactPrimary(9);
    const after = await read();
    assert.equal(after.thread.preview, "Sanitized");
    assert.notEqual(after.thread.preview, before.thread.preview);
    assert.deepEqual(after.turns, before.turns);
    const history = payload(await tools.mcp__codex_app__list_threads({hostId: thread.hostId}));
    assert.equal(history.threads[0].summary, "Sanitized");
});

test("abort hook interrupts exactly one successful CLI read", async () => {
    const command = "python3 ../../codexos.py heartbeat";
    const receipt = {exit_code: 0, output: JSON.stringify({mailbox: [{key: "fixture-work"}]})};
    const {tools, crashAfterRead} = fakeHost({execCommand: async () => receipt});
    crashAfterRead(command);
    assert.equal(await tools.exec_command({cmd: "other command"}), receipt);
    await assert.rejects(tools.exec_command({cmd: command}),
        error => error.result === receipt && /aborted after CLI read/.test(error.message));
    assert.equal(await tools.exec_command({cmd: command}), receipt);
});
