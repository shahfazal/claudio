"""Data loading and parsing for Claude Code session files."""

import gzip
import json
import logging
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from claudio.store import STORE_PROJECTS_DIR, read_index

CLAUDE_DIR = Path.home() / ".claude"
PROJECTS_DIR = CLAUDE_DIR / "projects"  # Claude Code's live tree (the sync source)
HISTORY_FILE = CLAUDE_DIR / "history.jsonl"
TODOS_DIR = CLAUDE_DIR / "todos"


def sessions_root() -> Path:
    """Directory stats and transcripts are read from.

    The durable store once it holds content (a superset of the live tree after
    a sync), else the live tree itself: before the first sync, under
    ``flask run`` without ``main()``, or in tests.
    """
    try:
        if STORE_PROJECTS_DIR.exists() and any(STORE_PROJECTS_DIR.iterdir()):
            return STORE_PROJECTS_DIR
    except OSError:
        pass
    return PROJECTS_DIR


def _session_id_from_path(path: Path) -> str:
    """Session id from a path, handling both .jsonl and .jsonl.gz."""
    name = path.name
    for suffix in (".jsonl.gz", ".jsonl"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return path.stem


def _session_files(proj_dir: Path) -> list[Path]:
    """Session files in a project dir. Prefers the uncompressed copy when both
    a .jsonl and a .jsonl.gz exist for the same session."""
    by_id: dict[str, Path] = {}
    for f in proj_dir.glob("*.jsonl.gz"):
        by_id[_session_id_from_path(f)] = f
    for f in proj_dir.glob("*.jsonl"):  # plain copy overrides a .gz of the same id
        by_id[_session_id_from_path(f)] = f
    return list(by_id.values())


def _store_index_sessions() -> dict:
    """Store-index session entries, or {} when not reading from the store."""
    if sessions_root() != STORE_PROJECTS_DIR:
        return {}
    return read_index(STORE_PROJECTS_DIR.parent / "index.json").get("sessions", {})


def is_archive_only(jsonl_path: Path) -> bool:
    """True if this session is served from the store but gone from the live tree."""
    key = f"{jsonl_path.parent.name}/{_session_id_from_path(jsonl_path)}.jsonl"
    return not _store_index_sessions().get(key, {}).get("live", True)


_STRIP_TAG_RE = re.compile(r"<([a-z][a-z_-]*)>.*?</\1>", re.DOTALL | re.IGNORECASE)

# Per-file parse cache: path -> (mtime, parsed_session).
# Avoids re-parsing unchanged JSONL on every request.
_parse_cache: dict = {}

# ---------------------------------------------------------------------------
# MODEL PRICING — loaded from ~/.claudio/pricing.json (user-editable).
# Falls back to src/claudio/pricing.default.json bundled in the repo.
# On first run the default is copied to ~/.claudio/pricing.json.
# Keys are exact model IDs as they appear in session JSONL.
# Rates are per million tokens: (input, cache_write, cache_read, output)
# ---------------------------------------------------------------------------

_DEFAULT_PRICING_FILE = Path(__file__).parent / "pricing.default.json"
_USER_PRICING_FILE = Path.home() / ".claudio" / "pricing.json"


def load_pricing_config(
    user_path: Path | None = None,
    default_path: Path | None = None,
) -> dict:
    """Load pricing config from user path, copying the default on first run."""
    if user_path is None:
        user_path = _USER_PRICING_FILE
    if default_path is None:
        default_path = _DEFAULT_PRICING_FILE

    if user_path.exists():
        try:
            return json.loads(user_path.read_text(encoding="utf-8"))
        except Exception as exc:
            logging.warning("Could not read %s, falling back to default: %s", user_path, exc)

    # First run or corrupt user file — copy default to user location
    try:
        user_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(default_path, user_path)
    except OSError as exc:
        logging.warning("Could not write %s: %s", user_path, exc)

    return json.loads(default_path.read_text(encoding="utf-8"))


def _build_pricing_table(config: dict) -> dict[str, tuple[float, float, float, float]]:
    """Convert pricing config dict to the internal (inp, cw, cr, out) tuple format."""
    table: dict[str, tuple[float, float, float, float]] = {}
    for model, data in config.get("models", {}).items():
        try:
            inp = float(data["input"])
            out = float(data["output"])
            table[model] = (
                inp,
                float(data.get("cache_write", inp * 1.25)),
                float(data.get("cache_read", inp * 0.1)),
                out,
            )
        except (KeyError, TypeError, ValueError) as exc:
            logging.warning("Skipping malformed pricing entry for %r: %s", model, exc)
    return table


try:
    PRICING: dict[str, tuple[float, float, float, float]] = _build_pricing_table(
        load_pricing_config()
    )
except Exception as exc:
    logging.warning("Failed to load pricing config, using empty table: %s", exc)
    PRICING = {}

# Models that generate no billable API cost (internal/tool-use messages)
_NO_COST_MODELS = {"<synthetic>"}


def _calc_cost(model: str, usage: dict) -> float | None:
    """Return cost in USD, or None if the model is unknown (can't price it)."""
    if model in _NO_COST_MODELS:
        return 0.0
    rates = PRICING.get(model)
    if rates is None:
        # Unknown model; caller must decide how to surface this
        total_tokens = (
            usage.get("input_tokens", 0)
            + usage.get("cache_creation_input_tokens", 0)
            + usage.get("cache_read_input_tokens", 0)
            + usage.get("output_tokens", 0)
        )
        return None if total_tokens > 0 else 0.0
    inp, cw, cr, out = rates
    return (
        usage.get("input_tokens", 0) * inp
        + usage.get("cache_creation_input_tokens", 0) * cw
        + usage.get("cache_read_input_tokens", 0) * cr
        + usage.get("output_tokens", 0) * out
    ) / 1_000_000


# ---------------------------------------------------------------------------
# JSONL content helpers
# ---------------------------------------------------------------------------


def _extract_text(content) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(
        b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"
    )


def _extract_tool_uses(content) -> list:
    if not isinstance(content, list):
        return []
    return [
        {"name": b.get("name", ""), "input": b.get("input", {})}
        for b in content
        if isinstance(b, dict) and b.get("type") == "tool_use"
    ]


def _clean_user_text(text: str) -> str:
    """Strip IDE/system injection tags injected by Claude Code."""
    prev = None
    while prev != text:
        prev = text
        text = _STRIP_TAG_RE.sub("", text)
    return text.strip()


# ---------------------------------------------------------------------------
# Session parsing
# ---------------------------------------------------------------------------


_COMPACT_SUMMARY_RE = re.compile(
    r"Primary Request and Intent:\s*\n\s*(.*?)(?:\n\s*\d+\.|$)",
    re.DOTALL,
)
_COMPACT_INTRO = "This session is being continued from a previous conversation"
_SENTENCE_END = re.compile(r"[.?!](?:\s|$)")

# Markdown stripping patterns
_MD_CODE_BLOCK = re.compile(r"```.*?```", re.DOTALL)
_MD_INLINE_CODE = re.compile(r"`([^`]+)`")
_MD_BOLD_ITALIC = re.compile(r"\*{1,3}([^*\n]+)\*{1,3}")
_MD_UNDERSCORE = re.compile(r"_{1,3}([^_\n]+)_{1,3}")
_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_MD_HEADING = re.compile(r"^#{1,6}\s+", re.MULTILINE)
_MD_BLOCKQUOTE = re.compile(r"^>\s?", re.MULTILINE)


def _first_sentence(text: str) -> str:
    m = _SENTENCE_END.search(text)
    return text[: m.start() + 1].strip() if m else text.strip()


def _strip_markdown(text: str) -> str:
    text = _MD_CODE_BLOCK.sub("", text)
    text = _MD_INLINE_CODE.sub(r"\1", text)
    text = _MD_BOLD_ITALIC.sub(r"\1", text)
    text = _MD_UNDERSCORE.sub(r"\1", text)
    text = _MD_LINK.sub(r"\1", text)
    text = _MD_HEADING.sub("", text)
    text = _MD_BLOCKQUOTE.sub("", text)
    return text.strip()


def _extract_compact_title(text: str) -> str | None:
    """Extract first sentence of 'Primary Request and Intent' from a compact-summary message."""
    if _COMPACT_INTRO not in text:
        return None
    m = _COMPACT_SUMMARY_RE.search(text)
    if not m:
        return None
    body = m.group(1).strip()
    return _first_sentence(body) or None


def parse_session(jsonl_path: Path) -> dict:
    """Parse a single session JSONL file into a structured dict."""
    session_id = _session_id_from_path(jsonl_path)
    messages = []
    compact_title = None
    ai_title = None
    cwd = None
    started_at = None
    ended_at = None
    pr_link = None
    model = None
    cost_usd = 0.0
    cost_unknown = False  # True if any message used an unpriced model with tokens
    compact_count = 0

    opener = gzip.open if jsonl_path.name.endswith(".gz") else open
    with opener(jsonl_path, "rt", encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue

            t = obj.get("type")

            if t == "system" and obj.get("subtype") == "compact_boundary":
                compact_count += 1

            elif t == "ai-title":
                ai_title = ai_title or obj.get("aiTitle")

            elif t == "pr-link":
                url = obj.get("url", "")
                if isinstance(url, str) and url.startswith(("https://", "http://")):
                    pr_link = url

            elif t in ("user", "assistant"):
                msg = obj.get("message", {})
                role = msg.get("role", t)
                content = msg.get("content", [])
                ts = obj.get("timestamp")

                if ts:
                    if started_at is None:
                        started_at = ts
                    ended_at = ts

                if cwd is None and t == "user":
                    cwd = obj.get("cwd")

                text = _extract_text(content)
                if role == "user":
                    text = _clean_user_text(text)
                    if compact_title is None:
                        compact_title = _extract_compact_title(text)

                tool_uses = _extract_tool_uses(content) if role == "assistant" else []

                if role == "assistant":
                    msg_model = msg.get("model") or ""
                    if msg_model and msg_model not in _NO_COST_MODELS:
                        model = model or msg_model
                    usage = msg.get("usage")
                    if usage:
                        msg_cost = _calc_cost(msg_model, usage)
                        if msg_cost is None:
                            cost_unknown = True
                        else:
                            cost_usd += msg_cost

                if text.strip() or tool_uses:
                    messages.append(
                        {
                            "role": role,
                            "text": text,
                            "tool_uses": tool_uses,
                            "timestamp": ts,
                            "uuid": obj.get("uuid"),
                            "is_sidechain": obj.get("isSidechain", False),
                        }
                    )

    return {
        "session_id": session_id,
        "compact_title": compact_title,
        "ai_title": ai_title,
        "cwd": cwd,
        "started_at": started_at,
        "ended_at": ended_at,
        "messages": messages,
        "message_count": len(messages),
        "model": model,
        "cost_usd": cost_usd if (not cost_unknown and cost_usd > 0) else None,
        "cost_unknown": cost_unknown,
        "compact_count": compact_count,
        "pr_link": pr_link,
        "path": str(jsonl_path),
    }


def load_all_sessions() -> tuple[list, list]:
    """Load metadata for every session across all projects, newest first.

    Returns (sessions, failures) where failures is a list of
    {"path": str, "filename": str, "project_slug": str, "error": str}
    dicts for files that could not be parsed.
    """
    sessions = []
    failures = []
    root = sessions_root()
    if not root.exists():
        return sessions, failures
    index_sessions = _store_index_sessions()
    for proj_dir in sorted(root.iterdir()):
        if not proj_dir.is_dir():
            continue
        for jf in sorted(_session_files(proj_dir), key=lambda f: f.stat().st_mtime, reverse=True):
            try:
                mtime = jf.stat().st_mtime
                if jf in _parse_cache and _parse_cache[jf][0] == mtime:
                    s = _parse_cache[jf][1]
                else:
                    s = parse_session(jf)
                    _parse_cache[jf] = (mtime, s)
                s["project_slug"] = proj_dir.name
                key = f"{proj_dir.name}/{_session_id_from_path(jf)}.jsonl"
                s["archive_only"] = not index_sessions.get(key, {}).get("live", True)
                sessions.append(s)
            except Exception as exc:
                logging.warning("Failed to parse %s: %s", jf, exc, exc_info=True)
                failures.append(
                    {
                        "path": str(jf),
                        "filename": jf.name,
                        "project_slug": proj_dir.name,
                        "error": str(exc),
                        "error_type": type(exc).__name__,
                    }
                )

    def _sort_key(s):
        ts = s.get("started_at")
        if not ts:
            return ""
        if isinstance(ts, (int, float)):
            return datetime.fromtimestamp(ts / 1000, tz=timezone.utc).isoformat()
        return ts

    sessions.sort(key=_sort_key, reverse=True)
    return sessions, failures


# ---------------------------------------------------------------------------
# Full-text search
# ---------------------------------------------------------------------------

_SNIPPET_RADIUS = 80
_SEARCH_WS_RE = re.compile(r"\s+")


def _highlight_parts(window: str, query: str) -> list[dict]:
    """Split a snippet window into alternating non-match / match segments.

    Matching is case-insensitive, but each matched segment keeps the original
    casing from ``window`` (not from ``query``). Returns a list of
    {"text", "hit"} dicts so the template can wrap hits in <mark> under Jinja
    autoescaping. No raw HTML is built here, so the result is XSS-safe.
    """
    qlen = len(query)
    if qlen == 0:
        # A zero-length needle never advances i; guard against an infinite loop
        # for any future direct caller (the snippet path already filters this).
        return [{"text": window, "hit": False}] if window else []
    parts: list[dict] = []
    low = window.lower()
    q = query.lower()
    i = 0
    while True:
        j = low.find(q, i)
        if j == -1:
            if i < len(window):
                parts.append({"text": window[i:], "hit": False})
            break
        if j > i:
            parts.append({"text": window[i:j], "hit": False})
        parts.append({"text": window[j : j + qlen], "hit": True})
        i = j + qlen
    return parts


def _make_snippet(text: str, query: str, radius: int = _SNIPPET_RADIUS) -> dict | None:
    """Build a highlighted snippet around the first occurrence of query in text.

    Returns {"prefix", "parts", "suffix"} or None if the query is absent.
    ``prefix``/``suffix`` are "…" when the window is clipped at that end.
    Whitespace inside the window is collapsed to single spaces for display.
    """
    idx = text.lower().find(query.lower())
    if idx == -1:
        return None
    start = max(0, idx - radius)
    end = min(len(text), idx + len(query) + radius)
    window = _SEARCH_WS_RE.sub(" ", text[start:end]).strip()
    return {
        "prefix": "…" if start > 0 else "",
        "parts": _highlight_parts(window, query),
        "suffix": "…" if end < len(text) else "",
    }


def search_sessions(query: str, sessions: list) -> list:
    """Return sessions whose message text contains query (case-insensitive).

    Each result is {"session", "match_count", "snippet", "snippet_role"}, where
    snippet is taken from the first matching message. Results are sorted by
    match count descending; the input order (newest-first) breaks ties, since
    the sort is stable. Only conversation text is searched, not tool-call
    payloads or titles. A blank query returns no results.
    """
    query = query.strip()
    if not query:
        return []
    q = query.lower()
    results = []
    for s in sessions:
        match_count = 0
        snippet = None
        snippet_role = None
        for m in s.get("messages", []):
            text = m.get("text") or ""
            if not text:
                continue
            count = text.lower().count(q)
            if not count:
                continue
            match_count += count
            if snippet is None:
                snippet = _make_snippet(text, query)
                snippet_role = m.get("role")
        if match_count:
            results.append(
                {
                    "session": s,
                    "match_count": match_count,
                    "snippet": snippet,
                    "snippet_role": snippet_role,
                }
            )
    results.sort(key=lambda r: r["match_count"], reverse=True)
    return results


# ---------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------


def load_history() -> dict:
    """Return {project_path: [entry, ...]} sorted newest-first."""
    history: dict = {}
    if not HISTORY_FILE.exists():
        return history
    with open(HISTORY_FILE, encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            raw = raw.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except json.JSONDecodeError:
                continue
            proj = obj.get("project", "")
            history.setdefault(proj, []).append(
                {
                    "display": obj.get("display", "").strip(),
                    "timestamp": obj.get("timestamp"),
                    "session_id": obj.get("sessionId"),
                }
            )
    for entries in history.values():
        entries.sort(
            key=lambda e: str(e["timestamp"]) if e["timestamp"] is not None else "", reverse=True
        )
    return history


# ---------------------------------------------------------------------------
# Todos
# ---------------------------------------------------------------------------


def load_todos() -> dict:
    """Return {session_id: [todo, ...]}."""
    todos: dict = {}
    if not TODOS_DIR.exists():
        return todos
    for tf in TODOS_DIR.iterdir():
        if tf.suffix != ".json":
            continue
        try:
            data = json.loads(tf.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, list) or not data:
            continue
        # Filename patterns: <session_id>-agent-<agent_id>.json or <pid>.json
        name = tf.stem
        sid = name.split("-agent-")[0] if "-agent-" in name else name
        todos.setdefault(sid, []).extend(data)
    return todos


# ---------------------------------------------------------------------------
# Display helpers
# ---------------------------------------------------------------------------


def fmt_bytes(n) -> str:
    """Human-readable byte size: 0 B, 12 KB, 3.4 MB, 1.2 GB."""
    try:
        size = float(n)
    except (TypeError, ValueError):
        return "0 B"
    if size < 1024:
        return f"{size:.0f} B"
    for unit in ("KB", "MB", "GB"):
        size /= 1024
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}"
    return f"{size:.1f} GB"


def fmt_cost(cost) -> str:
    """Format a USD cost for compact display: $0.0042 or $1.23."""
    if not cost:
        return ""
    if cost < 0.01:
        return f"${cost:.4f}"
    return f"${cost:.2f}"


def fmt_ts(ts) -> str:
    if not ts:
        return ""
    try:
        if isinstance(ts, (int, float)):
            dt = datetime.fromtimestamp(ts / 1000, tz=timezone.utc)
        else:
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt.astimezone().strftime("%Y-%m-%d %H:%M")
    except Exception:
        return str(ts)[:16]


def session_title(s: dict) -> str:
    # 1. Compact summary: first sentence of "Primary Request and Intent"
    if s.get("compact_title"):
        return s["compact_title"]
    # 2. ai-title event stored in JSONL (no API call, already local)
    if s.get("ai_title"):
        return s["ai_title"]
    # 3. Cleaned first user message: strip markdown, truncate, title-case
    for m in s.get("messages", []):
        if m["role"] == "user" and m["text"].strip():
            t = m["text"].strip()
            if _COMPACT_INTRO in t:
                continue
            clean = _strip_markdown(t)
            if clean:
                return clean[:80].title()
    # 4. Session <date>: last resort
    date = str(s.get("started_at") or "")[:10]
    return f"Session {date}" if date else "Session"


_HOME = str(Path.home())


def strip_home(path: str) -> str:
    """Replace the user's home directory prefix with ~ for display."""
    if path and path.startswith(_HOME):
        return "~" + path[len(_HOME) :]
    return path


def project_display(slug: str, cwd) -> str:
    if cwd:
        return strip_home(cwd)
    return strip_home("/" + slug.lstrip("-").replace("-", "/"))


def group_by_project(sessions: list) -> list:
    """Return list of project dicts sorted by most-recent session."""
    groups: dict = {}
    for s in sessions:
        slug = s["project_slug"]
        if slug not in groups:
            groups[slug] = {
                "slug": slug,
                "label": project_display(slug, s.get("cwd")),
                "cwd": s.get("cwd") or ("/" + slug.lstrip("-").replace("-", "/")),
                "sessions": [],
                "memory_count": 0,
            }
        groups[slug]["sessions"].append(s)

    root = sessions_root()
    for slug, group in groups.items():
        memory_dir = root / slug / "memory"
        if memory_dir.exists():
            group["memory_count"] = sum(
                1 for f in memory_dir.iterdir() if f.suffix == ".md" and f.name != "MEMORY.md"
            )

    return sorted(
        groups.values(),
        key=lambda g: g["sessions"][0].get("started_at") or "",
        reverse=True,
    )


# ---------------------------------------------------------------------------
# Memory
# ---------------------------------------------------------------------------


def _parse_frontmatter(text: str) -> tuple[dict, str]:
    """Extract frontmatter from a markdown file. Returns (meta_dict, body)."""
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end == -1:
        return {}, text
    meta: dict = {}
    for line in text[4:end].splitlines():
        if ":" in line:
            key, _, val = line.partition(":")
            meta[key.strip()] = val.strip()
    return meta, text[end + 5 :].strip()


_VALID_MEMORY_TYPES = {"user", "feedback", "project", "reference"}


def load_project_memory(project_slug: str) -> dict:
    """Return parsed memory files for a project slug.

    Returns {"count": int, "index": str|None, "files": [...]}.
    Each file dict: filename, name, description, type, body.
    """
    memory_dir = sessions_root() / project_slug / "memory"
    if not memory_dir.exists():
        return {"count": 0, "index": None, "files": []}

    index_content: str | None = None
    files: list = []

    for mf in sorted(memory_dir.iterdir()):
        if mf.suffix != ".md":
            continue
        try:
            text = mf.read_text(encoding="utf-8")
        except OSError as exc:
            logging.warning("Could not read memory file %s: %s", mf, exc)
            continue
        if mf.name == "MEMORY.md":
            index_content = text
        else:
            meta, body = _parse_frontmatter(text)
            raw_type = meta.get("type", "")
            files.append(
                {
                    "filename": mf.name,
                    "name": meta.get("name", mf.stem),
                    "description": meta.get("description", ""),
                    "type": raw_type if raw_type in _VALID_MEMORY_TYPES else "",
                    "body": body,
                }
            )

    return {"count": len(files), "index": index_content, "files": files}
