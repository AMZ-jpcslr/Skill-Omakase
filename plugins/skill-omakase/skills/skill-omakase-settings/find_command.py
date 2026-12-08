"""The search command the hook hands to the agent, and the Claude Code permission rules for it.

The hook asks the agent to run one search (`index find`) in its own words. That command used to
name router.py inside the plugin folder, which moves with every plugin update, and was written
for a POSIX shell. Two things went wrong with that:

- Codex on Windows runs commands in PowerShell, where a line starting with a quoted path is a
  string, not a command; it needs the call operator `&`.
- Claude Code asks before running any command that is not on its allow list, and before reading
  files outside the working folder, which is where ~/.agents/skills is. A rule for a path that
  changes with each update would stop matching after the next update.

So the command is built in one place, runs a small launcher at a fixed place in the state folder
(rewritten only when the plugin or Python moves), and gets the call operator when the shell is
PowerShell. `permissions on` adds, on the user's request, Claude Code allow rules for exactly that
command and for reading the skill folders; `permissions off` removes the rules it added.
"""
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile

LAUNCHER_NAME = "find.py"
FEEDBACK_DIR = "feedback-v2"
RECORD_NAME = "permissions.json"
HERE = Path(__file__).resolve().parent
STORE = runpy.run_path(str(HERE / "store.py"))


def state_folder():
    import runpy
    return runpy.run_path(str(HERE / "state_dir.py"))["STATE_DIR"]


def _launcher_text(router, python):
    return ("# Written by Skill Omakase. Runs `router.py index find` of the installed plugin, or\n"
            "# `router.py usage mark` (the user's verdict on a pick) when the first argument is --mark.\n"
            "# Rewritten when the plugin or Python moves; safe to delete.\n"
            f"# python: {python}\n"
            "import runpy, sys\n"
            f"ROUTER = {json.dumps(router)}\n"
            "args = sys.argv[1:]\n"
            "sys.argv = [ROUTER, 'usage', 'mark', *args[1:]] if args[:1] == ['--mark'] else [ROUTER, 'index', 'find', *args]\n"
            "runpy.run_path(ROUTER, run_name='__main__')\n")


def _write(path, text):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def launcher(state=None, python=None, router=None, *, sync=True, feedback=False):
    """The launcher's path, written or rewritten when needed; None when it cannot be written."""
    state = Path(state) if state else state_folder()
    python = Path(python or sys.executable).as_posix()
    router = Path(router or HERE / "router.py").resolve().as_posix()
    if feedback:
        state = state / FEEDBACK_DIR
        path = state / "mark.py"
        text = (f"# Skill Omakase feedback v2\nimport runpy, sys\nROUTER = {json.dumps(router)}\n"
                "if sys.argv[1:2] != ['--mark']: raise SystemExit(2)\n"
                "sys.argv = [ROUTER, 'usage', 'mark', *sys.argv[2:]]\n"
                "runpy.run_path(ROUTER, run_name='__main__')\n")
    else:
        path = state / LAUNCHER_NAME
        text = _launcher_text(router, python)
    try:
        if path.is_symlink() or state.is_symlink():
            return None
        if not path.is_file() or path.read_text(encoding="utf-8") != text:
            _write(path, text)
        if sync:
            # A different host may already have rewritten the shared launcher.
            try:
                synchronize_search(state, python, path, feedback=feedback)
            except (OSError, ValueError):
                pass
    except OSError:
        return None
    return path


def powershell(host=None):
    """Codex on Windows runs the agent's commands in PowerShell; Claude Code uses a POSIX shell."""
    host = host or os.environ.get("SKILL_OMAKASE_HOST") or ("codex" if os.environ.get("PLUGIN_ROOT") else "claude-code")
    return os.name == "nt" and host != "claude-code"


def command(arg="<task>", state=None, host=None):
    """The one-line search command for the agent, with `arg` as the placeholder for its words."""
    python = Path(sys.executable).as_posix()
    path = launcher(state)
    if path is not None:
        line = f'"{python}" "{path.as_posix()}" "{arg}"'
    else:
        line = f'"{python}" "{(HERE / "router.py").as_posix()}" index find "{arg}"'
    return ("& " + line) if powershell(host) else line


def mark_command(chat, request, state=None, host=None):
    """Pin a verdict to the turn seen by this hook, even if another host rewrites find.py."""
    python = Path(sys.executable).as_posix()
    path = launcher(state, feedback=True)
    if path is not None:
        line = f'"{python}" "{path.as_posix()}" --mark <good|bad|clear> --chat {chat} --request {request}'
    else:
        line = f'"{python}" "{(HERE / "router.py").as_posix()}" usage mark <good|bad|clear> --chat {chat} --request {request}'
    return ("& " + line) if powershell(host) else line


# ---- Claude Code permission rules ----

