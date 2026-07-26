"""Tests for the Obsidian adapter (vault export + Local REST API client).

Behavioral, per tasks/lessons.md: notes are written to a real temp vault from a
real seeded database; the REST client is exercised against a live local HTTP
server; redaction is asserted on the actual bytes that reach the vault.
"""

from __future__ import annotations

import re
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from mem2skills.adapters import obsidian
from mem2skills.adapters.obsidian import (
    ObsidianRestClient,
    ObsidianRestError,
    ObsidianVaultExporter,
    obsidian_open_uri,
    wikilink,
)
from mem2skills.core.skill_ir import Procedure, Provenance, SkillIR
from mem2skills.privacy.redactor import Redactor

SECRET = "ghp_" + "a1B2" * 9  # matches the GitHub-PAT redaction pattern


def _ir() -> SkillIR:
    return SkillIR(
        name="incident-bisect",
        description="Bisect to a regressing commit using a failing test as the oracle.",
        procedure=Procedure(steps=[{"tool": "Bash", "args": {"command": "git status"}}]),
        provenance=Provenance(
            source_episodes=["ep-1"], induction_method="anti-unification", confidence=0.9
        ),
        metadata={"intent_cluster": "incident-bisect"},
    )


def _seed(conn: sqlite3.Connection) -> None:
    """Populate memory → pattern → skill rows exercising the full note graph."""
    conn.execute(
        "INSERT INTO patterns (pattern_id, pattern_type, name, description, signature,"
        " frequency, score, status, first_seen, last_seen)"
        " VALUES ('pat-1', 'workflow', 'docker-debug', 'Debug docker builds', 'sig-1',"
        " 3, 0.8, 'candidate', '2026-01-01', '2026-01-02')"
    )
    conn.execute(
        "INSERT INTO memory_entries (project_name, file_path, entry_type, content,"
        " content_hash, first_seen, last_seen, promoted_to_pattern_id)"
        " VALUES ('projA', '/tmp/MEMORY.md', 'rule',"
        f" '## Never commit secrets\\ntoken {SECRET} at /home/alfred/repo', 'cafe1234feed',"
        " '2026-01-01', '2026-01-02', 'pat-1')"
    )
    conn.execute(
        "INSERT INTO skills (skill_id, skill_name, pattern_id, state, tier, score,"
        " frequency, description, source_projects)"
        " VALUES ('sk-1', 'docker-debug-flow', 'pat-1', 'staged', 'fresh', 0.8, 3,"
        " 'Debug docker build failures', '[\"projA\"]')"
    )
    ir = _ir()
    conn.execute(
        "INSERT INTO skill_ir (skill_id, version, ir_yaml, ir_hash, intent_cluster, status)"
        " VALUES ('incident-bisect', 1, ?, ?, 'incident-bisect', 'admitted')",
        (ir.to_yaml(), ir.hash()),
    )
    conn.commit()


@pytest.fixture
def exporter(db_conn: sqlite3.Connection) -> ObsidianVaultExporter:
    _seed(db_conn)
    return ObsidianVaultExporter(db_conn, Redactor(), folder="mem2skills")


# --- compiler contract (m2s compile --framework obsidian) --------------------


def test_compiles_and_validates() -> None:
    art = obsidian.compile(_ir())
    assert art.framework == "obsidian"
    assert art.filename == "incident-bisect.md"
    assert obsidian.validate(art) is True


def test_compile_deterministic() -> None:
    assert obsidian.compile(_ir()).content == obsidian.compile(_ir()).content


def test_compiled_note_has_frontmatter_and_procedure() -> None:
    art = obsidian.compile(_ir())
    _, fm_text, body = art.content.split("---\n", 2)
    fm = yaml.safe_load(fm_text)
    assert fm["kind"] == "skill-ir"
    assert fm["intent_cluster"] == "incident-bisect"
    assert "## Procedure" in body and "git status" in body


def test_validate_rejects_non_note() -> None:
    from mem2skills.adapters._common import CompiledArtefact

    assert obsidian.validate(CompiledArtefact("obsidian", "x.md", "no frontmatter", {})) is False


