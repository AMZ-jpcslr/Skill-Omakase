"""Small file helpers shared by the local records (usage.jsonl, no-fit.jsonl) and the keyword run.

Several conversations can end, or start, at the same moment, in Claude Code and Codex alike, and
each runs its own hook process. Three things follow:

- a JSON file is written through a temporary file of its own (two processes sharing one fixed
  temporary name overwrite or remove each other's file and an update is lost);
- a read-check-write step (has this turn been recorded already? then append) runs under a lock
  file, so two processes do not both decide "not yet" and one does not drop the other's update;
- lines past the keep period are removed when they are found, not only once the file is large,
  so a record said to last 180 days does not stay on disk longer because the file is small.

The lock is a file created with O_EXCL, which works the same on Windows and POSIX. A lock left
behind by a process that died is taken over after STALE seconds. Waiting is short: a hook has a
few seconds in all, and a record that could not get the lock is skipped rather than delaying
the user.
"""
import contextlib
import json
import os
from pathlib import Path
import tempfile
import time

STALE = 30.0


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def write_text(path, text):
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def try_lock(path, stale=STALE):
    """Take the lock file now, or return False. A lock not touched for `stale` seconds is taken over."""
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            try:
                if time.time() - path.stat().st_mtime > stale:
                    path.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            return False
        with os.fdopen(fd, "w") as f:
            f.write(str(os.getpid()))
        return True
    return False


@contextlib.contextmanager
def locked(path, wait=1.5):
    """Hold the lock file `path` for the block; raises TimeoutError when it stays taken."""
    end = time.monotonic() + wait
    while not try_lock(path):
        if time.monotonic() > end:
            raise TimeoutError(f"{Path(path).name} is held by another process")
        time.sleep(0.02)
    try:
        yield
    finally:
        Path(path).unlink(missing_ok=True)


def first_date(path):
    """The `d` (ISO date) of the first line of a JSONL file, or None."""
    try:
        with Path(path).open("r", encoding="utf-8") as f:
            line = f.readline()
        d = json.loads(line).get("d")
        return d if isinstance(d, str) else None
    except (OSError, ValueError, AttributeError):
        return None


def append_line(path, row, since, keep, max_bytes):
    """Append one JSON line, then rewrite the file with only `keep()` (its kept rows) when it has
    grown past `max_bytes` or its first line is older than `since` (an ISO date). Run under the
    caller's lock."""
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink():
        return
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    old = first_date(path)
    if path.stat().st_size > max_bytes or (old is not None and old < since):
        write_text(path, "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in keep()))


def prune(path, since, keep):
    """Rewrite a JSONL file without the lines older than `since` when its first line is older."""
    old = first_date(path)
    if old is not None and old < since:
        write_text(path, "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in keep()))
