"""SQLite history and a single model profile for the local demo."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit

from .recovery import StorageError, open_existing, storage_boundary

try:
    import win32crypt
    from pywintypes import error as DPAPIError
    from win32cryptcon import CRYPTPROTECT_UI_FORBIDDEN
except (ImportError, OSError):
    win32crypt = None


def _protect(key, base_url):
    if win32crypt is None:
        return None
    try:
        # Current-user DPAPI. Bind the blob to the endpoint as additional entropy.
        return win32crypt.CryptProtectData(
            key.encode(), None, base_url.encode(), None, None, CRYPTPROTECT_UI_FORBIDDEN
        )
    except (DPAPIError, OSError):
        return None


def _unprotect(blob, base_url):
    if win32crypt is None:
        return ""
    try:
        _, data = win32crypt.CryptUnprotectData(
            blob, base_url.encode(), None, None, CRYPTPROTECT_UI_FORBIDDEN
        )
        return data.decode()
    except (DPAPIError, OSError, TypeError, ValueError):
        return ""


def saved_profile(path):
    """Read only the endpoint, model and encrypted key. Never migrate the source DB."""
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        row = db.execute("SELECT base_url,model,protected_key FROM config WHERE id=1").fetchone()
    if not row or not row[2] or not row[1]:
        raise ValueError("配置库没有完整的已保存配置。")
    parsed = urlsplit(row[0])
    local = parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1")
    if (not local and parsed.scheme != "https") or not parsed.hostname or parsed.username is not None or parsed.query or parsed.fragment:
        raise ValueError("配置库模型地址无效。")
    return row


class Store:
    def __init__(self, path, *, profile_path=None):
        self.path = Path(path)
        if profile_path and self.path.resolve() == Path(profile_path).resolve():
            raise ValueError("独立运行库不能与配置来源相同。")
        self._profile = saved_profile(profile_path) if profile_path else None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()
        self._temporary = ("", "")
        with storage_boundary(), closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            # Check and initialize in one transaction. A dropped history table
            # passes quick_check but must not be recreated under existing jobs.
            if db.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                raise StorageError.damaged()
            tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "events" not in tables and tables.intersection({"tasks", "runs"}):
                raise StorageError.damaged()
            db.execute("""CREATE TABLE IF NOT EXISTS config (
                id INTEGER PRIMARY KEY CHECK(id = 1),
                base_url TEXT NOT NULL, model TEXT NOT NULL, protected_key BLOB
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY, thread TEXT NOT NULL, payload TEXT NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS by_thread ON events(thread, seq)")

    def _connect(self):
        return open_existing(self.path)

    def _read(self, db):
        row = self._profile or db.execute("SELECT base_url, model, protected_key FROM config").fetchone()
        if not row:
            return "", "", "", False
        url, model, blob = row
        if blob:
            key = _unprotect(blob, url)
            return url, model, key, bool(key)
        endpoint, key = self._temporary
        return url, model, key if endpoint == url else "", False

    def save_config(self, base_url, model, api_key=""):
        if self._profile:
            raise ValueError("研究版已只读加载模型配置。")
        base_url, model, api_key = base_url.strip(), model.strip(), api_key.strip()
        if not base_url or not model:
            raise ValueError("请填写 API 地址和模型名称。")
        with self._lock, self._connect() as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                if not api_key:
                    url, _, key, _ = self._read(db)
                    if url != base_url or not key:
                        raise ValueError("首次配置或切换 API 地址时请填写密钥。")
                    db.execute("UPDATE config SET model = ?", (model,))
                    return
                blob = _protect(api_key, base_url)
                db.execute("INSERT OR REPLACE INTO config VALUES (1, ?, ?, ?)",
                           (base_url, model, blob))
            self._temporary = ("", "") if blob else (base_url, api_key)

    def config(self):
        with self._lock, self._connect() as db:
            url, model, key, saved = self._read(db)
        result = dict(base_url=url, model=model, has_key=bool(key), key_saved=saved)
        if self._profile:
            result["read_only"] = True
        return result

    def credentials(self):
        with self._lock, self._connect() as db:
            url, model, key, _ = self._read(db)
        if not key:
            raise ValueError("请先配置模型和 API 密钥。")
        return dict(base_url=url, model=model, api_key=key)

    def clear_config(self):
        if self._profile:
            raise ValueError("研究版已只读加载模型配置。")
        with self._lock, self._connect() as db:
            with db:
                db.execute("DELETE FROM config")
            self._temporary = ("", "")

    def append(self, thread, event):
        payload = json.dumps(event, ensure_ascii=False, allow_nan=False)
        with self._connect() as db, db:
            db.execute("INSERT INTO events(thread, payload) VALUES (?, ?)", (thread, payload))

    def has_thread(self, thread):
        with self._connect() as db:
            return db.execute("SELECT 1 FROM events WHERE thread=? LIMIT 1", (thread,)).fetchone() is not None

    def events(self, thread):
        with self._connect() as db:
            rows = db.execute("SELECT payload FROM events WHERE thread = ? ORDER BY seq", (thread,))
            return [json.loads(payload) for payload, in rows]

    def sessions(self):
        with self._connect() as db:
            rows = db.execute("""
                SELECT thread, payload FROM events JOIN (
                    SELECT MIN(seq) AS first_seq, MAX(seq) AS last_seq FROM events GROUP BY thread
                ) ON seq = first_seq ORDER BY last_seq DESC
            """)
            return [dict(id=thread, title=json.loads(payload)["text"][:40]) for thread, payload in rows]
