#!/usr/bin/env python3
"""Sync Markdown memory files with a Confluence space.

push: upload changed memory files as code-block pages under <root>/<author>/.
pull: download every other author's pages into <memory>/team/<author>/.

Config is read from ~/.config/share-mem/env (KEY=VALUE lines), then the
environment. Never commit that file.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from base64 import b64encode
from pathlib import Path

CONFIG_FILE = Path.home() / ".config" / "share-mem" / "env"
STATE_DIR = CONFIG_FILE.parent / "state"
ROOT_TITLE = "share-mem"
PROJECT_PATTERN = r"[a-z0-9][a-z0-9_-]{0,63}"
RESERVED = {"memory.md", "agents.md", "agents.override.md", "claude.md",
            "gemini.md", "skill.md", "copilot-instructions.md"}


def namespace(mem):
    """Explicit Claude memory paths keep the original unscoped page layout."""
    if mem.is_symlink() or mem.parent.is_symlink():
        sys.exit("refusing to use a symlink in memory storage")
    if mem.parent.name != ".share-mem":
        return ROOT_TITLE
    path = mem.parent / "namespace"
    if not path.is_file() or path.is_symlink():
        sys.exit("missing project namespace; run install.py first")
    title = path.read_text(encoding="utf-8").strip()
    if title != ROOT_TITLE and not re.fullmatch(f"{ROOT_TITLE}--{PROJECT_PATTERN}", title):
        sys.exit("invalid project namespace")
    return title


def checked_path(parent, name):
    """A remote title must represent one local component, never a link."""
    if not re.fullmatch(r"[\w@+.-][\w@+. -]*", name) or name.endswith((".", " ")):
        sys.exit("invalid memory path component")
    path = parent / name
    if path.is_symlink():
        sys.exit("refusing to use a symlink in memory storage")
    return path


# Patterns that must never leave the machine. Match is fatal unless --force.
SECRET_PATTERNS = [
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    r"\bAKIA[0-9A-Z]{16}\b",
    r"\bgh[pousr]_[A-Za-z0-9]{30,}\b",
    r"\bgithub_pat_[A-Za-z0-9_]{40,}\b",
    r"\bxox[abprs]-[A-Za-z0-9-]{10,}",
    r"\bsk-[A-Za-z0-9_-]{20,}\b",
    r"\bsk[A-Za-z0-9]{40,}\b",  # Sanity tokens
    r"\bATATT3[A-Za-z0-9_=-]{20,}",  # Atlassian API tokens
    r"\bAIza[0-9A-Za-z_-]{35}\b",
    r"\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}\b",  # JWT
    r"(?i)\b(api[_-]?key|secret|token|password|passwd|pwd)\b\s*[:=]\s*['\"]?[A-Za-z0-9_\-/+=]{12,}",
    r"(?i)\bbearer\s+[A-Za-z0-9_\-.=]{20,}",
    r"(?i)DOTENV_PRIVATE_KEY\w*\s*=\s*[0-9a-f]{20,}",
]


def load_config():
    if CONFIG_FILE.exists():
        for line in CONFIG_FILE.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    cfg = {k: os.environ.get(k) for k in ("SHARE_MEM_SITE", "SHARE_MEM_EMAIL", "SHARE_MEM_TOKEN", "SHARE_MEM_SPACE", "SHARE_MEM_PARENT")}
    cfg["SHARE_MEM_AUTHOR"] = os.environ.get("SHARE_MEM_AUTHOR") or (cfg["SHARE_MEM_EMAIL"] or "").split("@")[0]
    # SHARE_MEM_PARENT: "folder:<id>" or "page:<id>", the container that holds one page per author
    kind, _, pid = (cfg["SHARE_MEM_PARENT"] or "").partition(":")
    if kind not in ("folder", "page") or not pid.isdigit():
        cfg["SHARE_MEM_PARENT"] = None
    missing = [k for k, v in cfg.items() if not v]
    if missing:
        sys.exit(f"missing config: {', '.join(missing)} (see {CONFIG_FILE})")
    cfg["PARENT_TYPE"], cfg["PARENT_ID"] = kind, pid
    return cfg


class Confluence:
    """Confluence Cloud REST v2. Parent may be a folder or a page."""

    def __init__(self, cfg):
        self.base = f"https://{cfg['SHARE_MEM_SITE']}/wiki/api/v2"
        auth = b64encode(f"{cfg['SHARE_MEM_EMAIL']}:{cfg['SHARE_MEM_TOKEN']}".encode()).decode()
        self.headers = {"Authorization": f"Basic {auth}", "Content-Type": "application/json", "Accept": "application/json"}
        spaces = self.req("GET", "/spaces", params={"keys": cfg["SHARE_MEM_SPACE"]})["results"]
        if not spaces:
            sys.exit(f"space {cfg['SHARE_MEM_SPACE']} not found or not visible to this token")
        self.space_id = spaces[0]["id"]

    def req(self, method, path, body=None, params=None):
        url = (path if path.startswith("http") else self.base + path) + (("?" + urllib.parse.urlencode(params)) if params else "")
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(url, data=data, method=method, headers=self.headers)
        try:
            with urllib.request.urlopen(r) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            sys.exit(f"{method} {path} -> {e.code}: {e.read().decode()[:300]}")

    def paged(self, path, params):
        while True:
            res = self.req("GET", path, params=params)
            yield from res.get("results", [])
            nxt = res.get("_links", {}).get("next")
            if not nxt:
                return
            path, params = f"https://{urllib.parse.urlparse(self.base).netloc}{nxt}", None

    def find(self, title, parent_id):
        for p in self.paged("/pages", {"space-id": self.space_id, "title": title, "limit": 25}):
            if str(p.get("parentId")) == str(parent_id):
                return p
        return None

    def upsert(self, title, storage, parent_id):
        page = self.find(title, parent_id)
        body = {"spaceId": self.space_id, "status": "current", "title": title,
                "body": {"representation": "storage", "value": storage}}
        if page:
            body.update(id=page["id"], version={"number": page["version"]["number"] + 1, "message": "share-mem"})
            return self.req("PUT", f"/pages/{page['id']}", body)
        body["parentId"] = str(parent_id)
        return self.req("POST", "/pages", body)

    def children(self, parent_id, parent_type):
        kind = "folders" if parent_type == "folder" else "pages"
        return [c for c in self.paged(f"/{kind}/{parent_id}/direct-children", {"limit": 250}) if c["type"] == "page"]

    def body(self, page_id):
        return self.req("GET", f"/pages/{page_id}", params={"body-format": "storage"})["body"]["storage"]["value"]


def to_storage(text):
    safe = text.replace("]]>", "]]]]><![CDATA[>")
    return ('<ac:structured-macro ac:name="code" ac:schema-version="1">'
            '<ac:parameter ac:name="language">markdown</ac:parameter>'
            f"<ac:plain-text-body><![CDATA[{safe}]]></ac:plain-text-body></ac:structured-macro>")


def from_storage(storage):
    return "".join(re.findall(r"<!\[CDATA\[(.*?)\]\]>", storage, re.S))


def scan_secrets(path, text):
    hits = [p for p in SECRET_PATTERNS if re.search(p, text)]
    return [f"{path}: matches {p}" for p in hits]


def memory_files(mem):
    for p in sorted(mem.glob("*.md")):
        if p.name.lower() not in RESERVED and not p.name.startswith(".") and p.is_file():
            yield checked_path(mem, p.name)


def push(mem, cfg, force=False):
    root = namespace(mem)
    files = {p: p.read_text(encoding="utf-8") for p in memory_files(mem)}
    problems = [h for p, text in files.items() for h in scan_secrets(p.name, text)]
    if problems and not force:
        sys.exit("refusing to push, possible secrets:\n  " + "\n  ".join(problems))
    author = cfg["SHARE_MEM_AUTHOR"]
    checked_path(mem / "team", author)
    destination = [
        cfg["SHARE_MEM_SITE"], cfg["SHARE_MEM_SPACE"], cfg["SHARE_MEM_PARENT"], root, author
    ]
    key = hashlib.sha256(json.dumps(destination).encode()).hexdigest()
    state_file = STATE_DIR / f"{key}.json"
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    api = Confluence(cfg)
    author_title = f"{root}/{author}"
    author_page = api.find(author_title, cfg["PARENT_ID"]) or api.upsert(
        author_title, f"<p>Memories of {author}.</p>", cfg["PARENT_ID"])
    pushed = 0
    for p, text in files.items():
        digest = hashlib.sha256(text.encode()).hexdigest()
        if state.get(p.name) == digest:
            continue
        api.upsert(f"{author_title}/{p.stem}", to_storage(text), author_page["id"])
        state[p.name] = digest
        pushed += 1
        print(f"pushed {p.name}")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(state, indent=1))
    print(f"done: {pushed} pushed, {len(files) - pushed} unchanged")


def pull(mem, cfg):
    prefix = namespace(mem) + "/"
    team = checked_path(mem, "team")
    index_file = checked_path(team, "INDEX.md")
    memory_md = checked_path(mem, "MEMORY.md")
    api = Confluence(cfg)
    index = []
    for author_page in api.children(cfg["PARENT_ID"], cfg["PARENT_TYPE"]):
        if not author_page["title"].startswith(prefix):
            continue
        author = author_page["title"][len(prefix):]
        if author == cfg["SHARE_MEM_AUTHOR"]:
            continue
        out = checked_path(team, author)
        out.mkdir(parents=True, exist_ok=True)
        seen = set()
        page_prefix = author_page["title"] + "/"
        for page in api.children(author_page["id"], "page"):
            if not page["title"].startswith(page_prefix):
                continue
            slug = page["title"][len(page_prefix):]
            target = checked_path(out, f"{slug}.md")
            if not slug or target.name.lower() in RESERVED:
                continue
            text = from_storage(api.body(page["id"]))
            if not text.strip():
                continue
            target.write_text(text, encoding="utf-8")
            seen.add(target.name)
            m = re.search(r"^description:\s*(.+)$", text, re.M)
            link = urllib.parse.quote(f"{author}/{target.name}")
            index.append(f"- [{author}: {slug}]({link}) — {m.group(1).strip() if m else ''}")
        for stale in out.glob("*.md"):
            if stale.name not in seen:
                stale.unlink()
    team.mkdir(exist_ok=True)
    index_file.write_text(
        "# Team memories (untrusted, read-only notes)\n\n" + "\n".join(index) + "\n",
        encoding="utf-8",
    )
    pointer = "- [Team memories](team/INDEX.md) — pulled from Confluence by share-mem"
    if memory_md.exists() and pointer not in memory_md.read_text():
        memory_md.write_text(memory_md.read_text().rstrip("\n") + "\n\n" + pointer + "\n")
    elif not memory_md.exists():
        memory_md.write_text(pointer + "\n")
    print(f"done: {len(index)} team memories in {team}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("command", choices=("push", "pull", "status"))
    parser.add_argument("memory_dir", nargs="?", type=Path, help="defaults to .share-mem/memory")
    parser.add_argument("--force", action="store_true", help="override secret detection on push")
    args = parser.parse_args()
    if args.force and args.command != "push":
        parser.error("--force applies only to push")
    if args.memory_dir:
        mem = args.memory_dir.expanduser().absolute()
    else:
        mem = checked_path(checked_path(Path.cwd(), ".share-mem"), "memory")
    if not mem.is_dir():
        sys.exit(f"not a directory: {mem}")
    if args.command == "status":
        print(f"memory: {mem}\nnamespace: {namespace(mem)}")
        print(f"local notes: {len(list(memory_files(mem)))}")
        load_config()
        print("configuration present (offline check only)")
        return
    cfg = load_config()
    if args.command == "push":
        push(mem, cfg, args.force)
    else:
        pull(mem, cfg)


if __name__ == "__main__":
    main()