def claude_settings_file():
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    return ((Path(base) if base else Path.home() / ".claude") / "settings.json").resolve()


def profiles(state):
    """Ownership is per settings file. Adopt the single-profile record from older builds."""
    try:
        d = json.loads((Path(state) / RECORD_NAME).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(d, dict):
        raise ValueError("invalid permission ownership record")
    if "profiles" in d:
        records = d["profiles"]
        if not isinstance(records, dict) or not all(
            Path(key).is_absolute() and Path(key).name.casefold() == "settings.json"
            and isinstance(rules, list) and all(isinstance(r, str) for r in rules)
            for key, rules in records.items()
        ):
            raise ValueError("invalid permission profiles")
        return records
    if d.get("enabled") and isinstance(d.get("settings"), str) and Path(d["settings"]).is_absolute():
        return {os.path.normcase(str(Path(d["settings"]).resolve())): d["rules"]}
    return {}


def save_profiles(state, records):
    STORE["write_json"](state / RECORD_NAME, {"profiles": records})


def _path_rule(p, tail="/**"):
    """A Read rule for a folder: ~/ under the home folder, // for an absolute path (on Windows
    C:\\x becomes //c/x, as Claude Code normalises paths before matching). With tail "" it
    is a rule for that one file."""
    p = Path(p)
    home = Path.home()
    if not p.is_relative_to(home):
        # Added roots are resolved. USERPROFILE can still contain a Windows 8.3 alias.
        home = home.resolve()
    if p.is_relative_to(home):
        return f"Read(~/{p.relative_to(home).as_posix()}{tail})"
    return _absolute_path_rule(p, tail)


def _absolute_path_rule(p, tail="/**"):
    s = p.as_posix()
    if len(s) > 1 and s[1] == ":":
        s = "/" + s[0].lower() + s[2:]
    return f"Read(/{s if s.startswith('/') else '/' + s}{tail})"


def linked_read_rules(idx=None):
    """Read rules for skills linked into a skill folder from elsewhere. Claude Code checks the
    file a link points at, so a rule for the skill folder alone does not cover them. Only the
    linked skill folder (or the one linked SKILL.md) is granted, never the folder around it."""
    import runpy
    idx = idx or runpy.run_path(str(HERE / "local_index.py"))
    return [_path_rule(t, "/**" if is_dir else "") for t, is_dir in idx["linked_reads"]()]


def wanted_rules(state, python=None):
    """Read rules for every skill folder the index reads, and one Bash rule for the search command."""
    import runpy
    idx = runpy.run_path(str(HERE / "local_index.py"))
    folders = [*idx["DEFAULT"], *idx["roots"]()]
    rules = list(dict.fromkeys([_path_rule(f) for f in folders] + linked_read_rules(idx)))
    python = Path(python or sys.executable).as_posix()
    path = launcher(state, python=python, sync=False)
    if path is not None:
        rules.append(f'Bash("{python}" "{path.as_posix()}" *)')
    return rules


def _load_settings(f):
    try:
        raw = f.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    d = json.loads(raw) if raw.strip() else {}
    if not isinstance(d, dict):
        raise ValueError("Claude Code settings.json is not a JSON object")
    return d


def _save_settings(f, d):
    _write(f, json.dumps(d, ensure_ascii=False, indent=2) + "\n")


def apply_rules(state, records, f, wanted):
    """Update only rules we own. Journal new ownership before adding rules, so a retry can finish."""
    key = os.path.normcase(str(f))
    old = set(records.get(key, []))
    d = _load_settings(f)
    perms = d.setdefault("permissions", {})
    if not isinstance(perms, dict):
        raise ValueError("permissions in Claude Code settings.json is not an object")
    allow = perms.setdefault("allow", [])
    if not isinstance(allow, list):
        raise ValueError("permissions.allow in Claude Code settings.json is not a list")
    wanted_rules = set(wanted)
    allowed_rules = set(allow)
    removed = [r for r in allow if r in old and r not in wanted_rules]
    added = [r for r in wanted if r not in allowed_rules]
    if added:
        records[key] = sorted(old.union(added))
        save_profiles(state, records)
    if added or removed:
        removed_rules = set(removed)
        perms["allow"] = [r for r in allow if r not in removed_rules] + added
        if not perms["allow"]:
            del perms["allow"]
            if not perms:
                del d["permissions"]
        _save_settings(f, d)
    managed = old.union(added)
    records[key] = [r for r in wanted if r in managed]
    return added, removed


def synchronize_search(state, python, path, *, feedback=False):
    f = claude_settings_file()
    key = os.path.normcase(str(f))
    suffix = "--mark *" if feedback else "*"
    rule = f'Bash("{python}" "{path.as_posix()}" {suffix})'
    def needs_update(owned):
        return any(r.startswith("Bash(") and r != rule for r in owned)
    if not needs_update(profiles(state).get(key, [])):
        return
    lock_dir = state.parent if feedback else state
    with STORE["locked"](lock_dir / "permissions.lock"):
        records = profiles(state)
        owned = records.get(key, [])
        if needs_update(owned):
            # Moving Python authorizes a replacement search command only.
            allow = _load_settings(f).get("permissions", {}).get("allow", [])
            wanted = [r for r in owned if not r.startswith("Bash(") and r in allow]
            apply_rules(state, records, f, wanted + [rule])
            save_profiles(state, records)


def sync_linked_reads(state=None, idx=None):
    """After the index changes, keep the read rules for linked skills in step with it, only while
    `permissions on` is in effect for this settings file. Other rules are left as they are, and a
    rule the user took out of settings.json is not put back."""
    state = Path(state) if state else state_folder()
    f = claude_settings_file()
    key = os.path.normcase(str(f))
    owned = profiles(state).get(key)
    if not owned:
        return []
    idx = idx or runpy.run_path(str(HERE / "local_index.py"))
    base = {_path_rule(p) for p in (*idx["DEFAULT"], *idx["roots"]())}
    links = linked_read_rules(idx)
    link_set = set(links)
    def plan(owned):
        owned_set = set(owned)
        stale = {r for r in owned if r.startswith("Read(") and r not in base and r not in link_set}
        return stale, [r for r in links if r not in owned_set]
    if not any(plan(owned)):
        return []
    with STORE["locked"](state / "permissions.lock"):
        records = profiles(state)
        owned = records.get(key) or []
        stale, missing = plan(owned)
        if not owned or (not stale and not missing):
            return []
        allow = set(_load_settings(f).get("permissions", {}).get("allow", []))
        added, _ = apply_rules(state, records, f, [r for r in owned if r in allow and r not in stale] + missing)
        save_profiles(state, records)
    return added


def feedback_rules(state, python=None):
    python = Path(python or sys.executable).as_posix()
    path = launcher(state, python=python, sync=False, feedback=True)
    return [f'Bash("{python}" "{path.as_posix()}" --mark *)'] if path else []


def enable(state=None, python=None):
    state = Path(state) if state else state_folder()
    f = claude_settings_file()
    try:
        # Bring the index up to date first: skills linked in from elsewhere get rules of their own.
        runpy.run_path(str(HERE / "auto_index.py"))["check"](runpy.run_path(str(HERE / "local_index.py")), prepare_only=True)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        pass
    with STORE["locked"](state / "permissions.lock"):
        rules, added = [], []
        for folder, wanted in ((state, wanted_rules(state, python)), (state / FEEDBACK_DIR, feedback_rules(state, python))):
            records = profiles(folder)
            new, _ = apply_rules(folder, records, f, wanted)
            save_profiles(folder, records)
            rules.extend(wanted)
            added.extend(new)
    return {"permissions": "on", "settings": str(f), "rules": rules, "added": added}


def disable(state=None):
    state = Path(state) if state else state_folder()
    f = claude_settings_file()
    removed = []
    key = os.path.normcase(str(f))
    with STORE["locked"](state / "permissions.lock"):
        for folder in (state, state / FEEDBACK_DIR):
            records = profiles(folder)
            if key in records:
                _, cleared = apply_rules(folder, records, f, [])
                removed.extend(cleared)
                del records[key]
                save_profiles(folder, records)
    return {"permissions": "off", "settings": str(f), "removed": removed}


def status(state=None):
    state = Path(state) if state else state_folder()
    f = claude_settings_file()
    try:
        allow = set((_load_settings(f).get("permissions") or {}).get("allow") or [])
    except (OSError, ValueError, AttributeError, TypeError):
        allow = set()
    rules = wanted_rules(state) + feedback_rules(state)
    missing = [r for r in rules if r not in allow]
    owned = [r for folder in (state, state / FEEDBACK_DIR)
             for r in profiles(folder).get(os.path.normcase(str(f)), [])]
    extra = [r for r in owned if r in allow and r not in rules]
    status_name = "on" if not missing else "off" if len(missing) == len(rules) else "partial"
    return {"permissions": "partial" if extra else status_name,
            "settings": str(f), "rules": rules, "missing": missing, "extra": extra}


def remove_root_permission(state, root):
    """A global root removal revokes only our own grants for that root, across profiles."""
    # Older versions could store a home-relative folder using its absolute spelling.
    rules = {_path_rule(root), _absolute_path_rule(root)}
    records = profiles(state)
    for key, owned in records.items():
        if rules.isdisjoint(owned):
            continue
        f = Path(key)
        if root == (f.parent / "skills").resolve():
            continue
        allow = _load_settings(f).get("permissions", {}).get("allow", [])
        apply_rules(state, records, f, [r for r in owned if r not in rules and r in allow])
        save_profiles(state, records)
