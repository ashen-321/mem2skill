# Platform Adapters

mem2skills generates skills in a platform-neutral representation and exports them to each code assistant's native format via adapters.

> **Status**: The export adapters below are planned for Phase 6; `m2s export` currently only prints a "not yet implemented" notice and writes nothing. This document describes the target architecture and supported platforms. Separately, `m2s compile --framework <fw>` already emits Skill IRs for claude_code, mcp, langgraph, crewai, letta and obsidian.

## Supported Platforms

| Platform | Native Format | Activation Model | Adapter Status |
|----------|--------------|------------------|----------------|
| **Claude Code** | `SKILL.md` (YAML frontmatter) | Progressive disclosure (description at startup, body on invoke) | Native — no adapter needed |
| **Cursor** | `.mdc` (YAML: `description`, `globs`, `alwaysApply`) | Intelligent (agent decides) or glob-matched | Planned |
| **GitHub Copilot** | `.instructions.md` (YAML: `applyTo`) | Glob-matched, always injected | Planned |
| **Windsurf** | `.md` (plain Markdown, no frontmatter) | Always On, Glob, Model Decision, or Manual | Planned |
| **OpenAI Codex CLI** | `AGENTS.md` sections (plain Markdown) | Directory-walk merge, always loaded | Planned |
| **Aider** | `CONVENTIONS.md` + `.aider.conf.yml` | Explicit via `read:` config | Planned |
| **Obsidian** | Wikilinked Markdown notes (YAML properties) | Knowledge-graph vault; `m2s obsidian sync` or `m2s compile --framework obsidian` | **Implemented** — see [obsidian_integration.md](obsidian_integration.md) |

## Agent Skills Open Standard

mem2skills generates skills conforming to the [Agent Skills](https://agentskills.io) open standard — a portable skill format adopted by 25+ tools including Claude Code, Cursor, GitHub Copilot, OpenAI Codex CLI, Gemini CLI, JetBrains Junie, and Roo Code.

Standard fields:

| Field | Required | Description |
|-------|----------|-------------|
| `name` | Yes | Max 64 chars, lowercase + hyphens, matches directory name |
| `description` | Yes | Max 1024 chars, what it does and when to use it |
| `license` | No | License name or reference to bundled file |
| `compatibility` | No | Max 500 chars, environment requirements |
| `metadata` | No | Arbitrary key-value mapping |
| `allowed-tools` | No | Pre-approved tools (experimental, platform-dependent) |

mem2skills-specific tracking is stored in `metadata` (generator, pattern_id, score, frequency, decay_tier, etc.), keeping the SKILL.md valid per the open standard.

## How Adapters Work

### Architecture

Each adapter implements a common interface:

```python
class PlatformAdapter:
    """Export skills to a specific platform's native format."""

    def export(self, skill: Skill, target_dir: Path) -> Path:
        """Write the skill in platform-native format."""
        ...

    def on_stale(self, skill: Skill) -> None:
        """Handle stale tier — platform-specific behavior."""
        ...

    def remove(self, skill: Skill) -> None:
        """Remove a skill from the platform."""
        ...
```

The registry stores skills in a platform-neutral representation. Export adapters translate to each format on demand.

### Export Flow

```
m2s export --target cursor
    │
    ▼
Registry (mem2skills.db)
    │
    ▼
CursorAdapter.export(skill, target_dir)
    │
    ▼
.cursor/rules/skill-name.mdc
```

## Platform-Specific Details

### Claude Code

Claude Code is the native target — skills are generated as `SKILL.md` with YAML frontmatter. No adapter transformation needed.

- Install path: `~/.claude/skills/<name>/SKILL.md`
- Description loaded at session start (budget: ~16K chars)
- Body loaded on invocation only
- Supports `allowed-tools`, `user-invocable`, `disable-model-invocation`

Stale behavior: set `disable-model-invocation: true` to prevent auto-invocation of aging skills.

#### Runtime recall surfaces (Claude Code plugin)

Beyond installing SKILL.md files, the Claude Code plugin exposes two query-time surfaces over the skill registry (experimental; gated by `recall.enabled`, which defaults to `false`):

- **`m2s_recall` MCP tool** — `m2s_recall(query, k=5)` returns the BM25-ranked matching skills as JSON. This is the explicit pull channel, available even while automatic injection is disabled.
- **`UserPromptSubmit` hook** — pipes each prompt through `timeout 3 m2s recall ... || true` and writes a token-budgeted block of matching skill descriptions to stdout for injection. The hook is strictly fail-open: it exits 0 on every path (m2s missing, database absent, recall disabled, empty stdin, timeout), so a prompt turn is never blocked.

### Cursor

Cursor uses `.mdc` files (Markdown with YAML frontmatter) in `.cursor/rules/`.

```yaml
---
description: When working with Docker deployments
globs:
  - "Dockerfile"
  - "docker-compose*.yml"
alwaysApply: false
---

# Docker Deployment Workflow
...
```

Key mapping:
- `description` → from skill description
- `globs` → inferred from file patterns in the skill's source sessions
- `alwaysApply` → `true` for high-scoring skills, `false` for aging/stale

### GitHub Copilot

Copilot uses `.instructions.md` files in `.github/instructions/`.

```yaml
---
applyTo: "**/*.py"
---

# Python Testing Workflow
...
```

Key mapping:
- `applyTo` → glob pattern inferred from session file types
- Content → skill body in plain Markdown

### Windsurf

Windsurf uses plain Markdown files (no YAML frontmatter) in `.windsurf/rules/`.

The adapter strips YAML frontmatter and writes a plain Markdown file. Activation mode is configured via Windsurf's UI (Always On, Glob, Model Decision, or Manual).

### OpenAI Codex CLI

Codex CLI reads `AGENTS.md` files via directory-walk merge — each directory's `AGENTS.md` is loaded when working in that context.

The adapter appends skill content as a new section in the appropriate `AGENTS.md` file.

### Aider

Aider reads convention files configured in `.aider.conf.yml`:

```yaml
read:
  - CONVENTIONS.md
```

The adapter appends skill content as a section in `CONVENTIONS.md`.

## CLI Usage

Planned interface (the `--target` and `--dry-run` options are accepted today, but the command does nothing yet):

```bash
# Export all active skills to a specific platform
m2s export --target cursor

# Export to all supported platforms
m2s export --target all

# Preview without writing files
m2s export --target copilot --dry-run
```

## Decay Tier Handling

Adapters handle stale skills differently per platform:

| Platform | Stale Behavior |
|----------|---------------|
| Claude Code | Set `disable-model-invocation: true` |
| Cursor | Set `alwaysApply: false` (agent must decide) |
| Copilot | Lower priority in description text |
| Windsurf | Lower priority in description text |
| Codex CLI | No stale mechanism |
| Aider | No stale mechanism |

## Writing a Custom Adapter

To add support for a new platform:

1. Create `src/mem2skills/adapters/<platform>.py`
2. Implement the `PlatformAdapter` interface
3. Register the adapter in `src/mem2skills/adapters/__init__.py`
4. Add the platform name to the `--target` choices in `cli.py`

The adapter receives a `Skill` dataclass with all registry metadata and the rendered SKILL.md content. It is responsible for writing the platform-native file format to the target directory.
