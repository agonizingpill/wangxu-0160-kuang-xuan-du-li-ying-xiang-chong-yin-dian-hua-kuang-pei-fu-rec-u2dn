"""Open the small SQLite store and apply local migrations atomically."""
from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
import threading

from runtime.errors import BusinessError

BASE = Path(__file__).resolve().parents[1]
DOMAIN = BASE / "domain"

#: Idle connections kept for reuse. Reconnecting and re-setting WAL is the
#: dominant cost of a short command, so a small per-process pool keeps a burst
#: of counter requests cheap without unbounded growth.
POOL_LIMIT = 8
POOL_MAX_KEYS = 32
_POOL = {}
_POOL_LOCK = threading.Lock()


def location():
    return Path(os.environ.get("SERVICE_DATABASE", "./data/service.sqlite3"))


def statements(path):
    buffer = []
    for line in path.read_text(encoding="utf-8").splitlines(keepends=True):
        buffer.append(line)
        value = "".join(buffer)
        if sqlite3.complete_statement(value):
            yield value.strip()
            buffer.clear()
    if any(line.strip() and not line.lstrip().startswith("--") for line in buffer):
        raise RuntimeError(f"Incomplete SQL in {path.name}")


def initialize(conn):
    schema = DOMAIN / "schema.sql"
    migrations = sorted((DOMAIN / "migrations").glob("*.sql"))
    known = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='service_metadata'"
    ).fetchone()
    if known and not migrations and conn.execute(
        "SELECT 1 FROM service_metadata WHERE name='schema:domain'"
    ).fetchone():
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        for sql in statements(BASE / "runtime" / "schema.sql"):
            conn.execute(sql)
        for key, path in [("schema:domain", schema), *((f"schema:{p.name}", p) for p in migrations)]:
            if not path.is_file() or conn.execute(
                "SELECT 1 FROM service_metadata WHERE name=?", (key,),
            ).fetchone():
                continue
            for sql in statements(path):
                conn.execute(sql)
            conn.execute("INSERT INTO service_metadata VALUES (?, 'applied')", (key,))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def open_connection(path):
    path = Path(path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=8, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=8000")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        # WAL checkpoints at commit boundaries; NORMAL still survives process
        # crashes and only risks losing the last commit on power loss, which is
        # the right trade for counter interactions that can be re-entered.
        conn.execute("PRAGMA synchronous=NORMAL")
        initialize(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def checkout(path):
    """Take a pooled connection for ``path`` or open a fresh one."""
    key = os.path.abspath(str(path))
    with _POOL_LOCK:
        idle = _POOL.get(key)
        if idle:
            return idle.pop(), True
    return open_connection(path), False


def checkin(path, conn):
    """Return a still-healthy connection to the pool, else close it."""
    key = os.path.abspath(str(path))
    keep = False
    with _POOL_LOCK:
        if len(_POOL) < POOL_MAX_KEYS or key in _POOL:
            idle = _POOL.setdefault(key, [])
            if len(idle) < POOL_LIMIT and conn.in_transaction is False:
                idle.append(conn)
                keep = True
    if not keep:
        conn.close()


@contextmanager
def connection(path=None):
    """Borrow the store's connection and return it to the pool afterwards."""
    path = Path(path) if path is not None else location()
    conn, _pooled = checkout(path)
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        if conn.in_transaction is False:
            checkin(path, conn)
        else:
            conn.close()


def connect(path=None):
    path = Path(path) if path is not None else location()
    return checkout(path)[0]


@contextmanager
def transaction(path=None, *, write=True):
    path = Path(path) if path is not None else location()
    conn, pooled = checkout(path)
    try:
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield conn
        conn.commit()
    except sqlite3.IntegrityError as error:
        conn.rollback()
        raise BusinessError("This record conflicts with persistent constraints", code="constraint") from error
    except BaseException:
        conn.rollback()
        raise
    finally:
        if pooled or conn.in_transaction is False:
            checkin(path, conn)
        else:
            conn.close()
