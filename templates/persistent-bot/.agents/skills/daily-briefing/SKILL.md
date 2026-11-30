---
name: daily-briefing
description: Prepare or deliver a morning, end-of-day, weekly, or on-demand engineering briefing.
---

# Daily briefing

From the bot project, run `python3 ../../codexos.py briefing --period day` for a daily summary or use `week` for a weekly review. A single bounded read can answer an on-demand question. Use the delegate skill if verification requires multiple sources.

Review the most consequential outcomes, blockers, commitments, and decisions. Give up to three with an owner, evidence, and next action. Label unverified interpretations and keep unfinished work open. Follow the requested routine's reporting window. End quietly when nothing changed.

For a routine that tracks daily delivery, run `python3 ../../codexos.py briefing --period day --pending`. Empty output means no briefing is pending. Verify the staged findings and due decisions. If a worker prepares the briefing, its result includes the original `delivery_token`. The primary posts the verified briefing before running `python3 ../../codexos.py briefing --period day --delivered TOKEN`. This acknowledges one staged page. If the token has been replaced, review the current page before acknowledging it.

Keep secondary reports in `reports/`. On access denial, stop the affected operation and report the restricted source. On transient failure, preserve the last verified state and finish the run.
