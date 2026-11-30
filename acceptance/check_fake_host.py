"""Run the stand-in host contract in the JavaScript runtime used by the replays."""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


if __name__ == "__main__":
    subprocess.run(["node", "--test", "acceptance/check_fake_host.js"], cwd=ROOT, check=True, timeout=30)
