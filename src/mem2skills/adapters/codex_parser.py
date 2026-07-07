"""Front-end parser for OpenAI Codex CLI rollout logs.

Maps Codex ``rollout-*.jsonl`` session files onto the same session/message/
tool-use schema that the Claude Code extractor populates, so the downstream
pipeline (mining, gating, abstraction) runs unchanged on Codex corpora.

Format (one JSON object per line):
  {"timestamp": ..., "type": "session_meta",  "payload": {"id", "cwd", ...}}
  {"timestamp": ..., "type": "response_item", "payload": {"type": "message" |
      "function_call" | "function_call_output" | "custom_tool_call" |
      "custom_tool_call_output" | "reasoning", ...}}

Like the Claude parser, this uses a two-pass approach: pass one builds the
``call_id -> output`` map, pass two emits rows with redaction applied at the
persistence boundary.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from mem2skills.db.schema import init_database
from mem2skills.privacy.redactor import Redactor, create_redactor

logger = logging.getLogger(__name__)

# Codex tool names that execute shell commands; mapped to the pipeline's
# canonical "Bash" tool so command-signal gating applies unchanged.
SHELL_TOOLS = {"exec_command", "shell", "local_shell_call", "container.exec"}

_EXIT_RE = re.compile(r"Process exited with code (-?\d+)")

# apply_patch inputs are raw patch text; file identities live in the headers.
_PATCH_FILE_RE = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", re.M)

CALL_TYPES = {"function_call", "custom_tool_call"}
OUTPUT_TYPES = {"function_call_output", "custom_tool_call_output"}


def _iter_entries(path: Path):
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                logger.warning("Skipping unparseable line in %s", path.name)


def _message_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for c in content:
            if isinstance(c, dict):
                parts.append(c.get("text") or c.get("content") or "")
            elif isinstance(c, str):
                parts.append(c)
        return "\n".join(p for p in parts if p)
    return ""


def parse_rollout_file(path: Path) -> dict:
    """Parse one rollout file into a session dict with messages and tool uses."""
    # Pass 1: map call_id -> output payload.
    outputs: dict[str, dict] = {}
    for entry in _iter_entries(path):
        if entry.get("type") != "response_item":
            continue
        payload = entry.get("payload") or {}
        if payload.get("type") in OUTPUT_TYPES and payload.get("call_id"):
            outputs[payload["call_id"]] = payload

    session_id = path.stem  # rollout-<ts>-<uuid>
    meta: dict = {}
    messages: list[dict] = []
    tool_uses: list[dict] = []
    seq = 0

    # Pass 2: emit rows in order.
    for entry in _iter_entries(path):
        etype = entry.get("type")
        payload = entry.get("payload") or {}
        ts = entry.get("timestamp")
        if etype == "session_meta":
            meta = payload
            continue
        if etype != "response_item":
            continue
        ptype = payload.get("type")
        if ptype == "message":
            seq += 1
            messages.append({
                "role": payload.get("role", "user"),
                "content": _message_text(payload.get("content")),
                "seq": seq,
                "timestamp": ts,
            })
        elif ptype in CALL_TYPES:
            name = payload.get("name", "unknown")
            raw_args = payload.get("arguments") or payload.get("input") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except (json.JSONDecodeError, TypeError):
                args = {"raw": str(raw_args)[:2000]}

            out_payload = outputs.get(payload.get("call_id", ""), {})
            output = out_payload.get("output")
            if isinstance(output, dict):
                output = json.dumps(output)
            output = (output or "")[:4000]

            exit_code = None
            m = _EXIT_RE.search(output)
            if m:
                exit_code = int(m.group(1))

            success = exit_code == 0 if exit_code is not None else True
            call_id = payload.get("call_id", str(seq))

            if name == "apply_patch":
                # One Edit row per patched file, mirroring Claude's Edit tool
                # so file-association mining sees Codex co-edits.
                patch_text = raw_args if isinstance(raw_args, str) else json.dumps(args)
                paths = _PATCH_FILE_RE.findall(patch_text) or ["unknown"]
                for k, fp in enumerate(paths):
                    seq += 1
                    tool_uses.append({
                        "tool_use_id": f"{session_id}:{call_id}:{k}",
                        "tool_name": "Edit",
                        "input_params": {"file_path": fp.strip()},
                        "output": output,
                        "success": success,
                        "seq": seq,
                        "timestamp": ts,
                    })
                continue

            if name in SHELL_TOOLS:
                tool_name = "Bash"
                cmd = args.get("cmd") or args.get("command") or ""
                if isinstance(cmd, list):
                    cmd = " ".join(str(c) for c in cmd)
                input_params = {"command": cmd}
            else:
                tool_name = name
                input_params = args

            seq += 1
            tool_uses.append({
                "tool_use_id": f"{session_id}:{call_id}",
                "tool_name": tool_name,
                "input_params": input_params,
                "output": output,
                "success": success,
                "seq": seq,
                "timestamp": ts,
            })

    cwd = meta.get("cwd") or ""
    project_name = cwd.replace("/", "-") if cwd else "codex-unknown"
    return {
        "session_id": session_id,
        "project_name": project_name,
        "file_path": str(path),
        "start_time": meta.get("timestamp"),
        "messages": messages,
        "tool_uses": tool_uses,
    }


def extract_codex_sessions(
    sessions_dir: Path,
    db_path: Path,
    redactor: Redactor | None = None,
) -> dict:
    """Parse every rollout file under ``sessions_dir`` into a mem2skills DB.

    Redaction is applied to every persisted string, matching the boundary
    discipline of the Claude Code extractor.
    """
    red = redactor or create_redactor()
    conn = init_database(db_path)
    files = sorted(sessions_dir.rglob("rollout-*.jsonl"))
    n_msgs = n_tools = 0

    for path in files:
        sess = parse_rollout_file(path)
        conn.execute(
            "INSERT OR IGNORE INTO sessions (session_id, project_name, file_path, file_offset)"
            " VALUES (?, ?, ?, 0)",
            (sess["session_id"], red.redact(sess["project_name"]),
             red.redact(sess["file_path"])),
        )
        msg_id_for_seq: dict[int, int] = {}
        for m in sess["messages"]:
            cur = conn.execute(
                "INSERT INTO messages (session_id, role, content, thinking, has_thinking, seq, timestamp)"
                " VALUES (?, ?, ?, NULL, 0, ?, ?)",
                (sess["session_id"], m["role"], red.redact(m["content"]),
                 m["seq"], m["timestamp"]),
            )
            msg_id_for_seq[m["seq"]] = cur.lastrowid or 0
            n_msgs += 1
        for t in sess["tool_uses"]:
            input_json = json.dumps(
                {k: red.redact(v) if isinstance(v, str) else v
                 for k, v in t["input_params"].items()})
            anchor = max((mid for s, mid in msg_id_for_seq.items() if s <= t["seq"]),
                         default=next(iter(msg_id_for_seq.values()), 0))
            conn.execute(
                "INSERT OR IGNORE INTO tool_uses (tool_use_id, session_id, message_id,"
                " tool_name, input_params, output, success, timestamp)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (t["tool_use_id"], sess["session_id"], anchor, t["tool_name"],
                 input_json, red.redact(t["output"]), 1 if t["success"] else 0,
                 t["timestamp"]),
            )
            n_tools += 1
        conn.commit()

    stats = {"sessions": len(files), "messages": n_msgs, "tool_uses": n_tools}
    conn.close()
    logger.info("Codex extraction: %s", stats)
    return stats
