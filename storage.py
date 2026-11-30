"""Versioned SQLite connections for local bot and mailbox state."""
from contextlib import closing, contextmanager
import sqlite3
import time

SCHEMA_VERSION = 3
BUSY_TIMEOUT_MS = 15000


def open_database(path, mode):
    db = sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=BUSY_TIMEOUT_MS / 1000)
    db.row_factory = sqlite3.Row
    db.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    db.execute("PRAGMA foreign_keys = ON")
    return db


def schema_version(db, target):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version > target:
        raise ValueError("This database requires a newer version of CodexOS")
    return version


def install_schema(path, install, *, version=SCHEMA_VERSION):
    path.parent.mkdir(exist_ok=True)
    with closing(open_database(path, "rwc")) as db:
        if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            deadline = time.monotonic() + BUSY_TIMEOUT_MS / 1000
            while True:
                try:
                    if db.execute("PRAGMA journal_mode = WAL").fetchone()[0] != "wal":
                        raise ValueError("Could not enable SQLite WAL for this database")
                    break
                except sqlite3.OperationalError as exc:
                    if (exc.sqlite_errorcode & 0xff) != sqlite3.SQLITE_BUSY or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.05)
        if schema_version(db, version) == version:
            return
        with db:
            db.execute("BEGIN IMMEDIATE")
            if schema_version(db, version) < version:
                install(db)
                db.execute(f"PRAGMA user_version = {version}")


@contextmanager
def connect(path, install, *, write=False, version=SCHEMA_VERSION):
    mode = "rw" if write else "ro"
    if path.exists():
        with closing(open_database(path, mode)) as db, db:
            if schema_version(db, version) == version:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
                return
    install_schema(path, install, version=version)
    with connect(path, install, write=write, version=version) as db:
        yield db
