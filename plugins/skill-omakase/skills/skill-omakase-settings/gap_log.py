"""Local record of work no installed skill was used for. Nothing leaves this computer.

Run by the Stop hook at the end of a turn. It reads the end of the host's own transcript
of this conversation, finds the user's last request and whether any skill was opened for
it after that (the Skill tool, or a SKILL.md read by any tool). A work request for which
no skill was opened, none was named by hand and no built-in guide applied is appended to
no-fit.jsonl beside the settings: the date, the host and the content words of the request
(single words, never the request itself). skill-suggest reads it to recommend skills for
that work. The hook prints nothing to the agent; when the same kind of work keeps coming
back, it shows the user one line at most once a week.
"""
from collections import Counter
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import stat
import time
import unicodedata

STATE_DIR = runpy.run_path(str(Path(__file__).resolve().parent / "state_dir.py"))["STATE_DIR"]
STORE = runpy.run_path(str(Path(__file__).resolve().parent / "store.py"))
LOG = STATE_DIR / "no-fit.jsonl"
MARK = STATE_DIR / "no-fit-state.json"
KEEP_DAYS = 180
MAX_ENTRIES = 3000
TAIL_BYTES = 3_000_000
MAX_TERMS = 12
# One line to the user when work of one kind went without a skill on this many days.
NOTICE_DAYS = 3
NOTICE_WINDOW = 60
NOTICE_EVERY = 7 * 86400
OWN = {"skill-suggest", "skill-omakase-settings", "skill-router-settings"}
TERM = re.compile(r"[a-z][a-z0-9+#.-]{2,}|[ァ-ヿー]{3,}|[㐀-鿿]{2,6}")
SKILL_PATH = re.compile(r"/([^/\n]+)/SKILL\.md\b", re.I)
INVOKED = re.compile(r"(?:^|(?<=\s))[/$](?:[a-z0-9-]+:)?([a-z0-9][a-z0-9-]{0,79})(?![a-z0-9_:/\\-]|\.\S)", re.I)
STOP_WORDS = {"the", "and", "this", "that", "with", "for", "please", "してください", "ください", "お願い"}


def plain_file(p):
    try:
        st = p.lstat()
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and not getattr(st, "st_file_attributes", 0) & 0x400


def content_terms(text, L):
    """The words that say what the work is about: Latin words, katakana runs and short
    kanji runs, without the words that only say what to do (作成, 修正, write) or ask."""
    O = L["OPEN"]
    out = []
    for t in TERM.findall(unicodedata.normalize("NFKC", text).casefold()):
        t = t.strip(".-")
        if (len(t) < 2 or t in STOP_WORDS or L["GENERIC"].fullmatch(t) or L["ACTION"].search(t)
                or O["REQUEST"].search(t) or O["features"](t)[2] & O["OPS"]):
            continue
        if t not in out:
            out.append(t)
    return out[:MAX_TERMS]


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        if any(isinstance(c, dict) and c.get("type") == "tool_result" for c in content):
            return None
        return "\n".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") in ("text", "input_text"))
    return None


def _tool_calls(node):
    stack = [node]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            if x.get("type") in ("tool_use", "function_call", "custom_tool_call", "local_shell_call"):
                yield x
                continue
            stack.extend(x.values())
        elif isinstance(x, list):
            stack.extend(x)


# The agent running Skill Omakase's own search, in either host's log format: router.py index find,
# or the launcher in the state folder that runs it (find_command.py).
SEARCHED = re.compile(r"router\.py[\s,\"'\\]*index[\s,\"'\\]*find\b|" + re.escape(STATE_DIR.name) + r"[/\\]+find\.py\b(?![\"'\s]+--mark)")
# A verdict may be saved alongside new work. Keep it distinct from other settings commands.
USAGE_COMMAND = re.compile(r"router\.py[\s,\"'\\]*usage\b")
VERDICT_COMMAND = re.compile(USAGE_COMMAND.pattern + r"\s+mark\b|feedback-v2[/\\]+mark\.py[\"'\s]+--mark\b|"
                             + re.escape(STATE_DIR.name) + r"[/\\]+find\.py[\"'\s]+--mark\b")

