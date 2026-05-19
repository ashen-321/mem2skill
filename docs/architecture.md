# Architecture Overview

## System Overview

mem2skills is a local-first continuous learning system. It reads Claude Code session logs, extracts structured data into SQLite, discovers patterns, and generates reusable skills — all offline, all deterministic, no LLM required.

```
~/.claude/
├── projects/                          # READ-ONLY — Claude Code session logs
│   └── <project>/
│       ├── *.jsonl                    # Raw session files
│       └── memory/MEMORY.md           # Native auto-memory
│
├── skills/                            # Native skill directory
│   └── <skill-name>/SKILL.md         # Promoted skills live here
│
└── mem2skills/                        # mem2skills system root
    ├── config.yaml                    # Configuration
    ├── mem2skills.db                  # Single SQLite database
    ├── staging/                       # Pre-promotion skills
    ├── archive/                       # Retired skills
    └── logs/                          # Processing logs
```

## Pipeline

The pipeline runs in four sequential phases:

```
Extract ──► Analyze ──► Synthesize ──► Update
```

### Extract

Parses JSONL session files from `~/.claude/projects/` using a two-pass approach:

1. **Pass 1** — Scan all entries, build a `{tool_use_id: result}` lookup map
2. **Pass 2** — Process entries sequentially, attach tool results from the map

Features:
- Incremental processing (tracks file byte offsets, skips unchanged files)
- Privacy redaction before storage (secrets, paths, entropy filtering)
- Handles subagent sessions (`subagents/agent-*.jsonl`)

### Analyze

Discovers recurring patterns from session data:

| Pattern Type | What It Detects |
|---|---|
| Tool Sequences | Repeated ordered tool chains (e.g., `Glob → Read → Edit → Bash`) |
| Error-Recovery | Failure → corrective action → success |
| Workflow Templates | Multi-step procedures for a task class |
| File Associations | Files frequently edited together |
| Command Patterns | Recurring Bash commands and flags |
| Preference Signals | User corrections and repeated instructions |

Patterns are scored by frequency, recency, complexity, cross-project presence, and success rate. Three novelty filters exclude low-value patterns: (1) `BASIC_TOOLS` gate for tool sequences (e.g., `Read → Edit` is not novel), (2) `TRIVIAL_COMMANDS` blocklist for command patterns (~50 universal shell commands like `ls`, `cat`, `grep` are excluded), and (3) ISF weighting to down-rank ubiquitous patterns.

### Synthesize

Generates `SKILL.md` files from high-scoring patterns using Jinja2 templates. No LLM involved — template selection is based on pattern type. Skills are written to `staging/` for human review.

### Update

Manages skill lifecycle: decay tiers (fresh → active → aging → stale), refresh on pattern re-observation, merge of similar skills, and auto-retirement of low-scoring stale skills.

## Database

Single SQLite file (`mem2skills.db`) with WAL mode for concurrent read safety.

### Tables

| Table | Purpose |
|-------|---------|
| `sessions` | Session metadata (project, model, timestamps, counts) |
| `messages` | Individual messages within sessions |
| `tool_uses` | Tool invocations with input/output |
| `patterns` | Discovered patterns with scores |
| `skills` | Skill registry (lifecycle state, decay tier, score) |
| `skill_usage` | When skills are invoked |
| `memory_entries` | Extracted MEMORY.md content |
| `pipeline_runs` | Execution history |
| `processing_log` | Detailed operation logs |
| `schema_version` | Migration tracking |

### Full-Text Search (FTS5)

Three FTS5 virtual tables with automatic trigger-based sync:

| FTS Table | Indexed Columns |
|-----------|----------------|
| `tool_uses_fts` | tool_name, input_params, output |
| `patterns_fts` | description, tool_sequence, context_tags |
| `memory_entries_fts` | content |

### Indexes

20+ indexes covering all common query patterns (by project, by time, by tool name, by score, etc.).

## Privacy

The privacy module runs **before** storage — raw PII never touches the database.

| Layer | What It Does |
|-------|-------------|
| Secret redaction | 20+ regex patterns (API keys, JWT, PEM, database URLs, etc.) |
| Path anonymization | Replaces `/home/<user>/` with `/home/user_<hash8>/` |
| Entropy filtering | Strings 40+ chars with Shannon entropy >= 3.5 → `[REDACTED]` |

## Claude Code Plugin

The plugin integrates mem2skills directly into Claude Code sessions:

```
plugin/
├── .claude-plugin/plugin.json   # Manifest
├── .mcp.json                    # MCP server config
├── hooks/                       # Stop hook for auto-extraction
├── commands/                    # Slash commands (/m2s-status, etc.)
├── skills/                      # Model-invokable skill
└── agents/                      # Analyst subagent
```

### MCP Server

Exposes three tools over stdio transport:

| Tool | Type | Purpose |
|------|------|---------|
| `m2s_status` | Read-only | Pipeline health, counts, recent sessions, top tools |
| `m2s_search_sessions` | Read-only | FTS5 search over tool uses |
| `m2s_run_pipeline` | Write | Trigger pipeline phases via subprocess |

Read-only tools open the database with `?mode=ro`. The pipeline runner shells out to the `m2s` CLI for safe isolation.

The tool logic lives in `src/mem2skills/mcp_tools.py` (pure functions, no fastmcp dependency) with `src/mem2skills/mcp_server.py` as a thin fastmcp wrapper. This separation allows testing without the MCP framework.

### Stop Hook

Fires after each Claude response. A 60-second throttle prevents redundant extraction — if the last run was < 60s ago, the hook exits immediately. Extraction runs in the background via `nohup`.

## Source Layout

```
src/mem2skills/
├── __init__.py              # Version
├── cli.py                   # Click CLI (m2s command)
├── config.py                # YAML config with defaults
├── mcp_server.py            # FastMCP wrapper
├── mcp_tools.py             # MCP tool logic (testable)
├── core/
│   └── extractor.py         # Two-pass JSONL parser
├── db/
│   ├── schema.py            # DDL, init_database, get_database_stats
│   ├── queries.py           # Shared query functions (FTS search, summaries)
│   └── models.py            # Dataclasses
├── privacy/
│   ├── redactor.py          # Redaction engine
│   └── patterns.py          # Secret detection regexes
└── adapters/
    └── __init__.py           # Platform export adapters (Phase 6)
```

## Dependencies

Core pipeline: `click`, `pyyaml`, `jinja2`, stdlib `sqlite3`. No LLM dependencies.

MCP server (optional): `fastmcp>=2.0.0` — installed via `pip install -e ".[mcp]"`.

## Design Principles

- **Local-only** — all data stays on disk, no cloud dependencies
- **Deterministic** — no LLM in the pipeline, reproducible outputs
- **Incremental** — only processes new data on each run
- **Privacy-first** — redaction before storage, never after
- **Minimal dependencies** — core pipeline uses only click, pyyaml, jinja2, stdlib sqlite3
