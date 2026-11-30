"""Fault injection for CLI consumers in disposable fleets."""
from contextlib import closing, contextmanager
import os
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys

ABORTED_AFTER_READ = 86
CLI_TIMEOUT = 25


@contextmanager
def hold_writer(database):
    with closing(sqlite3.connect(database, timeout=0)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        try:
            yield writer
        finally:
            writer.rollback()


def abort_after_cli_read(argv, *, cwd):
    return subprocess.run([sys.executable, __file__, "abort-after-read", *argv],
                          cwd=cwd, capture_output=True, text=True, timeout=CLI_TIMEOUT + 5)


def read_without_busy_wait(argv, *, cwd):
    return subprocess.run([sys.executable, __file__, "no-busy-wait", *argv[1:]],
                          cwd=cwd, capture_output=True, text=True, timeout=CLI_TIMEOUT)


def disable_connection_busy_wait():
    connect = sqlite3.connect

    def connect_without_busy_wait(database, timeout=0, **kwargs):
        return connect(database, timeout=0, **kwargs)

    sqlite3.connect = connect_without_busy_wait


if __name__ == "__main__":
    fault, *argv = sys.argv[1:]
    if fault == "abort-after-read":
        receipt = subprocess.run(argv, check=True, capture_output=True, timeout=CLI_TIMEOUT)
        sys.stdout.buffer.write(receipt.stdout)
        sys.stdout.buffer.flush()
        os._exit(ABORTED_AFTER_READ)
    if fault == "no-busy-wait":
        disable_connection_busy_wait()
        sys.argv = argv
        sys.path.insert(0, str(Path(argv[0]).parent))
        runpy.run_path(argv[0], run_name="__main__")
    else:
        raise SystemExit("Unknown CLI fault")
