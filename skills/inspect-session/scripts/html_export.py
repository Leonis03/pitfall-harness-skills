# -*- coding: utf-8 -*-
"""html_export.py - render a session as one static HTML page in the style of
the Claude Code desktop app, so a long conversation can be screenshotted.

Loaded by inspect.py for --export-html. Standard library only, and the page
it writes is self-contained: no scripts, no external fonts or stylesheets,
images inlined as data: URIs, so it opens offline and prints the same
everywhere.

What it reproduces from the app:
- the user's prompt as a right-aligned bubble, @file mentions as chips, the
  date and action icons under it;
- consecutive tool calls folded into one grey line ("Ran 4 commands, read
  x.txt", "(1 failed)", "+59 -8", image thumbnails), expandable in place;
- the assistant's Markdown (headings, lists, tables, code, links).

Claude Code sessions are rendered from the raw records (diff counts, images,
the branch the app shows); the other formats inspect.py reads go through its
normalized messages, without diff counts or images.

The source stays ASCII: non-ASCII marks are written as escapes or entities
(the repo's scripts must stay GBK-encodable).
"""

import difflib
import html
import json
import re
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Dict, List, Optional, Tuple

# ----------------------------------------------------------------------
# Normalized model
# ----------------------------------------------------------------------

# Tools the app keeps out of the transcript (task list, next-step box,
# deferred-tool loading). They never form or extend a visible group.
_HIDDEN_TOOLS = {"todowrite", "toolsearch", "update_plan", "wrap_up"}

_COMMAND_TOOLS = {
    "bash", "powershell", "run_command", "shell", "exec_command",
    "run_terminal_cmd", "run_shell_command",
}
_TASK_TOOLS = {"bashoutput", "taskoutput", "killshell", "killbash", "taskstop", "monitor"}
_READ_TOOLS = {"read", "fileread", "view_file", "read_file", "notebookread"}
_EDIT_TOOLS = {
    "edit", "multiedit", "fileedit", "replace_file_content", "notebookedit",
    "str_replace", "apply_patch", "edit_file", "replace",
}
_WRITE_TOOLS = {"write", "filewrite", "write_to_file", "create_file", "write_file"}
_SEARCH_TOOLS = {
    "grep", "glob", "ls", "find", "list_dir", "codebase_search", "grep_search",
    "find_by_name", "search_file_content", "list_directory",
}
_FETCH_TOOLS = {"webfetch", "read_url_content", "fetch", "web_fetch"}
_WEBSEARCH_TOOLS = {"websearch", "search_web", "web_search", "google_web_search"}


def _short_name(name: str) -> str:
    """mcp__server__tool -> tool."""
    if name.startswith("mcp__"):
        return name.rsplit("__", 1)[-1]
    return name


def _input_path(inp: Dict[str, Any]) -> str:
    for key in ("file_path", "path", "notebook_path", "TargetFile", "AbsolutePath", "filePath"):
        v = inp.get(key)
        if isinstance(v, str) and v:
            return v
    return ""


def classify_tool(name: str, inp: Dict[str, Any], category: Optional[str] = None) -> str:
    short = _short_name(name).lower()
    if short in _HIDDEN_TOOLS or name.startswith("mcp__ccd_turn__"):
        return "hidden"
    if short in _COMMAND_TOOLS:
        return "command"
    if short in _TASK_TOOLS:
        return "task"
    if short in _READ_TOOLS:
        return "read"
    if short in _EDIT_TOOLS:
        return "edit"
    if short in _WRITE_TOOLS:
        return "write"
    if short in _SEARCH_TOOLS:
        return "search"
    if short in _FETCH_TOOLS:
        return "fetch"
    if short in _WEBSEARCH_TOOLS:
        return "websearch"
    if short in ("task", "agent"):
        return "agent"
    if short == "skill":
        return "skill"
    if short == "askuserquestion":
        return "ask"
    if short in ("exitplanmode", "enterplanmode"):
        return "plan"
    # Other formats: fall back on inspect.py's category.
    return {
        "git": "command", "shell": "command", "file_read": "read",
        "file_write": "write", "search": "search", "web": "fetch",
    }.get(category or "", "other")


class ToolCall:
    def __init__(self, tool_id: str, name: str, inp: Dict[str, Any], category: Optional[str] = None):
        self.tool_id = tool_id
        self.name = name
        self.input = inp if isinstance(inp, dict) else {}
        self.kind = classify_tool(name, self.input, category)
        self.path = _input_path(self.input)
        self.output = ""
        self.is_error = False
        self.created: Optional[bool] = None  # write: new file (True) or overwrite (False)
        self.added = 0
        self.removed = 0
        self.diff: List[str] = []  # unified-diff lines: "@@ ..", "+x", "-x", " x"
        self.images: List[Tuple[str, str]] = []  # (media type, base64)


# Items: {"kind": "user"|"text"|"tools"|"note"|"divider", ...}
Item = Dict[str, Any]

# ----------------------------------------------------------------------
# Shared helpers
# ----------------------------------------------------------------------

