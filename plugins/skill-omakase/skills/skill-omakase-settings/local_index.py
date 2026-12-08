"""Local metadata index; no network, skill execution, or transcript storage."""
import argparse
from collections import Counter
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import runpy
import stat
import sys
import tempfile
import time
import unicodedata
import zlib

HOME=Path.home()
_paths=runpy.run_path(str(Path(__file__).resolve().parent / "state_dir.py"))
STATE=_paths["STATE_DIR"]
FORMAT=_paths["INDEX_FORMAT"]
CACHE_DIR=_paths["CACHE_DIR"]
INDEX=CACHE_DIR/_paths["INDEX_NAME"]
ROOTS=STATE/"skill-roots.json"
KEYWORDS=CACHE_DIR/"skill-keywords.json"
FEATURES=CACHE_DIR/f"skill-features-v{FORMAT}.json"
MAX_BYTES=12_000_000
MAX_SKILLS=12_000
MAX_DIRS=20_000
NAME=re.compile(r"[a-z0-9][a-z0-9-]{0,79}\Z")
CLAUDE_SKILLS=_paths["CLAUDE_HOME"]/"skills"
CODEX_SKILLS=_paths["CODEX_HOME"]/"skills"
DEFAULT=(HOME/".agents/skills", CODEX_SKILLS, CLAUDE_SKILLS)
# Re-read metadata, including old entries skipped by the frontmatter reader.
READABLE_FORMATS=(1,2,3,4,FORMAT)
DESCRIPTION_LIMIT=640
OPEN=runpy.run_path(str(Path(__file__).with_name("open_routing.py")))
# Cached features are valid only for the exact routing code that produced them.
# Line endings are left out so the CRLF (git on Windows) and LF (release ZIP) copies agree.
FEATURE_KEY=hashlib.sha256(Path(__file__).with_name("open_routing.py").read_bytes().replace(b"\r\n",b"\n")).hexdigest()[:16]

GENERIC=re.compile(r"(?:を|して|する|ください|お願い|みて|見て|対応|修正|作成|更新|テスト|変換|skill|workflow|best|coding|agent)",re.I)
ACTION=re.compile(r"作成|更新|修正|推敲|校正|添削|書き直|整え|言い換|変換|整理|作って|追加|抽出|集計|照合|確認|検証|実装|直して|(?:build|create|edit|fix|extract|convert|test)\b",re.I)

def norm(s):
    return unicodedata.normalize("NFKC",s).casefold()

def plain(path, mode):
    try:
        s=path.lstat()
    except OSError:
        return False
    return not (getattr(s,"st_file_attributes",0)&0x400) and mode(s.st_mode)

def linked(s):
    """A symlink, or on Windows any reparse point (a junction made by mklink /J)."""
    return stat.S_ISLNK(s.st_mode) or bool(getattr(s,"st_file_attributes",0)&0x400)

def is_file(path):
    """A regular file, or a link to one (a SKILL.md kept elsewhere and linked in)."""
    try:
        return stat.S_ISREG(path.stat().st_mode)
    except (OSError,ValueError):
        return False

def folder_target(path):
    """The real folder a linked folder (symlink, junction) points at, or None. Network paths,
    the home folder and drive roots are not followed, so a link cannot make a prompt walk them."""
    try:
        p=path.resolve(strict=True)
        if p.drive.startswith(chr(92)*2) or p in (HOME.resolve(), Path(p.anchor)) or not p.is_dir():
            return None
        return p
    except (RuntimeError,OSError,ValueError):
        return None

def linked_targets(records):
    targets = set()
    for row in records:
        real = row.get("real") if isinstance(row, dict) else None
        if isinstance(real, str):
            path = Path(real)
            if path.is_absolute():
                folder = bool(row.get("real_dir"))
                targets.add((path.parent if folder else path, folder))
    return targets

