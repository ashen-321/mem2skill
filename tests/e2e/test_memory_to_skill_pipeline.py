"""Golden-style e2e coverage for memory/session -> Skill IR -> compiled skill."""

from __future__ import annotations

import json

import pytest
import yaml
from click.testing import CliRunner

from mem2skills.cli import cli


def _entry(entry_type: str, role: str, content, ts: str, uuid: str, session: str) -> dict:
    return {
        "type": entry_type,
        "message": {"role": role, "content": content},
        "timestamp": ts,
        "uuid": uuid,
        "sessionId": session,
    }


def _write_recovery_session(project_dir, session: str, test_path: str, src_path: str) -> None:
    rows = [
        _entry(
            "user",
            "user",
            f"Stabilize flaky pytest test {test_path} by reproducing failure, patching deterministic wait, and rerunning tests",
            "2026-07-01T10:00:00Z",
            f"u-{session}-0",
            session,
        )
    ]

    def tool(idx: int, name: str, input_: dict, output: str, is_error: bool = False) -> None:
        tool_id = f"toolu_{session}_{idx}"
        rows.append(
            _entry(
                "assistant",
                "assistant",
                [{"type": "tool_use", "id": tool_id, "name": name, "input": input_}],
                f"2026-07-01T10:00:{idx:02d}Z",
                f"a-{session}-{idx}",
                session,
            )
        )
        rows.append(
            _entry(
                "user",
                "user",
                [{"type": "tool_result", "tool_use_id": tool_id, "content": output, "is_error": is_error}],
                f"2026-07-01T10:00:{idx:02d}Z",
                f"u-{session}-{idx}",
                session,
            )
        )

    tool(1, "Bash", {"command": f"pytest {test_path} -q --maxfail=1"}, "FAILED timeout", True)
    tool(2, "Read", {"file_path": f"/home/alice/proj/{test_path}"}, "wait_for_state(timeout=1)")
    tool(
        3,
        "Edit",
        {
            "file_path": f"/home/alice/proj/{src_path}",
            "old_string": "wait_for_state(timeout=1)",
            "new_string": "wait_for_state(timeout=5, poll=0.1)",
        },
        "Applied patch",
    )
    tool(4, "Bash", {"command": f"pytest {test_path} -q --maxfail=1"}, "1 passed in 0.12s")
    rows.append(
        _entry(
            "assistant",
            "assistant",
            "The flaky test now passes.",
            "2026-07-01T10:01:00Z",
            f"a-{session}-done",
            session,
        )
    )

    with (project_dir / f"{session}.jsonl").open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")


@pytest.mark.e2e
def test_memory_and_sessions_promote_to_verified_compiled_skills(temp_dir):
    projects = temp_dir / "projects"
    for project, session, test_path, src_path in (
        ("proj-a", "s-a", "tests/test_payment.py", "src/payment.py"),
        ("proj-b", "s-b", "tests/test_invoice.py", "src/invoice.py"),
    ):
        project_dir = projects / project
        project_dir.mkdir(parents=True)
        _write_recovery_session(project_dir, session, test_path, src_path)
        (project_dir / "MEMORY.md").write_text(
            "## Flaky pytest workflow\n\n"
            "When stabilizing flaky pytest tests, first reproduce with pytest --maxfail=1, "
            "patch deterministic polling, and rerun the same test before broad refactors.\n",
            encoding="utf-8",
        )

    config_path = temp_dir / "config.yaml"
    config_path.write_text(
        yaml.dump(
            {
                "paths": {
                    "claude_projects": str(projects),
                    "claude_skills": str(temp_dir / "skills"),
                    "mem2skills_root": str(temp_dir / "state"),
                    "database": str(temp_dir / "state" / "mem2skills.db"),
                    "staging": str(temp_dir / "state" / "staging"),
                    "archive": str(temp_dir / "state" / "archive"),
                },
                "extraction": {"incremental": False},
                "abstract": {"min_cluster_value": 0.55},
                "privacy": {"project_roots": ["/home/alice"]},
            }
        ),
        encoding="utf-8",
    )

    runner = CliRunner()
    assert runner.invoke(cli, ["--config", str(config_path), "init"]).exit_code == 0
    extract = runner.invoke(cli, ["--config", str(config_path), "extract", "--include-memory"])
    assert extract.exit_code == 0, extract.output
    assert "Episodes: 2 bundled" in extract.output
    assert "Memory: 2 new" in extract.output

    staging = temp_dir / "ir" / "staging"
    verified = temp_dir / "ir" / "verified"
    active = temp_dir / "ir" / "active"
    compiled = temp_dir / "compiled"

    abstract = runner.invoke(
        cli,
        ["--config", str(config_path), "abstract", "--min-cluster-size", "2", "--out", str(staging)],
    )
    assert abstract.exit_code == 0, abstract.output
    assert "2 candidate Skill IRs" in abstract.output

    verify = runner.invoke(
        cli,
        ["--config", str(config_path), "verify", "--ir-dir", str(staging), "--out", str(verified)],
    )
    assert verify.exit_code == 0, verify.output
    assert "2 passed RLVR threshold" in verify.output

    curate = runner.invoke(
        cli,
        ["--config", str(config_path), "curate", "--ir-dir", str(verified), "--out", str(active)],
    )
    assert curate.exit_code == 0, curate.output
    assert len(list(active.glob("*.yaml"))) == 2

    compile_result = runner.invoke(
        cli,
        [
            "--config", str(config_path),
            "compile",
            "--ir-dir", str(active),
            "--out", str(compiled),
            "--framework", "claude_code",
        ],
    )
    assert compile_result.exit_code == 0, compile_result.output
    assert len(list((compiled / "claude_code").glob("*/SKILL.md"))) == 2
