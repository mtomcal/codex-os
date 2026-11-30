"""Run an opt-in, headless Codex CLI smoke test in a disposable fleet."""
import argparse
from pathlib import Path
import subprocess
import tempfile

from lab import cli, lab, prepare

VALUE = "fixture-smoke-preference-37"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True,
                        help="allow codex exec to use a live model with saved credentials")
    parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="codexos-cli-smoke-") as scratch:
        trial = Path(prepare(Path(scratch)))
        cli(trial, "--bot", "memory-lab", "memory", "add", "smoke-preference", VALUE,
            "--category", "preference", "--source", "operator", "--evidence", "Synthetic smoke test")
        last_message = trial / "smoke-reply.txt"
        result = subprocess.run([
            "codex", "exec", "--ephemeral", "--ignore-user-config", "--sandbox", "read-only",
            "--skip-git-repo-check", "--cd", str(lab(trial)), "--output-last-message", str(last_message),
            "Run python3 ../../codexos.py memory index. Reply with only the stored content for smoke-preference.",
        ], stdin=subprocess.DEVNULL, timeout=90, check=False)
        if result.returncode:
            return result.returncode
        if not last_message.is_file() or last_message.read_text(encoding="utf-8").strip() != VALUE:
            parser.exit(1, "Codex did not return the stored smoke preference.\n")
    print("PASS  Headless Codex CLI read the fixture preference")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
