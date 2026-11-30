# Test a change

Install Node.js for the desktop replay checks. From the repository root, run:

```sh
python3 acceptance/run.py
```

The harness creates disposable bots, exercises the public CLI, and checks that cleanup removes only the test run. The candidate evaluator tries a deliberately broken monitor and must catch both a missed regression and a duplicate alert. The memory and dispatch graders also run against synthetic examples. Every run checks that the worker graders reject missing or mismatched archive evidence even when the ledger says cleanup succeeded. For a live callback trial, use `--notification-evidence results/notification-evidence.json`. A failing stage exits nonzero.

The unittest stage checks Git-tracked paths and text for temporary planning IDs and uppercase tracker keys. It also caps tracked Python, JavaScript, and shell files at 1,000 lines and Python and JavaScript functions at a cyclomatic complexity of 60. It runs `python3 quality.py` against the checkout and exercises the [domain import rules](architecture.md#code-ownership) in fixture repositories.

Set `CODEXOS_PROPERTY_SEED` to an integer to replay the core properties with a different seed.
Failures print the seed and command trace, and the mutation tests require every fault injected into a temporary copy to be detected.

For new evidence from the desktop app, follow the [live Memory Lab guide](memory-lab.md). To grade captured runs as part of the same suite, supply a directory containing `live-evidence.json` and `dispatch-evidence.json` with `--evidence-dir`. To save the test reports, add `--results results/trial-1` with a new output path.

With Node installed, the archive check also drives the desktop heartbeat through a running worker, a lost archive acknowledgement, and a retry. To replay a real missed cleanup, leave a reviewed worker unarchived after `dispatch delivered`, execute the heartbeat routine once, and compare the dispatch record and native archive before and after.

The desktop provisioning check uses Node, fake native Codex tools, and a disposable fleet with the real CLI. It covers the registration pause, launch recovery, startup verification, and persisted activation. Run it on its own with `python3 acceptance/check_provisioning.py`.

The heartbeat replay includes a sanitized projection of a read-only desktop `wait_threads` response observed on November 26, 2026. It retains the tool envelope and the status and turn fields used by the adapter. The live idle response had a string turn ID and a numeric completion time. A separate archived worker returned `notLoaded` with incomplete activity. The replay exercises the checked-in heartbeat with fixture inputs, including a malformed turn ID and the unavailable archived status.

The cursor-based primary reflection replay uses the sanitized desktop thread history shape and rejects a response bound to another thread. The replay uses existing read-only desktop captures and stand-in write responses to check automation retargeting, archival, and delivery to the primary chat.

The worker dispatch replay drives `dispatch-worker.js` and the real dispatch ledger. Its fixture retains the response structure observed in desktop `list_projects`, `list_threads`, and `read_thread` on November 26, 2026. The native worker history contained a `codex_app` `create_thread` output with a delegation envelope. The replay replaces identifiers, paths, and prompt text. It covers native binding and reuse, pending or denied launch, lost replies, mismatched hosts, and conflicting recovery candidates.

For the acceptance evidence used in publication, see [verify a published pull request](release.md).
