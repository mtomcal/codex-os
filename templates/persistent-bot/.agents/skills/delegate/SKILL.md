---
name: delegate
description: Route substantial work to a native Codex worker and reconcile handoffs, results, and delivery.
---

# Delegate

Run fleet commands from the bot project with `python3 ../../codexos.py`.

## Prepare and launch

1. Record a stable dispatch key, objective, allowed project and files, permissions, acceptance criteria, and durable delivery location. Run `dispatch show KEY` when recovering intake and `dispatch list --active` to find a worker with matching authority. Use the handoff procedure below when the exact bound worker is still active and the addition fits its scope.
2. Confirm the exact project ID, path, and host from the native project list. Use a worktree when requested. In the brief, name any predecessor sharing a checkout and specify where to save evidence and when to stop. A worker has no authority to expand scope or delegate.
3. Preflight foreseeable permissions. Verify the original grant against the action, target, and payload. Store missing decisions together in a plan of entries with `id`, `action`, `target`, and `required`. For dispatch use `dispatch reserve KEY --prepare --plan JSON` with the objective, scope, and `--launch-route JSON` containing `projectId`, `projectPath`, `hostId`, and `environment`. For an existing workload use `workload permissions ID --plan JSON`. Bundle missing decisions in one operator request. Save the verified subset with `dispatch permissions KEY --decisions JSON` or `workload permissions ID --decisions JSON`. Each decision has `decision` and an `evidence` reference to the actual grant or denial. Required approvals gate execution. Omit unapproved optional actions and use the native approval path at action time.
4. If completion messaging is authorized, include the exact grant from `completion_authorization`, the dispatch key, and the destination from `primary_thread`. The grant must cover one notice containing the key, outcome, and a concise verification summary.
5. Run the checked-in adapter in desktop code mode and reuse the same inputs during recovery.

   ```js
   const script = await tools.exec_command({cmd: "cat ../../dispatch-worker.js", workdir: coordinatorPath});
   if (script.exit_code !== 0) throw Error(script.output);
   text(await eval(script.output)(tools, coordinatorPath, {
       key, objective, scope, brief: workerBrief,
       projectId: approvedProject.projectId,
       projectPath: approvedProject.path,
       hostId: approvedProject.hostId,
   }));
   ```

Report the bound worker or the pending native step and end intake. A claimed or queued launch stays pending until the adapter finds and binds a unique matching native chat. If native absence is confirmed, use `dispatch abandon KEY --evidence REFERENCE`. A separately authorized new attempt uses a new key. Leave ambiguous launches open.

## Hand off a requirement

1. Use `dispatch reserve REQUIREMENT --reuse KEY --objective OBJECTIVE --scope SCOPE --requirement CHANGE` with the exact original objective and scope. Add `--required` if the result depends on it. Complete permission preflight for the addition and verify authorization to message the returned host and worker.
2. Run `dispatch handoff REQUIREMENT --claim AUTHORIZATION_REFERENCE`. Send with `send_message_to_thread` only when `send` is true. Include both keys, the authorized revision and delivery location, and ask for the worker's acknowledgement and revised evidence.
3. Record a confirmed send with `dispatch handoff REQUIREMENT --sent REFERENCE`. If delivery is uncertain, inspect the exact worker chat and leave the claim in sending until reconciled. Use `--reset REFERENCE` only after confirming the send failed without delivery. Use `--denied REFERENCE` for a native denial after claim and leave the requirement open.
4. For required changes, verify a worker-authored acknowledgement after the handoff with both keys and the action taken or committed. Record it with `dispatch handoff REQUIREMENT --acknowledged REFERENCE --host HOST --worker CHAT --turn TURN`. Verify the revised artifact before closing the dispatch.

## Review and deliver

A worker saves its result and evidence first. With verified authorization it may send one short completion notice to the exact primary chat. Keep raw logs and deliverables in the local receipt. If messaging is unavailable or denied, leave the outcome in the worker chat for heartbeat reconciliation.

1. Match a completion notice to the bound worker, host, and key. For polling, use `dispatch show KEY` or the desktop heartbeat's `workers_to_review`. CLI-only candidates require checking the exact native chat for a terminal turn. Leave active, unavailable, or mismatched results open.
2. Inspect the receipt or bound worker result. Run `dispatch report KEY --evidence REFERENCE` with the exact artifact and one `--covers REQUIREMENT` for each acknowledged change it includes. Independently verify the result and run `dispatch review KEY --decision accept --evidence REFERENCE` with `--verified REQUIREMENT` for each required change checked. Record a rejection or confirmed abandonment with evidence when applicable.
3. Post the outcome in the primary chat, then run `dispatch delivered KEY --evidence REFERENCE`. If interrupted after posting, recover the message reference from the primary chat. Run the desktop heartbeat from `routines/heartbeat.md` once for archival of the exact idle worker. Leave open cleanup to a later tick. Keep the primary chat and accepted artifacts.
4. When independent release review finds a blocker, keep the workload open with the reviewed commit, evidence, and next action. Send an authorized required handoff or reserve a follow-up. Rerun acceptance and independent review on the revised commit before authorized delivery.

For scheduled occurrences, review an outcome with `schedule review OCCURRENCE --revision REVISION --decision DECISION --evidence REFERENCE`. Verify termination and repeatability before approving a retry. Use `schedule attempts OCCURRENCE` to check the exact worker and receipt. Record `schedule review-attempt OCCURRENCE WORKER ATTEMPT --evidence REFERENCE`, post the outcome, then run `schedule delivered-attempt OCCURRENCE WORKER ATTEMPT --evidence REFERENCE`. The desktop heartbeat reconciles archival.

For a persistent specialist, the chief can use `mailbox assign TO KEY OBJECTIVE` with the evidence scope and stopping point. The specialist reads `mailbox list` and replies with `mailbox report KEY EVIDENCE`. Share only authorized references and verify the result before updating a commitment.
