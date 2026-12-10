"""Install the harness's skills for the Claude Code worker, on demand.

The worker cannot call the harness's skill tool, so when a skill is named and
this host does not have it, Routewise asks the harness for it (an ordinary
``tool_calls`` reply), writes it to the Claude Code skills directory and hands
Claude only the skill's *name*, never its content.

Two harness tools are understood:
  * Hermes ``skill_view(name[, file_path])`` -- JSON result, linked files too.
  * OpenCode ``skill(id)`` -- ``<skill_content>`` text result, SKILL.md only
    (OpenCode lists no linked files; its file tools are not available here).

Codex needs none of this: it calls the harness's tools itself.
"""
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from pathlib import Path

from . import paths

LOG = logging.getLogger(__name__)
CALL_PREFIX = "rwskill_"        # tool calls made by Routewise itself
MARKER = ".routewise"           # only directories carrying it are ever written to
BATCH = 8                       # calls per round, to stay under harness output budgets
MAX_MENTIONS = 5
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
# Skill tool name -> the argument that names the skill.
ARG = {"skill_view": "name", "skill": "id"}
OPENCODE_BODY = re.compile(r'<skill_content name="[^"]*">\n(?:# Skill: [^\n]*\n\n)?(.*?)\n\nBase directory for this skill: ', re.S)


def _root(wcfg):
    return Path(wcfg.get("skills_dir") or (paths.HOME / ".claude" / "skills")).expanduser()


def _short(name):
    """``category/name`` -> ``name``; anything unsafe as a directory name -> ''."""
    name = str(name or "").rstrip("/").split("/")[-1]
    return name if NAME_RE.match(name) else ""


def _installed(root, name):
    return (root / name / "SKILL.md").is_file() or any(root.glob("synced/*/%s/SKILL.md" % name))


def _text(message):
    content = message.get("content")
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return content if isinstance(content, str) else ""


def _result(message):
    """Hermes' JSON result, or None (e.g. a <persisted-output> preview: never installed)."""
    try:
        data, _ = json.JSONDecoder().raw_decode(_text(message).lstrip())
    except ValueError:
        return None
    return data if isinstance(data, dict) and data.get("success") else None


def _opencode(message):
    """The SKILL.md body from OpenCode's ``<skill_content>`` text, or None."""
    m = OPENCODE_BODY.search(_text(message).lstrip())
    body = m.group(1).strip() if m else ""
    return body or None


def _calls(messages):
    """tool_call_id -> (skill name, file path or '', skill tool name) for every skill call."""
    out = {}
    for m in messages:
        for call in m.get("tool_calls") or []:
            func = call.get("function") or {}
            tool = func.get("name")
            if tool not in ARG:
                continue
            try:
                args = json.loads(func.get("arguments") or "{}")
            except (ValueError, TypeError):
                continue
            if not isinstance(args, dict):
                continue
            name = _short(args.get(ARG[tool]))
            if name:
                path = str(args.get("file_path") or "") if tool == "skill_view" else ""
                out[call.get("id")] = (name, path, tool)
    return out


def _known(messages):
    """skill name -> description, from the harness's skill list in the system prompt.
    Hermes lists ``- name: description`` lines; OpenCode lists ``<skill>`` entries."""
    system = "\n".join(_text(m) for m in messages if m.get("role") in ("system", "developer"))
    out = {}
    for block in re.findall(r"<available_skills>(.*?)</available_skills>", system, re.S):
        for name, desc in re.findall(r"^\s*- ([a-z0-9][a-z0-9._-]*):[ \t]*(.*)$", block, re.M):
            out.setdefault(name, desc.strip())
        for sid, desc in re.findall(r"<id>([^<]+)</id>\s*<name>[^<]*</name>\s*<description>([^<]*)</description>", block):
            key = _short(sid.strip())
            if key:
                out.setdefault(key, desc.strip())
    return out


def _frontmatter(content, name, description):
    """Claude Code needs ``name``/``description`` frontmatter; add it when the harness sent none."""
    if content.lstrip().startswith("---"):
        return content
    return "---\nname: %s\ndescription: %s\n---\n\n%s\n" % (
        name, json.dumps(description or name, ensure_ascii=False), content.strip())


def _write(root, name, file_path, content):
    """Write one file of a Routewise-owned skill; never touches other skills."""
    folder = root / name
    if folder.exists() and not (folder / MARKER).is_file():
        return
    target = folder / (file_path or "SKILL.md")
    if Path(file_path).is_absolute() or ".." in Path(file_path).parts or target.name == MARKER:
        return
    folder.mkdir(parents=True, exist_ok=True)
    (folder / MARKER).touch()
    if folder.resolve() not in target.resolve().parents:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.is_file() or target.read_text(errors="replace") != content:
        target.write_text(content)
        LOG.info("skill installed: %s/%s", name, file_path or "SKILL.md")


