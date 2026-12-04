"""Local record of how Skill Omakase's picks were used. Nothing leaves this computer.

Run by the Stop hook at the end of a turn, for requests the routing hook handled in that
same turn (it notes the offered names and which request they were for). One line per
request goes to usage.jsonl beside the settings:

  d   the date; t is the local record's Unix timestamp for history (not exported)
  h   the host (claude-code or codex)
  id  a random id, so a later "that pick was wrong" can point at it
  o   the skill names offered to the agent (shortlist, Claude Code's own closest skills,
      skills found for to-do items)
  u   the skill names the agent actually opened (Skill tool, or a SKILL.md read)
  n   the skill names the user typed by hand ($name or /name)
  r   what happened: hit (an offered skill was used), found_by_search (a skill was used
      after the agent ran Skill Omakase's own search, as the hook asked it to),
      found_elsewhere (a skill was used that Skill Omakase did not offer), passed_over
      (skills were offered or searched for, none used), no_candidates (nothing offered,
      nothing used)
  w   up to 12 content words of the request (single words, never the request itself)

`router.py usage` shows a summary, `usage export` writes a file the user may choose to
share (words left out unless --words), `usage mark good|bad` notes the user's verdict on
the last pick, `usage forget` removes the record. record-gaps off (or record off) stops
the record and removes it. skill-suggest reads it for its suggestions.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import stat
import sys
import unicodedata

HERE = Path(__file__).resolve().parent
STATE_DIR = runpy.run_path(str(HERE / "state_dir.py"))["STATE_DIR"]
STORE = runpy.run_path(str(HERE / "store.py"))
LOG = STATE_DIR / "usage.jsonl"
MARK = STATE_DIR / "usage-state.json"
LOCK = STATE_DIR / "usage.lock"
EXPORTS = STATE_DIR / "exports"
KEEP_DAYS = 180
MAX_ENTRIES = 5000
MAX_NAMES = 30
OUTCOMES = ("hit", "found_by_search", "found_elsewhere", "passed_over", "no_candidates")
NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,79}\Z", re.I)


def plain_file(p):
    try:
        st = p.lstat()
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and not getattr(st, "st_file_attributes", 0) & 0x400


def _names(xs):
    out = []
    for x in xs or ():
        if isinstance(x, str):
            x = x.split(":")[-1].strip().lower()
            if NAME.match(x) and x not in out:
                out.append(x)
    return out[:MAX_NAMES]


def _today():
    return datetime.now(timezone.utc).astimezone().date()


def _read_mark():
    try:
        d = json.loads(MARK.read_text(encoding="utf-8")) if plain_file(MARK) else {}
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path, data):
    STORE["write_json"](path, data)


def read_all(today=None):
    """(entries, marks) of the last KEEP_DAYS days; malformed lines are skipped."""
    since = ((today or _today()) - timedelta(days=KEEP_DAYS)).isoformat()
    entries, marks = [], {}
    if not plain_file(LOG):
        return [], []
    try:
        with LOG.open("r", encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(e, dict) or not isinstance(e.get("d"), str) or e["d"] < since:
                    continue
                if e.get("fb") in ("good", "bad", "clear") and isinstance(e.get("ref"), str):
                    key = (e["ref"], e.get("s") if isinstance(e.get("s"), str) else None)
                    if e["fb"] == "clear":
                        marks.pop(key, None)
                    else:
                        marks[key] = e
                elif e.get("r") in OUTCOMES and isinstance(e.get("id"), str):
                    e["o"], e["u"], e["n"] = _names(e.get("o")), _names(e.get("u")), _names(e.get("n"))
                    e["w"] = [w for w in e.get("w", []) if isinstance(w, str)][:12] if isinstance(e.get("w"), list) else []
                    entries.append(e)
    except OSError:
        return [], []
    entries = entries[-MAX_ENTRIES:]
    ids = {e["id"] for e in entries}
    return entries, [m for m in marks.values() if m["ref"] in ids]


def _since(today=None):
    return ((today or _today()) - timedelta(days=KEEP_DAYS)).isoformat()


def _append(row):
    """Append under the caller's lock. Lines past KEEP_DAYS go as soon as there are any; the file
    is also cut to MAX_ENTRIES once it has grown."""
    def keep():
        entries, marks = read_all()
        return entries + marks
    STORE["append_line"](LOG, row, _since(), keep, 1_500_000)


def chat_tag(session_id):
    """A short one-way tag of the conversation id; the id itself is not stored."""
    if not session_id:
        return None
    return hashlib.sha256(str(session_id).encode()).hexdigest()[:10]


def outcome(offered, used, searched=False):
    if used:
        return "hit" if set(used) & set(offered) else "found_by_search" if searched else "found_elsewhere"
    return "passed_over" if offered or searched else "no_candidates"


def record(event, turn, session, idx, skip, host, turn_key, gap, today=None):
    """Stop hook: one line for the request this turn answered, when the routing hook handled it.
    Returns the entry written, or None."""
    if event.get("stop_hook_active"):
        return None
    prompt, opened, searched = (tuple(turn) + (False,))[:3]
    if prompt is None or not isinstance(session, dict):
        return None
    # Only a request the routing hook saw in this conversation, so `o` is what it offered.
    key = turn_key(prompt)
    if not key or session.get("last_key") != key:
        return None
    clean = unicodedata.normalize("NFKC", prompt).strip()
    # A turn about Skill Omakase itself (settings, suggestions, this record) is not work.
    if not clean or skip(clean) or opened & gap["OWN"]:
        return None
    clauses = idx["OPEN"]["work_clauses"](prompt)
    if not clauses:
        return None
    rid = key + "-" + str(session.get("last_turn") or "") + "-" + str(event.get("session_id"))[:40]
    try:
        with STORE["locked"](LOCK):
            return _record_once(rid, session, opened, searched, clean, clauses, idx, host, gap, today,
                                chat_tag(event.get("session_id")))
    except TimeoutError:
        return None


def _record_once(rid, session, opened, searched, clean, clauses, idx, host, gap, today, chat=None):
    """The duplicate check and the append, as one step under the lock: conversations ending at the
    same moment each get their line, and a turn that ends twice gets one."""
    mark = _read_mark()
    seen = mark.get("recent", [])
    if rid in seen:                       # a turn can end more than once
        return None
    mark["recent"] = (seen + [rid])[-50:]
    offered = _names(session.get("last_names"))
    used = _names(sorted(opened))
    typed = {m.group(1).lower() for m in gap["INVOKED"].finditer(clean)}
    named = [x for x in _names(sorted(typed)) if x in used or x in offered]
    entry = {"d": (today or _today()).isoformat(), "h": host,
             "t": session.get("last_at"), "id": session.get("last_turn") or secrets.token_hex(8),
             **({"c": chat} if chat else {}),
             "o": offered, "u": used, "n": named, "r": outcome(offered, used, searched),
             "w": gap["content_terms"](" ".join(clauses), idx)}
    _append(entry)
    _write_json(MARK, mark)
    return entry


def prune():
    """Drop lines past KEEP_DAYS now, even when nothing new is appended (run at the end of a turn)."""
    try:
        with STORE["locked"](LOCK, wait=0):
            STORE["prune"](LOG, _since(), lambda: sum(read_all(), []))
    except (TimeoutError, OSError):
        pass


def forget():
    for p in (LOG, MARK, STATE_DIR / "usage-chat.json"):
        try:
            p.unlink()
        except OSError:
            pass


def current_chat(chat):
    return chat or chat_tag(os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CODEX_THREAD_ID"))


def latest_turn(chat):
    if not chat or not re.fullmatch(r"[a-f0-9]{10}", chat):
        return None
    notes = list((STATE_DIR / "sessions").glob(chat + "*.json"))
    if len(notes) == 1 and plain_file(notes[0]):
        try:
            return json.loads(notes[0].read_text(encoding="utf-8")).get("last_turn")
        except (OSError, ValueError, AttributeError):
            pass
    return None


def mark(verdict, skill=None, today=None, chat=None, request=None):
    """Only mark the selected turn in this conversation. A missing Stop record stays unmarked."""
    chat = current_chat(chat)
    with STORE["locked"](LOCK):
        entries, marks = read_all(today)
        if not entries:
            return {"error": "nothing_recorded"}
        if not chat:
            return {"error": "conversation_required"}
        target = request or latest_turn(chat)
        entry = next((e for e in entries if e.get("c") == chat and e["id"] == target), None)
        if not entry:
            return {"error": "request_not_recorded"}
        row = {"d": (today or _today()).isoformat(), "fb": verdict, "ref": target}
        if skill:
            names = _names([skill])
            if not names or names[0] not in entry["o"] + entry["u"]:
                return {"error": "skill_not_in_request"}
            row["s"] = names[0]
        previous = next((m["fb"] for m in marks if m["ref"] == target and m.get("s") == row.get("s")), "clear")
        if previous != verdict:
            _append(row)
    return {"marked": verdict, "request": target, "request_date": entry["d"],
            "offered": entry["o"], "used": entry["u"], **({"skill": row["s"]} if skill else {})}


def history(chat, limit):
    chat = current_chat(chat)
    if not chat:
        return {"error": "conversation_required"}
    entries, marks = read_all()
    verdicts = defaultdict(list)
    for m in marks:
        verdicts[m["ref"]].append({k: m[k] for k in ("fb", "s") if k in m})
    return {"requests": [{"id": e["id"], "date": e["d"], "time": e.get("t"), "host": e["h"],
                          "offered": e["o"], "used": e["u"], "verdicts": verdicts[e["id"]]}
                         for e in reversed([e for e in entries if e.get("c") == chat][-limit:])]}


def summarize(entries, marks):
    """Counts by outcome and by skill. No words, only names and counts."""
    out = Counter(e["r"] for e in entries)
    verdict = {}
    for m in marks:
        verdict.setdefault(m["ref"], []).append(m)
    per = defaultdict(Counter)
    for e in entries:
        o, u = set(e["o"]), set(e["u"])
        for s in o:
            per[s]["offered"] += 1
            if s not in u:
                per[s]["offered_not_used"] += 1
        for s in u:
            per[s]["used"] += 1
            per[s]["used_when_offered" if s in o else "found_by_search" if e["r"] == "found_by_search" else "used_not_offered"] += 1
        for s in e["n"]:
            per[s]["named_by_hand"] += 1
        for m in verdict.get(e["id"], []):
            for s in ([m["s"]] if m.get("s") else sorted(u) or sorted(o)[:1]):
                per[s]["marked_" + m["fb"]] += 1
    found = out["hit"] + out["found_by_search"]
    used_turns = found + out["found_elsewhere"]
    # Requests where Skill Omakase offered skills or searched; a skill used where nothing was
    # offered (found_elsewhere with no `o`) is not one of them.
    offered = [e for e in entries if e["o"] or e["r"] in ("found_by_search", "passed_over")]
    offered_turns = len(offered)
    used_offered = sum(1 for e in offered if e["u"])
    skills = [dict(skill=s, **c) for s, c in per.items()]
    skills.sort(key=lambda r: (-r.get("used", 0), -r.get("offered", 0), r["skill"]))
    return {
        "requests": len(entries),
        "days": len({e["d"] for e in entries}),
        "first": min((e["d"] for e in entries), default=None),
        "last": max((e["d"] for e in entries), default=None),
        "hosts": dict(Counter(e["h"] for e in entries)),
        "outcomes": {k: out[k] for k in OUTCOMES},
        # Of the requests a skill was used for, how often Skill Omakase had offered it or found it
        # by its own search.
        "offered_when_used": round(found / used_turns, 2) if used_turns else None,
        # Of the requests something was offered for, how often a skill was used at all.
        "used_when_offered": round(used_offered / offered_turns, 2) if offered_turns else None,
        "verdicts": dict(Counter(m["fb"] for m in marks)),
        "skills": skills,
    }


def since(entries, marks, days, today=None):
    cut = ((today or _today()) - timedelta(days=days)).isoformat()
    return [e for e in entries if e["d"] >= cut], [m for m in marks if m["d"] >= cut]


def version():
    for p in (HERE.parent.parent / ".claude-plugin" / "plugin.json", HERE.parent.parent / ".codex-plugin" / "plugin.json"):
        try:
            return json.loads(p.read_text(encoding="utf-8")).get("version")
        except (OSError, ValueError, AttributeError):
            continue
    return None


def export(days=60, words=False, out=None, today=None):
    """Write the record to a file the user can look over and share. Words of the requests
    are left out unless asked for; skill names, outcomes and dates stay."""
    today = today or _today()
    entries, marks = since(*read_all(today), days, today)
    keep = ("d", "h", "o", "u", "n", "r") + (("w",) if words else ())
    rows = []
    verdict = {}
    for m in marks:
        verdict.setdefault(m["ref"], []).append({k: m[k] for k in ("fb", "s") if k in m})
    for e in entries:
        row = {k: e[k] for k in keep}
        if e["id"] in verdict:
            row["verdict"] = verdict[e["id"]]
        rows.append(row)
    doc = {"what": "Skill Omakase usage record (local, exported by the user)",
           "version": version(), "exported": today.isoformat(), "period_days": days,
           "includes_words": bool(words),
           "fields": {"d": "date", "h": "host", "o": "skills offered", "u": "skills used",
                      "n": "skills named by hand", "r": "outcome", "w": "content words of the request"},
           "summary": summarize(entries, marks), "requests": rows}
    path = Path(out).expanduser() if out else EXPORTS / f"skill-omakase-usage-{today.isoformat()}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return {"file": str(path.resolve()), "requests": len(rows), "includes_words": bool(words),
            "includes": ["dates", "host", "skill names offered/used/named", "outcomes", "your verdicts"]
            + (["content words of requests"] if words else [])}


def status(days=60, today=None):
    entries, marks = since(*read_all(today), days, today)
    s = summarize(entries, marks)
    s["skills"] = s["skills"][:20]
    s.update(period_days=days, file=str(LOG), recording=_recording())
    return s


def _recording():
    try:
        c = json.loads((STATE_DIR / "settings.json").read_text(encoding="utf-8"))
        return c.get("record_gaps", True) is not False
    except (OSError, ValueError, AttributeError):
        return True


def command(argv):
    p = argparse.ArgumentParser(prog="router.py usage", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("summary", help="counts by outcome and by skill (default)")
    s.add_argument("--days", type=int, choices=range(1, KEEP_DAYS + 1), default=60, metavar="1-180")
    x = sub.add_parser("export", help="write the record to a file you can share")
    x.add_argument("--days", type=int, choices=range(1, KEEP_DAYS + 1), default=60, metavar="1-180")
    x.add_argument("--words", action="store_true", help="include the content words of requests")
    x.add_argument("--out", help="file to write (default: exports/ beside the settings)")
    m = sub.add_parser("mark", help="your verdict on the latest pick")
    m.add_argument("verdict", choices=("good", "bad", "clear"))
    m.add_argument("--skill")
    m.add_argument("--chat", help="conversation tag supplied by the prompt hook")
    m.add_argument("--request", help="request id from the hook or usage history")
    h = sub.add_parser("history", help="recent picks and their current verdicts in this conversation")
    h.add_argument("--chat")
    h.add_argument("--limit", type=int, choices=range(1, 51), default=10, metavar="1-50")
    sub.add_parser("forget", help="remove the record")
    a = p.parse_args(argv)
    if a.cmd in (None, "summary"):
        out = status(getattr(a, "days", 60))
    elif a.cmd == "export":
        out = export(a.days, a.words, a.out)
    elif a.cmd == "mark":
        out = mark(a.verdict, a.skill, chat=a.chat, request=a.request)
    elif a.cmd == "history":
        out = history(a.chat, a.limit)
    else:
        forget()
        out = {"forgotten": True}
    sys.stdout.write(json.dumps(out, ensure_ascii=False, indent=1) + "\n")
    return 1 if "error" in out else 0