def linked_reads(records=None):
    """[(real path, is folder)] of indexed skills reached through a link that points outside the
    skill folder roots: what a host that checks the real file needs read permission for."""
    if records is None:
        try:
            records=read_json(INDEX,{}).get("records") or []
        except (OSError,ValueError,AttributeError):
            return []
    allowed = {p for p in map(safe_root, (*DEFAULT, *roots())) if p is not None}
    targets = linked_targets(records)
    folders = allowed | {p for p, is_dir in targets if is_dir}
    return sorted((p, is_dir) for p, is_dir in targets
                  if p not in allowed and folders.isdisjoint(p.parents))

def read_json(path, default):
    if path.is_symlink() or (path.exists() and not plain(path,stat.S_ISREG)):
        raise ValueError("not an ordinary file")
    try:
        with path.open("rb") as f:
            data=f.read(MAX_BYTES+1)
    except FileNotFoundError:
        return default
    if len(data)>MAX_BYTES: raise ValueError("index is too large")
    return json.loads(data)

def write_json(path,data):
    if path.parent.exists() and not plain(path.parent,stat.S_ISDIR):
        raise ValueError("index directory is not an ordinary directory")
    path.parent.mkdir(parents=True,exist_ok=True)
    raw=json.dumps(data,ensure_ascii=False,separators=(",",":")).encode("utf-8")
    if len(raw)>MAX_BYTES: raise ValueError("index is too large")
    handle,tmp=tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(handle,"wb") as f: f.write(raw)
        os.replace(tmp,path)
    finally:
        Path(tmp).unlink(missing_ok=True)

def roots():
    x=read_json(ROOTS,[])
    if not isinstance(x,list) or len(x)>16 or any(not isinstance(p,str) for p in x):
        raise ValueError("invalid skill roots")
    return [Path(p) for p in x]

def safe_root(path):
    path=path.expanduser()
    if not path.is_absolute() or path.drive.startswith(chr(92)*2):
        return None
    try:
        p=path.resolve(strict=True)
        if p in (HOME.resolve(), Path(p.anchor)) or not plain(p,stat.S_ISDIR):
            return None
        return p
    except (RuntimeError,OSError,ValueError):
        return None

def metadata(path,extra=None):
    """(name, description) from the front matter; `extra`, a dict, also gets `manual`."""
    with path.open("rb") as f:
        if f.readline(32).rstrip(b" \t\r\n").removeprefix(b"\xef\xbb\xbf")!=b"---": return None
        budget=8192
        fields={}
        block=plain=None
        chunks=[]
        while budget>0:
            line=f.readline(budget)
            if not line: return None
            budget-=len(line)
            if line.rstrip(b" \t\r\n")==b"---": break
            if not line.strip(): continue
            if block is not None and (line.startswith((b" ",b"\t")) or not line.strip()):
                chunks.append(line.decode("utf8").strip())
                continue
            if plain is not None and line.startswith((b" ",b"\t")) and line.strip():
                # A plain or quoted YAML scalar folded onto indented lines continues there.
                fields[plain]+=" "+line.decode("utf-8").strip()
                continue
            block=plain=None
            key,sep,value=line.partition(b":")
            if sep and key.strip()==b"disable-model-invocation":
                fields[b"manual"]=value.split(b"#",1)[0].strip().strip(b"'\"").lower()==b"true"
                continue
            if sep and key in (b"name",b"description"):
                if key in fields:return None
                field=value.decode("utf-8").strip()
                if key==b"description" and re.fullmatch(r"[|>](?:[+-][1-9]?|[1-9][+-]?)?(?:\s+#.*)?",field):
                    block=key
                    fields[key]=""
                else:
                    fields[key]=field
                    plain=key
        else:
            return None
    n=fields.get(b"name","").strip("'\\\"")
    d=fields.get(b"description","").strip("'\\\"") or " ".join(x for x in chunks if x)
    if not NAME.fullmatch(n) or not d:
        return None
    if extra is not None:
        extra["manual"]=bool(fields.get(b"manual"))
    return n,d[:DESCRIPTION_LIMIT]

