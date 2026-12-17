"""Obsidian vault adapter — knowledge-graph export + local-instance client.

Two integration surfaces (docs/obsidian_integration.md):

1. **Vault export** (`ObsidianVaultExporter`, `m2s obsidian sync`): renders
   memory entries, patterns, skills, and Skill IRs from mem2skills.db into a
   folder of wikilinked Markdown notes. Obsidian derives the knowledge graph
   from the ``[[wikilinks]]``; no plugin is required (plain file I/O).
2. **Local REST API client** (`ObsidianRestClient`): optional transport that
   talks to a *running* Obsidian instance via the community "Local REST API"
   plugin (PUT /vault/{path}, POST /open/{path}, GET /). Falls back to the
   ``obsidian://`` URI scheme for opening notes when REST is unavailable.

The vault is a persistence boundary: every string written into it passes
through the Redactor (redact at *every* write path; see
docs/obsidian_integration.md §5).

There is also a compiler-contract entry point (`compile`/`validate`) so
``m2s compile --framework obsidian`` emits one vault-ready note per Skill IR.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from mem2skills.adapters._common import CompiledArtefact, render_steps_as_markdown, safe_filename
from mem2skills.core.skill_ir import SkillIR
from mem2skills.privacy.redactor import Redactor

FRAMEWORK = "obsidian"

MANAGED_MARKER = "<!-- managed by mem2skills; edits will be overwritten on sync -->"

# Characters Obsidian forbids in note names, plus link-breaking ones.
_UNSAFE_NOTE_CHARS = re.compile(r"[\\/:#^\[\]|?*<>\"\n\r\t]+")

# ``[[target]]`` or ``[[target|alias]]`` — the graph's edge syntax.
_WIKILINK = re.compile(r"\[\[([^\]|]+)(?:\|[^\]]*)?\]\]")


def note_title(raw: str, max_len: int = 80) -> str:
    """Normalise free text into a safe Obsidian note title (no extension)."""
    title = _UNSAFE_NOTE_CHARS.sub(" ", raw or "").strip()
    title = re.sub(r"\s+", " ", title)
    if len(title) > max_len:
        title = title[:max_len].rstrip()
    return title or "untitled"


def _steps(raw: str | None) -> list[str]:
    """Split the pipe-delimited `patterns.tool_sequence` column into its steps."""
    return [step.strip() for step in (raw or "").split("|") if step.strip()]


def wikilink(vault_path: str, alias: str | None = None) -> str:
    """Render a vault-absolute wikilink, aliased for readable graph labels.

    Alias text is scrubbed of link-breaking characters — redaction can inject
    ``[REDACTED]`` into names, and a ``]`` inside the alias terminates the
    link early.
    """
    if alias:
        alias = re.sub(r"[\[\]|\n\r]+", " ", alias).strip()
    if alias and alias != vault_path:
        return f"[[{vault_path}|{alias}]]"
    return f"[[{vault_path}]]"


@dataclass
class VaultNote:
    """One Markdown note destined for the vault.

    ``path`` is vault-relative, without the ``.md`` extension (matches how
    Obsidian addresses notes in wikilinks and in the REST /vault/ API).
    """

    path: str
    frontmatter: dict[str, Any]
    body: str

    def render(self) -> str:
        fm = yaml.safe_dump(self.frontmatter, sort_keys=True, allow_unicode=True,
                            default_flow_style=False)
        return f"---\n{fm}---\n{MANAGED_MARKER}\n\n{self.body.rstrip()}\n"


@dataclass
class VaultGraph:
    """The note set plus the addressing needed to walk it as a graph.

    ``build_notes`` throws away the identities behind the notes it renders, which
    is fine for syncing and useless for auditing. This carries them: ``node_paths``
    maps ``"<kind>:<id>"`` (``skill:<skill_id>``, ``pattern:<pattern_id>``,
    ``memory:<entry_id>``, ``project:<project_name>``) to the note path, so a
    caller holding a database row can find its node.

    Edges are the ``[[wikilinks]]`` in the rendered bodies, i.e. exactly the edges
    Obsidian would draw.
    """

    notes: list[VaultNote]
    node_paths: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._by_path = {n.path: n for n in self.notes}

    def paths(self) -> set[str]:
        return set(self._by_path)

    def note_by_path(self, path: str) -> VaultNote | None:
        return self._by_path.get(path)

    def kind_of(self, path: str) -> str | None:
        note = self._by_path.get(path)
        return str(note.frontmatter.get("kind")) if note else None

    def links_from(self, path: str) -> list[str]:
        """Wikilink targets in the note at `path` (may include unresolved ones)."""
        note = self._by_path.get(path)
        if note is None:
            return []
        return [m.group(1).strip() for m in _WIKILINK.finditer(note.body)]


@dataclass
class SyncStats:
    written: int = 0
    unchanged: int = 0
    notes: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Compiler contract (m2s compile --framework obsidian)
# ---------------------------------------------------------------------------


def _ir_note_body(ir: SkillIR) -> str:
    parts: list[str] = [f"# {ir.name}", "", ir.description, ""]
    if ir.preconditions:
        parts.append("## Preconditions\n")
        parts.extend(f"- `{c}`" for c in ir.preconditions)
        parts.append("")
    if ir.parameters:
        parts.append("## Parameters\n")
        for name, spec in ir.parameters.items():
            req = " (required)" if spec.required else ""
            parts.append(f"- `{name}` ({spec.type}){req}")
        parts.append("")
    parts.append("## Procedure\n")
    parts.append(render_steps_as_markdown(ir))
    parts.append("")
    parts.append("## Provenance\n")
    parts.append(f"- induction: `{ir.provenance.induction_method}`"
                 f" (confidence {ir.provenance.confidence:.2f})")
    for ep in ir.provenance.source_episodes:
        parts.append(f"- episode `{ep}`")
    return "\n".join(parts)


def compile(ir: SkillIR) -> CompiledArtefact:
    """Emit one vault-ready note for a Skill IR."""
    ir.validate()
    frontmatter: dict[str, Any] = {
        "kind": "skill-ir",
        "description": ir.description,
        "tags": ["mem2skills/skill-ir"],
        "requires_network": ir.requires_network,
    }
    if ir.metadata.get("intent_cluster"):
        frontmatter["intent_cluster"] = ir.metadata["intent_cluster"]
    note = VaultNote(path=ir.name, frontmatter=frontmatter, body=_ir_note_body(ir))
    return CompiledArtefact(
        framework=FRAMEWORK,
        filename=safe_filename(ir, ".md"),
        content=note.render(),
        metadata={"vault_path": ir.name},
    )


def validate(artefact: CompiledArtefact) -> bool:
    if not artefact.content.startswith("---\n"):
        return False
    try:
        _, fm, body = artefact.content.split("---\n", 2)
        meta = yaml.safe_load(fm)
    except (ValueError, yaml.YAMLError):
        return False
    if not isinstance(meta, dict) or meta.get("kind") != "skill-ir":
        return False
    return "## Procedure" in body


# ---------------------------------------------------------------------------
# Knowledge-graph vault export
# ---------------------------------------------------------------------------


class ObsidianVaultExporter:
    """Render the mem2skills corpus as a wikilinked note graph.

    All queries tolerate a partially-populated database (fresh installs have
    empty tables). Every string that reaches a note passes through the
    Redactor: paths are anonymized first (teaching the redactor usernames),
    then secrets and learned usernames are scrubbed.
    """

    def __init__(self, conn: sqlite3.Connection, redactor: Redactor,
                 folder: str = "mem2skills"):
        self.conn = conn
        self.redactor = redactor
        self.folder = folder.strip("/") or "mem2skills"

    # -- redaction boundary -------------------------------------------------

    def _clean(self, text: str | None) -> str:
        if not text:
            return ""
        anonymized = self.redactor.anonymize_path(text)
        return self.redactor.redact(anonymized) or ""

    def _clean_fm(self, value: Any) -> Any:
        """Redact frontmatter values (strings and lists of strings)."""
        if isinstance(value, str):
            return self._clean(value)
        if isinstance(value, list):
            return [self._clean_fm(v) for v in value]
        return value

    # -- naming -------------------------------------------------------------

    def _slug(self, raw: str, max_len: int = 60) -> str:
        s = re.sub(r"[^a-z0-9]+", "-", (raw or "").lower()).strip("-")
        return (s[:max_len].rstrip("-")) or "untitled"

    def _vpath(self, section: str, name: str) -> str:
        return f"{self.folder}/{section}/{name}"

    def _skill_note_name(self, skill_name: str) -> str:
        """Sanitize a skill name into a single vault path segment.

        Registry skill names can be raw absolute paths (legacy synthesizer
        output); slashes would nest note paths and usernames would leak into
        filenames. When sanitization alters the name, a hash8 of the raw name
        keeps distinct skills distinct.
        """
        safe = self._slug(self._clean(skill_name))
        if safe != skill_name:
            safe = f"{safe}-{hashlib.sha256(skill_name.encode()).hexdigest()[:8]}"
        return safe

    def _prime_username(self, project_name: str) -> None:
        """Teach the redactor usernames hidden in flattened project dirs.

        Claude project dirs flatten absolute paths ("/home/al/x" →
        "-home-al-x"), which anonymize_path's /home/<user> regex cannot see.
        Reconstructing the slashes lets the redactor learn the username so
        scrub_username_text catches it everywhere else.
        """
        if project_name.startswith(("-home-", "-Users-")):
            self.redactor.anonymize_path("/" + project_name.lstrip("-").replace("-", "/"))

    def _project_path(self, project: str) -> str:
        title = note_title(self._clean(project))
        # Redaction can collapse distinct project names into one title
        # (e.g. "- REDACTED"); a hash of the raw name keeps hub notes unique
        # without leaking it (same hash8 convention as user-/proj- anonymization).
        if title != note_title(project):
            digest = hashlib.sha256(project.encode()).hexdigest()[:8]
            title = f"{title}-{digest}"
        return self._vpath("Projects", title)

    # -- queries ------------------------------------------------------------

    def _rows(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        cur = self.conn.execute(sql, params)
        cur.row_factory = sqlite3.Row  # type: ignore[assignment]
        return cur.fetchall()

    def build_notes(self) -> list[VaultNote]:
        """Assemble the full note set (index, projects, memories, patterns, skills)."""
        return self.build_graph().notes

    def build_graph(self) -> VaultGraph:
        """Assemble the note set together with its node addressing.

        Same rendering as `build_notes`; additionally records which note each
        database row became, so the graph can be walked by callers that start
        from a row (see `core.graph_audit`).
        """
        notes: list[VaultNote] = []
        node_paths: dict[str, str] = {}
        projects: set[str] = set()

        memory_rows = self._rows(
            "SELECT entry_id, project_name, topic, entry_type, content, content_hash,"
            "       promoted_to_pattern_id, first_seen, last_seen "
            "FROM memory_entries ORDER BY entry_id"
        )
        pattern_rows = self._rows(
            "SELECT pattern_id, pattern_type, name, description, frequency, score,"
            "       status, source_type, first_seen, last_seen, tool_sequence "
            "FROM patterns ORDER BY pattern_id"
        )
        skill_rows = self._rows(
            "SELECT skill_id, skill_name, display_name, pattern_id, state, tier,"
            "       score, frequency, description, source_projects "
            "FROM skills ORDER BY skill_name"
        )
        ir_rows = self._rows(
            "SELECT skill_id, MAX(version) AS version, ir_yaml, intent_cluster, status "
            "FROM skill_ir GROUP BY skill_id ORDER BY skill_id"
        )
        transition_rows = self._rows(
            "SELECT skill_id, from_state, to_state, reason, transitioned_at "
            "FROM skill_transitions ORDER BY transition_id"
        )

        # Pass 1 — teach the redactor every username before any note is
        # rendered (episode_writer's two-pass design): project names may be
        # flattened absolute paths, and free text learns via anonymize_path.
        for row in memory_rows:
            self._prime_username(row["project_name"])
            self.redactor.anonymize_path(row["content"] or "")
        for row in skill_rows:
            try:
                for proj in json.loads(row["source_projects"] or "[]"):
                    self._prime_username(proj)
            except json.JSONDecodeError:
                pass
            self.redactor.anonymize_path(row["skill_name"] or "")
        for row in pattern_rows:
            self.redactor.anonymize_path(row["description"] or "")

        pattern_paths: dict[str, str] = {}
        for row in pattern_rows:
            raw_title = row["name"] or row["description"][:60] or row["pattern_id"]
            title = self._slug(self._clean(raw_title))
            pattern_paths[row["pattern_id"]] = self._vpath(
                "Patterns", f"{title}-{row['pattern_id'][:8]}"
            )
            node_paths[f"pattern:{row['pattern_id']}"] = pattern_paths[row["pattern_id"]]

        # Memories -----------------------------------------------------------
        memory_paths: list[str] = []
        pattern_memories: dict[str, list[str]] = {}
        project_memories: dict[str, list[str]] = {}
        for row in memory_rows:
            projects.add(row["project_name"])
            first_line = (row["content"] or "").lstrip("# ").splitlines()[0] if row["content"] else ""
            name = f"{self._slug(first_line or row['entry_type'])}-{(row['content_hash'] or '')[:8]}"
            path = self._vpath("Memories", name)
            memory_paths.append(path)
            node_paths[f"memory:{row['entry_id']}"] = path
            project_memories.setdefault(row["project_name"], []).append(path)

            links = [wikilink(self._project_path(row["project_name"]),
                              self._clean(row["project_name"]))]
            if row["promoted_to_pattern_id"] in pattern_paths:
                ppath = pattern_paths[row["promoted_to_pattern_id"]]
                links.append(wikilink(ppath, ppath.rsplit("/", 1)[-1]))
                pattern_memories.setdefault(row["promoted_to_pattern_id"], []).append(path)

            fm = {
                "kind": "memory",
                "entry_type": row["entry_type"],
                "project": self._clean(row["project_name"]),
                "topic": self._clean(row["topic"]) or None,
                "first_seen": row["first_seen"],
                "last_seen": row["last_seen"],
                "tags": ["mem2skills/memory", f"mem2skills/{row['entry_type']}"],
            }
            body = self._clean(row["content"]) + "\n\n## Links\n" + \
                "\n".join(f"- {link}" for link in links)
            notes.append(VaultNote(path, {k: self._clean_fm(v) if k != "tags" else v
                                          for k, v in fm.items() if v is not None}, body))

        # Patterns -----------------------------------------------------------
        skillnames_by_pattern: dict[str, list[str]] = {}
        for row in skill_rows:
            if row["pattern_id"]:
                skillnames_by_pattern.setdefault(row["pattern_id"], []).append(
                    self._skill_note_name(row["skill_name"])
                )

        for row in pattern_rows:
            path = pattern_paths[row["pattern_id"]]
            links = [wikilink(m, m.rsplit("/", 1)[-1])
                     for m in pattern_memories.get(row["pattern_id"], [])]
            links += [wikilink(self._vpath("Skills", s), s)
                      for s in skillnames_by_pattern.get(row["pattern_id"], [])]
            fm = {
                "kind": "pattern",
                "pattern_type": row["pattern_type"],
                "status": row["status"],
                "source_type": row["source_type"],
                "frequency": row["frequency"],
                "score": round(row["score"] or 0.0, 3),
                "first_seen": row["first_seen"],
                "last_seen": row["last_seen"],
                "tags": ["mem2skills/pattern", f"mem2skills/{row['pattern_type']}"],
            }
            # The steps themselves, as a typed property rather than only as prose
            # inside `description` ("Tool sequence: Bash -> Edit"). Auditors and
            # Obsidian queries both need them structured.
            steps = _steps(row["tool_sequence"])
            if steps:
                fm["tool_sequence"] = steps
            body = self._clean(row["description"])
            if links:
                body += "\n\n## Links\n" + "\n".join(f"- {link}" for link in links)
            notes.append(VaultNote(path, {k: self._clean_fm(v) if k != "tags" else v
                                          for k, v in fm.items() if v is not None}, body))

        # Lineage (skill_transitions) ------------------------------------------
        # A retirement reason names its successor ("merged into 'x'"); turning
        # that into a wikilink makes the retired → survivor edge navigable.
        skill_note_paths = {
            row["skill_name"]: self._vpath("Skills", self._skill_note_name(row["skill_name"]))
            for row in skill_rows
        }
        name_by_id = {row["skill_id"]: row["skill_name"] for row in skill_rows}
        lineage: dict[str, list[str]] = {}
        successors: dict[str, str] = {}
        for row in transition_rows:
            reason = row["reason"] or ""
            entry = f"`{row['transitioned_at']}` {row['from_state']} → {row['to_state']}"
            if reason:
                entry += f" — {self._clean(reason)}"
            successor = next(
                (n for n in re.findall(r"'([^']+)'", reason)
                 if n in skill_note_paths and n != name_by_id.get(row["skill_id"])),
                None,
            )
            if successor:
                spath = skill_note_paths[successor]
                entry += f" → {wikilink(spath, spath.rsplit('/', 1)[-1])}"
                successors[row["skill_id"]] = spath.rsplit("/", 1)[-1]
            lineage.setdefault(row["skill_id"], []).append(entry)

        # Skills (v0.1 registry) ----------------------------------------------
        skill_paths: list[str] = []
        for row in skill_rows:
            path = skill_note_paths[row["skill_name"]]
            skill_paths.append(path)
            node_paths[f"skill:{row['skill_id']}"] = path
            links = []
            if row["pattern_id"] in pattern_paths:
                ppath = pattern_paths[row["pattern_id"]]
                links.append(wikilink(ppath, ppath.rsplit("/", 1)[-1]))
            try:
                source_projects = json.loads(row["source_projects"] or "[]")
            except json.JSONDecodeError:
                source_projects = []
            for proj in source_projects:
                projects.add(proj)
                links.append(wikilink(self._project_path(proj), self._clean(proj)))
            fm = {
                "kind": "skill",
                "state": row["state"],
                "tier": row["tier"],
                "score": round(row["score"] or 0.0, 3),
                "frequency": row["frequency"],
                "tags": ["mem2skills/skill", f"mem2skills/{row['state']}"],
            }
            if row["skill_id"] in successors:
                fm["successor"] = successors[row["skill_id"]]
            body = self._clean(row["display_name"] or row["skill_name"])
            body = f"# {body}\n\n" + self._clean(row["description"] or "")
            if links:
                body += "\n\n## Links\n" + "\n".join(f"- {link}" for link in links)
            if row["skill_id"] in lineage:
                body += "\n\n## Lineage\n" + "\n".join(
                    f"- {entry}" for entry in lineage[row["skill_id"]]
                )
            notes.append(VaultNote(path, fm, body))

        # Skill IRs (v0.4) ----------------------------------------------------
        for row in ir_rows:
            try:
                ir = SkillIR.from_yaml(row["ir_yaml"])
            except Exception:
                continue  # malformed IR rows must not break the whole sync
            path = self._vpath("Skills", ir.name)
            if path in skill_paths:
                path = self._vpath("Skills", f"{ir.name}-ir")
            art = compile(ir)
            _, fm_text, body = art.content.split("---\n", 2)
            fm = yaml.safe_load(fm_text)
            fm = {k: self._clean_fm(v) if k != "tags" else v for k, v in fm.items()}
            fm.update({"status": row["status"], "version": row["version"]})
            body = body.replace(MANAGED_MARKER, "").strip()
            body = self._clean(body)
            skill_paths.append(path)
            notes.append(VaultNote(path, fm, body))

        # Projects -------------------------------------------------------------
        for proj in sorted(projects):
            path = self._project_path(proj)
            node_paths[f"project:{proj}"] = path
            related_mem = [wikilink(m, m.rsplit("/", 1)[-1])
                           for m in project_memories.get(proj, [])]
            fm = {"kind": "project", "tags": ["mem2skills/project"]}
            body = f"# {self._clean(proj)}\n"
            if related_mem:
                body += "\n## Memories\n" + "\n".join(f"- {link}" for link in related_mem[:200])
            notes.append(VaultNote(path, fm, body))

        # Home index -------------------------------------------------------------
        index_body = [
            "# mem2skills knowledge graph",
            "",
            f"- memories: {len(memory_rows)}",
            f"- patterns: {len(pattern_rows)}",
            f"- skills: {len(skill_rows)} (+{len(ir_rows)} skill IRs)",
            f"- projects: {len(projects)}",
            "",
            "## Sections",
        ]
        for section in ("Memories", "Patterns", "Skills", "Projects"):
            index_body.append(f"- `{self.folder}/{section}/`")
        index_body += ["", "## All notes"]
        index_body += [f"- {wikilink(n.path, n.path.rsplit('/', 1)[-1])}"
                       for n in notes]
        notes.append(VaultNote(
            f"{self.folder}/Home",
            {"kind": "index", "tags": ["mem2skills/index"]},
            "\n".join(index_body),
        ))
        return VaultGraph(notes=notes, node_paths=node_paths)

    # -- transports ----------------------------------------------------------

    def sync_to_files(self, vault_root: Path) -> SyncStats:
        """Write notes under the vault root; skip byte-identical files."""
        stats = SyncStats()
        for note in self.build_notes():
            target = vault_root / f"{note.path}.md"
            content = note.render()
            if target.exists() and target.read_text(encoding="utf-8") == content:
                stats.unchanged += 1
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            stats.written += 1
            stats.notes.append(note.path)
        return stats

    def sync_to_rest(self, client: ObsidianRestClient) -> SyncStats:
        """PUT every note into a running Obsidian instance."""
        stats = SyncStats()
        for note in self.build_notes():
            client.put_note(f"{note.path}.md", note.render())
            stats.written += 1
            stats.notes.append(note.path)
        return stats


# ---------------------------------------------------------------------------
# Local REST API client (community plugin: obsidian-local-rest-api)
# ---------------------------------------------------------------------------


class ObsidianRestError(RuntimeError):
    """Raised when the Local REST API returns an error or is unreachable."""


class ObsidianRestClient:
    """Minimal stdlib client for the Obsidian "Local REST API" plugin.

    Endpoints used (plugin v3 surface):
      GET  /              — health/status (no auth required)
      PUT  /vault/{path}  — create or replace a note
      POST /open/{path}   — open the note in the Obsidian UI
    """

    def __init__(self, base_url: str, api_key: str, verify_tls: bool = True,
                 timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self._ssl_context: ssl.SSLContext | None = None
        if self.base_url.startswith("https") and not verify_tls:
            # The plugin serves a self-signed cert on 127.0.0.1; opting out of
            # verification is the documented localhost workflow.
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            self._ssl_context = ctx

    def _request(self, method: str, path: str, body: bytes | None = None,
                 content_type: str = "text/markdown") -> tuple[int, str]:
        url = f"{self.base_url}{path}"
        req = urllib.request.Request(url, data=body, method=method)
        req.add_header("Authorization", f"Bearer {self.api_key}")
        if body is not None:
            req.add_header("Content-Type", content_type)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout,
                                        context=self._ssl_context) as resp:
                return resp.status, resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace")[:300]
            raise ObsidianRestError(f"{method} {path} -> HTTP {e.code}: {detail}") from e
        except (urllib.error.URLError, OSError) as e:
            raise ObsidianRestError(
                f"Cannot reach Obsidian Local REST API at {self.base_url} ({e}). "
                "Is Obsidian running with the 'Local REST API' plugin enabled?"
            ) from e

    @staticmethod
    def _encode_vault_path(note_path: str) -> str:
        return "/".join(urllib.parse.quote(seg) for seg in note_path.split("/"))

    def ping(self) -> bool:
        status, _ = self._request("GET", "/")
        return status == 200

    def put_note(self, note_path: str, content: str) -> None:
        """Create or replace `note_path` (vault-relative, with .md) in the vault."""
        self._request("PUT", f"/vault/{self._encode_vault_path(note_path)}",
                      body=content.encode("utf-8"))

    def open_note(self, note_path: str) -> None:
        """Focus a note in the running Obsidian UI."""
        self._request("POST", f"/open/{self._encode_vault_path(note_path)}", body=b"")


def obsidian_open_uri(vault_name: str, note_path: str) -> str:
    """Build an ``obsidian://open`` URI (fallback when REST is unavailable)."""
    return ("obsidian://open?vault=" + urllib.parse.quote(vault_name, safe="")
            + "&file=" + urllib.parse.quote(note_path, safe=""))