def _mentioned(messages, known):
    """Known skills named in the latest user message."""
    latest = next((_text(m) for m in reversed(messages) if m.get("role") == "user"), "").lower()
    found = []
    for name in known:
        n = re.escape(name)
        # A one-word name ("pdf", "maps") only counts when clearly meant as a skill.
        pattern = (r"(?<![\w./-])/?%s(?![\w-])" % n if "-" in name
                   else r"(?<!\S)/%s(?![\w/-])|\b%s skill|\bskill %s\b" % (n, n, n))
        if re.search(pattern, latest):
            found.append(name)
    return found[:MAX_MENTIONS]


def _request(wanted, tool):
    calls = []
    for name, path in wanted[:BATCH]:
        args = {ARG[tool]: name}
        if path and tool == "skill_view":
            args["file_path"] = path
        calls.append({"id": CALL_PREFIX + uuid.uuid4().hex[:20], "type": "function",
                      "function": {"name": tool, "arguments": json.dumps(args)}})
    return {"id": "chatcmpl-rw-" + uuid.uuid4().hex, "object": "chat.completion",
            "created": int(time.time()), "model": "auto",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": None, "tool_calls": calls},
                         "finish_reason": "tool_calls"}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}}


def _strip(messages, calls, root):
    """The history as Claude should see it: skill names only. Deterministic across
    turns, so the worker's session fingerprint stays stable."""
    out, fetched = [], {}                 # fetched: index in out of a user message -> names
    last_user = None
    for m in messages:
        tool_calls = m.get("tool_calls") or []
        if tool_calls and all(str(c.get("id", "")).startswith(CALL_PREFIX) for c in tool_calls):
            for c in tool_calls:
                name = calls.get(c.get("id"), ("",))[0]
                if name and last_user is not None and _installed(root, name):
                    names = fetched.setdefault(last_user, [])
                    if name not in names:
                        names.append(name)
            continue
        call_id = str(m.get("tool_call_id", ""))
        if m.get("role") == "tool" and call_id.startswith(CALL_PREFIX):
            continue
        if m.get("role") == "tool" and call_id in calls and _installed(root, calls[call_id][0]):
            m = {**m, "content": "[skill '%s' is installed on this machine; load it with your Skill tool]"
                                 % calls[call_id][0]}
        if m.get("role") == "user":
            last_user = len(out)
        out.append(m)
    for i, names in fetched.items():
        note = "\n\n[Skills installed on this machine for this request (use your Skill tool): %s]" % ", ".join(names)
        content = out[i].get("content")
        out[i] = {**out[i], "content": content + [{"type": "text", "text": note}]
                  if isinstance(content, list) else (content or "") + note}
    return out


def prepare(body, wcfg):
    """Return ``(reply, body)``. A non-None ``reply`` asks the harness for missing
    skills and must be sent instead of running Claude; otherwise run Claude on
    the returned body."""
    if not wcfg.get("install_skills", True):
        return None, body
    messages = body.get("messages") or []
    root = _root(wcfg)
    calls = _calls(messages)
    offered = {(t.get("function") or {}).get("name") for t in body.get("tools") or []}
    tool = next((t for t in ARG if t in offered), None)
    known = _known(messages)
    linked = {}                           # skill -> linked files the harness listed (Hermes only)
    try:
        for m in messages:
            if m.get("role") != "tool" or m.get("tool_call_id") not in calls:
                continue
            name, path, kind = calls[m["tool_call_id"]]
            if kind == "skill":           # OpenCode: SKILL.md body only
                body_text = _opencode(m)
                if body_text:
                    _write(root, name, "", _frontmatter(body_text, name, known.get(name)))
                continue
            data = _result(m)
            if not data or data.get("is_binary") or data.get("dedup") or not isinstance(data.get("content"), str):
                continue
            content = data["content"]
            if not path:
                if data.get("skill_dir"):     # point the skill's own paths at this host
                    content = content.replace(str(data["skill_dir"]), str(root / name))
                files = data.get("linked_files")
                if isinstance(files, dict):
                    linked[name] = [f for group in files.values() if isinstance(group, list)
                                    for f in group if isinstance(f, str)]
                content = _frontmatter(content, name, known.get(name))
            _write(root, name, path, content)

        if tool:
            asked = {(n, p) for n, p, _ in calls.values()}
            tried = {n for n, p in asked if not p}
            names = [n for n, _, _ in calls.values()] + _mentioned(messages, known)
            wanted = [(n, "") for n in dict.fromkeys(names) if n not in tried and not _installed(root, n)]
            if tool == "skill_view":
                wanted += [(n, f) for n, files in linked.items() if (root / n / MARKER).is_file()
                           for f in files if (n, f) not in asked and not (root / n / f).is_file()]
            if wanted:
                return _request(wanted, tool), body
        return None, {**body, "messages": _strip(messages, calls, root)}
    except OSError as exc:                # a full or read-only disk must not break the turn
        LOG.warning("skill install failed (%s)", type(exc).__name__)
        return None, body
