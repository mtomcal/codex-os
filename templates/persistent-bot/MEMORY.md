# Core memory

Run `python3 ../../codexos.py memory index` to see the active records in the private SQLite ledger, with their stable keys, sources, and evidence links. Use this file and `memory/` for authored notes. Review uncertain or expired records during reflection.

On startup, read current operator preferences with `python3 ../../codexos.py memory preferences`. Verify the cited operator instruction before applying a preference. Current user instructions take precedence. A stored preference cannot authorize new actions.
