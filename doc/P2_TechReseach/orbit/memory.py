"""Current group and project memories. The caller owns the transaction."""
from os import PathLike, fspath
from os.path import normcase, realpath


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS memory_entries(
        revision INTEGER PRIMARY KEY AUTOINCREMENT,
        root TEXT NOT NULL, thread TEXT NOT NULL, key TEXT NOT NULL,
        text TEXT NOT NULL, author TEXT NOT NULL, UNIQUE(root,thread,key))""")
    db.execute("""CREATE INDEX IF NOT EXISTS memory_recency
                  ON memory_entries(root,thread,revision)""")


def _required(value, field):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(f"{field}必须为非空字符串。")
    return value


def _scope(root, thread):
    # Only None selects project memory. Keep group IDs identical to routing.
    group = "" if thread is None else _required(thread, "群 ID")
    if isinstance(root, PathLike):
        root = fspath(root)
    return normcase(realpath(_required(root, "工程路径"))), group


def put(db, root, key, text, *, thread=None, author="林一"):
    key = _required(key, "记忆键").strip()
    author = _required(author, "记录人").strip()
    text = _required(text, "记忆正文").strip()
    if len(text) > 1500:
        raise ValueError("记忆正文不能超过 1500 个字符。")
    # Replacing the current row assigns a fresh revision even on edits.
    cursor = db.execute("""INSERT OR REPLACE INTO memory_entries(root,thread,key,text,author)
                           VALUES(?,?,?,?,?)""", (*_scope(root, thread), key, text, author))
    return dict(key=key, text=text, author=author, revision=cursor.lastrowid)


def remove(db, root, key, *, thread=None):
    key = _required(key, "记忆键").strip()
    return db.execute("""DELETE FROM memory_entries WHERE root=? AND thread=? AND key=?""",
                      (*_scope(root, thread), key)).rowcount == 1


def entries(db, root, *, thread=None, limit=64) -> list[dict]:
    if type(limit) is not int or not 1 <= limit <= 64:
        raise ValueError("记忆条数须为 1 到 64 的整数。")
    rows = db.execute("""SELECT key,text,author,revision FROM memory_entries
                         WHERE root=? AND thread=? ORDER BY revision DESC LIMIT ?""",
                      (*_scope(root, thread), limit))
    return [dict(key=k, text=t, author=a, revision=r) for k, t, a, r in rows]
