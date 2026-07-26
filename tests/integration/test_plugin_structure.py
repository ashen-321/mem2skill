"""Validate the plugin directory structure and file formats."""

import json
import os
import subprocess
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent.parent / "plugin"


@pytest.mark.integration
class TestPluginStructure:
    def test_plugin_dir_exists(self):
        assert PLUGIN_ROOT.is_dir()

    def test_manifest_valid_json(self):
        manifest = PLUGIN_ROOT / ".claude-plugin" / "marketplace.json"
        assert manifest.exists()
        data = json.loads(manifest.read_text())
        assert "name" in data
        assert data["name"] == "mem2skills-local"
        assert "owner" in data
        assert "plugins" in data
        assert isinstance(data["plugins"], list)

    def test_codex_manifest_includes_obsidian(self):
        manifest = PLUGIN_ROOT / ".codex-plugin" / "plugin.json"
        assert manifest.exists()
        data = json.loads(manifest.read_text())
        assert data["name"] == "mem2skills"
        assert data["version"] == "0.5.0-dev"
        assert data["skills"] == "./skills/"
        assert data["mcpServers"] == "./.mcp.json"
        assert "Obsidian knowledge graph" in data["interface"]["capabilities"]

    def test_mcp_config_valid_json(self):
        mcp = PLUGIN_ROOT / ".mcp.json"
        assert mcp.exists()
        data = json.loads(mcp.read_text())
        assert "mcpServers" in data
        assert "mem2skills" in data["mcpServers"]
        server = data["mcpServers"]["mem2skills"]
        assert server["type"] == "stdio"
        assert server["cwd"] == "."
        assert server["args"] == ["./scripts/m2s-mcp.sh"]

    def test_mcp_launcher_is_valid_shell(self):
        script = PLUGIN_ROOT / "scripts" / "m2s-mcp.sh"
        result = subprocess.run(
            ["bash", "-n", str(script)],
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert result.returncode == 0, result.stderr

    def test_prompt_submit_hook_is_valid_shell(self):
        script = PLUGIN_ROOT / "hooks" / "on-prompt-submit.sh"
        result = subprocess.run(
            ["bash", "-n", str(script)],
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert result.returncode == 0, result.stderr

    def test_hooks_json_valid(self):
        hooks = PLUGIN_ROOT / "hooks" / "hooks.json"
        assert hooks.exists()
        data = json.loads(hooks.read_text())
        assert "hooks" in data
        assert isinstance(data["hooks"], dict)
        assert "Stop" in data["hooks"]
        assert "UserPromptSubmit" in data["hooks"]

    def test_hook_script_executable(self):
        script = PLUGIN_ROOT / "hooks" / "on-session-end.sh"
        assert script.exists()
        assert os.access(script, os.X_OK)

    def test_hook_command_skips_missing_plugin_root(self, tmp_path):
        hooks = json.loads((PLUGIN_ROOT / "hooks" / "hooks.json").read_text())
        command = hooks["hooks"]["Stop"][0]["hooks"][0]["command"]
        env = {
            "HOME": str(tmp_path),
            "PATH": "/usr/bin:/bin",
        }

        result = subprocess.run(
            ["/bin/sh", "-c", command],
            env=env,
            capture_output=True,
            text=True,
            timeout=5,
        )

        assert result.returncode == 0
        assert result.stderr == ""

    def test_hook_script_skips_when_m2s_is_unavailable(self, tmp_path):
        script = PLUGIN_ROOT / "hooks" / "on-session-end.sh"
        env = {
            "HOME": str(tmp_path),
            "PATH": "/usr/bin:/bin",
        }

        result = subprocess.run(
            [str(script)],
            env=env,
            capture_output=True,
            text=True,
            timeout=5,
        )

        assert result.returncode == 0
        assert result.stderr == ""

    def test_prompt_submit_hook_executable(self):
        script = PLUGIN_ROOT / "hooks" / "on-prompt-submit.sh"
        assert script.exists()
        assert os.access(script, os.X_OK)

    def test_prompt_submit_hook_skips_when_m2s_is_unavailable(self, tmp_path):
        script = PLUGIN_ROOT / "hooks" / "on-prompt-submit.sh"
        env = {
            "HOME": str(tmp_path),
            "PATH": "/usr/bin:/bin",
        }

        result = subprocess.run(
            [str(script)],
            env=env,
            input="how do I bisect this regression?",
            capture_output=True,
            text=True,
            timeout=5,
        )

        assert result.returncode == 0
        assert result.stderr == ""
        assert result.stdout == ""

    @staticmethod
    def _prompt_hook_env(tmp_path):
        """A fake `m2s` on PATH that records its argv, plus a database to find."""
        (tmp_path / ".claude" / "mem2skills").mkdir(parents=True)
        (tmp_path / ".claude" / "mem2skills" / "mem2skills.db").write_text("")
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        argv_log = tmp_path / "argv.txt"
        fake = bin_dir / "m2s"
        fake.write_text(
            f'#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done > "{argv_log}"\n'
        )
        fake.chmod(0o755)
        env = {"HOME": str(tmp_path), "PATH": f"{bin_dir}:/usr/bin:/bin"}
        return env, argv_log

    def test_prompt_submit_hook_forwards_session_identity(self, tmp_path):
        """The impression log is useless without the session it belongs to."""
        script = PLUGIN_ROOT / "hooks" / "on-prompt-submit.sh"
        env, argv_log = self._prompt_hook_env(tmp_path)
        envelope = json.dumps({
            "transcript_path": "/home/u/.claude/projects/-proj-x/abc123.jsonl",
            "prompt": "fix the flaky test\nsecond line",
        })

        result = subprocess.run([str(script)], env=env, input=envelope,
                                capture_output=True, text=True, timeout=10)

        assert result.returncode == 0
        argv = argv_log.read_text().splitlines()
        assert argv[0] == "recall"
        assert "fix the flaky test" in argv[1]
        assert argv[argv.index("--session-key") + 1] == "abc123"
        assert argv[argv.index("--project") + 1] == "-proj-x"

    def test_prompt_submit_hook_falls_back_on_malformed_stdin(self, tmp_path):
        """Non-JSON stdin still recalls, using the raw input as the prompt."""
        script = PLUGIN_ROOT / "hooks" / "on-prompt-submit.sh"
        env, argv_log = self._prompt_hook_env(tmp_path)

        result = subprocess.run([str(script)], env=env, input="bisect this regression",
                                capture_output=True, text=True, timeout=10)

        assert result.returncode == 0
        assert result.stderr == ""
        argv = argv_log.read_text().splitlines()
        assert argv[0] == "recall"
        assert argv[1] == "bisect this regression"
        # No transcript in the envelope ⇒ no identity flags invented.
        assert "--session-key" not in argv

    def test_prompt_submit_hook_is_silent_on_empty_stdin(self, tmp_path):
        """Empty stdin must not reach recall at all."""
        script = PLUGIN_ROOT / "hooks" / "on-prompt-submit.sh"
        env, argv_log = self._prompt_hook_env(tmp_path)

        result = subprocess.run([str(script)], env=env, input="",
                                capture_output=True, text=True, timeout=10)

        assert result.returncode == 0
        assert result.stdout == ""
        assert result.stderr == ""
        assert not argv_log.exists()

    def test_slash_commands_exist(self):
        commands = PLUGIN_ROOT / "commands"
        expected = ["m2s-status.md", "m2s-review.md", "m2s-run.md", "m2s-obsidian.md"]
        for name in expected:
            assert (commands / name).exists(), f"Missing command: {name}"

    def test_obsidian_user_guide_exists(self):
        guide = PLUGIN_ROOT / "assets" / "obsidian_user_guide.md"
        assert guide.exists()
        assert "m2s obsidian sync" in guide.read_text()

    def test_skill_exists(self):
        skill = PLUGIN_ROOT / "skills" / "mem2skills" / "SKILL.md"
        assert skill.exists()
        content = skill.read_text()
        assert "description:" in content

    def test_agent_exists(self):
        agent = PLUGIN_ROOT / "agents" / "mem2skills-analyst.md"
        assert agent.exists()
        content = agent.read_text()
        assert "model: sonnet" in content
