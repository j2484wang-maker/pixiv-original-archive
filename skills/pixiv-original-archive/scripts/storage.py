"""On-disk invariants for one author's archive and its verification records."""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

from inventory import folder, number, read_json, require, source

META = "_pixiv"
MANIFEST = META + "/manifest.json"
RECEIPTS = META + "/receipts.sqlite3"


def ordinary(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    require(not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 1024,
            f"Refusing symlink or reparse point: {path}")
    require(stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode), f"Not a regular directory or file: {path}")
    if stat.S_ISREG(info.st_mode):
        require(info.st_nlink == 1, f"Refusing a multiply linked file: {path}")


def base_path(out):
    root = Path(os.path.abspath(out))
    for parent in reversed(root.parents):
        ordinary(parent)
    ordinary(root)
    require(not root.exists() or root.is_dir(), "Archive path is not a directory")
    return root


def inside(root, relative):
    path = root
    for part in relative.split("/"):
        require(part not in {"", ".", ".."} and not set(part) & set("\\:\0"), "Unsafe archive path")
        path = path / part
        ordinary(path)
    require(path.is_relative_to(root), "Path escaped the archive")
    if os.name == "nt":
        require(len(str(path).encode("utf-16-le")) // 2 < 255,
                "Path too long. Use a shorter root or override the series name.")
    return path


def atomic(path, data, replace=False):
    """Commit a complete file only. Overwrite is reserved for generated metadata."""
    ordinary(path)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".pa-", suffix=".part", delete=False) as f:
            tmp = Path(f.name)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if replace:
            os.replace(tmp, path)
        elif os.name == "nt":
            os.rename(tmp, path)  # Windows refuses an existing destination
        else:
            os.link(tmp, path)    # atomic no-clobber on POSIX
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def write_meta(root, name, content):
    path = inside(root, META + "/" + name)
    atomic(path, content if isinstance(content, bytes) else content.encode("utf-8"), replace=True)


def write_manifest(root, data):
    write_meta(root, "manifest.json", json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def validate(state):
    require(isinstance(state, dict) and state.get("schema") == 1, "Unsupported manifest")
    require(str(number(state.get("author"), "author")) == state["author"], "Invalid manifest author")
    works = state.get("works")
    require(isinstance(works, list) and works, "Missing works")
    ids = set()
    for w in works:
        require(isinstance(w, dict), "Invalid work in manifest")
        pid = str(number(w.get("id"), "work ID"))
        require(pid == w["id"] and pid not in ids, "Invalid or duplicate work ID")
        ids.add(pid)
        for key in ("series", "chapter", "part", "title", "folder", "basis", "note", "date"):
            require(isinstance(w.get(key), str), "Missing manifest field " + key)
        require(w["folder"] == folder(w), f"{pid}: folder does not match labels")
        require(isinstance(w.get("urls"), list) and w["urls"], f"{pid}: missing sources")
        require(isinstance(w.get("first"), list) and len(w["first"]) in (0, 2), "Bad dimensions")
        for page, url in enumerate(w["urls"]):
            source(url, pid, page)
    current = state.get("current")
    require(isinstance(current, list) and current and len(set(current)) == len(current)
            and set(current) <= ids, "Bad current export IDs")
    require(state.get("scope") in {"export", "totals", "roster"}, "Invalid scope")
    return state


def previous(root):
    path = inside(root, MANIFEST)
    if not path.is_file():
        require(not root.exists() or not any(root.iterdir()),
                "Use a new empty directory or a previous archive created by this skill")
        return None
    return validate(read_json(path))


def merge(old, author, fresh, scope):
    require(not old or old["author"] == author, "This output belongs to a different author")
    index = {w["id"]: w for w in old["works"]} if old else {}
    kept = []
    for w in fresh:
        pid = w["id"]
        if pid in index:
            prior = index[pid]
            require(w["urls"] == prior["urls"], f"{pid}: source changed. Preserve this archive and use a new root for revised works.")
            if w["folder"] != prior["folder"]:
                kept.append(pid)
        else:
            index[pid] = w
    state = dict(schema=1, author=author, scope=scope, current=[w["id"] for w in fresh],
                 works=sorted(index.values(), key=lambda w: int(w["id"])))
    return validate(state), kept


@contextmanager
def writer(root):
    folder_path = inside(root, META)
    folder_path.mkdir(parents=True, exist_ok=True)
    path = inside(root, META + "/writer.lock")
    with path.open("a+b") as f:
        if f.tell() == 0:
            f.write(b"0")
            f.flush()
        f.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("Another writer is using the archive") from exc
        yield


@contextmanager
def receipts(root, writable=False):
    for suffix in ("-journal", "-shm", "-wal"):
        inside(root, RECEIPTS + suffix)
    path = inside(root, RECEIPTS)
    if not writable:
        require(path.is_file(), "Missing import receipts")
    mode = "rwc" if writable else "ro"
    db = sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=5)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        if writable:
            db.execute("""CREATE TABLE IF NOT EXISTS pages (
                url TEXT PRIMARY KEY, rel TEXT UNIQUE NOT NULL, sha256 TEXT NOT NULL,
                bytes INTEGER NOT NULL, width INTEGER NOT NULL, height INTEGER NOT NULL,
                format TEXT NOT NULL, reference_hash TEXT, imported TEXT NOT NULL)""")
        yield db
    finally:
        db.close()


def record(db, url, rel, info, reference_hash):
    with db:
        db.execute("""INSERT INTO pages VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))""",
                   (url, rel, info["sha256"], info["bytes"], info["width"], info["height"], info["format"], reference_hash))


def records(db):
    return {row["url"]: dict(row) for row in db.execute("SELECT * FROM pages")}


def jobs(state, current_only=False):
    current = set(state["current"])
    for work in state["works"]:
        if current_only and work["id"] not in current:
            continue
        for page, url in enumerate(work["urls"]):
            name, fmt = source(url, work["id"], page)
            yield work, page, url, work["folder"] + "/" + name, fmt