# A skill counts as used when its instructions were read: the Skill tool, a file-reading tool
# (Read), or a shell command that prints a file. A SKILL.md path in a listing, an existence check
# (test -f, ls, Glob) or a search is not a use; neither is a call that failed or was refused.
READ_TOOLS = {"read", "view", "read_file", "readfile"}
SHELL_TOOLS = {"bash", "shell", "exec_command", "local_shell", "local_shell_call", "powershell", "container.exec", "shell_command"}
READ_COMMAND = re.compile(r"(?:^|[\s;&|(\\/\"'])(?:cat|type|head|tail|sed|awk|less|more|bat|nl|get-content|gc)(?:\.exe)?(?=[\s\"'])", re.I)


def path_aliases(records):
    """Resolve folder aliases by their indexed path, even when two roots use the same folder name."""
    aliases = {}
    for row in records:
        path = Path(row["path"])
        folder = os.path.normcase(path.parent.name)
        if folder != row["name"]:
            spellings = [path.as_posix()]
            if path.is_relative_to(Path.home()):
                spellings.append("~/" + path.relative_to(Path.home()).as_posix())
            for spelling in spellings:
                aliases.setdefault(folder, []).append((os.path.normcase(spelling).replace("\\", "/"), row["name"]))
    return aliases


def path_names(text, aliases):
    text = os.path.normcase(str(text)).replace("\\", "/")
    found = set()
    for match in SKILL_PATH.finditer(text):
        folder = match[1]
        name = next((name for path, name in (aliases or {}).get(folder, ())
                     if text.endswith(path, 0, match.end())), None)
        if name or re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,79}", folder, re.I):
            found.add(name or folder.lower())
    return found


def call_args(call):
    args = call.get("input") or call.get("arguments") or call.get("action") or ""
    if isinstance(args, str):
        try:
            parsed = json.loads(args)
            args = parsed if isinstance(parsed, (dict, list)) else args
        except ValueError:
            pass
    return args


def _call_reads(call, aliases=None):
    """Skill names whose instructions this tool call read."""
    name = str(call.get("name") or call.get("type") or "").lower()
    args = call_args(call)
    if name == "skill" and isinstance(args, dict) and isinstance(args.get("skill"), str):
        return {args["skill"].split(":")[-1].lower()}
    if name in READ_TOOLS and isinstance(args, dict):
        target = args.get("file_path") or args.get("path") or ""
        return path_names(target, aliases)
    cmd = None
    if isinstance(args, dict):
        cmd = args.get("command", args.get("cmd"))
    elif name in SHELL_TOOLS:
        cmd = args
    if cmd is None:
        return set()
    cmd = " ".join(map(str, cmd)) if isinstance(cmd, list) else str(cmd)
    found = set()
    # Each part of a compound command is judged on its own: `test -f x && cat y` reads y only.
    for part in re.split(r"&&|\|\||[;\n|]", cmd):
        if READ_COMMAND.search(" " + part.strip()):
            found |= path_names(part, aliases)
    return found


def _shell_commands(o):
    for call in _tool_calls(o):
        name = str(call.get("name") or call.get("type") or "").lower().removeprefix("functions.")
        if name not in SHELL_TOOLS:
            continue
        args = call_args(call)
        cmd = args.get("cmd", args.get("command", "")) if isinstance(args, dict) else args
        if isinstance(cmd, list):
            cmd = " ".join(str(word) for word in cmd)
        if isinstance(cmd, str):
            yield cmd


def _searched(o):
    for call in _tool_calls(o):
        name = str(call.get("name") or call.get("type") or "").lower().removeprefix("functions.")
        if name not in SHELL_TOOLS:
            continue
        args = call_args(call)
        cmd = args.get("cmd", args.get("command", "")) if isinstance(args, dict) else args
        if isinstance(cmd, list):
            cmd = " ".join(str(word) for word in cmd)
        if isinstance(cmd, str) and SEARCHED.search(cmd):
            return True
    return False


def _opened(o):
    """Skill names one transcript record read (see _call_reads)."""
    found = set()
    for call in _tool_calls(o):
        found |= _call_reads(call)
    return found


