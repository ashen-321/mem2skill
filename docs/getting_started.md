# Getting Started with mem2skills

## Prerequisites

- Python 3.10+
- Claude Code (for session data and plugin integration)
- pip or uv

## Installation

```bash
git clone https://github.com/yourusername/mem2skills.git
cd mem2skills

# Core install
pip install -e .

# With development tools
pip install -e ".[dev]"

# With MCP server support (for Claude Code plugin)
pip install -e ".[mcp]"
```

## First Run

### 1. Initialize

Create the database and directory structure:

```bash
m2s init
```

This creates:

```
~/.claude/mem2skills/
├── mem2skills.db      # SQLite database (WAL mode)
├── config.yaml        # Configuration file
├── staging/           # Generated skills before promotion
└── archive/           # Retired skills
```

### 2. Extract Sessions

Parse your Claude Code session logs into the database:

```bash
m2s extract
```

The extractor reads JSONL files from `~/.claude/projects/`, including subagent sessions. Processing is incremental — only new or changed files are parsed on subsequent runs.

All data passes through the privacy module before storage: secrets are redacted, paths are anonymized, and high-entropy strings are filtered.

### 3. Check Status

```bash
m2s status
```

Shows session counts, tool use counts, discovered patterns, skill states, and last pipeline run.

### 4. Run the Full Pipeline

```bash
m2s run
```

Runs extract, analyze, synthesize, and update in sequence.

## Claude Code Plugin

For seamless integration with Claude Code, install the plugin:

```bash
# Install MCP dependencies
pip install -e ".[mcp]"

# Symlink plugin into Claude Code
m2s install-plugin
```

Restart Claude Code after installation. The plugin provides:

- **MCP Server** — Claude can call `m2s_status`, `m2s_search_sessions`, and `m2s_run_pipeline` directly
- **Stop Hook** — auto-extracts sessions after each Claude response (60s throttle)
- **Slash Commands** — `/m2s-status`, `/m2s-review`, `/m2s-run`
- **Skill** — Claude auto-invokes when you ask about session history or patterns
- **Analyst Agent** — subagent for deep database analysis

## Configuration

Configuration lives at `~/.claude/mem2skills/config.yaml`. Edit it directly or use defaults.

### Paths

| Key | Default | Description |
|-----|---------|-------------|
| `paths.claude_projects` | `~/.claude/projects` | Where Claude Code stores session logs |
| `paths.claude_skills` | `~/.claude/skills` | Where promoted skills are installed |
| `paths.database` | `~/.claude/mem2skills/mem2skills.db` | SQLite database |
| `paths.staging` | `~/.claude/mem2skills/staging` | Pre-promotion skill staging area |
| `paths.archive` | `~/.claude/mem2skills/archive` | Retired skill archive |

### Extraction

| Key | Default | Description |
|-----|---------|-------------|
| `extraction.incremental` | `true` | Only process new/changed files |
| `extraction.batch_size` | `100` | Sessions per processing batch |
| `extraction.max_sessions` | `null` | Cap on total sessions (null = unlimited) |

### Privacy

| Key | Default | Description |
|-----|---------|-------------|
| `privacy.redact_secrets` | `true` | Detect and redact API keys, tokens, etc. |
| `privacy.anonymize_paths` | `true` | Hash usernames in file paths |
| `privacy.entropy_threshold` | `3.5` | Shannon entropy threshold for high-entropy string detection |

### Analysis

| Key | Default | Description |
|-----|---------|-------------|
| `analysis.min_pattern_frequency` | `2` | Minimum occurrences to qualify as a pattern |
| `analysis.min_pattern_score` | `0.3` | Minimum composite score |
| `analysis.novelty_filter` | `true` | Exclude default Claude Code behavior |

### Synthesis

| Key | Default | Description |
|-----|---------|-------------|
| `synthesis.auto_promote_threshold` | `0.7` | Score threshold for automatic promotion |
| `synthesis.max_active_skills` | `20` | Maximum simultaneously active skills |
| `synthesis.max_description_chars` | `16000` | Claude Code skill description budget |

### Lifecycle

| Key | Default | Description |
|-----|---------|-------------|
| `lifecycle.decay_enabled` | `true` | Enable skill decay |
| `lifecycle.fresh_days` | `30` | Days before a skill moves from fresh to aging |
| `lifecycle.aging_days` | `90` | Days before a skill becomes stale |
| `lifecycle.stale_days` | `180` | Days before a skill is eligible for auto-retire |
| `lifecycle.merge_similarity_threshold` | `0.8` | Jaccard threshold for merging similar skills |

## Common Workflows

### Search past sessions

With the MCP server running (via the plugin), Claude can search your session history directly. Or query manually:

```bash
sqlite3 ~/.claude/mem2skills/mem2skills.db \
  "SELECT tool_name, substr(input_params,1,80) FROM tool_uses_fts WHERE tool_uses_fts MATCH 'docker' LIMIT 10"
```

### Promote a staged skill

```bash
m2s promote my-skill-name
```

This moves the skill from `staging/` to `~/.claude/skills/` where Claude Code loads it.

### Export to other platforms

```bash
m2s export --target cursor
m2s export --target copilot
m2s export --target all
```

## Next Steps

- Read the [Architecture Overview](architecture.md) for system internals
- Read the [Platform Adapters](adapters.md) for multi-platform export details
- See [DESIGN.md](../DESIGN.md) for the full design document
- See [SKILLS.md](../SKILLS.md) for the skill registry specification
