"""kb_save: write an agent answer into the KiwiFS `runs` space as a draft page (approval-gated).

The key (KIWI_RUNS_KEY, actor ops-agent-runs) has scope write on the `runs` space only: KiwiFS answers 401 for it on
the default space, so this tool cannot touch the curated knowledge base. kb_save is in
ops_tools.DESTRUCTIVE, so on /agui it stops for the Approve/Decline card; it is never given to REST /chat.
One tool instance per user (make_kb_save(user)), so the page's author is the approving user, not the model's guess.
"""
import json, os, re, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone

from strands import tool

KB = os.environ.get("KIWI_URL", "").rstrip("/")
RUNS_KEY = os.environ.get("KIWI_RUNS_KEY", "")
SPACE = os.environ.get("KB_RUNS_SPACE", "") or "runs"
SOURCE_TAG = os.environ.get("KB_SOURCE_TAG", "") or "ops-agent"   # tag + `source:` of saved pages
HOST_TAG = os.environ.get("KB_HOST_TAG", "")                       # `host:` frontmatter (omitted when empty)
KINDS = ("lesson", "runbook", "note")


def _slug(text: str) -> str:
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", text.lower())).strip("-")[:60] or "untitled"


def _yaml_str(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)  # a JSON string is a valid YAML double-quoted scalar


def _req(method: str, path: str, body: bytes | None = None):
    h = {"Authorization": f"Bearer {RUNS_KEY}", "X-Kiwi-Space": SPACE, "Content-Type": "text/markdown"}
    url = f"{KB}/api/kiwi/file?" + urllib.parse.urlencode({"path": path})
    with urllib.request.urlopen(urllib.request.Request(url, body, h, method=method), timeout=30) as r:
        return r.status, r.read().decode(errors="replace")


def _exists(path: str) -> bool:
    try:
        _req("GET", path)
        return True
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return False
        raise


def render(title: str, body: str, kind: str, author: str, today: str) -> str:
    tags = [SOURCE_TAG, kind]
    fm = [
        "---", f"type: {kind}", f"title: {_yaml_str(title)}", "status: draft", f"updated: {today}",
        f"tags: [{', '.join(tags)}]", f"source: {SOURCE_TAG}", f"author: {author}",
        *([f"host: {HOST_TAG}"] if HOST_TAG else []), "---", "",
    ]
    return "\n".join(fm) + f"# {title}\n\n{body.strip()}\n"


def save(title: str, body: str, kind: str, author: str) -> str:
    if not RUNS_KEY or not KB:
        return "error: KIWI_RUNS_KEY / KIWI_URL not configured; nothing saved"
    kind = kind if kind in KINDS else "note"
    title = (title or "").strip()[:120] or "Untitled"
    if not (body or "").strip():
        return "error: empty body; nothing saved"
    today = datetime.now(timezone.utc).date().isoformat()
    base = f"agent/{kind}s/{today}-{_slug(title)}"
    path = f"{base}.md"
    n = 2
    while _exists(path):
        path, n = f"{base}-{n}.md", n + 1
    try:
        status, _ = _req("PUT", path, render(title, body, kind, author, today).encode())
    except urllib.error.HTTPError as e:
        return f"error: KiwiFS answered HTTP {e.code} ({e.read()[:160].decode(errors='replace')}); nothing saved"
    except Exception as e:  # noqa: BLE001
        return f"error: {type(e).__name__}: {e}; nothing saved"
    return f"saved {SPACE}:{path} (KiwiFS space '{SPACE}', status draft, author {author}, HTTP {status})"


def make_kb_save(user: str):
    @tool
    def kb_save(title: str, body: str, kind: str = "note") -> str:
        """Save text to the knowledge base as a draft page in the agent's own `runs` space (needs approval).
        Use it when the user asks to save, keep or remember an answer, lesson or runbook. Pass the text unchanged.

        Args:
            title: short page title (under 80 characters).
            body: the Markdown text to save, unchanged.
            kind: "lesson" (something learned), "runbook" (steps to do something) or "note" (anything else).
        """
        return save(title, body, kind, user)

    return kb_save


if __name__ == "__main__":  # offline render check
    print(render("Test page", "Body", "lesson", "alice", time.strftime("%Y-%m-%d")))
