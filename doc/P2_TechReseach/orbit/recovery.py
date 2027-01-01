"""Storage errors safe to expose over HTTP and durable claim fencing."""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3


class StorageError(RuntimeError):
    """A failed write may already be committed. Keep the original request ID."""

    def __init__(self, message, *, retryable=False, corrupt=False):
        super().__init__(message)
        self.retryable = retryable
        self.corrupt = corrupt

    @classmethod
    def damaged(cls):
        return cls("存储不可用，数据库已损坏。请保留原文件并从备份恢复。", corrupt=True)


def storage_error(exc):
    if isinstance(exc, StorageError):
        return exc
    code = getattr(exc, "sqlite_errorcode", 0) & 255
    if code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
        return StorageError.damaged()
    if code in (sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_BUSY):
        return StorageError("数据库繁忙，请稍后使用原请求编号重试。", retryable=True)
    if code == sqlite3.SQLITE_FULL:
        return StorageError("存储空间不足，请释放空间后使用原请求编号重试。", retryable=True)
    return StorageError("存储不可用，请检查数据库后使用原请求编号核对结果。",
                        retryable=code in (sqlite3.SQLITE_IOERR, sqlite3.SQLITE_CANTOPEN)
                        or isinstance(exc, ConnectionError))


@contextmanager
def storage_boundary():
    try:
        yield
    except (sqlite3.Error, ConnectionError) as exc:
        raise storage_error(exc) from exc


@contextmanager
def open_existing(path):
    """Open a previously initialized database. The caller owns the transaction."""
    uri = Path(path).absolute().as_uri() + "?mode=rw"
    with storage_boundary(), closing(sqlite3.connect(uri, uri=True)) as db:
        yield db


def claim_state(db, job):
    """Only a committed, matching claim may publish, spend or finish."""
    # A receipt also carries the routing and file context. A valid generation
    # must not authorize a reply in a different thread or a different project.
    row = db.execute("""SELECT r.state FROM runs r JOIN run_policy p ON p.run_id=r.id
                        JOIN tasks t ON t.id=r.task_id
                        LEFT JOIN task_targets f ON f.task_id=t.id
                        WHERE r.id=? AND r.task_id=? AND r.agent=? AND p.generation=?
                          AND r.trigger_seq=? AND t.first_seq=? AND t.thread=?
                          AND t.root=? AND f.filename IS ?""",
                     (job["id"], job["task_id"], job["agent"], job["generation"],
                      job["trigger_seq"], job["first_seq"], job["thread"],
                      job["root"], job["filename"])).fetchone()
    return row[0] if row else None
