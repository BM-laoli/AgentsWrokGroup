"""Project file access shared by creation and engineering tools."""
from contextlib import contextmanager, ExitStack
from contextvars import ContextVar
import os
import re
from pathlib import Path
import stat
from typing import NamedTuple
from uuid import uuid4

from . import locks

ROOT = Path(__file__).resolve().parents[1] / "workspace" / "TomatoPotato"
_access = ContextVar("project_access")
_RESERVED = {"CON", "NUL", "PRN", "AUX", *(f"{p}{i}" for p in ("COM", "LPT") for i in range(10))}


def _target(root, name, create):
    suffixes = (".py", ".txt", ".md") if create else (".py", ".json", ".md", ".txt")
    if not isinstance(name, str) or not name.lower().endswith(suffixes):
        raise ValueError("只允许工程内的 " + "、".join(suffixes) + " 文件")
    parts = name.replace("\\", "/").split("/")
    for i, part in enumerate(parts):
        pattern = r"[a-zA-Z0-9_-]{1,64}" + (r"\.[a-zA-Z]+" if i == len(parts)-1 else "")
        if not re.fullmatch(pattern, part) or part.split(".")[0].upper() in _RESERVED:
            raise ValueError("工程路径或文件名无效")
    path = Path(os.path.abspath(root)).joinpath(*parts)
    # Refuse unsafe aliases before they can receive a separate grant. This is
    # only a preflight. Recheck after the wait and again at the mutation.
    try:
        _identity(path)
    except FileNotFoundError:
        pass  # A creator can still be in the queue.
    return path


def _identity(path, *, create=False):
    """Reject reparse points, aliases and multiply linked regular files."""
    ids = []
    for directory in reversed(path.parents):
        try:
            info = directory.lstat()
        except FileNotFoundError:
            if not create:
                raise
            directory.mkdir(exist_ok=True)
            info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"工程目录重定向或无效 {directory}")
        ids.append((info.st_dev, info.st_ino))
    try:
        info = path.lstat()
    except FileNotFoundError:
        return ids, None
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"拒绝链接或特殊文件 {path}")
    return ids, (info.st_dev, info.st_ino)


@contextmanager
def locked_files(root, names, *, create=False, on_wait=None, write=True, timeout=None, ttl=None):
    paths = tuple(_target(root, name, create) for name in names)
    if create and not write:
        raise ValueError("只读锁不能创建文件")
    with locks.hold(paths, write=write, on_wait=on_wait, timeout=timeout, ttl=ttl) as lease:
        try:
            identities = {p: _identity(p, create=create) for p in paths}
            token = _access.set((lease, identities))
            try:
                yield paths
            finally:
                _access.reset(token)
        except (ValueError, OSError) as exc:
            locks.manager.failed(lease, exc)
            raise


@contextmanager
def locked_file(root, name, *, create=False, on_wait=None, write=True, timeout=None, ttl=None):
    with locked_files(root, [name], create=create, on_wait=on_wait, write=write,
                      timeout=timeout, ttl=ttl) as paths:
        yield paths[0]


def validate(path):
    lease, identities = _access.get()
    if path not in identities or _identity(path) != identities[path]:
        raise ValueError(f"{lease.run_id} 目标已变更，请重读 {path}")


def current_lease():
    """For host-side heartbeats, never exposed in model observations."""
    return _access.get()[0]


class StagedFile(NamedTuple):
    path: Path
    identity: tuple
    data: bytes


@contextmanager
def _pin_parents(paths):
    """On Windows deny directory moves during the final path checks and syscall."""
    with ExitStack() as handles:
        if os.name == "nt":
            import win32file as win
            for parent in {path.parent for path in paths}:
                try:
                    handle = win.CreateFile(str(parent), 0, win.FILE_SHARE_READ | win.FILE_SHARE_WRITE,
                                            None, win.OPEN_EXISTING, win.FILE_FLAG_BACKUP_SEMANTICS |
                                            win.FILE_FLAG_OPEN_REPARSE_POINT, None)
                except win.error as exc:
                    raise OSError(f"无法固定目标目录 {parent}") from exc
                handles.callback(handle.Close)
        for path in paths:
            validate(path)
        yield


@contextmanager
def mutation(*paths, pending=None, baseline=None):
    lease = current_lease()
    with _pin_parents(paths):
        if pending is not None:
            if _identity(pending.path) != pending.identity or pending.path.read_bytes() != pending.data:
                raise ValueError("临时文件已被更改")
        if baseline is not None and paths[0].read_bytes() != baseline:
            raise ValueError("源文件已变更，请重读")
        with locks.manager.fence(lease, lease.run_id, paths):
            yield


@contextmanager
def staged(path, data):
    pending = path.with_name(f".orbit-{uuid4().hex}.tmp")
    identity = None
    try:
        with _pin_parents([path]), pending.open("xb") as output:
            identity = _identity(pending)
            output.write(data)
        yield StagedFile(pending, identity, data)
    finally:
        # A directory may have moved. Never unlink via its new target.
        if identity is not None:
            try:
                if _identity(pending) == identity:
                    pending.unlink()
            except (ValueError, FileNotFoundError):
                pass


def create_file(path, content, root=ROOT, *, on_wait=None):
    # engineering imports the project lock helpers at module load time.
    from .engineering import revision

    if not isinstance(path, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}\.(py|txt|md)", path):
        raise ValueError("只允许目标工程根目录下的 .py、.txt、.md 文件")
    if not isinstance(content, str) or not content.strip() or len(content) > 64000:
        raise ValueError("文件内容为空或过长")
    content = content.strip("\r\n") + "\n"
    if isinstance(path, str) and path.endswith(".py"):
        try:
            compile(content, path, "exec")
        except (SyntaxError, ValueError) as exc:
            raise ValueError("Python 语法检查失败") from exc
    payload = content.encode("utf-8")
    with locked_file(root, path, create=True, on_wait=on_wait) as file:
        try:
            if file.exists():
                raise FileExistsError
            with staged(file, payload) as prepared, mutation(file, pending=prepared):
                pending = prepared.path
                if os.name == "nt":
                    os.rename(pending, file)  # Windows refuses an existing destination
                else:
                    os.link(pending, file)
                    pending.unlink()
        except FileExistsError:
            raise ValueError("同名文件已存在，未覆盖") from None
        if file.read_bytes() != payload:
            raise ValueError("写入后校验失败")
        return dict(path=path, bytes=len(payload), lines=len(content.splitlines()), revision=revision(payload))


def write_project(result, history, root=ROOT, *, on_wait=None, author=None):
    content = result.get("content")
    if result.get("source") == "previous_python":
        blocks = [code for row in history if author and row["sender"] == author
                  for code in re.findall(r"```python\s*\n(.*?)\n```", row["text"], re.S)]
        if not blocks or not result["path"].endswith(".py"):
            raise ValueError("本对话没有匹配的 Python 源码")
        content = blocks[-1]
    return create_file(result["path"], content, root, on_wait=on_wait)
