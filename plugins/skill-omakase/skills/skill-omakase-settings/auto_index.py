"""Keeps the installed-skill index current without a manual `index refresh`.

On each routed prompt the hook lists the skill folders' top level (one directory read per
root) and compares the times of each folder and its SKILL.md with the last check. Only folders that changed are walked
again, so adding, removing or replacing a skill costs about as much as the skill itself.
A whole walk (unchanged files are still not reread) runs when there is no index yet, when
the index format changed with a plugin update, when a root was added, and once a day for
edits the top level does not show.

Keywords need the host model and take minutes, so they are written by a detached background
process. That starts on its own with the first routed prompt after install, so a new install
gets them without a command, and again for new or changed skills. It can be turned off in the
settings (`auto-keywords off`) or with SKILL_OMAKASE_NO_AUTO_KEYWORDS=1. While a large run goes
on, the hook tells the user how far it is (one line the host shows, not added to the agent's
context). Nothing here reads a request or sends anything; the background job sends each
skill's name and description excerpt to the user's own claude or codex command.
"""
import hashlib
import json
import os
import stat
from pathlib import Path
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
SWEEP = 24 * 3600        # whole walk at least this often
KEYWORD_RETRY = 3600     # a keyword run that did not finish is retried after this
KEYWORD_UNAVAILABLE = 24 * 3600
RUN_STALE = 15 * 60      # a run that has not reported for this long is taken as gone
NOTICE_MIN = 50          # runs this large are shown to the user; a few new skills are not
MAX_CHANGED = 64         # more changed folders than this: walk the roots whole
MAX_ENTRIES = 20_000


def _paths(L):
    state = L["CACHE_DIR"]
    return state / f"skill-auto-v{L['FORMAT']}.json", state / f"skill-auto-keywords-v{L['FORMAT']}.json"


def _progress_path(L):
    return L["CACHE_DIR"] / f"skill-auto-keywords-progress-v{L['FORMAT']}.json"