def _calls(o, aliases=None):
    """(call id, skill names read) for each tool call in one transcript record."""
    for call in _tool_calls(o):
        names = _call_reads(call, aliases)
        if names:
            yield call.get("id") or call.get("call_id"), names


def _failed_results(o):
    """Ids of tool calls this record reports as failed or refused: a Claude Code tool_result with
    is_error, or a Codex function_call_output whose exit code is not 0."""
    stack = [o]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            if x.get("type") == "tool_result" and x.get("is_error") and isinstance(x.get("tool_use_id"), str):
                yield x["tool_use_id"]
                continue
            if x.get("type") in ("function_call_output", "custom_tool_call_output") and isinstance(x.get("call_id"), str):
                out = x.get("output")
                code = None
                if isinstance(out, str):
                    try:
                        meta = json.loads(out).get("metadata", {})
                        code = meta.get("exit_code") if isinstance(meta, dict) else None
                    except (ValueError, AttributeError):
                        m = re.search(r"(?:Exit code|exit_code)[:=]\s*(-?\d+)", out)
                        code = int(m.group(1)) if m else None
                elif isinstance(out, dict):
                    code = (out.get("metadata") or {}).get("exit_code") if isinstance(out.get("metadata"), dict) else out.get("exit_code")
                if isinstance(code, int) and code != 0:
                    yield x["call_id"]
                continue
            stack.extend(x.values())
        elif isinstance(x, list):
            stack.extend(x)


