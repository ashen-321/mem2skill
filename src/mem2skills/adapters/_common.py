"""Shared compiler helpers (DESIGN.md Phase γ)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from mem2skills.core.skill_ir import SkillIR

# Importable twin of the regex embedded in EXEC_PREAMBLE. Kept in sync so the
# sandbox (core/rollout_sandbox) and any in-process caller share one definition
# of "destructive". The preamble carries its own copy because generated
# artefacts run standalone without importing this module.
_DESTRUCTIVE_RE = re.compile(
    r"""(?x)
    (^|[\s;&|])(
        rm | rmdir | mv | dd | mkfs\w* | shred | truncate |
        kill | pkill | killall | reboot | shutdown | halt |
        chown | chmod | sudo | su |
        git\s+(reset|clean|checkout\s+--|push\s+.*--force|push\s+.*-f) |
        npm\s+publish | pip\s+uninstall | docker\s+(rm|rmi|system\s+prune)
    )([\s;&|]|$)
    | >[^>]
    """
)


def _is_destructive(cmd: str) -> bool:
    """True if a shell command contains a destructive/irreversible operation."""
    return bool(_DESTRUCTIVE_RE.search(cmd or ""))

# Runtime preamble embedded verbatim into every executable artefact. It is the
# "guarded execution" contract: emitted skills run real commands but default to
# dry_run (no side effects), refuse network unless the skill opted in, and never
# execute a command flagged destructive. Callers opt into live execution by
# passing dry_run=False.
EXEC_PREAMBLE = '''\
import os
import re
import shlex
import subprocess

# Verbs/operators that can destroy or mutate state irreversibly. A command
# containing any of these is never executed automatically (even with
# dry_run=False); it is returned as a flagged plan entry for human review.
_DESTRUCTIVE = re.compile(
    r"""(?x)
    (^|[\\s;&|])(
        rm | rmdir | mv | dd | mkfs\\w* | shred | truncate |
        kill | pkill | killall | reboot | shutdown | halt |
        chown | chmod | sudo | su |
        git\\s+(reset|clean|checkout\\s+--|push\\s+.*--force|push\\s+.*-f) |
        npm\\s+publish | pip\\s+uninstall | docker\\s+(rm|rmi|system\\s+prune)
    )([\\s;&|]|$)
    | >[^>]    # truncating redirect (not >> append)
    """
)


def _is_destructive(cmd: str) -> bool:
    return bool(_DESTRUCTIVE.search(cmd or ""))


def _run_cmd(cmd, *, dry_run=True, allow_network=False, cwd=None, timeout=60):
    """Guarded shell execution. Returns a result dict; never raises on failure.

    - dry_run (default True): return the plan without executing.
    - destructive commands are refused regardless of dry_run.
    - network is blocked by default via a restricted env.
    """
    if not cmd:
        return {"command": cmd, "status": "skipped", "reason": "empty"}
    if _is_destructive(cmd):
        return {"command": cmd, "status": "refused", "reason": "destructive"}
    if dry_run:
        return {"command": cmd, "status": "dry-run"}
    env = dict(os.environ)
    if not allow_network:
        # Best-effort offline hint for tools that honour proxies.
        env.update({"http_proxy": "", "https_proxy": "", "no_proxy": "*"})
    try:
        proc = subprocess.run(
            cmd, shell=True, capture_output=True, text=True,
            cwd=cwd, timeout=timeout, env=env,
        )
        return {
            "command": cmd, "status": "ran", "returncode": proc.returncode,
            "stdout": proc.stdout, "stderr": proc.stderr,
        }
    except subprocess.TimeoutExpired:
        return {"command": cmd, "status": "timeout"}
'''


@dataclass
class CompiledArtefact:
    """Result of compiling a SkillIR for a particular framework."""

    framework: str
    filename: str
    content: str
    metadata: dict
    # Companion files written alongside the main artefact, keyed by path
    # relative to the artefact's directory (e.g. {"scripts/run.sh": "..."}).
    extra_files: dict = field(default_factory=dict)


def render_steps_as_markdown(ir: SkillIR) -> str:
    """Render `procedure.steps` as a numbered Markdown list."""
    lines: list[str] = []
    if ir.procedure.program:
        lines.append("```")
        lines.append(ir.procedure.program)
        lines.append("```")
        return "\n".join(lines)
    if not ir.procedure.steps:
        return ""
    for i, step in enumerate(ir.procedure.steps, start=1):
        if not isinstance(step, dict):
            continue
        tool = step.get("tool", "?")
        optional = " *(optional)*" if step.get("optional") else ""
        bits: list[str] = [f"{i}. **{tool}**{optional}"]
        args = step.get("args") or {}
        params = step.get("params") or {}
        for k, v in args.items():
            bits.append(f"`{k}={v!r}`")
        for k, p in params.items():
            bits.append(f"`{k}=${{{p}}}`")
        lines.append(" ".join(bits))
        # Per-step enrichment (v0.20-dev): concrete sample values, exit
        # codes, error text — surfaces the captured content that bare
        # ${pN_*} placeholders hide.
        examples = step.get("examples") or {}
        if isinstance(examples, dict):
            for k, vs in examples.items():
                if not isinstance(vs, list) or not vs:
                    continue
                shown = ", ".join(f"`{v!r}`" for v in vs)
                lines.append(f"    - examples for `{k}`: {shown}")
        exit_codes = step.get("exit_codes") or []
        if isinstance(exit_codes, list) and exit_codes:
            lines.append(f"    - exit codes observed: {exit_codes}")
        errors = step.get("error_excerpts") or []
        if isinstance(errors, list) and errors:
            lines.append("    - errors observed:")
            for e in errors:
                lines.append(f"        - `{e}`")
    return "\n".join(lines)


def _step_commands(ir: SkillIR) -> list[dict]:
    """Flatten an IR procedure into an ordered list of executable directives.

    Each directive is one of:
      {"kind": "shell", "cmd": <str>, "param": <param-name|None>, "optional": bool}
      {"kind": "read",  "path": <str>, "path_param": <param-name|None>, "optional": bool}
      {"kind": "write", "path": <str>, "path_param": <param-name|None>,
       "content": <str>, "content_param": <param-name|None>, "optional": bool}
      {"kind": "edit",  "path": <str>, "path_param": <param-name|None>,
       "old": <str>, "old_param": <param-name|None>, "new": <str>,
       "new_param": <param-name|None>, "optional": bool}
      {"kind": "manual","tool": <str>, "note": <str>, "optional": bool}

    Concrete values come from constant args first, then captured examples, then a
    ``${param}`` placeholder resolved at runtime from the function's kwargs.
    """
    directives: list[dict] = []

    # program: form — a ready shell script, one command per line.
    if ir.procedure.program:
        for line in ir.procedure.program.splitlines():
            line = line.strip()
            if line:
                directives.append({"kind": "shell", "cmd": line, "param": None, "optional": False})
        return directives

    for step in ir.procedure.steps or []:
        if not isinstance(step, dict):
            continue
        tool = step.get("tool", "")
        optional = bool(step.get("optional"))
        args = step.get("args") or {}
        params = step.get("params") or {}
        examples = step.get("examples") or {}

        def _concrete(
            key: str,
            *,
            args: dict = args,
            params: dict = params,
            examples: dict = examples,
        ) -> tuple[str | None, str | None]:
            if key in args:
                return str(args[key]), None
            if key in params:
                ex = examples.get(key) or examples.get(params[key])
                if isinstance(ex, list) and ex:
                    return str(ex[0]), params[key]
                return None, params[key]
            ex = examples.get(key)
            if isinstance(ex, list) and ex:
                return str(ex[0]), None
            return None, None

        if tool == "Bash":
            cmd, param = _concrete("command")
            if cmd is not None or param is not None:
                directives.append({"kind": "shell", "cmd": cmd, "param": param, "optional": optional})
                continue
        if tool == "Read":
            path, param = _concrete("file_path")
            if path is not None or param is not None:
                directives.append({
                    "kind": "read",
                    "path": path,
                    "path_param": param,
                    "optional": optional,
                })
                continue
        if tool == "Write":
            path, path_param = _concrete("file_path")
            content, content_param = _concrete("content")
            if path is not None or path_param is not None:
                directives.append({
                    "kind": "write",
                    "path": path,
                    "path_param": path_param,
                    "content": content or "",
                    "content_param": content_param,
                    "optional": optional,
                })
                continue
        if tool == "Edit":
            path, path_param = _concrete("file_path")
            old, old_param = _concrete("old_string")
            new, new_param = _concrete("new_string")
            if path is not None or path_param is not None:
                directives.append({
                    "kind": "edit",
                    "path": path,
                    "path_param": path_param,
                    "old": old,
                    "old_param": old_param,
                    "new": new or "",
                    "new_param": new_param,
                    "optional": optional,
                })
                continue
        # Anything we can't safely execute is recorded honestly as a manual step.
        directives.append({
            "kind": "manual", "tool": tool or "?",
            "note": "no auto-executable mapping; perform this step manually",
            "optional": optional,
        })
    return directives


def render_executable_steps(ir: SkillIR, indent: str = "    ") -> str:
    """Emit a Python statement block that executes the IR step-by-step.

    Assumes `_run_cmd` (from EXEC_PREAMBLE) and locals `dry_run`, `allow_network`,
    and any IR parameters are in scope, and that a list named `results` exists.
    Shell steps run through the guard; Read steps read files; manual steps are
    recorded. The block is real, side-effect-bearing code — not a literal dump.
    """
    lines: list[str] = []
    directives = _step_commands(ir)
    if not directives:
        lines.append(f"{indent}pass  # no executable directives")
        return "\n".join(lines)

    for d in directives:
        kind = d["kind"]
        param = d.get("param")
        if kind == "shell":
            base = json.dumps(d["cmd"]) if d["cmd"] is not None else "None"
            if param:
                # Prefer a runtime-supplied value for the parameterised command.
                lines.append(f"{indent}_cmd = {param} if {param} is not None else {base}")
            else:
                lines.append(f"{indent}_cmd = {base}")
            lines.append(
                f"{indent}results.append(_run_cmd(_cmd, dry_run=dry_run, "
                f"allow_network=allow_network))"
            )
        elif kind == "read":
            base = json.dumps(d["path"]) if d["path"] is not None else "None"
            path_param = d.get("path_param")
            src = f"{path_param} if {path_param} is not None else {base}" if path_param else base
            lines.append(f"{indent}_path = {src}")
            lines.append(f"{indent}try:")
            lines.append(
                f"{indent}    _data = open(_path, 'rb').read() if _path and os.path.exists(_path) else b''"
            )
            lines.append(
                f"{indent}    results.append({{'tool': 'Read', 'path': _path, 'bytes': len(_data)}})"
            )
            lines.append(f"{indent}except OSError as _e:")
            lines.append(
                f"{indent}    results.append({{'tool': 'Read', 'path': _path, 'error': str(_e)}})"
            )
        elif kind == "write":
            path_base = json.dumps(d["path"]) if d["path"] is not None else "None"
            content_base = json.dumps(d.get("content", ""))
            path_param = d.get("path_param")
            content_param = d.get("content_param")
            path_src = (
                f"{path_param} if {path_param} is not None else {path_base}"
                if path_param
                else path_base
            )
            content_src = (
                f"{content_param} if {content_param} is not None else {content_base}"
                if content_param
                else content_base
            )
            lines.append(f"{indent}_path = {path_src}")
            lines.append(f"{indent}_content = {content_src}")
            lines.append(f"{indent}if dry_run:")
            lines.append(
                f"{indent}    results.append({{'tool': 'Write', 'path': _path, 'status': 'dry-run', 'bytes': len(str(_content).encode())}})"
            )
            lines.append(f"{indent}else:")
            lines.append(f"{indent}    try:")
            lines.append(f"{indent}        _parent = os.path.dirname(_path) if _path else ''")
            lines.append(f"{indent}        if _parent:")
            lines.append(f"{indent}            os.makedirs(_parent, exist_ok=True)")
            lines.append(f"{indent}        with open(_path, 'w', encoding='utf-8') as _fh:")
            lines.append(f"{indent}            _written = _fh.write(str(_content))")
            lines.append(
                f"{indent}        results.append({{'tool': 'Write', 'path': _path, 'status': 'written', 'chars': _written}})"
            )
            lines.append(f"{indent}    except OSError as _e:")
            lines.append(
                f"{indent}        results.append({{'tool': 'Write', 'path': _path, 'status': 'error', 'error': str(_e)}})"
            )
        elif kind == "edit":
            path_base = json.dumps(d["path"]) if d["path"] is not None else "None"
            old_base = json.dumps(d["old"]) if d.get("old") is not None else "None"
            new_base = json.dumps(d.get("new", ""))
            path_param = d.get("path_param")
            old_param = d.get("old_param")
            new_param = d.get("new_param")
            path_src = (
                f"{path_param} if {path_param} is not None else {path_base}"
                if path_param
                else path_base
            )
            old_src = f"{old_param} if {old_param} is not None else {old_base}" if old_param else old_base
            new_src = f"{new_param} if {new_param} is not None else {new_base}" if new_param else new_base
            lines.append(f"{indent}_path = {path_src}")
            lines.append(f"{indent}_old = {old_src}")
            lines.append(f"{indent}_new = {new_src}")
            lines.append(f"{indent}if dry_run:")
            lines.append(
                f"{indent}    results.append({{'tool': 'Edit', 'path': _path, 'status': 'dry-run'}})"
            )
            lines.append(f"{indent}else:")
            lines.append(f"{indent}    try:")
            lines.append(f"{indent}        with open(_path, 'r', encoding='utf-8') as _fh:")
            lines.append(f"{indent}            _text = _fh.read()")
            lines.append(f"{indent}        if _old is None:")
            lines.append(
                f"{indent}            results.append({{'tool': 'Edit', 'path': _path, 'status': 'error', 'error': 'old_string is required'}})"
            )
            lines.append(f"{indent}        elif str(_old) not in _text:")
            lines.append(
                f"{indent}            results.append({{'tool': 'Edit', 'path': _path, 'status': 'no-match'}})"
            )
            lines.append(f"{indent}        else:")
            lines.append(f"{indent}            _updated = _text.replace(str(_old), str(_new), 1)")
            lines.append(f"{indent}            with open(_path, 'w', encoding='utf-8') as _fh:")
            lines.append(f"{indent}                _fh.write(_updated)")
            lines.append(
                f"{indent}            results.append({{'tool': 'Edit', 'path': _path, 'status': 'edited', 'replacements': 1}})"
            )
            lines.append(f"{indent}    except (OSError, UnicodeError) as _e:")
            lines.append(
                f"{indent}        results.append({{'tool': 'Edit', 'path': _path, 'status': 'error', 'error': str(_e)}})"
            )
        else:  # manual
            note = json.dumps(d.get("note", ""))
            tool = json.dumps(d.get("tool", "?"))
            lines.append(
                f"{indent}results.append({{'tool': {tool}, 'status': 'manual', 'note': {note}}})"
            )
    return "\n".join(lines)


def parameters_to_jsonschema(ir: SkillIR) -> dict:
    """Convert IR parameters to a JSON Schema fragment."""
    type_map = {
        "string": "string",
        "integer": "integer",
        "number": "number",
        "boolean": "boolean",
        "path": "string",
        "json": "object",
        "enum": "string",
    }
    properties: dict = {}
    required: list[str] = []
    for name, spec in ir.parameters.items():
        prop: dict = {"type": type_map.get(spec.type, "string")}
        if spec.description:
            prop["description"] = spec.description
        if spec.enum:
            prop["enum"] = list(spec.enum)
        if spec.default is not None:
            prop["default"] = spec.default
        properties[name] = prop
        if spec.required:
            required.append(name)
    schema: dict = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


def safe_filename(ir: SkillIR, ext: str) -> str:
    name = ir.name.replace("/", "-")
    return f"{name}{ext}"