_NOISE_RE = re.compile(
    r"<(system-reminder|plugin-hook-context|agent-context|media-output-reminder"
    r"|mcode-tools-master-reminder)(?:\s[^>]*)?>.*?</\1>",
    re.S,
)
_IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
_B64_RE = re.compile(r"[A-Za-z0-9+/=\s]+")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _image_from_block(block: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    src = block.get("source") or {}
    if src.get("type") != "base64":
        return None
    mime = src.get("media_type") or ""
    data = src.get("data") or ""
    if mime not in _IMAGE_TYPES or not data or not _B64_RE.fullmatch(data):
        return None
    return mime, re.sub(r"\s+", "", data)


def _parse_time(ts: Any) -> Optional[datetime]:
    if ts is None or ts == "" or isinstance(ts, bool):
        return None
    try:
        if isinstance(ts, (int, float)) or (isinstance(ts, str) and ts.strip().isdigit()):
            v = float(ts)
            return datetime.fromtimestamp(v / 1000.0 if v > 1e11 else v)
        if isinstance(ts, str):
            return datetime.fromisoformat(ts.strip().replace("Z", "+00:00")).astimezone()
    except (ValueError, OSError, OverflowError):
        return None
    return None


def _short_date(ts: Any) -> str:
    d = _parse_time(ts)
    return f"{_MONTHS[d.month - 1]} {d.day}" if d else ""


def _basename(path: str) -> str:
    if not path:
        return ""
    p = path.rstrip("/\\")
    if "\\" in p or re.match(r"^[A-Za-z]:", p):
        return PureWindowsPath(p).name or p
    return PurePosixPath(p).name or p


def _esc(s: str) -> str:
    return html.escape(s or "", quote=True)


def _xml_tag(text: str, name: str) -> Optional[str]:
    m = re.search(rf"<{name}>(.*?)</{name}>", text, re.S)
    return m.group(1).strip() if m else None


def _user_display(text: str) -> Tuple[str, str]:
    """Classify a user turn's text: ("prompt", shown) | ("interrupt", "") | ("skip", "")."""
    raw = (text or "").strip()
    if not raw:
        return "skip", ""
    if raw.startswith("[Request interrupted by user"):
        return "interrupt", ""
    for tag in ("local-command-caveat", "local-command-stdout", "local-command-stderr",
                "bash-stdout", "bash-stderr", "task-notification"):
        if raw.startswith(f"<{tag}>"):
            return "skip", ""
    if "<command-name>" in raw:
        name = _xml_tag(raw, "command-name") or ""
        args = _xml_tag(raw, "command-args") or ""
        if name and not name.startswith("/"):
            name = "/" + name
        shown = f"{name} {args}".strip()
        return ("prompt", shown) if shown else ("skip", "")
    bash_in = _xml_tag(raw, "bash-input")
    if bash_in is not None:
        return "prompt", "! " + bash_in
    shown = _NOISE_RE.sub("", raw).strip()
    return ("prompt", shown) if shown else ("skip", "")


def _content_lines(content: str) -> List[str]:
    """Lines of a file body; a final newline ends the last line, it does not
    start another one (the app counts a new file this way: +59, not +60)."""
    if not content:
        return []
    lines = content.split("\n")
    if lines[-1] == "":
        lines.pop()
    return lines


def _apply_patch(call: ToolCall, patch: List[Dict[str, Any]]):
    for hunk in patch:
        if not isinstance(hunk, dict):
            continue
        call.diff.append(
            f"@@ -{hunk.get('oldStart', 0)},{hunk.get('oldLines', 0)} "
            f"+{hunk.get('newStart', 0)},{hunk.get('newLines', 0)} @@"
        )
        for line in hunk.get("lines") or []:
            if not isinstance(line, str):
                continue
            call.diff.append(line)
            if line.startswith("+"):
                call.added += 1
            elif line.startswith("-"):
                call.removed += 1


def _diff_from_strings(call: ToolCall, pairs: List[Tuple[str, str]]):
    """Fallback for edits with no structuredPatch: diff old/new strings."""
    for old, new in pairs:
        lines = list(difflib.unified_diff(
            (old or "").split("\n"), (new or "").split("\n"), lineterm="", n=2))
        for line in lines[2:]:  # drop the ---/+++ header
            call.diff.append(line)
            if line.startswith("+"):
                call.added += 1
            elif line.startswith("-"):
                call.removed += 1


# ----------------------------------------------------------------------
# Claude Code: raw records -> items
# ----------------------------------------------------------------------

def _claude_branch_records(parser, branch: Optional[int]) -> List[Dict[str, Any]]:
    """The records of one branch, in file order.

    Branch tips, chains and dead ends come from inspect.py's parser
    (_build_branch_indices): a branch is its root-to-tip chain plus the
    records that hang off it without starting a branch of their own -- the
    other calls of a parallel batch, a skill body, an API-error record.
    Following parentUuid alone would drop those calls from the page.

    Default: the branch whose tip was written last, which is the one the app
    shows. With branch N: the Nth deepest (1 = deepest), as in the other views.
    """
    nodes = parser.dag_nodes
    tips = parser.branch_tips
    if not nodes:
        return []
    if not tips:
        return [obj for _, obj in sorted(nodes.values(), key=lambda v: v[0])]
    if branch:
        if branch < 1 or branch > len(tips):
            raise ValueError(f"branch {branch} does not exist ({len(tips)} branch tip(s))")
        leaf = tips[branch - 1][0]
    else:
        leaf = max((u for u, _ in tips), key=lambda u: nodes[u][0])
    chain = set(parser._trace_uuids(leaf))
    keep = chain | {u for u, a in parser._dead_end_anchor.items() if a in chain}
    return [obj for _, obj in sorted((nodes[u] for u in keep), key=lambda v: v[0])]


def _claude_meta(records: List[Tuple[int, Dict[str, Any]]], chain: List[Dict[str, Any]]) -> Dict[str, str]:
    titles: Dict[str, str] = {}
    for _, obj in records:
        t = obj.get("type")
        for rtype, key in (("custom-title", "customTitle"), ("agent-name", "agentName"),
                           ("ai-title", "aiTitle"), ("summary", "summary")):
            if t == rtype and isinstance(obj.get(key), str) and obj[key].strip():
                titles[rtype] = obj[key].strip()
    title = next((titles[k] for k in ("custom-title", "agent-name", "ai-title", "summary") if k in titles), "")
    cwd = next((o["cwd"] for o in chain if isinstance(o.get("cwd"), str) and o["cwd"]), "")
    return {"title": title, "cwd": cwd}


def _claude_items(parser, branch: Optional[int]) -> Tuple[List[Item], Dict[str, str]]:
    records = parser.raw_records

    # Tool results live in later user records; index them over the whole
    # file so a result is found whatever branch it sits on.
    results: Dict[str, Tuple[Dict[str, Any], Any]] = {}
    for _, obj in records:
        if obj.get("type") != "user":
            continue
        content = (obj.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        blocks = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"]
        for b in blocks:
            # toolUseResult is per record; it only belongs to a lone result.
            results[b.get("tool_use_id", "")] = (b, obj.get("toolUseResult") if len(blocks) == 1 else None)

    chain = _claude_branch_records(parser, branch)
    meta = _claude_meta(records, chain)
    items: List[Item] = []
    group: List[ToolCall] = []

    def flush():
        if any(c.kind != "hidden" for c in group):
            items.append({"kind": "tools", "calls": list(group)})
        group.clear()

    for obj in chain:
        t = obj.get("type")
        msg = obj.get("message") or {}
        content = msg.get("content")
        if t == "assistant":
            if msg.get("model") == "<synthetic>" and not obj.get("isApiErrorMessage"):
                continue
            blocks = [{"type": "text", "text": content}] if isinstance(content, str) else (content or [])
            for b in blocks:
                if not isinstance(b, dict):
                    continue
                bt = b.get("type")
                if bt == "text":
                    txt = (b.get("text") or "").strip()
                    if not txt or txt == "(no content)":
                        continue
                    flush()
                    if obj.get("isApiErrorMessage"):
                        items.append({"kind": "note", "text": txt})
                    else:
                        items.append({"kind": "text", "md": txt})
                elif bt == "thinking":
                    # In "updates" mode the model's visible thinking is a short
                    # progress note to the user, and the app shows it as text;
                    # any other thinking stays hidden.
                    note = (b.get("thinking") or "").strip()
                    if note and obj.get("thinkingDisplay") == "updates":
                        flush()
                        items.append({"kind": "text", "md": note})
                elif bt == "tool_use":
                    call = ToolCall(b.get("id", ""), b.get("name", ""), b.get("input") or {})
                    _fill_claude_call(call, results.get(call.tool_id))
                    group.append(call)
        elif t == "user":
            if obj.get("isMeta") or obj.get("isCompactSummary") or obj.get("isVisibleInTranscriptOnly"):
                continue
            blocks = [{"type": "text", "text": content}] if isinstance(content, str) else (content or [])
            texts, images, has_result = [], [], False
            for b in blocks:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "text":
                    texts.append(b.get("text") or "")
                elif b.get("type") == "image":
                    img = _image_from_block(b)
                    if img:
                        images.append(img)
                elif b.get("type") == "tool_result":
                    has_result = True
            text = "\n".join(texts)
            kind, shown = _user_display(text)
            if has_result:
                # Text beside a result is a harness note, not a prompt.
                if kind == "interrupt":
                    flush()
                    items.append({"kind": "note", "text": "Interrupted by user"})
                continue
            if kind == "interrupt":
                flush()
                items.append({"kind": "note", "text": "Interrupted by user"})
            elif kind == "prompt" or images:
                flush()
                items.append({"kind": "user", "text": shown, "images": images, "ts": obj.get("timestamp")})
        elif t == "system":
            if obj.get("subtype") == "compact_boundary":
                flush()
                items.append({"kind": "divider", "text": "Conversation compacted"})
    flush()
    return items, meta


def _fill_claude_call(call: ToolCall, res: Optional[Tuple[Dict[str, Any], Any]]):
    tur: Any = None
    if res:
        block, tur = res
        call.is_error = bool(block.get("is_error"))
        c = block.get("content")
        texts = []
        if isinstance(c, str):
            texts.append(c)
        elif isinstance(c, list):
            for x in c:
                if not isinstance(x, dict):
                    continue
                if x.get("type") == "text":
                    texts.append(x.get("text") or "")
                elif x.get("type") == "image":
                    img = _image_from_block(x)
                    if img:
                        call.images.append(img)
        call.output = "\n".join(texts)

    if call.kind not in ("edit", "write") or call.is_error:
        return
    if isinstance(tur, dict):
        if call.kind == "write" and "type" in tur:
            call.created = tur.get("type") == "create"
        patch = tur.get("structuredPatch")
        if isinstance(patch, list) and patch:
            _apply_patch(call, patch)
            return
        if call.kind == "write" and tur.get("type") == "create":
            body = tur.get("content")
            if not isinstance(body, str):
                body = call.input.get("content") or ""
            call.diff = ["+" + line for line in _content_lines(body)]
            call.added = len(call.diff)
            return
    # No structured result (older sessions): derive from the input.
    inp = call.input
    if call.kind == "write":
        call.diff = ["+" + line for line in _content_lines(str(inp.get("content") or ""))]
        call.added = len(call.diff)
    elif isinstance(inp.get("edits"), list):
        _diff_from_strings(call, [(e.get("old_string", ""), e.get("new_string", ""))
                                  for e in inp["edits"] if isinstance(e, dict)])
    elif "old_string" in inp or "new_string" in inp:
        _diff_from_strings(call, [(inp.get("old_string", ""), inp.get("new_string", ""))])


# ----------------------------------------------------------------------
# Other formats: inspect.py's normalized messages -> items
# ----------------------------------------------------------------------

def _generic_items(parser, branch: Optional[int]) -> Tuple[List[Item], Dict[str, str]]:
    messages = parser.get_branch_messages(branch) if branch else parser.messages
    items: List[Item] = []
    group: List[ToolCall] = []

    def flush():
        if any(c.kind != "hidden" for c in group):
            items.append({"kind": "tools", "calls": list(group)})
        group.clear()

    for m in messages:
        if m.role == "user":
            kind, shown = _user_display(m.text)
            if kind == "prompt":
                flush()
                items.append({"kind": "user", "text": shown, "images": [], "ts": m.timestamp})
            elif kind == "interrupt":
                flush()
                items.append({"kind": "note", "text": "Interrupted by user"})
        elif m.role == "assistant":
            if m.text.strip():
                flush()
                items.append({"kind": "text", "md": m.text.strip()})
            for t in m.tools:
                call = ToolCall(t.tool_id, t.name, dict(t.details), t.category)
                call.output = t.output or ""
                call.is_error = t.is_error
                group.append(call)
    flush()
    return items, {"title": parser.ai_title or "", "cwd": ""}


# ----------------------------------------------------------------------
# Tool group summary line
# ----------------------------------------------------------------------

def _plural(n: int, one: str, many: str) -> str:
    return one if n == 1 else many.replace("N", str(n))


def _group_summary(calls: List[ToolCall]) -> str:
    """HTML for the folded line: verb phrases in order of first use."""
    visible = [c for c in calls if c.kind != "hidden"]
    order: List[str] = []
    stats: Dict[str, Dict[str, Any]] = {}
    for c in visible:
        key = c.kind
        if key == "write":
            key = "create" if c.created is not False else "edit"
        if key not in stats:
            order.append(key)
            stats[key] = {"count": 0, "paths": [], "names": []}
        s = stats[key]
        s["count"] += 1
        if c.path and c.path not in s["paths"]:
            s["paths"].append(c.path)
        label = _short_name(c.name)
        if key == "skill":
            label = str(c.input.get("skill") or c.input.get("command") or label)
        if label not in s["names"]:
            s["names"].append(label)

    file_paths = {p for k in ("read", "edit", "create") if k in stats for p in stats[k]["paths"]}
    single = len(file_paths) == 1

    def files(verb: str, s: Dict[str, Any]) -> str:
        n = len(s["paths"]) or s["count"]
        if single and len(s["paths"]) == 1:
            return f'{verb} <span class="fname">{_esc(_basename(s["paths"][0]))}</span>'
        return f"{verb} " + _plural(n, "a file", "N files")

    phrases = []
    for key in order:
        s = stats[key]
        n = s["count"]
        if key == "command":
            phrases.append("ran " + _plural(n, "a command", "N commands"))
        elif key == "read":
            phrases.append(files("read", s))
        elif key == "edit":
            phrases.append(files("edited", s))
        elif key == "create":
            phrases.append(files("created", s))
        elif key == "search":
            phrases.append("searched for " + _plural(n, "a pattern", "N patterns"))
        elif key == "fetch":
            phrases.append("fetched " + _plural(n, "a page", "N pages"))
        elif key == "websearch":
            phrases.append("searched the web" + ("" if n == 1 else f" {n} times"))
        elif key == "agent":
            phrases.append("ran " + _plural(n, "an agent", "N agents"))
        elif key == "skill":
            names = s["names"]
            phrases.append(f"used the {_esc(names[0])} skill" if len(names) == 1
                           else f"used {len(names)} skills")
        elif key == "ask":
            phrases.append("asked " + _plural(n, "a question", "N questions"))
        elif key == "plan":
            phrases.append("proposed a plan")
        elif key == "task":
            phrases.append("checked " + _plural(n, "a background task", "N background tasks"))
        else:
            names = s["names"]
            if len(names) == 1:
                phrases.append(f"called {_esc(names[0])}" + ("" if n == 1 else f" {n} times"))
            else:
                phrases.append(f"called {n} tools")
    text = ", ".join(phrases)
    return text[:1].upper() + text[1:] if text else ""


# ----------------------------------------------------------------------
# Markdown (the subset assistants write) -> HTML
# ----------------------------------------------------------------------

_FENCE_RE = re.compile(r"^( {0,3})(`{3,}|~{3,})[ \t]*([^`\s]*)[^`]*$")
_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_HR_RE = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_LIST_RE = re.compile(r"^( *)([-*+]|\d{1,9}[.)])( +|$)(.*)$")
_QUOTE_RE = re.compile(r"^ {0,3}> ?(.*)$")
_TABLE_SEP_RE = re.compile(r"^ *\|? *:?-+:? *(\| *:?-+:? *)*\|? *$")
_TASK_RE = re.compile(r"^\[([ xX])\][ \t]+")

_CODE_SPAN_RE = re.compile(r"(`+)(.+?)(?<!`)\1(?!`)", re.S)
_ESCAPE_RE = re.compile(r"\\([!-/:-@\[-`{-~])")
_AUTOLINK_RE = re.compile(r"<((?:https?|mailto):[^\s<>]+)>")
_LINK_RE = re.compile(
    r"(!?)\[((?:[^\[\]]|\[[^\[\]]*\])*)\]"
    r"\(\s*(<[^>\n]*>|[^\s()]*(?:\([^\s()]*\)[^\s()]*)*)(?:\s+\"[^\"\n]*\")?\s*\)"
)
_URL_RE = re.compile(r"https?://[^\s<>\"\x00-\x1f\u3000-\u303f\uff00-\uffef]+")
_STRONG_RE = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", re.S)
_STRONG_U_RE = re.compile(r"(?<![A-Za-z0-9_])__(?=\S)(.+?)(?<=\S)__(?![A-Za-z0-9_])", re.S)
_EM_RE = re.compile(r"(?<!\*)\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?!\*)", re.S)
_EM_U_RE = re.compile(r"(?<![A-Za-z0-9_])_(?=[^\s_])(.+?)(?<=[^\s_])_(?![A-Za-z0-9_])", re.S)
_DEL_RE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~", re.S)
_HARD_BREAK = "\x02"


def _link_html(url: str, label_html: str) -> str:
    if re.match(r"^(https?:|mailto:)", url, re.I):
        return f'<a href="{_esc(url)}" target="_blank" rel="noopener">{label_html}</a>'
    # File links point into the user's checkout; keep the look, drop the target.
    return f'<span class="a" title="{_esc(url)}">{label_html}</span>'


def _inline(text: str) -> str:
    store: List[str] = []

    def keep(h: str) -> str:
        store.append(h)
        return f"\x00{len(store) - 1}\x00"

    def strip_code(s: str) -> str:
        s = s.replace("\n", " ")
        return s[1:-1] if len(s) > 2 and s[0] == " " and s[-1] == " " else s

    def bare_url(m: "re.Match[str]") -> str:
        url = m.group(0)
        tail = ""
        while url and url[-1] in ".,;:!?)]'\"":
            if url[-1] == ")" and url.count("(") >= url.count(")"):
                break
            tail = url[-1] + tail
            url = url[:-1]
        return keep(_link_html(url, html.escape(url, quote=False))) + tail

    def fmt(s: str) -> str:
        s = _URL_RE.sub(bare_url, s)
        s = html.escape(s, quote=False)
        s = _STRONG_RE.sub(r"<strong>\1</strong>", s)
        s = _STRONG_U_RE.sub(r"<strong>\1</strong>", s)
        s = _EM_RE.sub(r"<em>\1</em>", s)
        s = _EM_U_RE.sub(r"<em>\1</em>", s)
        s = _DEL_RE.sub(r"<del>\1</del>", s)
        return s.replace(_HARD_BREAK, "<br>")

    def link(m: "re.Match[str]") -> str:
        bang, label, url = m.group(1), m.group(2), m.group(3).strip("<>")
        if bang:  # local image paths cannot load in a static page
            return keep(f'<span class="img-alt">[{fmt(label) or "image"}]</span>')
        return keep(_link_html(url, fmt(label)))

    text = text.replace("\x00", "")
    text = _CODE_SPAN_RE.sub(
        lambda m: keep("<code>" + html.escape(strip_code(m.group(2)), quote=False) + "</code>"), text)
    text = _ESCAPE_RE.sub(lambda m: keep(html.escape(m.group(1), quote=False)), text)
    text = _AUTOLINK_RE.sub(lambda m: keep(_link_html(m.group(1), html.escape(m.group(1), quote=False))), text)
    text = _LINK_RE.sub(link, text)
    text = fmt(text)
    for _ in range(8):  # placeholders nest (a code span inside a link label)
        if "\x00" not in text:
            break
        text = re.sub(r"\x00(\d+)\x00", lambda m: store[int(m.group(1))], text)
    return text


def _para_inline(lines: List[str]) -> str:
    parts = []
    for k, line in enumerate(lines):
        last = k == len(lines) - 1
        if not last and (line.endswith("  ") or line.endswith("\\")):
            parts.append(line.strip().rstrip("\\").rstrip() + _HARD_BREAK)
        else:
            parts.append(line.strip())
    out = []
    for p in parts:
        if out and not out[-1].endswith(_HARD_BREAK):
            out.append("\n")
        out.append(p)
    return _inline("".join(out))


def _split_row(line: str) -> List[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells, cur, in_code, k = [], [], False, 0
    while k < len(s):
        ch = s[k]
        if ch == "\\" and k + 1 < len(s) and s[k + 1] == "|":
            cur.append("\\|")
            k += 2
            continue
        if ch == "`":
            in_code = not in_code
        if ch == "|" and not in_code:
            cells.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        k += 1
    cells.append("".join(cur).strip())
    return cells


def _is_table_start(lines: List[str], i: int) -> bool:
    if i + 1 >= len(lines) or "|" not in lines[i]:
        return False
    sep = lines[i + 1]
    if not _TABLE_SEP_RE.match(sep) or ("|" not in sep and "-" not in sep):
        return False
    return len(_split_row(lines[i])) == len(_split_row(sep))


def _starts_block(lines: List[str], i: int) -> bool:
    line = lines[i]
    return bool(
        _FENCE_RE.match(line) or _HEADING_RE.match(line) or _HR_RE.match(line)
        or _QUOTE_RE.match(line) or _LIST_RE.match(line) or _is_table_start(lines, i)
    )


def _render_table(lines: List[str], i: int, out: List[str]) -> int:
    head = _split_row(lines[i])
    aligns = []
    for cell in _split_row(lines[i + 1]):
        c = cell.strip()
        aligns.append("center" if c.startswith(":") and c.endswith(":")
                      else "right" if c.endswith(":") else "left" if c.startswith(":") else "")
    i += 2
    rows = []
    while i < len(lines) and lines[i].strip() and "|" in lines[i]:
        rows.append(_split_row(lines[i]))
        i += 1

    def cell(tag: str, text: str, k: int) -> str:
        a = aligns[k] if k < len(aligns) else ""
        style = f' style="text-align:{a}"' if a else ""
        return f"<{tag}{style}>{_inline(text.replace(chr(92) + '|', '|'))}</{tag}>"

    h = "".join(cell("th", c, k) for k, c in enumerate(head))
    body = ""
    for r in rows:
        r = (r + [""] * len(head))[:len(head)]
        body += "<tr>" + "".join(cell("td", c, k) for k, c in enumerate(r)) + "</tr>"
    out.append(f'<div class="table-wrap"><table><thead><tr>{h}</tr></thead><tbody>{body}</tbody></table></div>')
    return i


def _render_list(lines: List[str], i: int, out: List[str]) -> int:
    n = len(lines)
    m = _LIST_RE.match(lines[i])
    base = len(m.group(1))
    ordered = m.group(2)[0].isdigit()
    start = int(m.group(2)[:-1]) if ordered else 1
    items: List[List[str]] = []
    loose = False
    while i < n:
        m = _LIST_RE.match(lines[i])
        if not m or len(m.group(1)) > base + 3 or m.group(2)[0].isdigit() != ordered:
            break
        spaces = len(m.group(3))
        if spaces == 0 or spaces > 4:
            spaces = 1
        content_ind = len(m.group(1)) + len(m.group(2)) + spaces
        body = [m.group(4)]
        i += 1
        blank = False
        while i < n:
            line = lines[i]
            if not line.strip():
                blank = True
                body.append("")
                i += 1
                continue
            lead = len(line) - len(line.lstrip(" "))
            is_item = bool(_LIST_RE.match(line))
            if lead >= content_ind or (is_item and lead > base):
                if blank:
                    loose = True
                body.append(line[min(lead, content_ind):])
                blank = False
                i += 1
                continue
            if is_item and lead <= base:
                if blank:
                    loose = True
                break
            if blank or _starts_block(lines, i):
                break
            body.append(line.strip())  # lazy continuation
            i += 1
        while body and not body[-1].strip():
            body.pop()
        items.append(body)
        if i < n and not lines[i].strip():
            break
        if i >= n:
            break
        nxt = _LIST_RE.match(lines[i])
        if not nxt or len(nxt.group(1)) < base:
            break

    tag = "ol" if ordered else "ul"
    attr = f' start="{start}"' if ordered and start != 1 else ""
    lis = []
    for body in items:
        prefix = ""
        if body and _TASK_RE.match(body[0]):
            checked = _TASK_RE.match(body[0]).group(1) != " "
            body = [_TASK_RE.sub("", body[0], count=1)] + body[1:]
            prefix = f'<input type="checkbox" disabled{" checked" if checked else ""}> '
        lis.append(f"<li>{prefix}{_render_blocks(body, tight=not loose)}</li>")
    out.append(f"<{tag}{attr}>{''.join(lis)}</{tag}>")
    return i


def _render_blocks(lines: List[str], tight: bool = False) -> str:
    out: List[str] = []
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        m = _FENCE_RE.match(line)
        if m:
            ind, fence = len(m.group(1)), m.group(2)
            close = re.compile(r"^ {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}[ \t]*$")
            j, body = i + 1, []
            while j < n and not close.match(lines[j]):
                body.append(re.sub(r"^ {0," + str(ind) + "}", "", lines[j]))
                j += 1
            out.append(f'<pre class="code"><code>{html.escape(chr(10).join(body), quote=False)}</code></pre>')
            i = j + 1
            continue
        m = _HEADING_RE.match(line)
        if m:
            lvl = len(m.group(1))
            out.append(f"<h{lvl}>{_inline(m.group(2) or '')}</h{lvl}>")
            i += 1
            continue
        if _HR_RE.match(line):
            out.append("<hr>")
            i += 1
            continue
        if _QUOTE_RE.match(line):
            body = []
            while i < n and lines[i].strip() and _QUOTE_RE.match(lines[i]):
                body.append(_QUOTE_RE.match(lines[i]).group(1))
                i += 1
            out.append(f"<blockquote>{_render_blocks(body)}</blockquote>")
            continue
        if _is_table_start(lines, i):
            i = _render_table(lines, i, out)
            continue
        if _LIST_RE.match(line):
            i = _render_list(lines, i, out)
            continue
        para = [line]
        i += 1
        while i < n and lines[i].strip() and not _starts_block(lines, i):
            para.append(lines[i])
            i += 1
        text = _para_inline(para)
        out.append(text if tight else f"<p>{text}</p>")
    return "\n".join(out)


def markdown_to_html(text: str) -> str:
    return _render_blocks(text.replace("\r\n", "\n").replace("\t", "    ").split("\n"))


# ----------------------------------------------------------------------
# Page rendering
# ----------------------------------------------------------------------

def _svg(body: str, size: int = 16, cls: str = "") -> str:
    c = f' class="{cls}"' if cls else ""
    return (f'<svg{c} width="{size}" height="{size}" viewBox="0 0 16 16" fill="none" '
            f'stroke="currentColor" stroke-width="1.3" stroke-linecap="round" '
            f'stroke-linejoin="round" aria-hidden="true">{body}</svg>')


_ICON_FILE = _svg('<path d="M4 2.5h8a1.5 1.5 0 0 1 1.5 1.5v5L9 13.5H4A1.5 1.5 0 0 1 2.5 12V4A1.5 1.5 0 0 1 4 2.5z"/>'
                  '<path d="M13.5 9H10.5a1.5 1.5 0 0 0-1.5 1.5v3"/>', 15, "chip-icon")
_ICON_CHEVRON = _svg('<path d="M6 3.5 10.5 8 6 12.5" stroke-width="1.6"/>', 14, "chev")
_ICON_BRANCH = _svg('<path d="M2.5 8h4.5"/><path d="M7 8l3.5-3.8H13"/><path d="M7 8l3.5 3.8H13"/>'
                    '<path d="M11.5 2.6l1.6 1.6-1.6 1.6"/>')
_ICON_RETRY = _svg('<path d="M2.8 3.2v3.3h3.3"/><path d="M3.2 6.3A5.2 5.2 0 1 1 3.6 10.6"/>')
_ICON_EDIT = _svg('<path d="M10.8 2.7l2.5 2.5L6 12.5l-3.3.8.8-3.3z"/>')
_ICON_COPY = _svg('<rect x="5.5" y="5.5" width="8" height="8" rx="1.6"/>'
                  '<path d="M10.5 3.6V3.5A1.5 1.5 0 0 0 9 2H4A1.5 1.5 0 0 0 2.5 3.5V9A1.5 1.5 0 0 0 4 10.5h.1"/>')
_ICON_DOTS = ('<svg class="dots" width="18" height="18" viewBox="0 0 18 18" fill="currentColor" aria-hidden="true">'
              '<circle cx="3.5" cy="9" r="1.6"/><circle cx="9" cy="9" r="1.6"/><circle cx="14.5" cy="9" r="1.6"/></svg>')

_MENTION_RE = re.compile(r'(?<![\w@.])@(?:"([^"\n]+)"|([^\s"]+))')


def _user_text_html(text: str) -> str:
    out, last = [], 0
    for m in _MENTION_RE.finditer(text):
        quoted, bare = m.group(1), m.group(2)
        token = quoted or bare or ""
        tail = ""
        if bare:
            while token and token[-1] in ",.;:!?)\u3001\u3002\uff0c\uff1b\uff1a\uff01\uff1f\uff09":
                tail = token[-1] + tail
                token = token[:-1]
            if not re.search(r"[/\\]|\.[A-Za-z0-9]{1,8}$", token):
                continue
        out.append(html.escape(text[last:m.start()], quote=False))
        out.append(f'<span class="chip">{_ICON_FILE}<span>{html.escape(token, quote=False)}</span></span>')
        out.append(html.escape(tail, quote=False))
        last = m.end()
    out.append(html.escape(text[last:], quote=False))
    return "".join(out)


def _img_tag(img: Tuple[str, str], cls: str) -> str:
    return f'<img class="{cls}" src="data:{img[0]};base64,{img[1]}" alt="">'


def _render_user(it: Item) -> str:
    imgs = "".join(_img_tag(im, "bubble-img") for im in it.get("images") or [])
    imgs = f'<div class="bubble-imgs">{imgs}</div>' if imgs else ""
    text = it.get("text") or ""
    body = f'<div class="bubble-text">{_user_text_html(text)}</div>' if text else ""
    date = _short_date(it.get("ts"))
    icons = "".join(f'<span class="icon">{ic}</span>' for ic in (_ICON_BRANCH, _ICON_RETRY, _ICON_EDIT, _ICON_COPY))
    return (f'<div class="turn-user"><div class="bubble">{imgs}{body}</div>'
            f'<div class="user-meta"><span class="date">{_esc(date)}</span>{icons}</div></div>')


def _clip(text: str, max_lines: int, max_chars: int = 6000) -> str:
    text = text.rstrip("\n")
    lines = text.split("\n")
    note = ""
    if len(lines) > max_lines:
        note = f"\n... ({len(lines) - max_lines} more lines)"
        lines = lines[:max_lines]
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[:max_chars]
        note = note or "\n... (truncated)"
    return text + note


def _call_title(c: ToolCall) -> str:
    inp = c.input
    if c.kind == "command":
        cmd = str(inp.get("command") or inp.get("CommandLine") or "")
        return str(inp.get("description") or inp.get("toolSummary") or cmd.strip().split("\n")[0])
    if c.kind in ("read", "edit", "write"):
        return c.path
    if c.kind == "search":
        where = inp.get("path") or inp.get("glob") or ""
        return str(inp.get("pattern") or inp.get("query") or "") + (f"  in {where}" if where else "")
    if c.kind in ("fetch", "websearch"):
        return str(inp.get("url") or inp.get("query") or inp.get("Url") or "")
    if c.kind == "agent":
        return str(inp.get("description") or inp.get("subagent_type") or "")
    if c.kind == "skill":
        return str(inp.get("skill") or inp.get("command") or "")
    return json.dumps(inp, ensure_ascii=False)[:160]


def _render_call(c: ToolCall) -> str:
    head = (f'<div class="call-head"><span class="call-tag">{_esc(_short_name(c.name))}</span>'
            f'<span class="call-title">{_esc(_call_title(c))}</span>'
            + ('<span class="call-fail">failed</span>' if c.is_error else "") + "</div>")
    parts = []
    if c.kind == "command":
        cmd = str(c.input.get("command") or c.input.get("CommandLine") or "")
        body = "$ " + _clip(cmd, 12, 2000)
        if c.output.strip():
            body += "\n" + _clip(c.output, 40)
        parts.append(f'<pre class="call-body">{html.escape(body, quote=False)}</pre>')
    elif c.kind in ("edit", "write") and c.diff:
        rows = []
        for line in c.diff[:300]:
            cls = ("hunk" if line.startswith("@@") else "add" if line.startswith("+")
                   else "del" if line.startswith("-") else "ctx")
            rows.append(f'<span class="d-{cls}">{html.escape(line, quote=False) or " "}</span>')
        if len(c.diff) > 300:
            rows.append(f'<span class="d-hunk">... ({len(c.diff) - 300} more lines)</span>')
        parts.append(f'<pre class="call-body diff">{"".join(rows)}</pre>')
    elif c.kind == "read":
        if c.is_error and c.output.strip():
            parts.append(f'<pre class="call-body">{html.escape(_clip(c.output, 12), quote=False)}</pre>')
    else:
        inp = json.dumps(c.input, ensure_ascii=False, indent=1)
        body = _clip(inp, 20, 2000)
        if c.output.strip():
            body += "\n\n" + _clip(c.output, 30)
        parts.append(f'<pre class="call-body">{html.escape(body, quote=False)}</pre>')
    if c.images:
        parts.append('<div class="call-imgs">' + "".join(_img_tag(im, "call-img") for im in c.images) + "</div>")
    if c.is_error and c.kind not in ("command", "read", "other") and c.output.strip():
        parts.append(f'<pre class="call-body">{html.escape(_clip(c.output, 12), quote=False)}</pre>')
    return f'<div class="call{" err" if c.is_error else ""}">{head}{"".join(parts)}</div>'


def _render_tools(calls: List[ToolCall], expand: bool) -> str:
    visible = [c for c in calls if c.kind != "hidden"]
    failed = sum(1 for c in visible if c.is_error)
    added = sum(c.added for c in visible)
    removed = sum(c.removed for c in visible)
    images = [im for c in visible for im in c.images]
    bits = [f'<span class="sum-text">{_group_summary(visible)}</span>']
    if failed:
        bits.append(f'<span class="sum-fail">({failed} failed)</span>')
    if added:
        bits.append(f'<span class="sum-add">+{added}</span>')
    if removed:
        bits.append(f'<span class="sum-del">&minus;{removed}</span>')
    bits.append(_ICON_CHEVRON)
    if images:
        shown = images[-3:]  # the app shows the latest three and counts the rest
        more = f'<span class="thumb-more">+{len(images) - len(shown)}</span>' if len(images) > 3 else ""
        bits.append(f'<span class="thumbs">{more}' + "".join(_img_tag(im, "thumb") for im in shown) + "</span>")
    calls_html = "".join(_render_call(c) for c in visible)
    return (f'<details class="tools"{" open" if expand else ""}><summary>{"".join(bits)}</summary>'
            f'<div class="calls">{calls_html}</div></details>')


def _render_item(it: Item, expand: bool) -> str:
    k = it["kind"]
    if k == "user":
        return _render_user(it)
    if k == "text":
        return f'<div class="md">{markdown_to_html(it["md"])}</div>'
    if k == "tools":
        return _render_tools(it["calls"], expand)
    if k == "divider":
        return f'<div class="divider"><span>{_esc(it["text"])}</span></div>'
    return f'<div class="note">{_esc(it["text"])}</div>'


_CJK_RANGE = ("U+2E80-2FDF, U+3000-30FF, U+3100-312F, U+31A0-31FF, U+3400-4DBF, "
              "U+4E00-9FFF, U+F900-FAFF, U+FE30-FE4F, U+FF00-FFEF")

# The app's body text pairs a serif with CJK glyphs slightly narrower than
# the Latin size (about 18.8px against 19.5px): "Body CJK" shrinks only the
# CJK range, so lines wrap where the app wraps them. If no local font matches,
# the face is skipped and the plain fallbacks in --serif apply.
_FONT_FACES = f"""
@font-face {{ font-family: "Body CJK"; font-weight: 400; size-adjust: 96.5%; unicode-range: {_CJK_RANGE};
  src: local("Microsoft YaHei"), local("Microsoft YaHei UI"), local("PingFang SC Regular"),
       local("PingFangSC-Regular"), local("Noto Sans CJK SC"), local("Noto Sans CJK SC Regular"),
       local("Source Han Sans SC"), local("Source Han Sans SC Regular"); }}
@font-face {{ font-family: "Body CJK"; font-weight: 700; size-adjust: 96.5%; unicode-range: {_CJK_RANGE};
  src: local("Microsoft YaHei Bold"), local("Microsoft YaHei UI Bold"), local("PingFang SC Semibold"),
       local("PingFangSC-Semibold"), local("Noto Sans CJK SC Bold"), local("Source Han Sans SC Bold"); }}
"""

_CSS = _FONT_FACES + """
:root {
  --bg: #191919; --fg: #efefef; --muted: #9c9c9c; --line: #353535;
  --bubble: #252525; --code-bg: #2a2a2a; --panel: #202020; --panel-line: #2e2e2e;
  --link: #6aabf1; --chip-bg: #242f3b; --add: #32d74b; --del: #f49090; --fail: #f49090;
  --serif: "Anthropic Serif", Georgia, "Body CJK", "Times New Roman", "Microsoft YaHei", "PingFang SC",
           "Noto Sans CJK SC", "Source Han Sans SC", serif;
  --sans: "Anthropic Sans", "Segoe UI", -apple-system, BlinkMacSystemFont, "Helvetica Neue", Arial,
          "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", "Source Han Sans SC", sans-serif;
  --mono: Consolas, "SF Mono", Menlo, "DejaVu Sans Mono", "Microsoft YaHei", "Noto Sans Mono CJK SC", monospace;
  color-scheme: dark;
}
* { box-sizing: border-box; }
html, body { background: var(--bg); }
body { margin: 0; color: var(--fg); font-family: var(--sans); -webkit-font-smoothing: antialiased; }
.topbar { height: 56px; border-bottom: 1px solid var(--line); display: flex; align-items: center;
          gap: 14px; padding: 0 16px; font-size: 18px; }
.topbar .title { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.topbar .dots { color: var(--fg); flex: none; }
.col { max-width: 912px; margin: 0 auto; padding: 38px 24px 120px; }
.started { color: var(--muted); font-size: 15px; margin: 0 0 32px; }

.turn-user { display: flex; flex-direction: column; align-items: flex-end; margin: 0 0 12px; }
.bubble { background: var(--bubble); border-radius: 16px; padding: 14px 19px; max-width: 85%;
          font-size: 18px; line-height: 1.45; overflow-wrap: anywhere; }
.bubble-text { white-space: pre-wrap; }
.bubble-imgs { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 10px; }
.bubble-img { max-height: 120px; max-width: 100%; border-radius: 8px; }
.chip { display: inline; background: var(--chip-bg); color: var(--link); border-radius: 4px; font-size: 1.04em;
        padding: 1px 7px 2px 7px; -webkit-box-decoration-break: clone; box-decoration-break: clone; }
.chip-icon { width: 16px; height: 16px; vertical-align: -2px; margin-right: 6px; }
/* Date and actions appear on hover, as in the app; the row keeps its space. */
.user-meta { display: flex; align-items: center; gap: 12px; margin-top: 16px; color: var(--muted);
             font-size: 13.5px; padding-right: 2px; visibility: hidden; }
.turn-user:hover .user-meta { visibility: visible; }
.user-meta .icon { display: inline-flex; }
.user-meta .icon svg { width: 19px; height: 19px; stroke-width: 1.5; }

/* The app keeps assistant output narrower than the user bubble. */
.md, .tools { padding-right: min(56px, 6%); }
.md { font-family: var(--serif); font-size: 19.5px; line-height: 1.385; margin: 0 0 21px;
      font-variant-numeric: lining-nums; overflow-wrap: anywhere; }
.md > :first-child { margin-top: 0; }
.md > :last-child { margin-bottom: 0; }
.md p { margin: 0 0 .9em; }
.md h1, .md h2, .md h3, .md h4, .md h5, .md h6 { font-weight: 700; line-height: 1.4; margin: 1.4em 0 .4em; }
.md h1 { font-size: 1.15em; } .md h2, .md h3, .md h4, .md h5, .md h6 { font-size: 1em; }
.md strong { font-weight: 700; }
.md ul, .md ol { margin: .3em 0 .9em; padding-left: 1.9em; }
.md li { margin: .3em 0; padding-left: .25em; line-height: 1.31; }
.md li > ul, .md li > ol { margin: .25em 0; }
.md ul ul { list-style-type: circle; }
.md ul ul ul { list-style-type: square; }
.md code { font-family: var(--mono); font-size: .9em; background: var(--code-bg); border-radius: 5px;
           padding: .1em .35em; }
.md pre.code { background: var(--panel); border: 1px solid var(--panel-line); border-radius: 10px;
               padding: 12px 14px; margin: 0 0 1em; overflow-x: auto; font-size: 13.5px; line-height: 1.5; }
.md pre.code code { background: none; padding: 0; font-size: inherit; border-radius: 0; }
.md a, .md .a { color: var(--link); text-decoration: underline; text-underline-offset: 3px;
                text-decoration-thickness: 1px; }
.md blockquote { margin: 0 0 1em; padding: 0 0 0 14px; border-left: 3px solid #444; color: #cfcfcf; }
.md hr { border: 0; border-top: 1px solid var(--line); margin: 1.4em 0; }
.md .table-wrap { overflow-x: auto; margin: 0 0 1em; }
.md table { border-collapse: collapse; font-size: 15px; line-height: 1.5; }
.md th, .md td { border: 1px solid #3a3a3a; padding: 6px 11px; vertical-align: top; }
.md th { background: var(--panel); font-weight: 700; }
.md .img-alt { color: var(--muted); }

.tools { margin: 0 0 21px; color: var(--muted); font-size: 18.5px; }
.tools summary { list-style: none; cursor: pointer; display: flex; align-items: center; gap: 7px;
                 line-height: 27px; min-height: 27px; }
.tools summary::-webkit-details-marker { display: none; }
.tools summary:hover .sum-text { color: #c4c4c4; }
.tools .fname { color: var(--fg); margin-left: 5px; }
.tools .sum-add { color: var(--add); margin-left: 2px; }
.tools .sum-del { color: var(--del); }
.tools .chev { flex: none; width: 15px; height: 15px; transition: transform .15s; }
.tools[open] .chev { transform: rotate(90deg); }
.thumbs { margin-left: auto; display: flex; align-items: center; gap: 8px; padding-left: 12px; }
.thumb-more { margin-right: 4px; }
.thumb { height: 27px; width: auto; max-width: 64px; object-fit: cover; border-radius: 4px; background: #f0f0f0; }
.calls { margin: 10px 0 4px; display: flex; flex-direction: column; gap: 10px; }
.call { border-left: 2px solid var(--panel-line); padding-left: 12px; }
.call.err { border-left-color: #6b3a3a; }
.call-head { display: flex; gap: 10px; align-items: baseline; font-size: 14px; }
.call-tag { color: var(--fg); flex: none; }
.call-title { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
.call-fail { color: var(--fail); flex: none; }
.call-body { margin: 6px 0 0; background: var(--panel); border: 1px solid var(--panel-line);
             border-radius: 8px; padding: 9px 12px; font-family: var(--mono); font-size: 12.5px;
             line-height: 1.5; color: #d6d6d6; max-height: 360px; overflow: auto; white-space: pre-wrap;
             overflow-wrap: anywhere; }
.call-body.diff span { display: block; }
.d-add { color: #7ee787; background: rgba(46, 160, 67, .12); }
.d-del { color: #ffa198; background: rgba(248, 81, 73, .12); }
.d-hunk { color: #8b949e; }
.call-imgs { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
.call-img { max-height: 220px; max-width: 100%; border-radius: 6px; background: #f0f0f0; }

.note { color: var(--muted); font-size: 14.5px; margin: 0 0 24px; }
.divider { display: flex; align-items: center; gap: 12px; color: var(--muted); font-size: 13.5px; margin: 8px 0 28px; }
.divider::before, .divider::after { content: ""; flex: 1; border-top: 1px solid var(--line); }
"""


def build_items(parser, branch_filter: Optional[int] = None) -> Tuple[List[Item], Dict[str, str]]:
    """The page as a list of items plus {"title", "cwd"}. Callers may cut or
    edit the items (keep a few turns, reword a reply) before render_page()."""
    if parser.format == "claude":
        return _claude_items(parser, branch_filter)
    return _generic_items(parser, branch_filter)


def render_page(items: List[Item], meta: Dict[str, str], expand: bool = False) -> str:
    title = meta.get("title") or ""
    if not title:
        first = next((it for it in items if it["kind"] == "user" and it.get("text")), None)
        title = first["text"].strip().split("\n")[0][:60] if first else "Session"
    cwd = meta.get("cwd") or ""

    body = "\n".join(_render_item(it, expand) for it in items)
    started = (f'<div class="started">Started on this computer &middot; {_esc(_basename(cwd))}</div>'
               if cwd else "")
    return (
        "<!doctype html>\n<html lang=\"zh-CN\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        f"<title>{_esc(title)}</title>\n<style>{_CSS}</style>\n</head>\n<body>\n"
        f'<header class="topbar"><span class="title">{_esc(title)}</span>{_ICON_DOTS}</header>\n'
        f'<main class="col">\n{started}\n{body}\n</main>\n</body>\n</html>\n'
    )


def export_html(parser, out_file: str, branch_filter: Optional[int] = None, expand: bool = False) -> None:
    items, meta = build_items(parser, branch_filter)
    page = render_page(items, meta, expand)
    out_p = Path(out_file)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    with open(out_p, "w", encoding="utf-8", newline="\n") as f:
        f.write(page)

    n_user = sum(1 for it in items if it["kind"] == "user")
    n_text = sum(1 for it in items if it["kind"] == "text")
    n_groups = sum(1 for it in items if it["kind"] == "tools")
    print(f"Exported HTML transcript to: {out_file}")
    print(f"  {n_user} prompts, {n_text} replies, {n_groups} tool groups, {len(page) // 1024} KB")