def last_turn(path, keep_own=False, detail=False, aliases=None, separate_work=None):
    """(request text or None, skills opened after it) from the end of a Claude Code or Codex
    transcript. None when the last turn did not start with the user's own words (a slash
    command, a notification) or is not in the part read."""
    p = Path(path)
    if not plain_file(p):
        return (None, set(), False) if detail else (None, set())
    with p.open("rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - TAIL_BYTES))
        if size > TAIL_BYTES:
            f.readline()
        lines = f.read().splitlines()
    prompt, searched = None, False
    verdict = False
    reads = []          # [(call id or None, names)], in order
    for raw in lines:
        if not raw.strip():
            continue
        try:
            o = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(o, dict):
            continue
        payload = o.get("payload") if isinstance(o.get("payload"), dict) else {}
        start = None
        if o.get("type") == "user" and not o.get("isMeta"):
            # Claude Code: the user's turn. Tool results come back as user records too.
            text = _text((o.get("message") or {}).get("content"))
            if text is not None and text.strip():
                start = text
        elif o.get("type") == "event_msg" and payload.get("type") == "user_message" and isinstance(payload.get("message"), str):
            start = payload["message"]                            # Codex
        if start is not None:
            # A slash command or a host notice starts a turn that is not a request in words.
            prompt = None if start.lstrip().startswith("<") else start
            reads, searched = [], False
            verdict = False
            continue
        failed = set(_failed_results(o))
        if failed:
            reads = [(i, n) for i, n in reads if i is None or i not in failed]
        reads.extend(_calls(o, aliases))
        for cmd in _shell_commands(o):
            if VERDICT_COMMAND.search(cmd):
                verdict = True
            elif USAGE_COMMAND.search(cmd):
                reads.append((None, {"skill-omakase-settings"}))
        searched = searched or _searched(o)
    opened = set().union(*(n for _, n in reads)) if reads else set()
    if keep_own and verdict:
        if opened - OWN or searched or (prompt and separate_work and separate_work(prompt)):
            opened -= OWN
        else:
            opened.add("skill-omakase-settings")
    opened = opened if keep_own else opened - OWN
    return (prompt, opened, searched) if detail else (prompt, opened)



# The one line the agent ends a reply with (router.py PICKS_LINE): the skills it used, each with
# the part of the request it was used for in brackets. Read back so a later step (a usage record,
# a suggestion) can see what was picked and why without asking the agent again.
PICKS = re.compile(r"^[\s>*_`-]*Skill Omakase:\s*(.+?)[\s*_`]*$", re.M)
PICK = re.compile(r"\s*`?([a-z0-9][a-z0-9_.:-]{0,120})`?\s*(?:[（(]([^（）()]{0,120})[）)])?\s*(?:[、,，]|$)", re.I)
NONE = re.compile(r"(?:該当なし|none)[。.]?", re.I)


def picks(text):
    """[{"skill", "reason", "guide"}] from the last `Skill Omakase: …` line of a reply; [] when the
    line says none was used, None when the reply has no such line."""
    if not isinstance(text, str):
        return None
    found = PICKS.findall(text)
    if not found:
        return None
    body = found[-1].strip()
    if NONE.fullmatch(body):
        return []
    out, pos = [], 0
    while pos < len(body):
        m = PICK.match(body, pos)
        if not m or m.end() == pos:
            break
        reason = (m.group(2) or "").strip()
        guide = bool(re.match(r"(?:ガイド|guide)\b", reason, re.I))
        reason = re.sub(r"^(?:ガイド|guide)\s*[:：]?\s*", "", reason, flags=re.I) if guide else reason
        out.append({"skill": m.group(1).split(":")[-1], "reason": reason, "guide": guide})
        pos = m.end()
    return out


def last_reply(event):
    """The agent's last reply of the turn: the Stop event's own field when the host gives it
    (Claude Code and Codex do), else the end of the transcript."""
    text = event.get("last_assistant_message")
    if isinstance(text, str) and text.strip():
        return text
    path = event.get("transcript_path")
    p = Path(path) if isinstance(path, str) and path else None
    if p is None or not plain_file(p):
        return None
    with p.open("rb") as f:
        f.seek(0, 2)
        f.seek(max(0, f.tell() - TAIL_BYTES))
        lines = f.read().splitlines()
    for raw in reversed(lines):
        try:
            o = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(o, dict):
            continue
        payload = o.get("payload") if isinstance(o.get("payload"), dict) else {}
        if o.get("type") == "assistant":
            text = _text((o.get("message") or {}).get("content"))
        elif payload.get("type") == "agent_message":
            text = payload.get("message")                          # Codex
        elif payload.get("type") == "message" and payload.get("role") == "assistant":
            text = "\n".join(c.get("text", "") for c in payload.get("content") or [] if isinstance(c, dict))
        else:
            continue
        if isinstance(text, str) and text.strip():
            return text
    return None

def read_entries(today=None):
    today = today or date.today()
    since = (today - timedelta(days=KEEP_DAYS)).isoformat()
    out = []
    if not plain_file(LOG):
        return out
    try:
        with LOG.open("r", encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if (isinstance(e, dict) and isinstance(e.get("d"), str) and e["d"] >= since
                        and isinstance(e.get("w"), list) and all(isinstance(w, str) for w in e["w"])):
                    out.append(e)
    except OSError:
        return []
    return out[-MAX_ENTRIES:]


def _write_json(path, data):
    STORE["write_json"](path, data)


def append(entry):
    """Append under the caller's lock. Entries past KEEP_DAYS go as soon as there are any; the
    file is also cut to MAX_ENTRIES once it has grown."""
    since = (date.today() - timedelta(days=KEEP_DAYS)).isoformat()
    STORE["append_line"](LOG, entry, since, read_entries, 400_000)


def prune():
    """Drop entries past KEEP_DAYS now, even when nothing new is appended (run at the end of a turn)."""
    try:
        with STORE["locked"](STATE_DIR / "no-fit.lock", wait=0):
            STORE["prune"](LOG, (date.today() - timedelta(days=KEEP_DAYS)).isoformat(), read_entries)
    except (TimeoutError, OSError):
        pass


def forget():
    for p in (LOG, MARK):
        try:
            p.unlink()
        except OSError:
            pass


def themes(entries, limit=8):
    """Recorded requests grouped by the kind of work: two requests are one kind when they
    share two content words, or one word that few other requests use. Each theme gives its
    most frequent words, the days it came up and how many requests."""
    n = len(entries)
    df = Counter(w for e in entries for w in set(e["w"]))
    rare = lambda w: df[w] <= max(2, n // 10)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    by_word = {}
    for i, e in enumerate(entries):
        for w in set(e["w"]):
            by_word.setdefault(w, []).append(i)
    for i, e in enumerate(entries):
        mine = set(e["w"])
        near = Counter(j for w in mine for j in by_word[w] if j < i)
        for j, shared in near.items():
            if shared >= 2 or any(rare(w) for w in mine & set(entries[j]["w"])):
                parent[find(i)] = find(j)
    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(entries[i])
    out = []
    for g in groups.values():
        words = Counter(w for e in g for w in set(e["w"]))
        top = [w for w, _ in sorted(words.items(), key=lambda kv: (-kv[1], -len(kv[0]), kv[0]))[:5]]
        out.append({"terms": top, "days": len({e["d"] for e in g}), "requests": len(g),
                    "last": max(e["d"] for e in g), "hosts": sorted({e.get("h", "") for e in g} - {""})})
    out.sort(key=lambda t: (-t["days"], -t["requests"], t["terms"]))
    return out[:limit]


def _notice(entry, today):
    """One line for the user when the kind of work just recorded keeps coming back."""
    try:
        mark = json.loads(MARK.read_text(encoding="utf-8")) if plain_file(MARK) else {}
    except (OSError, ValueError):
        mark = {}
    if time.time() - float(mark.get("noticed", 0) or 0) < NOTICE_EVERY:
        return None
    since = (today - timedelta(days=NOTICE_WINDOW)).isoformat()
    recent = [e for e in read_entries(today) if e["d"] >= since]
    mine = set(entry["w"])
    for t in themes(recent, limit=50):
        if t["days"] >= NOTICE_DAYS and mine & set(t["terms"]):
            mark["noticed"] = time.time()
            _write_json(MARK, mark)
            return ("Skill Omakase: 「" + "・".join(t["terms"][:3]) + "」の作業で、合う導入済みスキルがない日が"
                    f"{t['days']}日ありました。「おすすめのスキルを教えて」と頼むと、合う公開スキルを探します。"
                    "（記録はこのPCの中だけ。止めるには「Skill Omakaseの記録をオフにして」）")
    return None


def record(event, idx, narrow_pick, skip=lambda text: False, host="codex", today=None, turn=None, turn_id=None):
    """Stop hook: append the last request when no skill was used for it. Returns the hook
    output: {} or a one-line notice for the user. `turn` is last_turn's result when the
    caller has already read the transcript."""
    if event.get("stop_hook_active"):
        return {}
    path = event.get("transcript_path")
    if not isinstance(path, str) or not path:
        return {}
    prompt, opened = turn if turn is not None else last_turn(path)
    if prompt is None or opened:
        return {}
    clean = unicodedata.normalize("NFKC", prompt).strip()
    if not clean or skip(clean) or INVOKED.search(clean):
        return {}
    clauses = idx["OPEN"]["work_clauses"](prompt)
    if not clauses or narrow_pick("。".join(clauses)):
        return {}
    words = content_terms(" ".join(clauses), idx)
    if not words:
        return {}
    # A turn can end more than once (background work finishing); it is recorded once.
    # The routing hook's id for the request tells the same words sent again apart from it.
    key = hashlib.sha256((str(event.get("session_id")) + "\0" + str(turn_id or "") + "\0" + clean).encode()).hexdigest()[:20]
    today = today or datetime.now(timezone.utc).astimezone().date()
    entry = {"d": today.isoformat(), "h": host, "w": words}
    try:
        # The duplicate check and the append are one step, so conversations ending together
        # each get their line and a turn that ends twice gets one.
        with STORE["locked"](STATE_DIR / "no-fit.lock"):
            try:
                mark = json.loads(MARK.read_text(encoding="utf-8")) if plain_file(MARK) else {}
            except (OSError, ValueError):
                mark = {}
            if key in mark.get("recent", []):
                return {}
            mark["recent"] = (mark.get("recent", []) + [key])[-50:]
            _write_json(MARK, mark)
            append(entry)
            line = _notice(entry, today)
    except TimeoutError:
        return {}
    return {"systemMessage": line} if line else {}
