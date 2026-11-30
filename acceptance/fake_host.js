"use strict";

const fixture = require("./fixtures/desktop-worker-history.json");

const stamp = 1700000000;
const uuid = sequence => "00000000-0000-4000-8000-" + String(sequence).padStart(12, "0");
const reply = payload => ({content: [{type: "text", text: JSON.stringify(payload)}], isError: false});
const error = message => ({content: [{type: "text", text: message}], isError: true});

function page(rows, cursor, limit) {
    const offset = cursor == null ? 0 : Number(cursor);
    return {
        rows: rows.slice(offset, offset + limit),
        next: offset + limit < rows.length ? String(offset + limit) : null,
    };
}

function fakeHost({projects = fixture.projects.projects, primaryThreadId, execCommand} = {}) {
    const threads = new Map();
    const automations = new Map();
    let sequence = 0;
    let crashCommand;
    let delegationSource = primaryThreadId;

    function seedThread({thread, turns = [], projectId = null, archived = false}) {
        if (threads.has(thread.id)) throw Error("Duplicate fixture thread " + thread.id);
        threads.set(thread.id, {...structuredClone({thread, turns, projectId, archived}), revision: 1});
    }

    function lookup(threadId, hostId) {
        const entry = threads.get(threadId);
        return entry?.thread.hostId === hostId ? entry : undefined;
    }

    function seedHistory(count, {archived = false, project = projects[0], updatedAt = stamp} = {}) {
        for (let index = 0; index < count; index++) {
            const title = "Fixture history " + index;
            seedThread({
                thread: {
                    id: uuid(++sequence), kind: "codex", hostId: project.hostId, title, preview: title,
                    status: {type: "idle"}, cwd: project.path, createdAt: stamp, updatedAt,
                },
                projectId: project.projectId,
                archived,
            });
        }
    }

    function list({hostId, archived = false, cursor, limit = 50}) {
        const history = [...threads.values()]
            .filter(entry => entry.thread.hostId === hostId && entry.archived === archived)
            .sort((a, b) => b.thread.updatedAt - a.thread.updatedAt);
        const {rows, next} = page(history, cursor, limit);
        return reply({
            threads: rows.map(({thread, projectId}) => ({
                id: thread.id, kind: thread.kind, projectId, hostId: thread.hostId,
                status: thread.status.type, cwd: thread.cwd, updatedAt: thread.updatedAt,
                title: thread.title, summary: thread.preview,
            })),
            nextCursor: next,
        });
    }

    function startTurn(entry, item) {
        const turn = {id: uuid(++sequence), status: "inProgress", items: [{id: uuid(++sequence), ...item}]};
        entry.turns.unshift(turn);
        entry.thread.status.type = "active";
        entry.thread.updatedAt = stamp + sequence;
        entry.revision++;
    }

    function itemPage(turn, cursor, limit, includeOutputs, maxChars) {
        const offset = cursor ?? 0;
        const end = Math.max(0, turn.items.length - offset);
        const start = Math.max(0, end - limit);
        return {
            items: turn.items.slice(start, end).map(item => {
                if (!item.output) return item;
                if (!includeOutputs) return {...item, output: undefined};
                if (item.output.text.length <= maxChars) return item;
                return {...item, output: {text: item.output.text.slice(0, maxChars), truncated: true}};
            }),
            nextItemCursor: start > 0 ? turn.id + ":" + (turn.items.length - start) : null,
        };
    }

    const tools = {
        async mcp__codex_app__list_projects() {
            return reply({schemaVersion: 1, projects});
        },
        async mcp__codex_app__list_threads(args) {
            return list(args);
        },
        async mcp__codex_app__list_archived_threads(args) {
            return list({...args, archived: true});
        },
        async mcp__codex_app__create_thread({title, prompt, target}) {
            const project = projects.find(row => row.projectId === target.projectId);
            if (!project) return error("No Codex project found");
            const {projectId, hostId, path: cwd} = project;
            const id = uuid(++sequence);
            seedThread({
                thread: {id, kind: "codex", hostId, title, preview: prompt,
                    status: {type: "active"}, cwd, createdAt: stamp + sequence, updatedAt: stamp + sequence},
                projectId,
            });
            const entry = threads.get(id);
            startTurn(entry, delegationSource ? {
                type: "functionCallOutput", namespace: "codex_app", name: "create_thread",
                output: {
                    text: `<codex_delegation>\n  <source_thread_id>${delegationSource}</source_thread_id>\n  <input>${prompt}</input>\n</codex_delegation>`,
                    truncated: false,
                },
            } : {type: "userMessage", content: [{type: "text", text: prompt}]});
            return reply({threadId: id, hostId});
        },
        async mcp__codex_app__wait_threads({targets}) {
            const polls = [], errors = [];
            for (const {threadId, hostId, afterRevision} of targets) {
                const entry = lookup(threadId, hostId);
                if (!entry) {
                    errors.push({threadId, hostId, message: "No Codex thread found"});
                    continue;
                }
                const {thread: {id, status}, revision, turns} = entry;
                const [turn] = turns;
                const latestTurn = turn && {...turn, items: undefined};
                polls.push({schemaVersion: 1, revision, changed: revision !== afterRevision,
                    thread: {id, hostId, status}, latestTurn});
            }
            return reply({timedOut: false, polls, errors});
        },
        async mcp__codex_app__read_thread({threadId, hostId, cursor, itemCursor, turnLimit = 10, itemLimit = 100,
            includeOutputs = false, maxOutputCharsPerItem = Infinity}) {
            const entry = lookup(threadId, hostId);
            if (!entry) return error("No Codex thread found");
            const {thread, turns} = entry;
            if (itemCursor != null) {
                const [turnId, offset] = itemCursor.split(":");
                const turn = turns.find(row => row.id === turnId);
                if (!turn) return error("No Codex turn found");
                return reply({threadId, turnId, ...itemPage(turn, Number(offset), itemLimit,
                    includeOutputs, maxOutputCharsPerItem)});
            }
            const {rows, next} = page(turns, cursor, turnLimit);
            return reply({
                schemaVersion: 1, thread,
                page: {order: "newest_first", limit: turnLimit, nextCursor: next, hasMore: next !== null},
                turns: rows.map(turn => {
                    const {items, nextItemCursor} = itemPage(turn, 0, itemLimit, includeOutputs, maxOutputCharsPerItem);
                    return {...turn, items, ...(nextItemCursor === null ? {} : {nextItemCursor})};
                }),
            });
        },
        async mcp__codex_app__send_message_to_thread({threadId, hostId, prompt}) {
            const entry = lookup(threadId, hostId);
            if (!entry || entry.archived) return error("No active Codex thread found");
            startTurn(entry, {type: "userMessage", content: [{type: "text", text: prompt}]});
            return reply({threadId, hostId});
        },
        async mcp__codex_app__set_thread_archived({threadId, hostId, archived}) {
            const entry = lookup(threadId, hostId);
            if (!entry) return error("No Codex thread found");
            entry.archived = archived;
            return reply({});
        },
        async mcp__codex_app__automation_update({mode, id, ...settings}) {
            if (mode === "create") id = "fixture-automation-" + ++sequence;
            else if (!automations.has(id)) return error("No Codex automation found");
            if (mode === "delete") {
                automations.delete(id);
                return reply({id});
            }
            if (mode === "create" || mode === "update")
                automations.set(id, {...automations.get(id), ...settings, id});
            return reply(automations.get(id));
        },
    };

    if (execCommand) tools.exec_command = async args => {
        const result = await execCommand(args);
        if (args.cmd === crashCommand && result.exit_code === 0) {
            crashCommand = undefined;
            throw Object.assign(Error("Fixture turn aborted after CLI read"), {result});
        }
        return result;
    };

    return {
        tools, seedThread, seedHistory,
        setDelegationSource(threadId) { delegationSource = threadId; },
        finishThread(threadId, status = "completed") {
            const entry = threads.get(threadId);
            Object.assign(entry.turns[0], {status, completedAt: stamp + ++sequence});
            entry.thread.status.type = "idle";
            entry.revision++;
            return entry.turns[0].id;
        },
        crashAfterRead(command) { crashCommand = command; },
        compactPrimary(maxChars) {
            const {thread} = threads.get(primaryThreadId);
            thread.preview = thread.preview.slice(0, maxChars);
        },
    };
}

module.exports = {fakeHost};