def keywords_allowed(L):
    """Automatic keywords are on unless turned off in the settings or by the environment."""
    if os.environ.get("SKILL_OMAKASE_NO_AUTO_KEYWORDS"):
        return False
    try:
        c = json.loads((L["STATE"] / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    return not (isinstance(c, dict) and c.get("auto_keywords") is False)


def _keywords_module():
    import runpy
    return runpy.run_path(str(HERE / "keywords.py"))


def _running(prog, now):
    return bool(prog.get("beat")) and now - float(prog["beat"]) < RUN_STALE


def _count(n):
    return f"{int(n):,}"


def _minutes(sec):
    return "1分以内" if sec < 90 else f"約{round(sec / 60)}分"


def _load(L, path):
    try:
        x = L["read_json"](path, {})
    except (OSError, ValueError):
        return {}
    return x if isinstance(x, dict) else {}


def _keyword_code():
    # Line endings are left out: a git checkout on Windows (Claude Code's plugin copy) has CRLF
    # and the release ZIP (Codex) has LF, and the two hosts share one state folder.
    return hashlib.sha256((HERE / "keywords.py").read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:16]


def roots(L):
    out = []
    for p in (*L["DEFAULT"], *L["roots"]()):
        r = L["safe_root"](p)
        if r is not None and r not in out:
            out.append(r)
    return out


def file_stamp(path):
    try:
        # A linked SKILL.md is stamped by the file it names, so an edit there is noticed.
        st = os.stat(path)
        return [st.st_mtime_ns, st.st_size]
    except OSError:
        return None


def _folder_time(e):
    # On Windows a listing carries the folder times its parent directory cached, and NTFS
    # updates that copy later than the folder itself (a folder made and filled just now can
    # still show its creation time). Asking the folder itself keeps an unchanged folder
    # unchanged between prompts. Elsewhere DirEntry.stat is the same lstat call.
    if os.name == "nt":
        t = os.lstat(e.path).st_mtime_ns
    else:
        t = e.stat(follow_symlinks=False).st_mtime_ns
    # A SKILL.md saved in place (its description edited) leaves its folder's time as it was on
    # every system; its own time is asked too, so the edit is indexed with the next prompt.
    stamp = [t, file_stamp(os.path.join(e.path, "SKILL.md")),
             file_stamp(os.path.join(e.path, "agents", "openai.yaml"))]
    st = os.stat(e.path, follow_symlinks=False)
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
        # A linked folder: the folder it points at changes, not the link.
        try:
            stamp.append(os.stat(e.path).st_mtime_ns)
        except OSError:
            stamp.append(None)
    return stamp


def fingerprint(paths, nested=None):
    """Track top-level folders and the skill files and invocation policies already indexed."""
    out = {}
    for root in paths:
        try:
            top = os.stat(root).st_mtime_ns
            kids = {}
            with os.scandir(root) as it:
                for e in it:
                    if len(kids) >= MAX_ENTRIES:
                        break
                    if e.is_dir():  # linked skill folders are indexed too
                        stamp = _folder_time(e)
                        for rel in (nested or {}).get(str(root), {}).get(e.name, []):
                            skill = root / rel
                            stamp.extend((file_stamp(skill), file_stamp(skill.parent / "agents/openai.yaml")))
                        kids[e.name] = stamp
        except OSError:
            continue
        out[str(root)] = [top, kids]
    return out


def changes(old, new):
    """{root: folders to walk again}; None when a root must be walked whole."""
    if not isinstance(old, dict) or set(old) - set(new):
        return None
    out = {}
    for root, (top, kids) in new.items():
        prev = old.get(root)
        if not (isinstance(prev, list) and len(prev) == 2 and isinstance(prev[1], dict)):
            return None
        names = {n for n in set(kids) | set(prev[1]) if kids.get(n) != prev[1].get(n)}
        if names or top != prev[0]:
            out[root] = names
    return out


def settle(before, after, walked):
    """The fingerprint to remember after a walk. Reading a folder can move the times the
    system reports for it, so walked folders (all of them for a whole walk) take their time
    from after the walk. Folders not walked keep the time from before it, so a change made
    while walking is still seen next time instead of being taken as already indexed."""
    out = {}
    for root, (top, kids) in before.items():
        new = after.get(root)
        if new is None:
            out[root] = [top, dict(kids)]
            continue
        names = walked.get(root, set())
        whole = names is None
        # Only folders listed before the walk are taken as indexed: one that appeared or went
        # away during the walk keeps showing as changed.
        merged = {n: new[1][n] if (whole or n in names) and n in new[1] else t
                  for n, t in kids.items()}
        # The root time only matters for "something here changed"; it is safe to take the new
        # one, because any folder added or removed meanwhile still differs by name next time.
        out[root] = [new[0] if (whole or root in walked) else top, merged]
    return out


def _stale_folders(paths, rts):
    out = {}
    for p in paths:
        # Roots are resolved, so the path is too: on Windows the same folder can be spelled
        # with a short (8.3) name, other letter case or a link, and would not sit "under" its root.
        try:
            p = Path(p).resolve()
        except (OSError, RuntimeError, ValueError):
            p = Path(p)
        for r in rts:
            try:
                rel = p.relative_to(r)
            except ValueError:
                continue
            if len(rel.parts) > 1:
                out.setdefault(str(r), set()).add(rel.parts[0])
            break
    return out


def check(L, stale=(), now=None, *, prepare_only=False):
    """Bring the index up to date for this prompt. Returns what was done (for tests/status)."""
    now = time.time() if now is None else now
    auto_path, kw_path = _paths(L)
    st = _load(L, auto_path)
    previous_target = st.get("kw_try_for", [st.get("changed"), st.get("kw_code")])
    rts = roots(L)
    nested = st.get("nested", {})
    fp = fingerprint(rts, nested)
    # The index format is remembered here, so the index itself is not read on every prompt.
    whole = (st.get("format") != L["FORMAT"] or not L["INDEX"].is_file()
             or st.get("index_stamp") != file_stamp(L["INDEX"])
             or now - float(st.get("swept") or 0) > SWEEP)
    diff = None if whole else changes(st.get("fp"), fp)
    if diff is not None:
        for r, names in _stale_folders(stale, rts).items():
            diff.setdefault(r, set()).update(names)
        if sum(len(v) for v in diff.values()) > MAX_CHANGED:
            diff = None
    done = {"walked": None}
    if diff is None:
        stats = L["scan"](rts, L["INDEX"])
        st["swept"] = now
        st["format"] = L["FORMAT"]
        done["walked"] = "whole"
    elif diff:
        stats = L["scan"](rts, L["INDEX"], changed={r: diff.get(r, set()) for r in map(str, rts)})
        done["walked"] = sorted(n for v in diff.values() for n in v)
    else:
        stats = None
    if stats is not None:
        walked = {str(r): None for r in rts} if diff is None else {r: set(v) for r, v in diff.items()}
        # A whole or partial scan already wrote a coherent snapshot. Remember the
        # nested files in it so later in-place edits can invalidate their top folder.
        nested = {}
        for row in L["read_json"](L["INDEX"], {})["records"]:
            path = Path(row["path"])
            for root in rts:
                if path.is_relative_to(root):
                    rel = path.relative_to(root)
                    if len(rel.parts) > 2:
                        nested.setdefault(str(root), {}).setdefault(rel.parts[0], []).append(str(rel))
                    break
        st["nested"] = nested
        st["index_stamp"] = file_stamp(L["INDEX"])
        fp = settle(fp, fingerprint(rts, nested), walked)
    retry_links = st.pop("retry_linked_reads", False)
    if retry_links or (stats is not None and stats.get("linked_targets_changed", True)):
        # A full scan may follow a manual refresh. Incremental edits to descriptions alone
        # leave the effective read rules unchanged. Retry a failed settings update next time.
        try:
            import runpy
            runpy.run_path(str(HERE / "find_command.py"))["sync_linked_reads"](L["STATE"], L)
        except (OSError, ValueError, AttributeError, TypeError, KeyError, RuntimeError):
            st["retry_linked_reads"] = True
    if stats is not None and (stats["read"] or stats["removed"] or done["walked"] == "whole"):
        st["changed"] = now
    code = _keyword_code()
    dirty = retry_links or stats is not None or st.get("fp") != fp or st.get("kw_code") != code
    st.update(fp=fp, kw_code=code, version=1)
    if prepare_only:
        if dirty:
            L["write_json"](auto_path, st)
        return done
    # Keywords: written in the background for new or changed skills, from the first prompt on.
    if keywords_allowed(L):
        if st.pop("kw_off", None):
            st.pop("kw_try", None)  # turned back on: start again now, not after the retry wait
            dirty = True
        kw = _load(L, kw_path)
        prog = _load(L, _progress_path(L))
        want = [float(st.get("changed") or 0), code]
        behind = kw.get("done_for") != want
        wait = KEYWORD_UNAVAILABLE if kw.get("unavailable") else KEYWORD_RETRY
        finished_previous = kw.get("done_for") is not None and kw["done_for"] == previous_target
        if _running(prog, now):
            done["keywords"] = "running"
        elif behind and (finished_previous or "kw_try" not in st or now - st["kw_try"] >= wait):
            st["kw_try"] = now
            st["kw_try_for"] = want
            dirty = True
            first = not L["KEYWORDS"].is_file()
            host = _keywords_module()["runner_name"]()
            if host is None:
                # Neither claude nor codex here: say so once, and look again after a day.
                L["write_json"](kw_path, {"done_for": None, "finished": now, "unavailable": True,
                                          "error": "neither claude nor codex command found"})
                done["keywords"] = "unavailable"
                if not st.get("kw_told_unavailable"):
                    st["kw_told_unavailable"] = True
                    done["notice"] = ("Skill Omakase: 日本語の検索語を作るには claude か codex のコマンドが要りますが、見つかりませんでした。"
                                      "検索語がなくても使えますが、日本語の依頼では選ぶ前の検索が1回増えます。")
            else:
                st.pop("kw_told_unavailable", None)
                done["keywords"] = spawn_keywords(want)
                if first and done["keywords"] == "started":
                    n = len(_load(L, L["INDEX"]).get("records", []))
                    if n >= NOTICE_MIN:
                        done["notice"] = (f"Skill Omakase: 日本語の依頼でもスキルを見つけやすくするため、{_count(n)}件のスキルの検索語づくりを裏で始めました。"
                                          f"終わるまでもそのまま使えます。{host}の利用枠を少し使います"
                                          "（送るのはスキル名と説明の一部だけで、依頼の内容は送りません）。"
                                          "止めたいときは Skill Omakase 設定で「検索語の自動作成をオフにして」と頼みます。")
        if "notice" not in done:
            done["notice"] = _progress_notice(st, kw, prog, now)
            if st.get("kw_told") != kw.get("finished") and kw.get("finished") and not _running(prog, now):
                st["kw_told"] = kw["finished"]
                dirty = True
        if not done["notice"]:
            del done["notice"]
    elif not st.get("kw_off"):
        st["kw_off"] = True
        dirty = True
    if dirty:
        L["write_json"](auto_path, st)
    return done


def _progress_notice(st, kw, prog, now):
    """One line for the user while a large keyword run goes on, and once when it ends."""
    if _running(prog, now):
        total, n = int(prog.get("total") or 0), int(prog.get("done") or 0)
        if total < NOTICE_MIN:
            return ""
        line = f"Skill Omakase: 検索語を作成中 {_count(n)}/{_count(total)}件"
        took = now - float(prog.get("started") or now)
        if n and took > 0:
            line += f"（あと{_minutes(took / n * (total - n))}）"
        return line + "。できた分から選び方に使っています。"
    if not kw.get("finished") or st.get("kw_told") == kw.get("finished"):
        return ""
    if int(kw.get("total") or 0) < NOTICE_MIN:
        return ""
    if kw.get("error"):
        return f"Skill Omakase: 検索語を作れませんでした（{kw['error'][:120]}）。あとでもう一度試します。"
    written, failed = int(kw.get("keywords_written") or 0), int(kw.get("keywords_failed") or 0)
    if kw.get("keywords_stopped"):
        return f"Skill Omakase: 検索語づくりを止めました（{_count(written)}件まで作成済み）。"
    line = f"Skill Omakase: 検索語ができました（{_count(written)}件）。日本語の依頼でも、追加の検索なしで選べるようになります。"
    if failed:
        line += f"作れなかった{_count(failed)}件は、あとで作り直します。"
    return line


def spawn_keywords(want):
    """Start `auto_index.py keywords` detached, with no console and no handle to the hook's
    pipes, so the hook returns at once and the host does not wait for it."""
    cmd = [sys.executable, "-I", "-B", "-X", "utf8", str(HERE / "auto_index.py"), "keywords", json.dumps(want)]
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    try:
        if os.name == "nt":
            flags = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED_PROCESS, NEW_PROCESS_GROUP, NO_WINDOW
            try:
                subprocess.Popen(cmd, creationflags=flags | 0x01000000, **kw)  # BREAKAWAY_FROM_JOB
            except OSError:
                subprocess.Popen(cmd, creationflags=flags, **kw)
        else:
            subprocess.Popen(cmd, start_new_session=True, **kw)
        return "started"
    except OSError:
        return "failed"


def run_keywords(L, want, runner=None):
    """The background job: keywords for rows without current ones, then the feature cache.
    How far it is goes to a progress file after each batch, which the hook reads to show the
    user and to know a run is still going."""
    _, kw_path = _paths(L)
    prog_path = _progress_path(L)
    # One run at a time for both hosts: two first prompts at the same moment (two chats, or Claude
    # Code and Codex) each start this job, and the second one leaves at once instead of writing
    # the same keywords again. The lock is touched with each batch; one left by a job that died is
    # taken over once it is older than any batch can take.
    lock = Path(kw_path).with_name("skill-auto-keywords.lock")
    store = _store()
    if not store["try_lock"](lock, stale=KEYWORD_LOCK_STALE):
        return {"skipped": "another keyword run is going"}
    try:
        return _run_keywords(L, want, runner, kw_path, prog_path, lock)
    finally:
        lock.unlink(missing_ok=True)


KEYWORD_LOCK_STALE = 900


def _store():
    import runpy
    return runpy.run_path(str(HERE / "store.py"))


def _run_keywords(L, want, runner, kw_path, prog_path, lock):
    records = _load(L, L["INDEX"]).get("records", [])
    started = time.time()
    seen = {"total": 0}

    def beat(done=0, total=None):
        if total is not None:
            seen["total"] = total
        try:
            os.utime(lock)
        except OSError:
            pass
        try:
            L["write_json"](prog_path, {"pid": os.getpid(), "started": started, "beat": time.time(),
                                        "done": done, "total": seen["total"]})
        except (OSError, ValueError):
            pass

    beat()
    out = {"done_for": None, "started": started}
    try:
        stats = L["write_keywords"](records, runner=runner, progress=beat, stop=lambda: not keywords_allowed(L))
        out.update(stats)
        if not stats.get("keywords_failed") and not stats.get("keywords_stopped"):
            out["done_for"] = want
    except RuntimeError as err:
        out["unavailable"] = type(err).__name__ == "Unavailable"
        out["error"] = str(err)[:200]
    out["total"] = seen["total"]
    if out["done_for"]:
        # Before the run is marked finished, so "done" means the features already use the keywords.
        try:
            L["prepared_features"](L["with_keywords"](L["one_per_name"](records)))
        except (OSError, ValueError):
            pass
    out["finished"] = time.time()
    L["write_json"](kw_path, out)
    try:
        prog_path.unlink()
    except OSError:
        pass
    return out


def status(L):
    auto_path, kw_path = _paths(L)
    st, kw, prog = _load(L, auto_path), _load(L, kw_path), _load(L, _progress_path(L))
    out = {"last_whole_walk": st.get("swept"), "last_change": st.get("changed"),
           "keywords_auto": keywords_allowed(L),
           "keywords_last_run": {k: kw[k] for k in ("finished", "keywords_written", "keywords_failed",
                                                     "keywords_stopped", "error") if k in kw}}
    if _running(prog, time.time()):
        out["keywords_running"] = {"done": prog.get("done"), "total": prog.get("total"), "started": prog.get("started")}
    return out


if __name__ == "__main__":
    import runpy
    if len(sys.argv) == 3 and sys.argv[1] == "keywords":
        os.environ["SKILL_OMAKASE_CHILD"] = "1"
        L = runpy.run_path(str(HERE / "local_index.py"))
        try:
            run_keywords(L, json.loads(sys.argv[2]))
        except (OSError, ValueError, TypeError, KeyError):
            raise SystemExit(1)
