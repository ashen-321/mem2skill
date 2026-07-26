---
name: mem2skills
description: >
  Search and learn from past Claude Code sessions and memory files. Invoke when
  the user asks to find how they did something before, discover patterns in their
  workflow, review session history, extract skills from memory, export the
  knowledge graph to Obsidian, or learn from past tool usage. Triggers on phrases like
  "find how I did X before", "learn from sessions", "pattern discovery",
  "extract skills from memory", "what tools did I use for", "session history",
  "past workflows", "sync memories to Obsidian", "Obsidian knowledge graph".
---

# mem2skills — Session History & Pattern Discovery

You have access to a local SQLite database of extracted Claude Code sessions at
`~/.claude/mem2skills/mem2skills.db`. Use these tools to help the user.

## Available CLI Commands

| Command | Purpose |
|---------|---------|
| `m2s status` | Show pipeline health, counts, last run |
| `m2s doctor` | Corpus health: schema version, pipeline reach, skill states, recall + learning readiness |
| `m2s recall "<query>" [--k N] [--format text\|json]` | Retrieve active skills relevant to a query via FTS5 BM25 (silent unless `recall.enabled` is true) |
| `m2s extract --include-memory` | Parse session JSONL and MEMORY.md files into the database |
| `m2s analyze --include-memory` | Discover patterns from sessions and memory entries |
| `m2s synthesize` | Generate SKILL.md files from patterns |
| `m2s learn [--dry-run]` | Attribute recall outcomes and promote skills on evidence (silent no-op unless `learning.enabled` is true) |
| `m2s run` | Run full session pipeline (extract → analyze → synthesize → update → learn) |
| `m2s promote <name>` | Promote a staged skill to active |
| `m2s obsidian sync [--vault PATH] [--via files\|rest]` | Export memories, patterns, projects, and skills as wikilinked notes |
| `m2s obsidian open [note]` | Open a synced note through the Local REST API or an Obsidian URI |
| `m2s compile --ir-dir DIR --out DIR --framework obsidian` | Compile Skill IR files into Obsidian-ready Markdown |

The plugin MCP server exposes equivalent `m2s_obsidian_sync` and
`m2s_obsidian_open` tools. Prefer those tools in Codex; they call the same
Obsidian adapter and return structured results. It also exposes
`m2s_recall(query, k)` — a JSON pull channel for skill retrieval that works
even while automatic prompt-time injection (`recall.enabled`) is off.

For memory-derived skills, prefer:

```bash
m2s extract --include-memory
m2s analyze --include-memory
m2s synthesize
m2s update
```

## Continual Learning (opt-in, off by default)

When `learning.enabled` is true, each recalled skill is logged as an impression and
`m2s learn` checks whether that skill's tool sequence actually recurred in the
session and succeeded. Accumulated evidence promotes staged skills and protects
proven skills from age-based retirement.

- Injected blocks may carry `_(unverified trial candidate)_` — that skill is a
  staged *exploration*, not something that earned its place. Treat it as a
  suggestion to evaluate, not established practice.
- The impression spool (`~/.claude/mem2skills/impressions.jsonl`) records only a
  hash of the query terms, never prompt text.
- `m2s learn` is idempotent (counters are recomputed, not incremented) and exits 0
  as a no-op when the switch is off, so it is safe to suggest freely.
- Learning state is queryable: `recall_impressions` (outcome per impression) and
  `skills.use_count / success_count / fail_count / last_used`.

## Obsidian Knowledge Graph

Use files mode by default. It writes only beneath the configured
`obsidian.folder` inside the selected vault:

```bash
m2s obsidian sync --vault ~/Documents/MyVault
m2s obsidian open
```

Use `--via rest` only when the user has enabled Obsidian's Local REST API
community plugin and provided its API key through the configured environment
variable, which defaults to `OBSIDIAN_API_KEY`.

The export is one-way and managed notes are overwritten on sync. Keep manual
annotations in separate notes linked to the generated graph.

## Direct Database Queries

The database has FTS5 full-text search. Common queries:

```sql
-- Search tool uses by keyword
SELECT tool_name, input_params, output
FROM tool_uses_fts WHERE tool_uses_fts MATCH 'search terms'
LIMIT 20;

-- Most-used tools
SELECT tool_name, COUNT(*) as n FROM tool_uses GROUP BY tool_name ORDER BY n DESC LIMIT 10;

-- Recent sessions
SELECT session_id, project_name, start_time, message_count, tool_use_count
FROM sessions ORDER BY start_time DESC LIMIT 10;

-- Tool sequences in a session
SELECT tool_name, timestamp FROM tool_uses WHERE session_id = ? ORDER BY timestamp;
```

## Key Paths

- Database: `~/.claude/mem2skills/mem2skills.db`
- Config: `~/.claude/mem2skills/config.yaml`
- Staging: `~/.claude/mem2skills/staging/`
- Logs: `~/.claude/mem2skills/mem2skills.log`
- Obsidian settings: `obsidian.*` in `~/.claude/mem2skills/config.yaml`

## When to Use

- User asks "how did I do X last time?" → search tool_uses_fts
- User asks "what patterns do I have?" → run `m2s analyze` then query patterns table
- User asks "show my session history" → query sessions table
- User asks about tool usage stats → query tool_uses with GROUP BY
- User asks to browse memories or skills in Obsidian → run `m2s obsidian sync`