# --- vault export: graph structure -------------------------------------------


def test_sync_writes_note_graph(exporter: ObsidianVaultExporter, temp_dir: Path) -> None:
    stats = exporter.sync_to_files(temp_dir)
    assert stats.written > 0
    root = temp_dir / "mem2skills"
    assert (root / "Home.md").is_file()
    assert list((root / "Memories").glob("*.md"))
    assert list((root / "Patterns").glob("*.md"))
    assert (root / "Skills" / "docker-debug-flow.md").is_file()
    assert (root / "Skills" / "incident-bisect.md").is_file()
    assert (root / "Projects" / "projA.md").is_file()


def test_wikilinks_resolve_to_existing_notes(
    exporter: ObsidianVaultExporter, temp_dir: Path
) -> None:
    """Graph integrity: every [[target]] written must exist as a note (0 broken links)."""
    exporter.sync_to_files(temp_dir)
    all_notes = {p.relative_to(temp_dir).with_suffix("").as_posix()
                 for p in temp_dir.rglob("*.md")}
    broken = []
    for p in temp_dir.rglob("*.md"):
        for target in re.findall(r"\[\[([^\]|]+)(?:\|[^\]]*)?\]\]", p.read_text()):
            if target not in all_notes:
                broken.append((p.name, target))
    assert broken == []


def test_memory_note_links_pattern_and_project(
    exporter: ObsidianVaultExporter, temp_dir: Path
) -> None:
    exporter.sync_to_files(temp_dir)
    mem = next((temp_dir / "mem2skills" / "Memories").glob("*.md")).read_text()
    assert "[[mem2skills/Patterns/docker-debug-" in mem
    assert "[[mem2skills/Projects/projA|projA]]" in mem


def test_resync_is_idempotent(exporter: ObsidianVaultExporter, temp_dir: Path) -> None:
    first = exporter.sync_to_files(temp_dir)
    second = exporter.sync_to_files(temp_dir)
    assert second.written == 0
    assert second.unchanged == first.written


# --- vault export: redaction boundary ----------------------------------------


def test_vault_write_path_redacts_secrets_and_usernames(
    exporter: ObsidianVaultExporter, temp_dir: Path
) -> None:
    """The seeded memory contains a GitHub PAT and /home/alfred; neither may
    survive into any vault file (lesson: redact at every persistence boundary)."""
    exporter.sync_to_files(temp_dir)
    for p in temp_dir.rglob("*.md"):
        content = p.read_text()
        assert SECRET not in content, p
        assert "/home/alfred" not in content, p
    mem = next((temp_dir / "mem2skills" / "Memories").glob("*.md")).read_text()
    assert "[REDACTED]" in mem
    assert "/home/user-" in mem


# --- Local REST API client ----------------------------------------------------


class _RecordingHandler(BaseHTTPRequestHandler):
    requests: list[dict] = []

    def _record(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        type(self).requests.append({
            "method": self.command,
            "path": self.path,
            "auth": self.headers.get("Authorization"),
            "body": self.rfile.read(length).decode("utf-8") if length else "",
        })
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"{}")

    do_GET = do_PUT = do_POST = _record

    def log_message(self, *args: object) -> None:  # silence test output
        pass


