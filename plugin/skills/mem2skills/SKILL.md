---
description: >
  Search and learn from past Claude Code sessions. Invoke when the user asks to
  find how they did something before, discover patterns in their workflow, review
  session history, or learn from past tool usage. Triggers on phrases like
  "find how I did X before", "learn from sessions", "pattern discovery",
  "what tools did I use for", "session history", "past workflows".
---

# mem2skills — Session History & Pattern Discovery

You have access to a local SQLite database of extracted Claude Code sessions at
`~/.claude/mem2skills/mem2skills.db`. Use these tools to help the user.

## Available CLI Commands

| Command | Purpose |
|---------|---------|
| `m2s status` | Show pipeline health, counts, last run |
| `m2s extract` | Parse new session JSONL files into the database |
| `m2s run` | Run full pipeline (extract → analyze → synthesize → update) |
| `m2s analyze` | Discover patterns from sessions (Phase 2) |
| `m2s synthesize` | Generate SKILL.md files from patterns (Phase 3) |
| `m2s promote <name>` | Promote a staged skill to active |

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

## When to Use

- User asks "how did I do X last time?" → search tool_uses_fts
- User asks "what patterns do I have?" → run `m2s analyze` then query patterns table
- User asks "show my session history" → query sessions table
- User asks about tool usage stats → query tool_uses with GROUP BY
