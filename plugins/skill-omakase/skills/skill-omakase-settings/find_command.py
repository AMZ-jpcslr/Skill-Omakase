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
import sys
import tempfile

LAUNCHER_NAME = "find.py"
RECORD_NAME = "permissions.json"
HERE = Path(__file__).resolve().parent


def state_folder():
    import runpy
    return runpy.run_path(str(HERE / "state_dir.py"))["STATE_DIR"]


def _launcher_text(router, python):
    return ("# Written by Skill Omakase. Runs `router.py index find` of the installed plugin.\n"
            "# Rewritten when the plugin or Python moves; safe to delete.\n"
            f"# python: {python}\n"
            "import runpy, sys\n"
            f"ROUTER = {json.dumps(router)}\n"
            "sys.argv = [ROUTER, 'index', 'find', *sys.argv[1:]]\n"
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


def launcher(state=None, python=None, router=None):
    """The launcher's path, written or rewritten when needed; None when it cannot be written."""
    state = Path(state) if state else state_folder()
    python = Path(python or sys.executable).as_posix()
    router = Path(router or HERE / "router.py").resolve().as_posix()
    path = state / LAUNCHER_NAME
    text = _launcher_text(router, python)
    try:
        if path.is_symlink():
            return None
        if not path.is_file() or path.read_text(encoding="utf-8") != text:
            _write(path, text)
            if read_record(state).get("enabled"):
                # Rules the user asked for follow a move of Python or the plugin.
                try:
                    enable(state, python=python)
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


# ---- Claude Code permission rules ----

def claude_settings_file():
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(base) if base else Path.home() / ".claude") / "settings.json"


def read_record(state):
    try:
        d = json.loads((Path(state) / RECORD_NAME).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _path_rule(p):
    """A Read rule for a folder: ~/ under the home folder, // for an absolute path (on Windows
    C:\\x becomes //c/x, as Claude Code normalises paths before matching)."""
    p = Path(p)
    home = Path.home()
    try:
        rel = p.relative_to(home)
        return f"Read(~/{rel.as_posix()}/**)"
    except ValueError:
        pass
    s = p.as_posix()
    if len(s) > 1 and s[1] == ":":
        s = "/" + s[0].lower() + s[2:]
    return f"Read(/{s if s.startswith('/') else '/' + s}/**)"


def wanted_rules(state, python=None):
    """Read rules for every skill folder the index reads, and one Bash rule for the search command."""
    import runpy
    idx = runpy.run_path(str(HERE / "local_index.py"))
    folders = [*idx["DEFAULT"], *idx["roots"]()]
    rules = list(dict.fromkeys(_path_rule(f) for f in folders))
    python = Path(python or sys.executable).as_posix()
    path = launcher(state, python=python)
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


def enable(state=None, python=None):
    state = Path(state) if state else state_folder()
    f = claude_settings_file()
    d = _load_settings(f)
    perms = d.setdefault("permissions", {})
    if not isinstance(perms, dict):
        raise ValueError("permissions in Claude Code settings.json is not an object")
    allow = perms.setdefault("allow", [])
    if not isinstance(allow, list):
        raise ValueError("permissions.allow in Claude Code settings.json is not a list")
    old = set(read_record(state).get("rules", []))
    rules = wanted_rules(state, python)
    # Rules added before for an older Python or plugin place go; rules the user wrote stay.
    kept = [r for r in allow if r not in old or r in rules]
    added = [r for r in rules if r not in kept]
    perms["allow"] = kept + added
    if perms["allow"] != allow or not f.exists():
        _save_settings(f, d)
    mine = [r for r in rules if r in added or r in old]
    _write(state / RECORD_NAME, json.dumps({"enabled": True, "rules": mine, "settings": str(f)}, ensure_ascii=False) + "\n")
    return {"permissions": "on", "settings": str(f), "rules": rules, "added": added}


def disable(state=None):
    state = Path(state) if state else state_folder()
    rec = read_record(state)
    mine = set(rec.get("rules", []))
    f = claude_settings_file()
    removed = []
    d = _load_settings(f)
    allow = (d.get("permissions") or {}).get("allow") if isinstance(d.get("permissions"), dict) else None
    if isinstance(allow, list) and mine:
        removed = [r for r in allow if r in mine]
        d["permissions"]["allow"] = [r for r in allow if r not in mine]
        if removed:
            # Leave no empty list or object behind where only these rules were.
            if not d["permissions"]["allow"]:
                del d["permissions"]["allow"]
                if not d["permissions"]:
                    del d["permissions"]
            _save_settings(f, d)
    (state / RECORD_NAME).unlink(missing_ok=True)
    return {"permissions": "off", "settings": str(f), "removed": removed}


def status(state=None):
    state = Path(state) if state else state_folder()
    f = claude_settings_file()
    try:
        allow = set((_load_settings(f).get("permissions") or {}).get("allow") or [])
    except (OSError, ValueError, AttributeError, TypeError):
        allow = set()
    rules = wanted_rules(state)
    missing = [r for r in rules if r not in allow]
    return {"permissions": "on" if not missing else "partial" if len(missing) < len(rules) else "off",
            "settings": str(f), "rules": rules, "missing": missing}
