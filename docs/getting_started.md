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

All data passes through the privacy module before storage: secrets are redacted (48 regex patterns), paths are anonymized, and high-entropy strings (Shannon entropy ≥ 3.5) are filtered.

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
| `analysis.min_frequency` | `2` | Minimum occurrences to qualify as a pattern |
| `analysis.min_score` | `0.3` | Minimum composite score |
| `analysis.novelty_filter` | `true` | Filter basic-tool-only sequences (BASIC_TOOLS filter) |
| `analysis.include_memory` | `false` | Include memory-derived patterns |
| `analysis.lookback_days` | `180` | How far back to analyze sessions |

### Synthesis

| Key | Default | Description |
|-----|---------|-------------|
| `synthesis.auto_promote` | `false` | When `true`, install staged skills with score ≥ `auto_promote_threshold` automatically. Off by default — review with `m2s list` and install with `m2s promote <name>`. |
| `synthesis.auto_promote_threshold` | `0.85` | Score threshold used only when `auto_promote: true`. |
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

### Obsidian

| Key | Default | Description |
|-----|---------|-------------|
| `obsidian.vault` | `null` | Vault root directory (required for `m2s obsidian sync` in files mode) |
| `obsidian.folder` | `mem2skills` | Subfolder inside the vault owned by mem2skills |
| `obsidian.rest_api.base_url` | `http://127.0.0.1:27123` | Local REST API plugin endpoint (HTTPS: `https://127.0.0.1:27124`) |
| `obsidian.rest_api.api_key_env` | `OBSIDIAN_API_KEY` | Env var holding the API key (the key is never stored in config) |
| `obsidian.rest_api.verify_tls` | `false` | Accept the plugin's self-signed localhost certificate |

See the [Obsidian User Guide](obsidian_user_guide.md) for setup and usage.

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

### Browse the knowledge graph in Obsidian

Export memories, patterns, and skills into an Obsidian vault as a wikilinked
note graph:

```bash
m2s obsidian sync --vault ~/Documents/MyVault   # or set obsidian.vault in config
m2s obsidian open                               # open the Home index note
```

See the [Obsidian User Guide](obsidian_user_guide.md) for graph navigation,
live sync into a running instance, and troubleshooting.

## Upgrading

### From 0.1.1 to 0.4.0-dev

v0.4 introduces the **Skill IR pipeline** — a five-stage, agent-agnostic chain
(Mine → Abstract → Verify-RLVR → Verify-Game → Curate) that emits a typed
intermediate representation and compiles it into the format of your target
framework. Stages 3 and 4 are opt-in; the default profile is offline-deterministic.

**Upgrade steps:**

```bash
cd mem2skills
git pull
pip install -e ".[dev]"

# Migrate the database (additive: schema v3 → v4)
m2s init    # idempotent; creates the v0.4 tables alongside v0.1.1's
```

**New CLI commands:**

| Command | Stage | Purpose |
|---------|-------|---------|
| `m2s extract` | 1 | Existing extractor + new bridge that writes the `episodes` table read by Stage 2 |
| `m2s abstract --out <dir>` | 2 | Anti-unify episode clusters into candidate Skill IR YAMLs |
| `m2s verify --ir-dir <in> --out <out> [--enable-game]` | 3+4 | RLVR (deterministic) and optional game stage |
| `m2s curate --ir-dir <in> --out <out>` | 5 | MMR + cluster-dedupe selection of the active set |
| `m2s compile --ir-dir <in> --out <dist> --framework <fw\|all>` | — | Emit framework-native artefacts (claude_code, mcp, langgraph, crewai, letta, obsidian) |
| `m2s skill list [--ir-dir <dir>] [--status candidate\|rlvr_passed\|admitted]` | — | List Skill IRs with derived lifecycle status |
| `m2s skill show <path>` | — | Print one IR or every `*.yaml` in a directory |
| `m2s skill validate <file>` | — | Validate a Skill IR YAML against the schema |

The legacy `m2s analyze`, `m2s synthesize`, `m2s update` commands remain stable.

> **Staging directory.** Pick a separate path for v0.4 IRs (e.g.
> `~/.claude/mem2skills/ir/staging`) so v0.1 SKILL.md folders in
> `paths.staging` don't get mixed in with the new `<name>.yaml` files.
> `m2s list` covers v0.1 staged skills; `m2s skill list` covers v0.4 IRs.

For full details see `docs/new_mem2skills/DEPLOYMENT.md` and `OPERATIONS.md`.

### From 0.1.0 to 0.1.1

**What changed:** The analyzer now filters out low-level tool sequence skills (e.g., `read-edit-bash`, `bash-read-read`) that were just mechanical permutations of basic tools. Error recovery skills are now classified by error type for meaningful naming.

**Upgrade steps:**

```bash
# 1. Pull the latest code
cd mem2skills
git pull

# 2. Reinstall
pip install -e ".[dev]"

# 3. Remove old low-quality skills from ~/.claude/skills/
#    These are the basic-tool-only skills that should never have been created.
#    Review the list first:
ls ~/.claude/skills/ | grep -E '^(read|edit|write|bash|glob|grep|taskupdate)-'

#    Remove them (adjust the pattern to match your skills):
for d in ~/.claude/skills/{read,edit,write,bash,glob,grep,taskupdate}-*; do
  [ -d "$d" ] && echo "Removing: $d" && rm -rf "$d"
done

# 4. Clear old patterns and re-analyze
sqlite3 ~/.claude/mem2skills/mem2skills.db "DELETE FROM patterns WHERE pattern_type = 'tool_sequence';"
sqlite3 ~/.claude/mem2skills/mem2skills.db "DELETE FROM skills WHERE source_type = 'session_pattern' AND state != 'active';"

# 5. Re-run the pipeline
m2s run
```

**Key behavior changes:**
- Tool sequences composed entirely of basic tools (Read, Edit, Write, Bash, Glob, Grep, TaskUpdate, etc.) are no longer extracted as patterns
- Only sequences containing at least one distinctive tool (Agent, WebFetch, NotebookEdit, etc.) become tool sequence skills
- Error recovery patterns are classified by error type (test-failure, file-not-found, import-error, syntax-error, etc.)
- Generic error recovery patterns (unknown error type + all basic tools) are filtered out
- Error recovery skills are named by error type: `test-failure-bash-recovery` instead of `bash-error-read-edit-bash`

## Next Steps

- Read the [Architecture Overview](architecture.md) for system internals
- Read the [Platform Adapters](adapters.md) for multi-platform export details
- Read the [Obsidian User Guide](obsidian_user_guide.md) to browse your knowledge graph in Obsidian
- See [DESIGN.md](../DESIGN.md) for the full design document
- See [SKILLS.md](../SKILLS.md) for the skill registry specification
