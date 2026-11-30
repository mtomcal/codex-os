const assert = require("node:assert/strict");
const {execFileSync} = require("node:child_process");
const {readFileSync, writeFileSync} = require("node:fs");
const {join} = require("node:path");

const desktopHeartbeat = eval(readFileSync(join(__dirname, "../heartbeat.js"), "utf8"));
const provisionBot = eval(readFileSync(join(__dirname, "../provision-bot.js"), "utf8"));
const [, , fleet, python] = process.argv;
const chief = join(fleet, "bots/chief-of-staff");
const cli = (...args) => JSON.parse(execFileSync(python, [join(fleet, "codexos.py"), ...args], {
    cwd: chief, encoding: "utf8",
}));
const reply = data => ({content: [{type: "text", text: JSON.stringify(data)}]});
const hostId = "local";
const projectId = "project";
const chatId = "11111111-1111-4111-8111-111111111111";
const dispatcherThreadId = "33333333-3333-4333-8333-333333333333";
const sourceChatId = "22222222-2222-4222-8222-222222222222";

const typedPrompt = text => ({type: "userMessage", content: [{type: "text", text}]});
function nativeLaunch(prompt, source = sourceChatId) {
    return {
        type: "functionCallOutput", namespace: "codex_app", name: "create_thread",
        output: {
            text: `<codex_delegation>\n  <source_thread_id>${source}</source_thread_id>\n  <input>${prompt}</input>\n</codex_delegation>`,
            truncated: false,
        },
    };
}

const createArgs = id => ["create-bot", id, "--name", "Trial specialist", "--mission", "Exercise startup"];

function scenario(id, setupFile) {
    const args = createArgs(id);
    if (setupFile) args.push("--setup", setupFile);
    cli(...args);
    const directory = join(fleet, "bots", id);
    const project = {projectId, hostId, projectKind: "local", path: directory};
    const chat = {id: chatId, hostId, projectId, kind: "codex", cwd: directory, title: "CodexOS Main - " + id};
    const plan = {
        projects: [project], chats: [], archived: [], launchCount: 0, loseLaunchReply: false,
        itemDirectory: directory, chatDirectory: directory, exitCode: 0, turnStatus: "inProgress",
        answer: (setupFile ? "CodexOS startup verified: " : "CodexOS ready: ") + id, phase: "final_answer",
        trigger: prompt => [nativeLaunch(prompt)],
    };
    const tools = {
        async exec_command({cmd, workdir}) {
            assert.equal(workdir, chief);
            assert.match(cmd, /^python3 \.\.\/\.\.\/codexos\.py /);
            const output = execFileSync("/bin/sh", ["-c", 'exec "$1" ' + cmd.slice("python3 ".length),
                "provision-fixture", python], {cwd: workdir, encoding: "utf8"});
            return {exit_code: 0, output};
        },
        async mcp__codex_app__list_projects() {
            if (plan.projectListUnavailable) throw Error("Native project list unavailable");
            return reply({projects: plan.projects});
        },
        async mcp__codex_app__list_threads({mode, hostId: requestedHost, archived, cursor}) {
            assert.equal(mode, "history");
            assert.equal(requestedHost, hostId);
            if (archived) return reply({threads: plan.archived});
            // Ensure recovery checks more than the first page.
            return cursor ? reply({threads: plan.chats}) : reply({threads: [], nextCursor: "page-two"});
        },
        async mcp__codex_app__create_thread({target, title, prompt}) {
            assert.deepEqual(target, {type: "project", projectId, environment: {type: "local"}});
            assert.equal(title, chat.title);
            plan.launchCount++;
            plan.prompt = prompt;
            if (plan.deferLaunch) return reply({clientThreadId: chatId});
            plan.chats.push(chat);
            if (plan.loseLaunchReply) throw Error("Lost launch acknowledgement");
            return reply({threadId: chatId, hostId});
        },
        async mcp__codex_app__read_thread({threadId, hostId: requestedHost, includeOutputs, turnLimit}) {
            assert.ok(threadId === chatId || (turnLimit && threadId === dispatcherThreadId));
            assert.equal(requestedHost, hostId);
            if (turnLimit && plan.routineHistoryUnavailable) throw Error("Routine history unavailable");
            return reply({
                thread: {...chat, id: threadId, cwd: plan.chatDirectory, status: {type: plan.turnStatus === "inProgress" ? "active" : "idle"}},
                turns: turnLimit && plan.routineTurns ? plan.routineTurns : [{status: plan.turnStatus, nextItemCursor: plan.nextItemCursor, items: [
                    ...plan.trigger(plan.prompt).map(item => includeOutputs ? item : {...item, output: undefined}),
                    {type: "commandExecution", command: "/bin/zsh -lc 'python3 ../../codexos.py status'",
                        cwd: plan.itemDirectory, status: "completed", exitCode: plan.exitCode},
                    {type: "agentMessage", phase: plan.phase, text: plan.answer},
                ]}],
            });
        },
    };
    const manifest = () => JSON.parse(readFileSync(join(directory, "bot.json"), "utf8"));
    const proposed = () => {
        assert.equal(manifest().lifecycle, "proposed");
        assert.equal(manifest().primary_thread, null);
    };
    const saveManifest = data => writeFileSync(join(directory, "bot.json"), JSON.stringify(data));
    const active = () => {
        assert.equal(manifest().lifecycle, "active");
        assert.equal(manifest().primary_thread, chatId);
    };
    return {plan, project, chat, manifest, saveManifest, proposed, active, run: () => provisionBot(tools, chief, id)};
}

module.exports = {
    fleet, python, chief, cli, reply, hostId, projectId, chatId, dispatcherThreadId, sourceChatId,
    typedPrompt, nativeLaunch, createArgs, scenario, desktopHeartbeat,
};