@pytest.fixture
def rest_server():
    _RecordingHandler.requests = []
    server = HTTPServer(("127.0.0.1", 0), _RecordingHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", _RecordingHandler.requests
    server.shutdown()


def test_rest_client_puts_note_with_auth(rest_server) -> None:
    base_url, requests = rest_server
    client = ObsidianRestClient(base_url, api_key="k3y")
    client.put_note("mem2skills/Home.md", "# hello")
    assert client.ping() is True
    put = requests[0]
    assert put["method"] == "PUT"
    assert put["path"] == "/vault/mem2skills/Home.md"
    assert put["auth"] == "Bearer k3y"
    assert put["body"] == "# hello"


def test_rest_client_encodes_note_paths(rest_server) -> None:
    base_url, requests = rest_server
    ObsidianRestClient(base_url, api_key="k").open_note("mem2skills/My Note.md")
    assert requests[0]["path"] == "/open/mem2skills/My%20Note.md"
    assert requests[0]["method"] == "POST"


def test_rest_client_unreachable_raises(rest_server) -> None:
    # A port with no listener: connection refused must surface as ObsidianRestError.
    client = ObsidianRestClient("http://127.0.0.1:1", api_key="k", timeout=0.5)
    with pytest.raises(ObsidianRestError, match="Local REST API"):
        client.ping()


def test_sync_to_rest_puts_every_note(
    exporter: ObsidianVaultExporter, rest_server
) -> None:
    base_url, requests = rest_server
    stats = exporter.sync_to_rest(ObsidianRestClient(base_url, api_key="k"))
    puts = [r for r in requests if r["method"] == "PUT"]
    assert len(puts) == stats.written > 0
    assert all(r["path"].startswith("/vault/mem2skills/") for r in puts)
    # Redaction holds on the REST transport too.
    assert all(SECRET not in r["body"] for r in puts)


# --- URI fallback ---------------------------------------------------------------


def test_obsidian_open_uri_encodes() -> None:
    uri = obsidian_open_uri("My Vault", "mem2skills/Home")
    assert uri == "obsidian://open?vault=My%20Vault&file=mem2skills%2FHome"


def test_wikilink_alias() -> None:
    assert wikilink("mem2skills/Skills/x", "x") == "[[mem2skills/Skills/x|x]]"
    assert wikilink("mem2skills/Home") == "[[mem2skills/Home]]"


# --- CLI ------------------------------------------------------------------------


def test_cli_obsidian_sync_files(temp_dir: Path, db_conn: sqlite3.Connection) -> None:
    _seed(db_conn)
    vault = temp_dir / "vault"
    vault.mkdir()
    config = {
        "paths": {"database": str(temp_dir / "mem2skills.db"),
                  "mem2skills_root": str(temp_dir)},
        "obsidian": {"vault": str(vault)},
    }
    config_path = temp_dir / "config.yaml"
    config_path.write_text(yaml.dump(config))

    from mem2skills.cli import cli

    result = CliRunner().invoke(cli, ["--config", str(config_path), "obsidian", "sync"])
    assert result.exit_code == 0, result.output
    assert (vault / "mem2skills" / "Home.md").is_file()
    assert "Synced" in result.output


def test_cli_obsidian_sync_fails_without_vault(temp_dir: Path, db_conn: sqlite3.Connection) -> None:
    config_path = temp_dir / "config.yaml"
    config_path.write_text(yaml.dump(
        {"paths": {"database": str(temp_dir / "mem2skills.db"),
                   "mem2skills_root": str(temp_dir)}}
    ))
    from mem2skills.cli import cli

    result = CliRunner().invoke(cli, ["--config", str(config_path), "obsidian", "sync"])
    assert result.exit_code == 1
    assert "vault" in result.output.lower()


def test_cli_compile_framework_obsidian(temp_dir: Path) -> None:
    ir_dir = temp_dir / "ir"
    ir_dir.mkdir()
    (ir_dir / "incident-bisect.yaml").write_text(_ir().to_yaml())
    out = temp_dir / "dist"

    from mem2skills.cli import cli

    result = CliRunner().invoke(
        cli, ["compile", "--ir-dir", str(ir_dir), "--out", str(out),
              "--framework", "obsidian"],
    )
    assert result.exit_code == 0, result.output
    note = out / "obsidian" / "incident-bisect.md"
    assert note.is_file()
    parsed = yaml.safe_load(note.read_text().split("---\n", 2)[1])
    assert parsed["kind"] == "skill-ir"


def test_exporter_tolerates_empty_database(db_conn: sqlite3.Connection, temp_dir: Path) -> None:
    """Fresh install: no rows anywhere. Sync must still produce a valid Home note."""
    exporter = ObsidianVaultExporter(db_conn, Redactor())
    stats = exporter.sync_to_files(temp_dir)
    assert stats.written == 1  # just Home
    home = (temp_dir / "mem2skills" / "Home.md").read_text()
    assert "memories: 0" in home


def test_exporter_skips_malformed_ir_rows(db_conn: sqlite3.Connection, temp_dir: Path) -> None:
    db_conn.execute(
        "INSERT INTO skill_ir (skill_id, version, ir_yaml, ir_hash, status)"
        " VALUES ('bad', 1, 'not: [valid', 'h', 'candidate')"
    )
    db_conn.commit()
    exporter = ObsidianVaultExporter(db_conn, Redactor())
    stats = exporter.sync_to_files(temp_dir)  # must not raise
    assert stats.written >= 1


def test_note_title_strips_unsafe_characters() -> None:
    assert obsidian.note_title("a/b\\c:d#e^f[g]h|i") == "a b c d e f g h i"
    assert obsidian.note_title("") == "untitled"


# --- vault export: skill lineage (skill_transitions) --------------------------


def _seed_lineage(conn: sqlite3.Connection) -> None:
    """A retired skill merged into a surviving one, with its audit trail."""
    conn.execute(
        "INSERT INTO skills (skill_id, skill_name, pattern_id, state, tier, score,"
        " frequency, description, source_projects)"
        " VALUES ('sk-old', 'docker-debug-old', 'pat-1', 'retired', 'stale', 0.4, 1,"
        " 'Superseded docker flow', '[\"projA\"]')"
    )
    conn.execute(
        "INSERT INTO skill_transitions (skill_id, from_state, to_state, from_tier,"
        " to_tier, reason, transitioned_at)"
        " VALUES ('sk-old', 'active', 'retired', 'stale', 'stale',"
        " \"merged into 'docker-debug-flow'\", '2026-02-01T00:00:00')"
    )
    conn.execute(
        "INSERT INTO skill_transitions (skill_id, from_state, to_state, from_tier,"
        " to_tier, reason, transitioned_at)"
        " VALUES ('sk-1', 'staged', 'staged', 'fresh', 'fresh',"
        " \"merge survivor: absorbed 1 skills as 'docker-debug-flow'\","
        " '2026-02-01T00:00:00')"
    )
    conn.commit()


@pytest.mark.unit
def test_retired_skill_note_links_successor(
    exporter: ObsidianVaultExporter, temp_dir: Path
) -> None:
    _seed_lineage(exporter.conn)
    exporter.sync_to_files(temp_dir)

    note = (temp_dir / "mem2skills" / "Skills" / "docker-debug-old.md").read_text()
    fm = yaml.safe_load(note.split("---\n")[1])
    assert fm["successor"] == "docker-debug-flow"
    assert "## Lineage" in note
    assert "active → retired" in note
    assert "[[mem2skills/Skills/docker-debug-flow|docker-debug-flow]]" in note


@pytest.mark.unit
def test_survivor_note_shows_lineage_without_self_link(
    exporter: ObsidianVaultExporter, temp_dir: Path
) -> None:
    _seed_lineage(exporter.conn)
    exporter.sync_to_files(temp_dir)

    note = (temp_dir / "mem2skills" / "Skills" / "docker-debug-flow.md").read_text()
    assert "## Lineage" in note
    assert "absorbed 1 skills" in note
    assert "[[mem2skills/Skills/docker-debug-flow" not in note  # no self-link
    assert "successor" not in yaml.safe_load(note.split("---\n")[1])


@pytest.mark.unit
def test_lineage_links_are_not_broken(
    exporter: ObsidianVaultExporter, temp_dir: Path
) -> None:
    _seed_lineage(exporter.conn)
    exporter.sync_to_files(temp_dir)
    all_notes = {p.relative_to(temp_dir).with_suffix("").as_posix()
                 for p in temp_dir.rglob("*.md")}
    for p in temp_dir.rglob("*.md"):
        for target in re.findall(r"\[\[([^\]|]+)(?:\|[^\]]*)?\]\]", p.read_text()):
            assert target in all_notes, (p.name, target)