def yaml_parser():
    # Hook processes run with -I and installations need only Python.
    name = "_skill_omakase_pyyaml"
    if name not in sys.modules:
        package = Path(__file__).resolve().parents[2] / "vendor/pyyaml/__init__.py"
        spec = importlib.util.spec_from_file_location(name, package)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]

def codex_manual(folder):
    f=folder/"agents"/"openai.yaml"
    try:
        if not plain(f,stat.S_ISREG):
            try:
                f.lstat()
            except FileNotFoundError:
                return False
            return True
        with f.open("rb") as h:
            raw = h.read(65537)
    except OSError:
        return True
    if len(raw) > 65536:
        return True
    yaml = yaml_parser()
    try:
        doc = yaml.safe_load(raw)
    except (yaml.YAMLError, RecursionError, ValueError):
        return True
    if doc is None:
        return False
    if not isinstance(doc, dict):
        return True
    policy = doc.get("policy", {})
    return not isinstance(policy, dict) or str(policy.get("allow_implicit_invocation", True)).lower() != "true"

def manual_stamp(folder):
    """Part of a row's stamp: a change of agents/openai.yaml is read again like a SKILL.md change."""
    try:
        st=(folder/"agents"/"openai.yaml").stat()
        return [st.st_mtime_ns,st.st_size]
    except OSError:
        return None

def scan(roots_to_scan,idx,changed=None):
    """Rebuild the index. With `changed` ({root: names of its folders that changed}), only those
    folders are walked again; rows under the root's other folders are kept as they are. A root
    missing from `changed` is walked whole."""
    try:
        old = read_json(idx, {})
    except ValueError:
        if not plain(idx, stat.S_ISREG):
            raise
        old = {}
    previous = old.get("records") if isinstance(old, dict) and old.get("version") == FORMAT else None
    if not isinstance(previous, list) or not all(
        isinstance(row, dict) and all(isinstance(row.get(k), str) for k in ("path", "name", "description"))
        for row in previous
    ):
        previous = []
        changed = None
    prev = {row["path"]: row for row in previous}
    records={}
    stats={"reused":0,"read":0,"skipped":0,"removed":0,"truncated":False}
    scanned=[]
    dirs=0
    codex_root=safe_root(CODEX_SKILLS)
    visited=set()
    for root in dict.fromkeys(p for p in map(safe_root,roots_to_scan) if p is not None):
        scanned.append(str(root))
        only=None if changed is None else changed.get(str(root))
        if only is not None:
            # Rows are grouped by the root's folder they sit in; unchanged folders are not walked.
            prefix=str(root).rstrip(os.sep)+os.sep
            for key,row in prev.items():
                rest=key[len(prefix):]
                if key.startswith(prefix) and os.sep in rest and rest.split(os.sep,1)[0] not in only:
                    records[key]=row
                    stats["reused"]+=1
        # Folders are remembered by their real location, so a link back up the tree or to a
        # folder already walked is not followed. Rows keep the path the folder was reached by.
        visited.add(root)
        stack=[(root,0,root,False)]
        while stack:
            base,depth,real,through=stack.pop()
            dirs+=1
            if dirs>MAX_DIRS or len(records)>=MAX_SKILLS:
                stats["truncated"]=True
                break
            path=base/"SKILL.md"
            if is_file(path):
                try:
                    stamp=path.stat()
                    stamp=[stamp.st_mtime_ns,stamp.st_size,stamp.st_ino]
                    # agents/openai.yaml is stamped apart: the SKILL.md stamp is what the keywords
                    # are tied to, and it must not change for them to be kept.
                    mstamp=manual_stamp(base)
                    key=str(path)
                    if key in records: continue
                    oldrow=prev.get(key,{})
                    if oldrow.get("stamp")==stamp and oldrow.get("mstamp")==mstamp:
                        row=oldrow
                        stats["reused"]+=1
                    else:
                        stats["read"]+=1
                        flags={}
                        parsed=metadata(path,flags)
                        row={"name":parsed[0],"description":parsed[1],"path":key,"stamp":stamp} if parsed else None
                        if row and mstamp is not None:
                            row["mstamp"]=mstamp
                        # A skill its author made manual-only (Claude Code disable-model-invocation,
                        # Codex allow_implicit_invocation: false) is never offered automatically.
                        if row and (flags.get("manual") or codex_manual(base)):
                            row["manual"]=True
                    if row:
                        # Reached through a link: where the file really is, for the host's read
                        # permission (Claude Code checks the file a link points at).
                        real_file=path.resolve() if linked(path.lstat()) else real/"SKILL.md" if through else None
                        want={"real":str(real_file),"real_dir":real_file==real/"SKILL.md"} if real_file else {}
                        if {k:row.get(k) for k in ("real","real_dir")}!={k:want.get(k) for k in ("real","real_dir")}:
                            row={k:v for k,v in row.items() if k not in ("real","real_dir")}|want
                        records[key]=row
                    else: stats["skipped"]+=1
                except (OSError,UnicodeError):
                    stats["skipped"]+=1
            if depth>=5: continue
            try:
                for x in sorted(base.iterdir(),reverse=True):
                    if not ((only is None or depth or x.name in only)
                            and (not x.name.startswith(".") or (depth==0 and x.name==".system" and root==codex_root))
                            and x.name not in ("node_modules","__pycache__","references","assets","scripts")):
                        continue
                    try:
                        s=x.lstat()
                    except OSError:
                        continue
                    if linked(s):
                        # Skill folders are often linked in (installers, dotfiles, a cloned repo):
                        # follow a link to a folder, but never to one that holds the root itself.
                        # A folder already walked is not walked again through a link.
                        target=folder_target(x)
                        if target is None or target in visited or root.is_relative_to(target):
                            continue
                    elif stat.S_ISDIR(s.st_mode):
                        target=real/x.name
                    else:
                        continue
                    visited.add(target)
                    stack.append((x,depth+1,target,through or linked(s)))
            except OSError:
                stats["skipped"]+=1
        if stats["truncated"]: break
    stats["removed"]=len(set(prev)-set(records))
    current=sorted(records.values(),key=lambda x:(x["name"],x["path"]))
    if changed is not None:
        stats["linked_targets_changed"] = linked_targets(previous) != linked_targets(current)
    write_json(idx,{"version":FORMAT,"roots":scanned,"records":current})
    return {**stats,"indexed":len(current),"roots":len(scanned)}

