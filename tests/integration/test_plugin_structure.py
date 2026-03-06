"""Validate the plugin directory structure and file formats."""

import json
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

    def test_mcp_config_valid_json(self):
        mcp = PLUGIN_ROOT / ".mcp.json"
        assert mcp.exists()
        data = json.loads(mcp.read_text())
        assert "mcpServers" in data
        assert "mem2skills" in data["mcpServers"]
        server = data["mcpServers"]["mem2skills"]
        assert server["type"] == "stdio"

    def test_hooks_json_valid(self):
        hooks = PLUGIN_ROOT / "hooks" / "hooks.json"
        assert hooks.exists()
        data = json.loads(hooks.read_text())
        assert "hooks" in data
        assert isinstance(data["hooks"], dict)
        assert "Stop" in data["hooks"]

    def test_hook_script_executable(self):
        script = PLUGIN_ROOT / "hooks" / "on-session-end.sh"
        assert script.exists()
        import os
        assert os.access(script, os.X_OK)

    def test_slash_commands_exist(self):
        commands = PLUGIN_ROOT / "commands"
        expected = ["m2s-status.md", "m2s-review.md", "m2s-run.md"]
        for name in expected:
            assert (commands / name).exists(), f"Missing command: {name}"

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
