"""Report the plugin and profile actually seen by this process and the last hook on each host."""
import json
import os
from pathlib import Path
import runpy

HERE = Path(__file__).resolve().parent
HOSTS = ("claude-code", "codex")


def snapshot(idx):
    plugin = HERE.parent.parent
    manifest = json.loads((plugin / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
    return {"plugin": str(plugin), "version": manifest["version"], "feedback_protocol": 2,
            "roots": [str(p) for p in dict.fromkeys((*idx["DEFAULT"], *idx["roots"]()))],
            "index": str(idx["INDEX"])}


def observe(idx):
    host = os.environ.get("SKILL_OMAKASE_HOST") or ("codex" if os.environ.get("PLUGIN_ROOT") else None)
    if host not in HOSTS:
        return
    record = idx["STATE"] / "hosts" / (host + ".json")
    data = snapshot(idx)
    if idx["read_json"](record, {}) != data:
        idx["write_json"](record, data)


def launcher_info(path):
    info = {"path": str(path), "present": path.is_file()}
    if info["present"] and not path.is_symlink():
        try:
            with path.open(encoding="utf-8") as f:
                for line in f.read(8192).splitlines():
                    if line.startswith("ROUTER = "):
                        target = Path(json.loads(line.split(" = ", 1)[1]))
                        info["router"] = str(target)
                        if target.is_absolute() and target.parts[-3:] == ("skills", "skill-omakase-settings", "router.py"):
                            manifest = target.parents[2] / ".claude-plugin/plugin.json"
                            with manifest.open(encoding="utf-8") as meta:
                                info["version"] = json.loads(meta.read(65536))["version"]
                        break
        except (OSError, ValueError, TypeError, KeyError):
            info["unreadable"] = True
    return info


def report(idx):
    state = idx["STATE"]
    current = snapshot(idx)
    hosts = {host: idx["read_json"](state / "hosts" / (host + ".json"), None) for host in HOSTS}
    versions = {item["version"] for item in hosts.values() if isinstance(item, dict) and "version" in item}
    find = runpy.run_path(str(HERE / "find_command.py"))
    search = launcher_info(state / find["LAUNCHER_NAME"])
    feedback = launcher_info(state / find["FEEDBACK_DIR"] / "mark.py")
    versions.update(item["version"] for item in (search, feedback) if "version" in item)
    return {"current": current, "last_observed_hosts": hosts,
            "versions_differ": len(versions | {current["version"]}) > 1,
            "indexed_roots": idx["read_json"](idx["INDEX"], {}).get("roots", []),
            "search_launcher": search, "feedback_launcher": feedback}