def rank(prompt,records,guide_names=(),explanations=None,prepared=None):
    """[(stage,row)]: the skills whose descriptions clearly answer a work clause of the prompt by
    the search score alone (one far ahead, or a short list of close ones). The hook does not use
    it; skill-suggest does, to tell which requests an installed skill already covers."""
    parts=OPEN["work_clauses"](prompt)
    if not parts:return []
    seen=set()
    return [(k,r) for k,r in OPEN["rank_open"](parts,records,explanations=explanations,prepared=prepared,prompt=prompt)
            if r["path"] not in seen and not seen.add(r["path"])]

def claude_location(path,root):
    """Direct personal skills take precedence over account-synced skills, then other copies."""
    folder=Path(path).parent
    if folder.parent==root and folder.name.casefold()!="synced":
        return 2
    return int(folder.is_relative_to(root/"synced") and folder!=root/"synced")

def claude_native(row,root):
    # A direct copy may exist even when the candidate came from another indexed root.
    return bool(claude_location(row["path"],root)) or (row["name"].casefold()!="synced" and
            (root/row["name"]/"SKILL.md").is_file())

def one_per_name(records):
    """The same skill installed in two places (~/.codex/skills and ~/.claude/skills) is one
    candidate, not a tie that hides both. Prefer the copy Claude Code loads itself."""
    native=None
    best={}
    for row in records:
        key=row["name"]
        previous=best.get(key)
        if previous is None:
            best[key]=row
            continue
        # Only a name collision needs a native-path check. Keep the first native copy.
        if native is None:
            native=CLAUDE_SKILLS.resolve()
        if claude_location(row["path"],native)>claude_location(previous["path"],native):
            best[key]=row
    return [r for r in records if best[r["name"]] is r]

def keyword_data(path=None):
    file = path or KEYWORDS
    if path is None and CACHE_DIR != STATE and not file.exists():
        file = STATE / "skill-keywords.json"
    return read_json(file, {})


def with_keywords(records,path=None):
    """Attach index-time keywords to rows whose SKILL.md has not changed since."""
    obj=keyword_data(path)
    saved=obj.get("records",{}) if isinstance(obj,dict) and obj.get("version")==1 else {}
    out=[]
    for row in records:
        k=saved.get(row["path"])
        if isinstance(k,dict) and k.get("stamp")==row.get("stamp") and isinstance(k.get("keywords"),list):
            # Requests written for the skill ("取引先へのお詫びメールを書いて") are matched like keywords.
            asks=[x for x in k.get("requests") or () if isinstance(x,str)][:8]
            row=dict(row,keywords=[x for x in k["keywords"] if isinstance(x,str)][:12]+asks)
            if k.get("kind") in ("task","tool","writing"):
                row["kind"]=k["kind"]
        out.append(row)
    return out

class Prepared(dict):
    """{path: features}, filled on first use from the cache's packed rows, plus catalogue term
    counts and postings (term -> positions in `order`) when they match these records."""
    counts=None
    post=None
    order=None
    def __init__(self,raw=None):
        super().__init__()
        self.raw=raw or {}
    def __missing__(self,path):
        packed=self.raw.get(path)
        if packed is None:raise KeyError(path)
        entry=OPEN["unpack"](json.loads(packed))
        self[path]=entry
        return entry
    def get(self,path,default=None):
        try:return self[path]
        except KeyError:return default

def prepared_features(records,path=None,save=True):
    """Per-row routing features, cached on disk so a hook neither re-tokenizes every skill nor
    unpacks rows the request shares no word with."""
    path=path or FEATURES
    try:
        obj=read_json(path,{})
    except (ValueError,json.JSONDecodeError):
        obj={}
    if not isinstance(obj,dict) or obj.get("key")!=FEATURE_KEY:obj={}
    cache=obj.get("records",{})
    # A row is current while its SKILL.md and its keywords are unchanged.
    sigs={r["path"]:[r.get("stamp"),zlib.crc32("\n".join([r["description"],*(r.get("keywords") or ())]).encode("utf-8"))] for r in records}
    order=[r["path"] for r in records]
    try:
        if (obj.get("order")==order and all(cache[p][0]==sigs[p] for p in order)
                and isinstance(obj.get("post"),dict) and isinstance(obj.get("counts"),list)):
            out=Prepared({p:cache[p][1] for p in order})
            c=obj["counts"]
            out.counts=(Counter(c[0]),Counter(c[1]),{j:[tuple(x) for x in v] for j,v in c[2].items()})
            out.post=obj["post"]; out.order=order
            return out
    except (KeyError,TypeError,ValueError,IndexError,AttributeError):
        pass
    out=Prepared()
    fresh={}
    for row in records:
        hit=cache.get(row["path"])
        entry=None
        try:
            if hit and hit[0]==sigs[row["path"]]:entry=OPEN["unpack"](json.loads(hit[1]))
        except (TypeError,ValueError):
            entry=None
        if entry is None:entry=OPEN["prepare"](row)
        out[row["path"]]=entry
        fresh[row["path"]]=[sigs[row["path"]],json.dumps(OPEN["pack"](entry),ensure_ascii=False,separators=(",",":"))]
    out.counts=OPEN["catalog_counts"](out[p] for p in order)
    out.post=OPEN["postings"]([out[p] for p in order],out.counts)
    out.order=order
    if save:
        try:
            write_json(path,{"key":FEATURE_KEY,"order":order,"records":fresh,"post":out.post,
                             "counts":[dict(out.counts[0]),dict(out.counts[1]),out.counts[2]]})
        except (OSError,ValueError):
            pass
    return out

# One hook can route the request and then list close skills; both read the same catalogue.
_CATALOG={}

def catalog(obj,index):
    """(records, prepared features) of an index already read, reused within one process
    while the index and keyword files are unchanged."""
    try:
        key=tuple((p.stat().st_mtime_ns,p.stat().st_size) for p in (Path(index),KEYWORDS) if p.exists())
    except OSError:
        key=None
    hit=_CATALOG.get(str(index))
    if key is not None and hit and hit[0]==key:
        return hit[1],hit[2]
    records=with_keywords(one_per_name(obj["records"]))
    prepared=prepared_features(records)
    if key is not None:
        _CATALOG[str(index)]=(key,records,prepared)
    return records,prepared

def summary(text, limit=180):
    """Single-line excerpt of a skill description, shown to the agent as data."""
    clean=" ".join("".join(c if c.isprintable() else " " for c in str(text)).split())
    return clean if len(clean)<=limit else clean[:limit-1]+"…"

SNIPPET_HEAD=.5
BREAK=re.compile(r"[.;:!?)]\s+|[。；：！？）、]|,\s+")

def snippet(text, request, limit=180):
    """summary(), but when the description is cut, the part that names the request's own words is
    kept: its opening, then the passage further on with most of them ("... .xlsx, .csv or .tsv
    file" for a request about a CSV). A long description often says what a skill handles only
    after its first sentence, so an opening alone can hide the reason it fits."""
    clean=summary(text,10**6)
    if len(clean)<=limit:
        return clean
    head=int(limit*SNIPPET_HEAD)
    q=OPEN["normalize"](request)
    latin=OPEN["words"](q)
    # Japanese and other unspaced runs of the request, two characters or more, as written.
    runs={m for m in OPEN["JP_WORD_RUN"].findall(q) if len(m)>=2}
    low=OPEN["normalize"](clean)
    if len(low)!=len(clean):
        low=clean.lower()
    hits=[m.start() for m in OPEN["WORD"].finditer(low) if OPEN["canonical"](m.group())in latin]
    for r in runs:
        hits+=[m.start() for m in re.finditer(re.escape(r),low)]
    hits=sorted(h for h in hits if h>=head)
    if not hits:
        return summary(clean,limit)
    room=limit-head-2
    # The window, as long as the room left, that holds the most of the request's words.
    best=max(hits,key=lambda h:(sum(h<=x<h+room for x in hits),-h))
    # From the start of the clause the passage is in, when that is close enough to keep the words.
    start=next((m.end() for m in BREAK.finditer(clean,max(head,best-room//2),best)),best)
    return clean[:head].rstrip()+"… "+summary(clean[start:],room)

# Indexed SKILL.md files found edited while routing; the hook rereads them (auto_index.py).

def indexed_path(row,allowed):
    p=Path(row["path"])
    if not NAME.fullmatch(row["name"]) or any(ord(c)<32 for c in str(p)) or p.name!="SKILL.md":
        return None
    # The path the index reached it by: inside a skill folder root with no ".." step. A skill
    # folder linked into a root (and a linked SKILL.md) is offered by that path, as the host sees it.
    if (not p.is_absolute() or os.path.normpath(p)!=str(p)
            or not any(p.is_relative_to(root) for root in allowed) or not is_file(p)):
        return None
    return p

JAPANESE=re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")

def untranslated(index=INDEX):
    """How many indexed skills a Japanese request cannot reach by its own words: their
    description is not Japanese and no Japanese keywords have been written for them yet
    (keywords are written in the background after a skill is added, and not at all where no
    model command is available)."""
    obj=read_json(index,{})
    if not isinstance(obj,dict) or obj.get("version") not in READABLE_FORMATS:return 0
    records,_=catalog(obj,index)
    return sum(1 for r in records if not r.get("keywords") and not JAPANESE.search(r.get("description","")))

def scored(task,index=INDEX):
    """[(score,row)] of every installed skill sharing evidence with the task, best first."""
    obj=read_json(index,{})
    if not isinstance(obj,dict) or obj.get("version") not in READABLE_FORMATS:return []
    records,prepared=catalog(obj,index)
    text=OPEN["normalize"](task)[:400]
    counts=prepared.counts or OPEN["catalog_counts"](prepared[r["path"]] for r in records)
    q=OPEN["Query"](text,"",counts)
    rows=records
    if prepared.post is not None and prepared.order==[r["path"] for r in records]:
        rows=[records[i] for i in OPEN["posted"](q,prepared.post)]
    pool=[]
    for row in rows:
        if row.get("manual"):
            continue
        sc,ev,_=OPEN["score_skill"](q,prepared[row["path"]],counts[0],counts[1],len(records),row)
        if ev and sc>0:pool.append((sc,row))
    pool.sort(key=lambda x:(-x[0],x[1]["name"],x[1]["path"]))
    return pool

# The request's words do not separate the closest skills when the runner-up scores at least this
# share of the best: their descriptions say nearly the same thing in the request's terms.
CLOSE=.85

def contested(task,index=INDEX,near=CLOSE):
    """True when two differently named skills score within `near` of each other for the task, so
    the words of the request alone cannot tell which fits; the agent's own wording of the main
    work, and a look at the descriptions side by side, can."""
    return close_scores(scored(task,index),near)

def close_scores(pool,near=CLOSE):
    if len(pool)<2:return False
    best=pool[0]
    rival=next((sc for sc,row in pool[1:] if row["name"]!=best[1]["name"]),0)
    return rival>=best[0]*near

def find(task,limit=5,index=INDEX,min_score=0,ratio=.5,summary_len=180,*,pool=None):
    """Installed skills for a task the agent wrote itself, as a line ("write an apology email
    to a client"). The agent's wording reaches skills the user's own words missed; it is
    scored like a request, and the closest few are listed for the agent to choose among.
    With ratio 0 and a larger limit it is the hook's wide shortlist: every skill sharing evidence
    with the request, best first, for the agent to choose among."""
    if pool is None:
        pool=scored(task,index)
    allowed=[p for p in map(safe_root,(*DEFAULT,*roots())) if p is not None]
    out=[]
    for sc,row in pool:
        if sc<pool[0][0]*ratio or sc<min_score or len(out)==limit:break
        p=indexed_path(row,allowed)
        if p is None:continue
        out.append({"name":row["name"],"path":p.as_posix(),"summary":snippet(row.get("description",""),task,summary_len),
                    **({"kind":row["kind"]} if row.get("kind") else {})})
    return out

def write_keywords(records,limit=None,runner=None,progress=None,stop=None,save_every=60):
    """Have the host model write keywords for new or changed skills (keywords.py). Raises
    RuntimeError (keywords.Unavailable) when there is no way to, with nothing written.
    A long run saves what it has at most every `save_every` seconds, so the router uses the
    keywords already made and an interrupted run keeps them; progress(done,total) follows it."""
    K=runpy.run_path(str(Path(__file__).with_name("keywords.py")))
    old=keyword_data()
    saved=old.get("records",{}) if isinstance(old,dict) and old.get("version")==1 else {}
    last=[time.monotonic()]
    def step(keep,done,total):
        if done<total and time.monotonic()-last[0]>=save_every:
            try:
                write_json(KEYWORDS,{"version":1,"records":dict(keep)})
                last[0]=time.monotonic()
            except (OSError,ValueError):
                pass  # the file was busy (Windows); the next batch tries again
        if progress:
            progress(done,total)
    saved,stats=K["update"](records,saved,runner=runner,limit=limit,progress=step,stop=stop)
    for attempt in range(5):
        try:
            write_json(KEYWORDS,{"version":1,"records":saved})
            break
        except PermissionError:
            if attempt==4:raise
            time.sleep(.2)
    return stats

def upgrade_index():
    """Make the format-specific cache available to commands run before the first prompt."""
    if not INDEX.exists() and plain(STATE / "skill-index.json", stat.S_ISREG):
        scan((*DEFAULT, *roots()), INDEX)


def prepare():
    started = time.monotonic()
    auto = runpy.run_path(str(Path(__file__).with_name("auto_index.py")))
    checked = auto["check"](globals(), prepare_only=True)
    records = read_json(INDEX, {}).get("records", [])
    prepared_features(with_keywords(one_per_name(records)))
    return {"indexed": len(records), "walked": checked["walked"], "seconds": round(time.monotonic() - started, 3)}


def command(argv):
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="sub",required=True)
    sub.add_parser("prepare", help="prepare the index and search features locally")
    r=sub.add_parser("refresh")
    r.add_argument("--keywords",action="store_true",help="also have the host model write Japanese keywords for new or changed skills")
    k=sub.add_parser("keywords",help="write Japanese keywords for new or changed skills")
    for x in (r,k):x.add_argument("--limit",type=int,default=None)
    sub.add_parser("status")
    f=sub.add_parser("find",help="list installed skills for a task described in a line (the agent's own wording)")
    f.add_argument("task")
    for verb in ("add-root","remove-root"):
        sub.add_parser(verb).add_argument("path")
    a=p.parse_args(argv)
    if a.sub in ("find", "keywords", "status"):
        upgrade_index()
    if a.sub == "prepare":
        result = prepare()
    elif a.sub in ("refresh","keywords"):
        result=scan((*DEFAULT,*roots()),INDEX) if a.sub=="refresh" else {}
        records=read_json(INDEX,{}).get("records",[])
        if a.sub=="keywords" or a.keywords:
            try:
                # How far it is, on stderr, so a run of minutes is not silent; stdout stays one JSON line.
                show=lambda done,total:print(f"keywords {done}/{total}",file=sys.stderr,flush=True)
                result.update(write_keywords(records,limit=a.limit,progress=show))
            except RuntimeError as err:
                # Say so plainly; the index itself is still refreshed.
                result["keywords_error"]=str(err)
                print(json.dumps(result,ensure_ascii=True))
                return 2
        prepared_features(with_keywords(one_per_name(records)))
    elif a.sub=="find":
        # Five rows, so each can show its description at the length the hook gives its closest few.
        result={"candidates":find(a.task,summary_len=320)}
        if any(r.get("kind")=="tool" for r in result["candidates"]):
            # Same rule as the hook's candidates: a skill for one product or format is not the main work's skill.
            result["note"]=("kind が tool の候補は、特定の製品・サービス・アプリ・ファイル形式を扱うためのスキル。"
                            "依頼が最終的に求める作業がその製品や形式の操作そのものでなければ選ばない。")
    elif a.sub=="status":
        curr=read_json(INDEX,{})
        kw=read_json(KEYWORDS,{}).get("records",{})
        result={"indexed":len(curr.get("records",[])),"with_keywords":len(kw),"extra_roots":[str(p) for p in roots()],
                "auto":runpy.run_path(str(Path(__file__).with_name("auto_index.py")))["status"](globals())}
    else:
        arg=Path(a.path).expanduser()
        if a.sub=="add-root":
            root=safe_root(arg)
            if root is None or not root.is_dir():p.error("choose a specific local directory of installed skills")
        else:
            if not arg.is_absolute():p.error("absolute root required")
            root=arg.resolve(strict=False)
        rights = runpy.run_path(str(Path(__file__).with_name("find_command.py")))
        with rights["STORE"]["locked"](STATE / "permissions.lock"):
            saved = roots()
            if a.sub == "add-root":
                if root not in saved:
                    if len(saved) == 16:
                        p.error("too many extra roots")
                    saved.append(root)
            else:
                saved = [x for x in saved if x != arg and x != root]
            write_json(ROOTS, [str(x) for x in saved])
            if a.sub == "remove-root" and root not in (p.resolve() for p in DEFAULT):
                rights["remove_root_permission"](STATE, root)
            result = {"extra_roots": [str(x) for x in saved], "refresh_required": True}
            if a.sub == "add-root" and os.path.normcase(str(rights["claude_settings_file"]())) in rights["profiles"](STATE):
                result["permissions"] = rights["status"](STATE)
    print(json.dumps(result,ensure_ascii=True))
    return 0
