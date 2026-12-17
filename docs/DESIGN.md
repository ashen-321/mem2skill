# mem2skills: Continuous Learning from Agent Memory to Dynamic Skills

## Design Document for Claude Code Implementation

---

## 1. Vision

**mem2skills** is a local-first continuous learning system that closes the loop between what Claude Code *does* and what it *knows*. It extracts structured knowledge from past Claude Code sessions, distills recurring patterns into reusable skills (SKILL.md), and dynamically maintains those skills as new sessions accumulate — all within Claude Code's native memory and skills infrastructure.

The result: Claude Code gets better at *your* work over time, without cloud training, without data export, entirely under your control.

```
 ┌──────────────────────────────────────────────────────────────────┐
 │                    CONTINUOUS LEARNING LOOP                      │
 │                                                                  │
 │   ┌──────────┐     ┌──────────┐     ┌──────────┐               │
 │   │  EXTRACT  │────▶│ ANALYZE  │────▶│SYNTHESIZE│               │
 │   │ Sessions  │     │ Patterns │     │  Skills  │               │
 │   └──────────┘     └──────────┘     └──────────┘               │
 │        ▲                                   │                     │
 │        │           ┌──────────┐            │                     │
 │        │           │  UPDATE  │            │                     │
 │        └───────────│  & Decay │◀───────────┘                    │
 │                    └──────────┘                                  │
 │                                                                  │
 └──────────────────────────────────────────────────────────────────┘
```

---

## 2. Source Analysis & Inspirations

### 2.1 Clawdbot Memory Architecture

Clawdbot (32K+ stars) implements a two-layer memory system running locally at `~/clawd/`:

| Layer | Storage | Purpose |
|-------|---------|---------|
| **Layer 1** | `memory/YYYY-MM-DD.md` | Append-only daily session logs |
| **Layer 2** | `MEMORY.md` | Curated long-term knowledge (compacted) |

**Key design decisions we adopt:**
- **Hybrid search**: `finalScore = (0.7 * vectorScore) + (0.3 * textScore)` — semantic search handles concepts while BM25 keyword search catches exact terms (function names, error codes)
- **Indexing pipeline**: file watcher → chunking (~400 tokens, 80-token overlap) → embeddings → SQLite via `sqlite-vec` + FTS5
- **Memory flush before compaction**: before summarizing old context, critical facts are flushed to disk, preventing knowledge loss during compression
- **Context vs Memory distinction**: context is ephemeral/bounded/costly; memory is persistent/unbounded/cheap/searchable

### 2.2 DataClaw Session Extraction

DataClaw extracts Claude Code conversation histories from `~/.claude/projects/` and provides the parsing blueprint:

**Session discovery**: iterates `~/.claude/projects/*/` directories, reads `.jsonl` session files including subagent sessions under `subagents/agent-*.jsonl`.

**Per-session data extracted:**
- `session_id`, `model`, `git_branch`, `start_time`, `end_time`
- Messages with role, content, thinking blocks, and tool uses
- Tool use details: tool name, input params, output, success/failure status
- Stats: message counts, tool use counts, token usage

**Critical implementation detail**: DataClaw's two-pass parsing — first pass builds a `{tool_use_id: result}` lookup map, second pass processes entries and attaches results to their corresponding tool calls. We must replicate this for reliable tool-use extraction.

**Privacy layers we adopt**: path anonymization (strip home dirs), username hashing, regex-based secret detection (20+ patterns), Shannon entropy analysis (>= 3.5 threshold for high-entropy strings).

### 2.3 Claude Code Native Infrastructure

Claude Code already provides the two systems we build on:

**Auto Memory** (`~/.claude/projects/<project>/memory/`):
- `MEMORY.md` — first 200 lines loaded at session start
- Topic files (e.g., `debugging.md`, `patterns.md`) — read on demand
- Claude reads/writes these during sessions

**Skills** (`~/.claude/skills/<name>/SKILL.md`):
- YAML frontmatter: `name`, `description`, `allowed-tools`, `user-invocable`, `disable-model-invocation`, `context`, `agent`, `model`
- Auto-discovered from `~/.claude/skills/` (personal) and `.claude/skills/` (project)
- Support for `scripts/`, `references/`, `assets/` subdirectories
- Dynamic context injection via `` !`command` `` syntax
- Description budget: 2% of context window (~16K chars fallback)
- Body loaded on invocation only; descriptions always in context

**The gap**: Memory and Skills are disconnected islands. Nothing analyzes past sessions to automatically populate either. mem2skills bridges this.

### 2.4 Ecosystem Patterns Informing the Design

**OpenViking** (ByteDance, 4K+ stars): L0/L1/L2 tiered context loading. We adopt the principle — load minimally, expand on demand.

**Project Intelligence**: Skill decay model (Pinned → Fresh → Aging → Stale). Reasoning progressions tracking how understanding evolves. Auto-synthesis every N sessions.

**Clawbot-skills**: ICE-Crawler pipeline (Frost → Glacier → Crystal → Residue) that harvests repos and produces skill specs. We adapt this into a lighter extraction pipeline.

---

## 3. Architecture

### 3.1 System Overview

```
~/.claude/
├── projects/
│   └── <project>/
│       ├── *.jsonl                     # Raw Claude Code sessions (READ-ONLY)
│       └── memory/
│           ├── MEMORY.md               # Auto-memory (native, first 200 lines loaded)
│           └── *.md                    # Topic files (native, on-demand)
│
├── skills/                             # Personal skills (native)
│   ├── deep-research/SKILL.md          # Pre-existing skills
│   └── ...
│
└── mem2skills/                         # ◀ OUR SYSTEM
    ├── config.yaml                     # Configuration
    ├── mem2skills.db                   # SQLite: sessions, patterns, registry (single DB)
    ├── mem2skills.db-wal               # WAL journal (auto-created by SQLite)
    ├── logs/                           # Processing logs
    │   └── runs/YYYY-MM-DD_HH-MM.json
    └── staging/                        # Candidate skills before promotion
        └── <skill-name>/SKILL.md
```

### 3.2 Core Components

```
┌─────────────────────────────────────────────────────────────────────┐
│                         mem2skills                                   │
│                                                                     │
│  ┌────────────┐  ┌──────────────┐  ┌─────────────┐  ┌───────────┐ │
│  │  Extractor  │─▶│   Analyzer   │─▶│ Synthesizer │─▶│  Updater  │ │
│  │             │  │              │  │             │  │           │ │
│  │ Parse JSONL │  │ Find patterns│  │ Generate    │  │ Decay/    │ │
│  │ Index in DB │  │ Cluster acts │  │ SKILL.md    │  │ Refresh/  │ │
│  │ Deduplicate │  │ Score freq   │  │ Stage for   │  │ Merge/    │ │
│  │             │  │              │  │ review      │  │ Retire    │ │
│  └────────────┘  └──────────────┘  └─────────────┘  └───────────┘ │
│                                                                     │
│  ┌─────────────────────────────────────────────────────────────────┐│
│  │                     Orchestrator (CLI + Skill)                  ││
│  │  m2s extract | m2s analyze | m2s synthesize | m2s update | m2s  ││
│  │  run (full pipeline) | m2s status | m2s promote | m2s retire   ││
│  └─────────────────────────────────────────────────────────────────┘│
└─────────────────────────────────────────────────────────────────────┘
```

---

## 4. Component Design

### 4.1 Extractor — Parse & Index Sessions

**Purpose**: Read raw `.jsonl` session files from `~/.claude/projects/`, parse them into structured records, and store them in a local SQLite database for efficient querying.

**Input**: `~/.claude/projects/<project>/*.jsonl`

**Output**: `~/.claude/mem2skills/mem2skills.db` (sessions, messages, tool_uses tables)

#### 4.1.1 Session Parser (adapt from DataClaw)

```python
# Core data structures

@dataclass
class ToolUse:
    tool: str           # "Read", "Edit", "Bash", "Grep", "Write", etc.
    input: dict         # Normalized tool input
    output: str | None  # Tool result (truncated to max_output_chars)
    status: str         # "success" | "error"

@dataclass
class Message:
    role: str           # "user" | "assistant"
    content: str        # Text content
    thinking: str | None  # Extended thinking (if present)
    tool_uses: list[ToolUse]
    timestamp: str | None  # May not be present in all JSONL formats

@dataclass
class Session:
    session_id: str     # Derived from JSONL filename (stem)
    project: str        # Decoded project path
    model: str
    git_branch: str | None
    start_time: str     # From first entry with timestamp, or file mtime
    end_time: str       # From last entry with timestamp, or file mtime
    messages: list[Message]
    stats: SessionStats
```

**Parsing algorithm** (two-pass, from DataClaw):
1. **Pass 1** — Scan all entries for `type="user"` with `type="tool_result"` content blocks. Build lookup: `{tool_use_id: {output, status}}`.
2. **Pass 2** — Process entries sequentially:
   - First entry with `cwd` → extract session metadata
   - `type="user"` → extract text content (string or list-of-blocks)
   - `type="assistant"` → process content blocks: `text`, `thinking`, `tool_use` (attach results from pass-1 map)

**JSONL format verification**: Before implementing the parser, sample 5+ real JSONL files from `~/.claude/projects/` and document the actual field inventory. Build the schema from observed reality. Key fields to verify: per-entry timestamps, token counts, session boundaries, subagent linkage format.

**Incremental processing**: Two-layer strategy:
1. **Fast path**: Compare file mtime — skip entirely if unchanged since last run.
2. **Incremental path**: If mtime changed, `seek()` to last-processed byte offset and parse only new entries. Track offsets per file in `mem2skills.db`.

#### 4.1.2 SQLite Schema

All tables live in a single `mem2skills.db` with WAL mode for concurrent read safety.

```sql
-- Database initialization
PRAGMA journal_mode=WAL;              -- Safe concurrent reads, crash resilience
PRAGMA foreign_keys=ON;

-- Schema versioning for future migrations
CREATE TABLE schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT (datetime('now')),
    description TEXT
);
INSERT INTO schema_version (version, description) VALUES (1, 'Initial schema');

-- File tracking for incremental processing
CREATE TABLE tracked_files (
    file_path TEXT PRIMARY KEY,
    last_offset INTEGER NOT NULL DEFAULT 0,  -- Byte offset of last processed position
    last_mtime REAL NOT NULL,                -- File modification time
    last_size INTEGER NOT NULL               -- File size at last processing
);

CREATE TABLE sessions (
    session_id TEXT PRIMARY KEY,
    project TEXT NOT NULL,
    model TEXT,
    git_branch TEXT,
    start_time TEXT,
    end_time TEXT,
    message_count INTEGER,
    tool_use_count INTEGER,
    processed_at TEXT,
    source_file TEXT         -- Path to the source JSONL file
);

CREATE TABLE messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT,
    thinking TEXT,
    seq INTEGER,            -- Message order within session
    timestamp TEXT
);

CREATE TABLE tool_uses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER REFERENCES messages(id) ON DELETE CASCADE,
    session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
    tool TEXT NOT NULL,
    input_json TEXT,        -- JSON-serialized input
    output_text TEXT,       -- Truncated output
    status TEXT,
    project TEXT
);

-- FTS5 with content= linkage (external content tables, no data duplication)
CREATE VIRTUAL TABLE messages_fts USING fts5(
    content, thinking,
    content=messages, content_rowid=id,
    tokenize='porter'
);
CREATE VIRTUAL TABLE tool_uses_fts USING fts5(
    tool, input_json, output_text,
    content=tool_uses, content_rowid=id,
    tokenize='porter'
);

-- Triggers to keep FTS indexes in sync
CREATE TRIGGER messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, content, thinking) VALUES (new.id, new.content, new.thinking);
END;
CREATE TRIGGER messages_ad AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, content, thinking) VALUES ('delete', old.id, old.content, old.thinking);
END;
CREATE TRIGGER tool_uses_ai AFTER INSERT ON tool_uses BEGIN
    INSERT INTO tool_uses_fts(rowid, tool, input_json, output_text) VALUES (new.id, new.tool, new.input_json, new.output_text);
END;
CREATE TRIGGER tool_uses_ad AFTER DELETE ON tool_uses BEGIN
    INSERT INTO tool_uses_fts(tool_uses_fts, rowid, tool, input_json, output_text) VALUES ('delete', old.id, old.tool, old.input_json, old.output_text);
END;

-- Indexes for pattern analysis queries
CREATE INDEX idx_tool_uses_tool ON tool_uses(tool);
CREATE INDEX idx_tool_uses_session ON tool_uses(session_id);
CREATE INDEX idx_tool_uses_project ON tool_uses(project);
CREATE INDEX idx_messages_session ON messages(session_id);
CREATE INDEX idx_sessions_project ON sessions(project);
CREATE INDEX idx_sessions_time ON sessions(start_time);
```

#### 4.1.3 Privacy & Redaction

Apply before storing in DB (never store raw PII):
- **Path anonymization**: Strip `/home/<user>/` and `/Users/<user>/` prefixes, replace username with `user_<hash8>`
- **Secret redaction**: 20+ regex patterns from DataClaw (JWT, API keys, PEM blocks, database URLs, bearer tokens, etc.)
- **Entropy filter**: Strings 40+ chars with Shannon entropy >= 3.5 and mixed character types → `[REDACTED]`
- **Custom redaction**: User-configured strings in `config.yaml`

### 4.2 Analyzer — Discover Patterns

**Purpose**: Process the session database to identify recurring patterns, workflows, and techniques that are candidates for skill synthesis.

**Input**: `~/.claude/mem2skills/mem2skills.db` (sessions, messages, tool_uses tables)

**Output**: `~/.claude/mem2skills/mem2skills.db` (patterns table, same database)

#### 4.2.1 Pattern Types

| Pattern Type | What We Look For | Example |
|---|---|---|
| **Tool Sequences** | Repeated ordered tool use chains | `Glob → Read → Edit → Bash(test)` = "TDD edit cycle" |
| **Error-Recovery** | Tool failure → corrective action | `Bash(npm test) fails → Edit → Bash(npm test) passes` |
| **Workflow Templates** | Multi-step procedures for a task class | "Add API endpoint: schema → handler → route → test" |
| **File Associations** | Files frequently edited together | `routes.py` + `schemas.py` + `tests/test_routes.py` |
| **Command Patterns** | Frequently used Bash commands/flags | `pytest -xvs -k "test_name"`, `git stash && git pull` |
| **Preference Signals** | User corrections or repeated instructions | "use pnpm not npm", "always run type-check first" |

#### 4.2.2 Analysis Pipeline

```python
# Tools that are part of basic coding workflow — sequences composed
# entirely of these are not distinctive enough to become skills.
BASIC_TOOLS = {
    "Read", "Edit", "Write", "Bash", "Glob", "Grep",
    "TaskUpdate", "TaskCreate", "TaskGet", "TaskList", "TaskOutput",
    "AskUserQuestion", "EnterPlanMode", "ExitPlanMode", "ToolSearch",
}

# Error classifiers: (regex, label) — first match wins
ERROR_CLASSIFIERS = [
    (r"FileNotFoundError|ENOENT|not found",       "file-not-found"),
    (r"ModuleNotFoundError|ImportError",            "import-error"),
    (r"SyntaxError|IndentationError",               "syntax-error"),
    (r"FAILED|AssertionError|test.*fail",           "test-failure"),
    (r"PermissionError|EACCES|permission denied",  "permission-error"),
    (r"TypeError|AttributeError|NameError",         "type-error"),
    (r"ConnectionError|timeout|ECONNREFUSED",       "connection-error"),
    (r"command not found|not recognized",           "command-not-found"),
    (r"merge conflict|CONFLICT",                    "merge-conflict"),
]

def analyze(db: SessionsDB, config: Config) -> list[Pattern]:
    patterns = []

    # 1. Tool sequence mining (with BASIC_TOOLS filter)
    sequences = extract_tool_sequences(db, min_length=3, min_occurrences=3)
    # Filter: skip sequences composed entirely of basic tools.
    # "Read → Edit → Bash" is just coding — not a distinctive skill.
    # Only keep sequences with at least one non-basic tool (Agent, WebFetch, etc.)
    sequences = [s for s in sequences if not all(t in BASIC_TOOLS for t in s)]
    # Weight by inverse session frequency (rare-across-sessions = more distinctive)
    patterns.extend(score_sequences(sequences, idf_weight=True))

    # 2. Error-recovery patterns (with error classification)
    failures = db.query_tool_uses(status="error")
    for failure in failures:
        recovery = find_recovery_sequence(db, failure)
        if recovery:
            error_type = classify_error(failure.output, ERROR_CLASSIFIERS)
            # Filter: skip generic errors (unknown type + all basic tools)
            all_tools = [failure.tool] + recovery.tools
            if error_type == "unknown" and all(t in BASIC_TOOLS for t in all_tools):
                continue
            patterns.append(ErrorRecoveryPattern(failure, recovery, error_type))

    # 3. File co-edit analysis
    coedits = find_file_coedits(db, min_cooccurrence=3)
    patterns.extend(coedits)

    # 4. Command frequency analysis
    commands = db.query_tool_uses(tool="Bash")
    frequent = find_frequent_commands(commands, min_count=5)
    patterns.extend(frequent)

    # 5. Preference extraction (routed to memory, not skills)
    corrections = extract_corrections(db)
    patterns.extend(corrections)

    return deduplicate_and_rank(patterns)
```

**Noise filtering strategy**: Naive N-gram extraction produces hundreds of meaningless patterns (`Read → Edit → Bash` appears in nearly every session). We apply two filters:

1. **Basic tools filter**: Any sequence composed entirely of basic tools (Read, Edit, Write, Bash, Glob, Grep, etc.) is skipped. These are just "coding" — every session uses them in various orders. Only sequences with at least one distinctive tool (Agent, WebFetch, NotebookEdit, etc.) survive as tool sequence skills.
2. **Trivial commands filter**: Command patterns are checked against a `TRIVIAL_COMMANDS` blocklist (~50 entries) of universal shell commands (`ls`, `cat`, `grep`, `find`, `mkdir`, `chmod`, `python3`, etc.). These carry zero skill value — every developer uses them constantly. Only specialized commands (`pytest`, `docker compose`, `terraform`, `kubectl`, etc.) survive as command pattern skills.
3. **Error classification filter**: Error-recovery patterns are classified by error type (test-failure, file-not-found, import-error, etc.) using regex matching on error output. Generic errors (unknown type + all basic tools) are filtered. Classified errors produce semantically named skills like `test-failure-bash-recovery` instead of `bash-error-read-edit-bash`.
4. **Inverse session frequency (ISF)**: Weight surviving sequences by how distinctive they are. A pattern appearing in 90% of sessions is uninformative; one in 15% is interesting.

#### 4.2.3 Pattern Scoring

Each pattern receives a composite score:

```
score = (
    0.35 * frequency_score +      # How often does this appear?
    0.25 * recency_score +        # More recent = higher weight
    0.20 * complexity_score +     # Multi-step patterns > simple ones
    0.10 * cross_project_score +  # Appears across projects? Higher value
    0.10 * success_rate           # Did the pattern lead to successful outcomes?
)
```

- `frequency_score` = `min(1.0, occurrences / (2 * min_occurrences))`
- `recency_score` = exponential decay, half-life of 30 days
- `complexity_score` = `min(1.0, unique_steps / 8)`
- `cross_project_score` = `min(1.0, log2(distinct_projects + 1) / log2(6))` — log scale, saturates at 5 projects instead of 3
- `success_rate` = proportion of occurrences without subsequent error/retry

**Threshold**: Patterns with `score >= 0.5` are candidates for skill synthesis.

#### 4.2.4 Pattern Storage

Stored in `mem2skills.db` alongside sessions:

```sql
CREATE TABLE patterns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL,           -- "tool_sequence", "error_recovery", "command", "memory_knowledge", etc.
    name TEXT,                    -- Human-readable label
    description TEXT,
    signature TEXT UNIQUE,        -- Dedupe key (hash of normalized pattern)
    score REAL,
    novelty_score REAL,           -- How distinctive vs. default Claude behavior
    frequency INTEGER,
    first_seen TEXT,
    last_seen TEXT,
    source_type TEXT NOT NULL DEFAULT 'session',  -- "session" | "memory" | "hybrid"
    session_ids TEXT,             -- JSON array of contributing sessions
    memory_entry_ids TEXT,        -- JSON array of contributing memory entries (if source=memory)
    details_json TEXT,            -- Full pattern details
    status TEXT DEFAULT 'candidate'  -- "candidate" | "synthesized" | "rejected" | "merged"
);

CREATE INDEX idx_patterns_status ON patterns(status);
CREATE INDEX idx_patterns_score ON patterns(score);
CREATE INDEX idx_patterns_type ON patterns(type);
```

### 4.3 Synthesizer — Generate Skills

**Purpose**: Transform high-scoring patterns into valid Claude Code SKILL.md files, staged for human review before promotion.

**Input**: `~/.claude/mem2skills/mem2skills.db` (patterns with `score >= threshold`)

**Output**: `~/.claude/mem2skills/staging/<skill-name>/SKILL.md` + new entry in `skill_registry` table

#### 4.3.1 Skill Generation Strategy

The Synthesizer does NOT use an LLM to generate skills. It uses **template-based generation** with structured pattern data. This keeps the system deterministic, fast, and offline-capable.

**Template selection by pattern type:**

| Pattern Type | Skill Structure |
|---|---|
| Tool Sequence | Full workflow with process code, intent classification, semantic process steps (action/reasoning/verification), trigger conditions, reasoning guidelines, verification checklist, and self-learning hooks |
| Error-Recovery | Diagnostic reasoning, root-cause analysis, classified recovery process with semantic steps, verification, and success-rate tracking |
| Command Pattern | Command catalog with trigger conditions, execution reasoning guidelines, and self-learning |
| Preference Signal | Behavioral rule (routed to memory, not skill) |
| File Association | Co-edit guide with change propagation reasoning and self-learning |

#### 4.3.2 SKILL.md Template

Each generated skill includes six components: (i) a **process code** for traceability, (ii) **semantic process steps** with action/reasoning/verification per tool, (iii) **trigger conditions**, (iv) **reasoning guidelines**, (v) a **verification checklist**, and (vi) **self-learning** hooks.

The `TOOL_SEMANTICS` mapping (16 entries) converts raw tool names into semantic steps. For example, `Agent` becomes "Delegate complex subtask to specialized subagent" with reasoning "Break down the problem — identify which aspect requires focused exploration or parallel execution."

Intent classification maps tool combinations to workflow types: `subagent-orchestration`, `research-and-integration`, `notebook-analysis`, `parallel-task-orchestration`, `mcp-integration`, or `automated-workflow`.

```markdown
---
name: {skill_name}
description: >
  {description}
  Process code: {process_code}. Capabilities: {capabilities}.
  Auto-generated by mem2skills from {occurrence_count} sessions across
  {project_count} projects. Last observed: {last_seen}.
user-invocable: {true if workflow, false if behavioral}
disable-model-invocation: false
allowed-tools: {inferred from tool_uses in pattern}
metadata:
  generator: mem2skills
  version: "1.1"
  pattern_id: {pattern_id}
  process_code: {process_code}
  intent: {intent}
  score: {score}
  frequency: {frequency}
  decay_tier: fresh
---

# {Skill Title}

**Process Code**: `{process_code}`
**Intent**: {intent}
**Capabilities**: {capabilities}

{Generated description of what this skill does and when to use it.}

## Trigger Conditions

{When to activate this skill — derived from tool types and intent.}

## Process Steps

### P1. {Semantic action name}

- **Tool**: `{tool_name}`
- **Action**: {What this step does}
- **Reasoning**: {How to think about this step}
- **Verify**: {How to confirm this step succeeded}

### P2. ...

## Reasoning Guidelines

{Pre-execution analysis steps — assess fit, verify prerequisites, define success criteria.}

## Verification

{Post-execution checklist — goal achieved, files valid, no side effects.}

## Self-Learning

- **Track outcomes**: Note whether the workflow achieved its goal
- **Success rate**: {rate}% across {frequency} observations
- **Adaptation**: If a step consistently fails, investigate root cause before retrying
- **Feedback**: If this skill produces suboptimal results, flag for review

## Context

- Observed {occurrence_count} times across {project_count} project(s)
- Pattern score: {score}
- Projects: {project_list}
```

#### 4.3.3 Allowed-Tools Inference

Extract from the pattern's tool uses with smart command parsing:
```python
# Common multi-word command patterns that need deeper parsing
MODULE_COMMANDS = {"python -m", "python3 -m", "npm run", "npx", "docker compose", "cargo"}

def infer_allowed_tools(pattern: Pattern) -> list[str]:
    tools = set()
    for tool_use in pattern.tool_uses:
        if tool_use.tool == "Bash":
            cmd = tool_use.input.get("command", "").strip()
            if not cmd:
                continue
            bash_scope = _parse_bash_scope(cmd)
            if bash_scope:
                tools.add(f"Bash({bash_scope})")
        else:
            tools.add(tool_use.tool)
    return sorted(tools)

def _parse_bash_scope(cmd: str) -> str | None:
    """Extract a scoped Bash permission from a command string.

    Returns a permission pattern like 'pytest *' or 'python -m pytest *'.
    Avoids overly broad permissions like 'python *'.
    """
    parts = cmd.split()
    if not parts:
        return None

    # Handle module-style commands: "python -m pytest ..." → "python -m pytest *"
    if len(parts) >= 3 and f"{parts[0]} {parts[1]}" in MODULE_COMMANDS:
        return f"{parts[0]} {parts[1]} {parts[2]} *"

    # Handle run-style commands: "npm run test" → "npm run test *"
    if len(parts) >= 2 and f"{parts[0]} {parts[1]}" in MODULE_COMMANDS:
        return f"{parts[0]} {parts[1]} *" if len(parts) == 2 else f"{parts[0]} {parts[1]} {parts[2]} *"

    # Default: first word + wildcard, but skip overly broad interpreters
    if parts[0] in ("python", "python3", "node", "ruby", "perl", "sh", "bash"):
        return None  # Too broad — skip rather than grant "python *"

    return f"{parts[0]} *"
```

#### 4.3.4 Preference Signals → Memory (not Skills)

Preference signals (user corrections, repeated instructions) go to auto-memory instead.

**Important**: Never write directly to `MEMORY.md` — the user may have carefully curated its 200-line content. Instead, write to a dedicated topic file and add a single reference line.

```python
TOPIC_FILE = "preferences-m2s.md"
REFERENCE_LINE = f"- See [{TOPIC_FILE}]({TOPIC_FILE}) for auto-discovered preferences\n"

def write_preference_to_memory(preference: PreferencePattern, project: str):
    memory_dir = Path(f"~/.claude/projects/{project}/memory").expanduser()
    memory_dir.mkdir(parents=True, exist_ok=True)

    topic_file = memory_dir / TOPIC_FILE
    memory_file = memory_dir / "MEMORY.md"

    entry = f"- {preference.description} (observed {preference.frequency}x)\n"

    # Write to topic file (create or append, with dedup)
    existing = topic_file.read_text() if topic_file.exists() else ""
    if entry not in existing:
        with open(topic_file, "a") as f:
            f.write(entry)

    # Add reference in MEMORY.md if not already there (one-time, single line)
    if memory_file.exists():
        memory_content = memory_file.read_text()
        if TOPIC_FILE not in memory_content:
            with open(memory_file, "a") as f:
                f.write(REFERENCE_LINE)
```

### 4.4 Updater — Lifecycle Management

**Purpose**: Manage the lifecycle of generated skills — decay stale ones, refresh active ones, merge overlapping ones, and retire obsolete ones.

#### 4.4.1 Decay Tiers

Inspired by Project Intelligence's decay model:

| Tier | Age Since Last Seen | Action |
|------|--------------------|-|
| **Pinned** | N/A (manual) | Never decays. User explicitly pinned. |
| **Fresh** | < 30 days | Full description in context budget. |
| **Active** | 30–90 days | Full description in context budget. |
| **Aging** | 90–180 days | Registry tracks tier; no modification to installed SKILL.md. |
| **Stale** | > 180 days | Excluded from context budget. Candidate for auto-retirement. |
| **Retired** | > 180 days + score < 0.3 | Moved to `~/.claude/mem2skills/archive/`. Removed from skills directory. |

**Critical rule**: The Updater NEVER modifies an installed SKILL.md in `~/.claude/skills/` in-place. The user may have hand-edited it. Instead:
- Decay tier is tracked in the `skill_registry` table (see §4.6).
- When a tier transition requires changing the SKILL.md (e.g., Stale → set `disable-model-invocation: true`), the Updater regenerates from the registry's stored template and writes to staging for review, or auto-applies only if the installed file matches the registry's `content_hash`.
- If the installed file has been user-modified (hash mismatch), the Updater logs a warning and skips.

#### 4.4.2 Refresh Mechanism

When the analyzer finds a pattern that matches an existing skill:
1. Update `last_seen` in the `skill_registry` table
2. Bump decay tier back to **Fresh**
3. If the pattern has evolved (new steps, different tool sequence), generate an updated SKILL.md in staging
4. Log the transition in `skill_transitions` table

#### 4.4.3 Merge Detection

When two skills have overlapping patterns (Jaccard similarity of tool sequences > 0.8):
1. Flag both for review
2. Generate a merged candidate in staging
3. Log merge proposal in the `skill_registry` table (see §4.6)

#### 4.4.4 Registry

The skill registry lives in `mem2skills.db` as SQLite tables (not a JSON file). This provides atomicity, concurrent access safety, and relational queries. See **§4.6 Skill Registry** for the full design.

### 4.5 Memory Discovery & Knowledge Extraction

**Purpose**: Scan existing auto-memory files (`~/.claude/projects/*/memory/`) to extract curated knowledge that can inform pattern analysis and skill generation. This closes the loop — the agent's accumulated memory becomes a source of skill candidates alongside raw session data.

#### 4.5.1 Why Memory as a Source

Claude Code's auto-memory files contain *already curated* knowledge: patterns the agent (or user) found important enough to write down. This is higher-signal than raw session mining:

| Source | Signal Quality | Volume | Example |
|--------|---------------|--------|---------|
| Raw JSONL sessions | Low (noisy) | High | 1000s of tool calls |
| MEMORY.md | High (curated) | Low | 50–200 lines of distilled knowledge |
| Topic files (*.md) | High (organized) | Medium | Debugging tips, workflow notes |

Memory-derived patterns skip the noise-filtering problem entirely — if something is in memory, the agent already deemed it worth remembering.

#### 4.5.2 Memory Discovery Pipeline

```python
def discover_memory_files(projects_dir: Path) -> list[MemoryFile]:
    """Scan all projects for memory files."""
    memory_files = []
    for project_dir in projects_dir.iterdir():
        memory_dir = project_dir / "memory"
        if not memory_dir.is_dir():
            continue
        for md_file in memory_dir.glob("*.md"):
            memory_files.append(MemoryFile(
                path=md_file,
                project=project_dir.name,
                file_type="primary" if md_file.name == "MEMORY.md" else "topic",
                topic=md_file.stem if md_file.name != "MEMORY.md" else None,
            ))
    return memory_files

@dataclass
class MemoryFile:
    path: Path
    project: str
    file_type: str       # "primary" (MEMORY.md) or "topic" (other *.md)
    topic: str | None    # Topic name from filename (e.g., "debugging", "patterns")
```

#### 4.5.3 Knowledge Extraction from Memory

Memory files are parsed into structured knowledge entries:

```python
@dataclass
class KnowledgeEntry:
    content: str              # The raw text
    entry_type: str           # "rule", "pattern", "preference", "reference"
    project: str              # Source project
    topic: str | None         # Source topic file
    confidence: float         # 1.0 for explicit rules, 0.7 for inferred patterns

def extract_knowledge(memory_file: MemoryFile) -> list[KnowledgeEntry]:
    """Parse a memory file into structured knowledge entries."""
    entries = []
    content = memory_file.path.read_text()

    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue

        entry_type = classify_entry(line)
        entries.append(KnowledgeEntry(
            content=line.lstrip("- "),
            entry_type=entry_type,
            project=memory_file.project,
            topic=memory_file.topic,
            confidence=1.0 if entry_type == "rule" else 0.7,
        ))

    return entries

def classify_entry(line: str) -> str:
    """Classify a memory line by type using keyword heuristics."""
    lower = line.lower()
    # Rules: explicit instructions ("always", "never", "must", "use X not Y")
    if any(kw in lower for kw in ("always", "never", "must", "don't", "do not", "use .* not")):
        return "rule"
    # Preferences: tool/style choices
    if any(kw in lower for kw in ("prefer", "instead of", "rather than", "default to")):
        return "preference"
    # References: file paths, links, commands
    if any(kw in lower for kw in ("see ", "refer to", "located at", "defined in")):
        return "reference"
    # Default: general pattern
    return "pattern"
```

#### 4.5.4 Memory → Pattern Promotion

Knowledge entries are promoted to patterns when they appear across multiple projects or reinforce session-derived patterns:

```python
def extract_memory_knowledge(db: SessionsDB, config: Config) -> list[Pattern]:
    """Extract patterns from auto-memory files across all projects."""
    all_entries = []
    projects_dir = Path(config.claude_projects_dir).expanduser()

    for mf in discover_memory_files(projects_dir):
        entries = extract_knowledge(mf)
        all_entries.extend(entries)

    # Group by normalized content (fuzzy dedup)
    clusters = cluster_similar_entries(all_entries, threshold=0.8)

    patterns = []
    for cluster in clusters:
        # Cross-project entries are high-value
        projects = {e.project for e in cluster}
        if len(cluster) >= 2 or len(projects) >= 2:
            pattern = MemoryPattern(
                name=generate_pattern_name(cluster[0].content),
                description=cluster[0].content,
                entry_type=cluster[0].entry_type,
                frequency=len(cluster),
                projects=list(projects),
                source="memory",
            )
            # Memory-derived patterns get a confidence boost
            pattern.score = compute_memory_score(pattern, config)
            patterns.append(pattern)

    return patterns
```

**Scoring for memory-derived patterns**: Memory entries get a confidence multiplier (1.2x) since they represent already-curated knowledge. Cross-project memory entries (same rule in 2+ projects) get an additional boost.

#### 4.5.5 Memory Knowledge Storage

```sql
-- Stored in mem2skills.db alongside sessions and patterns
CREATE TABLE memory_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project TEXT NOT NULL,
    source_file TEXT NOT NULL,       -- Path to the memory file
    topic TEXT,                      -- Topic name (NULL for MEMORY.md)
    content TEXT NOT NULL,
    entry_type TEXT NOT NULL,        -- "rule", "pattern", "preference", "reference"
    content_hash TEXT NOT NULL,      -- For dedup across runs
    first_seen TEXT,
    last_seen TEXT,
    promoted_to_pattern_id INTEGER REFERENCES patterns(id)
);

CREATE INDEX idx_memory_content_hash ON memory_entries(content_hash);
CREATE INDEX idx_memory_project ON memory_entries(project);
```

### 4.6 Skill Registry — Detailed Design

**Purpose**: Central tracking system for all skills throughout their lifecycle. The registry is the single source of truth for what skills exist, their state, lineage, and relationship to source patterns and memory.

#### 4.6.1 Why SQLite (Not JSON)

The original design used `registry.json`. This was changed because:
- **Atomicity**: JSON requires read-modify-write; a crash mid-write corrupts the file. SQLite transactions are atomic.
- **Concurrency**: PostSessionEnd hooks and manual `m2s run` can execute simultaneously. SQLite with WAL mode handles concurrent readers safely.
- **Queries**: "Find all skills in decay tier X with score below Y" is a SQL query, not a JSON traversal.
- **Single source**: Everything in one `mem2skills.db` — no cross-file consistency concerns.

#### 4.6.2 Registry Schema

```sql
-- Skill registry: tracks every skill from discovery through retirement
CREATE TABLE skill_registry (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    skill_name TEXT UNIQUE NOT NULL,         -- e.g., "tdd-edit-cycle"
    display_name TEXT NOT NULL,              -- e.g., "TDD Edit Cycle"

    -- Lifecycle state
    status TEXT NOT NULL DEFAULT 'staged',   -- See state machine below
    decay_tier TEXT NOT NULL DEFAULT 'fresh', -- "pinned"|"fresh"|"active"|"aging"|"stale"
    pinned BOOLEAN NOT NULL DEFAULT 0,

    -- Scoring
    score REAL NOT NULL DEFAULT 0.0,
    frequency INTEGER NOT NULL DEFAULT 0,
    novelty_score REAL NOT NULL DEFAULT 0.0,

    -- Provenance
    source_type TEXT NOT NULL,               -- "session_pattern"|"memory_knowledge"|"merged"|"manual"
    pattern_id INTEGER REFERENCES patterns(id),
    source_projects TEXT NOT NULL DEFAULT '[]',  -- JSON array of project names

    -- Versioning
    version INTEGER NOT NULL DEFAULT 1,
    content_hash TEXT,                       -- SHA-256 of installed SKILL.md content
    template_content TEXT,                   -- The generated SKILL.md content (for regeneration)

    -- Paths
    staging_path TEXT,                       -- Path in staging dir (when staged)
    installed_path TEXT,                     -- Path in ~/.claude/skills/ (when promoted)

    -- Timestamps
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    promoted_at TEXT,                        -- When moved from staging to skills
    last_refreshed_at TEXT,                  -- When last bumped by new pattern match
    retired_at TEXT,

    -- Metadata
    allowed_tools TEXT DEFAULT '[]',         -- JSON array of tool permissions
    description TEXT,                        -- Skill description for context budget
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Track skill state transitions for auditability
CREATE TABLE skill_transitions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    skill_id INTEGER NOT NULL REFERENCES skill_registry(id),
    from_status TEXT,
    to_status TEXT NOT NULL,
    from_tier TEXT,
    to_tier TEXT,
    reason TEXT,                             -- Why the transition happened
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Track merge proposals between overlapping skills
CREATE TABLE skill_merge_proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    skill_a_id INTEGER NOT NULL REFERENCES skill_registry(id),
    skill_b_id INTEGER NOT NULL REFERENCES skill_registry(id),
    similarity REAL NOT NULL,                -- Jaccard similarity score
    merged_skill_id INTEGER REFERENCES skill_registry(id),  -- Result (if accepted)
    status TEXT NOT NULL DEFAULT 'pending',  -- "pending"|"accepted"|"rejected"
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Pipeline run log (replaces logs/runs/*.json for structured querying)
CREATE TABLE pipeline_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'running',  -- "running"|"completed"|"failed"
    sessions_processed INTEGER DEFAULT 0,
    patterns_found INTEGER DEFAULT 0,
    skills_staged INTEGER DEFAULT 0,
    skills_promoted INTEGER DEFAULT 0,
    skills_decayed INTEGER DEFAULT 0,
    error_message TEXT
);

CREATE INDEX idx_registry_status ON skill_registry(status);
CREATE INDEX idx_registry_tier ON skill_registry(decay_tier);
CREATE INDEX idx_registry_score ON skill_registry(score);
CREATE INDEX idx_transitions_skill ON skill_transitions(skill_id);
```

#### 4.6.3 Skill State Machine

```
                  ┌──────────────────────────────────────────────┐
                  │                                              │
                  ▼                                              │
  discovered ──► staged ──► promoted ──► active ──► stale ──► retired
                  │            ▲          │  ▲        │
                  │            │          │  │        │
                  └─rejected   │          ▼  │        └─► archived
                               │       aging─┘
                               │          │
                               └──────────┘
                               (refresh: new pattern match
                                bumps back to active/fresh)
```

**State definitions:**

| Status | Where it lives | Description |
|--------|---------------|-------------|
| `discovered` | DB only | Pattern identified, not yet synthesized into SKILL.md |
| `staged` | `~/.claude/mem2skills/staging/<name>/` | SKILL.md generated, awaiting review |
| `promoted` | `~/.claude/skills/<name>/` | Installed and active in Claude Code |
| `active` | `~/.claude/skills/<name>/` | Promoted + recently seen (fresh/active tier) |
| `stale` | `~/.claude/skills/<name>/` | Not seen in >120 days, `disable-model-invocation: true` |
| `retired` | `~/.claude/mem2skills/archive/<name>/` | Removed from skills dir, preserved in archive |
| `rejected` | DB only (status=rejected) | User explicitly rejected from staging |
| `archived` | `~/.claude/mem2skills/archive/<name>/` | Permanently shelved |

#### 4.6.4 Registering a New Skill

The full flow from pattern discovery to active skill:

```python
def register_new_skill(
    db: Database,
    pattern: Pattern,
    config: Config,
) -> SkillRegistryEntry:
    """Register a newly discovered pattern as a skill candidate."""

    # 1. Generate skill name from pattern
    skill_name = generate_skill_name(pattern)  # e.g., "tdd-edit-cycle"

    # 2. Check for conflicts
    existing = db.query("SELECT * FROM skill_registry WHERE skill_name = ?", skill_name)
    if existing:
        # Pattern matches existing skill — refresh instead of creating new
        return refresh_existing_skill(db, existing, pattern)

    # 3. Check for overlapping skills (merge candidates)
    overlaps = find_overlapping_skills(db, pattern, threshold=0.7)
    if overlaps:
        for overlap in overlaps:
            propose_merge(db, overlap, pattern)

    # 4. Generate SKILL.md content from template
    template_content = synthesize_skill_md(pattern, config)

    # 5. Register in the database
    entry = db.execute("""
        INSERT INTO skill_registry (
            skill_name, display_name, status, score, frequency,
            novelty_score, source_type, pattern_id, source_projects,
            template_content, first_seen, last_seen, allowed_tools,
            description
        ) VALUES (?, ?, 'staged', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        skill_name, pattern.display_name, pattern.score, pattern.frequency,
        pattern.novelty_score, pattern.source_type, pattern.id,
        json.dumps(pattern.projects), template_content,
        pattern.first_seen, pattern.last_seen,
        json.dumps(infer_allowed_tools(pattern)),
        pattern.description,
    )

    # 6. Log the transition
    db.execute("""
        INSERT INTO skill_transitions (skill_id, to_status, reason)
        VALUES (?, 'staged', ?)
    """, entry.id, f"New pattern discovered: {pattern.name}")

    # 7. Write to staging directory
    staging_path = write_to_staging(skill_name, template_content, config)
    db.execute("UPDATE skill_registry SET staging_path = ? WHERE id = ?",
               staging_path, entry.id)

    # 8. Auto-promote if score exceeds threshold
    if pattern.score >= config.auto_promote_threshold:
        promote_skill(db, entry.id, config, auto=True)

    return entry
```

#### 4.6.5 Skill Promotion

```python
def promote_skill(db: Database, skill_id: int, config: Config, auto: bool = False):
    """Move a skill from staging to ~/.claude/skills/."""
    skill = db.query_one("SELECT * FROM skill_registry WHERE id = ?", skill_id)

    # Enforce max_active_skills cap
    active_count = db.query_scalar(
        "SELECT COUNT(*) FROM skill_registry WHERE status IN ('promoted', 'active')"
    )
    if active_count >= config.max_active_skills:
        # Evict lowest-scoring non-pinned active skill
        evicted = db.query_one("""
            SELECT id FROM skill_registry
            WHERE status IN ('promoted', 'active') AND pinned = 0
            ORDER BY score ASC LIMIT 1
        """)
        if evicted and skill.score > evicted.score:
            retire_skill(db, evicted.id, reason="evicted: score below new skill")
        else:
            raise SkillCapReached(f"Cannot promote: {active_count} active skills at cap")

    # Install to ~/.claude/skills/<name>/SKILL.md
    install_dir = Path("~/.claude/skills").expanduser() / skill.skill_name
    install_dir.mkdir(parents=True, exist_ok=True)
    installed_path = install_dir / "SKILL.md"
    installed_path.write_text(skill.template_content)

    content_hash = hashlib.sha256(skill.template_content.encode()).hexdigest()

    # Update registry
    db.execute("""
        UPDATE skill_registry
        SET status = 'promoted', installed_path = ?, content_hash = ?,
            promoted_at = datetime('now'), decay_tier = 'fresh',
            updated_at = datetime('now')
        WHERE id = ?
    """, str(installed_path), content_hash, skill_id)

    # Log transition
    reason = "auto-promote: score >= threshold" if auto else "manual promotion"
    db.execute("""
        INSERT INTO skill_transitions (skill_id, from_status, to_status, to_tier, reason)
        VALUES (?, 'staged', 'promoted', 'fresh', ?)
    """, skill_id, reason)
```

#### 4.6.6 Skill Naming

Pattern-to-name generation uses a deterministic algorithm:

```python
def generate_skill_name(pattern: Pattern) -> str:
    """Generate a URL-safe skill name from a pattern.

    Examples:
        ToolSequence(Read,Write(test),Bash(pytest),Edit,Bash(pytest))
            → "test-first-dev"
        ErrorRecovery(Bash(npm install) fails → rm node_modules → Bash(npm install))
            → "npm-install-recovery"
        CommandPattern(pytest -xvs -k)
            → "pytest-focused-run"
    """
    # Use pattern type + key tools/commands to build a descriptive slug
    if pattern.type == "tool_sequence":
        key_tools = extract_distinctive_tools(pattern)
        name = "-".join(key_tools[:3]).lower()
    elif pattern.type == "error_recovery":
        trigger = pattern.trigger_tool
        name = f"{trigger}-recovery"
    elif pattern.type == "command_pattern":
        cmd = pattern.primary_command.split()[0]
        name = f"{cmd}-workflow"
    elif pattern.type == "memory_knowledge":
        # Use first 3 significant words from the knowledge entry
        words = extract_keywords(pattern.description, max_words=3)
        name = "-".join(words).lower()
    else:
        name = f"pattern-{pattern.id}"

    # Sanitize: lowercase, hyphens only, max 30 chars
    name = re.sub(r'[^a-z0-9-]', '-', name)
    name = re.sub(r'-+', '-', name).strip('-')[:30]

    return name
```

#### 4.6.7 Context Budget Enforcement

```python
def check_context_budget(db: Database, config: Config) -> BudgetReport:
    """Check total skill description size against Claude Code's ~16K char budget."""
    MAX_BUDGET = 16_000  # chars

    skills = db.query("""
        SELECT skill_name, description, decay_tier
        FROM skill_registry
        WHERE status IN ('promoted', 'active') AND decay_tier != 'stale'
    """)

    total_chars = sum(len(s.description or "") for s in skills)
    usage_pct = total_chars / MAX_BUDGET * 100

    return BudgetReport(
        total_chars=total_chars,
        max_chars=MAX_BUDGET,
        usage_pct=usage_pct,
        skill_count=len(skills),
        warning=usage_pct > 70,
        critical=usage_pct > 90,
    )
```

When `max_active_skills` is reached, promotion evicts the lowest-scoring non-pinned skill. When context budget exceeds 70%, `m2s status` prints a warning.

---

## 5. Orchestrator — CLI & Skill Interface

### 5.1 CLI Commands

The system is a Python CLI installed as `m2s`. Global options (`--config <path>`, `-v/--verbose`) go before the subcommand:

```bash
# Full pipeline (extract → analyze → synthesize → update → learn)
m2s run [--dry-run]

# Individual stages
m2s extract [--max-sessions N] [--since <date>] [--include-memory/--no-memory]
m2s analyze [--include-memory] [--min-score <float>] [--pattern-type <type>]
m2s synthesize [--min-score <float>]
m2s update                          # Run decay/refresh/merge cycle

# Management
m2s status                          # Show registry summary
m2s status --patterns               # List discovered patterns
m2s status --stale                  # List stale skills
m2s list [--all]                    # List skills (--all includes retired)
m2s doctor                          # Corpus health: schema version, pipeline reach, recall readiness
m2s recall "<query>" [--k N] [--format text|json]  # BM25 retrieval of active skills (requires recall.enabled)
m2s learn [--dry-run]               # Attribute recall outcomes, promote on evidence (requires learning.enabled)

m2s promote <skill-name>            # Move from staging to ~/.claude/skills/
m2s retire <skill-name>             # Move to archive
m2s pin <skill-name>                # Pin to prevent decay
m2s unpin <skill-name>

m2s diff <skill-name>               # Show changes between staged and installed version
m2s review                          # List staged skills and pending merge proposals

# Configuration
m2s config --show
m2s config --set <key> <value>
```

### 5.2 Claude Code Skill (for invocation within sessions)

Install as `~/.claude/skills/mem2skills/SKILL.md`:

```yaml
---
name: mem2skills
description: >
  Continuous learning system that extracts patterns from past Claude Code sessions
  and synthesizes reusable skills. Use when the user asks to learn from history,
  generate skills from past work, review generated skills, or manage the skill lifecycle.
allowed-tools: Bash(m2s *), Bash(python *), Read, Glob, Edit, Write
---
```

This allows users to invoke `/mem2skills` or `/mem2skills review` directly in Claude Code.

### 5.3 Hook Integration (Automatic Triggering)

Add to `~/.claude/settings.json` to run extraction after every session:

```json
{
  "hooks": {
    "PostSessionEnd": [
      {
        "command": "m2s run --quiet --auto-promote-threshold 0.85",
        "description": "Extract learnings and update skills"
      }
    ]
  }
}
```

**Auto-promote threshold**: When `synthesis.auto_promote` is `true` (default `false`), skills with score >= 0.85 are automatically promoted without manual review. Otherwise, and below that threshold, they go to staging.

The shipped plugin uses `Stop` rather than `PostSessionEnd` (and `m2s run` has no `--quiet` or `--auto-promote-threshold` flags; auto-promotion is set with `synthesis.auto_promote` and `synthesis.auto_promote_threshold`), and chains `m2s extract && m2s learn` inside one backgrounded subshell holding the extraction lock, so attribution never races the extraction it reads. See [§9.12](#912-continual-learning-evidence-over-score-shipped-disabled-v050).

---

## 6. Configuration

`~/.claude/mem2skills/config.yaml`:

```yaml
# Paths
paths:
  claude_projects: "~/.claude/projects"
  staging: "~/.claude/mem2skills/staging"

# Data sources
sources:
  include_subagents: true
  include_thinking: false          # Extended thinking blocks (large, usually not needed)

# Extraction
extraction:
  max_output_chars: 2000           # Truncate tool outputs beyond this
  skip_projects: []                # Project names to exclude
  since: null                      # Only process sessions after this date (ISO 8601)
  incremental: true                # Only process new/changed files

# Privacy
privacy:
  redact_secrets: true
  anonymize_paths: true
  custom_redact_strings: []
  entropy_threshold: 3.5

# Analysis
analysis:
  min_frequency: 2                 # Minimum times a pattern must appear
  min_score: 0.3                   # Minimum score for synthesis candidacy
  min_cluster_size: 3              # Minimum sessions per workflow cluster
  lookback_days: 180               # How far back to analyze

# Synthesis
synthesis:
  auto_promote: false              # Off by default; promote manually with `m2s promote`
  auto_promote_threshold: 0.85     # Auto-promote skills above this score (only when auto_promote is true)
  max_active_skills: 20            # Cap to prevent context budget overflow
  prefer_project_skills: false     # true = install to .claude/skills/, false = ~/.claude/skills/

# Lifecycle
lifecycle:
  fresh_days: 30
  aging_days: 90
  stale_days: 180
  auto_retire: true                # Automatically retire stale low-score skills

# Learning (opt-in; off ⇒ zero behaviour change)
learning:
  enabled: false                   # Master switch for the whole loop
  trial_slots: 1                   # Staged candidates explored per recall (tail slots only)
  holdout_rate: 0.1                # Impressions logged but NOT rendered — the control arm
  min_sessions: 2                  # Distinct sessions of successful application to promote
  min_success_rate: 0.5            # Wilson lower bound required to promote
  attribution_window_min: 60       # Minutes after recall in which tool use counts
  attribution_ttl_days: 7          # Unattributable after this ⇒ 'expired', excluded from stats
  spool_max_bytes: 1048576         # Impression spool cap; refuse appends past it

# Output
output:
  verbose: false
  log_dir: "~/.claude/mem2skills/logs"
```

---

## 7. Data Flow — End-to-End Example

### Scenario: TDD Pattern Discovery

**Session 1** (project-api, Jan 15): User asks to add validation. Claude runs:
`Read(models.py) → Edit(models.py) → Write(tests/test_models.py) → Bash(pytest -xvs) → Edit(models.py) → Bash(pytest -xvs) ✓`

**Session 2** (project-api, Jan 20): User asks to fix auth bug. Claude runs:
`Read(auth.py) → Write(tests/test_auth.py) → Bash(pytest -xvs tests/test_auth.py) → Edit(auth.py) → Bash(pytest -xvs tests/test_auth.py) ✓`

**Session 3** (project-web, Feb 1): User asks to add API endpoint. Claude runs:
`Read(routes.py) → Write(tests/test_routes.py) → Bash(pytest -xvs) → Edit(routes.py) → Write(schemas.py) → Bash(pytest -xvs) ✓`

**Sessions 4–7**: Similar test-first patterns observed...

### Pipeline execution:

```
m2s run
```

**Step 1 — Extract**: Parse 7 session files → 7 records in mem2skills.db, 42 tool_uses indexed. Scan memory files across both projects.

**Step 2 — Analyze**: Tool sequence mining (with novelty filtering) discovers:
```
Pattern: "test-first-development"
  Signature: Read → Write(test) → Bash(pytest) → Edit → Bash(pytest)
  Frequency: 7
  Novelty: 0.65 (includes Write(test) before Bash — not default behavior)
  Projects: [project-api, project-web]
  Score: 0.78
  Source: session
  Status: candidate
```

**Step 3 — Synthesize + Register**: Generate `staging/test-first-dev/SKILL.md`, register in `skill_registry`:

```markdown
---
name: test-first-dev
description: >
  Test-first development workflow. Write failing test, implement code,
  verify test passes. Use when adding features or fixing bugs.
allowed-tools: Read, Edit, Write, Bash(pytest *)
metadata:
  generator: mem2skills
  pattern_id: 1
  score: 0.78
  frequency: 7
  decay_tier: fresh
---

# Test-First Development

When adding a feature or fixing a bug:

1. **Read** the relevant source file to understand current implementation
2. **Write** a test file that captures the expected behavior (test should fail)
3. **Run** `pytest -xvs <test_file>` to confirm the test fails as expected
4. **Edit** the source file to implement the fix/feature
5. **Run** `pytest -xvs <test_file>` to confirm the test passes

## Verification
- All new tests pass
- No existing tests broken (run full suite if in doubt)
```

**Step 4 — Update**: Score 0.78 < auto_promote_threshold 0.85, so skill stays in staging. Registry entry created with `status='staged'`, `decay_tier='fresh'`.

**User review**:
```
m2s review
→ Staged: test-first-dev (score: 0.78, 7 occurrences, 2 projects, source: session)
  [p]romote  [s]kip  [r]eject  [e]dit  [d]iff?

m2s promote test-first-dev
→ Installed to ~/.claude/skills/test-first-dev/SKILL.md
→ Registry updated: status='promoted', content_hash=sha256(...)
→ Transition logged: staged → promoted (manual promotion)
```

**Next session**: Claude Code loads the skill description and applies the test-first workflow when relevant — without being told.

**Later**: When Sessions 8–12 trigger the same pattern, the Updater matches it to the existing `test-first-dev` registry entry, bumps `last_seen`, and refreshes the decay tier to Fresh.

---

## 8. Implementation Plan

### Phase 0: JSONL Format Discovery (Before coding)

| # | Task | Details |
|---|------|---------|
| 0 | Sample real JSONL files | Read 5+ real session files from `~/.claude/projects/`. Document actual fields: per-entry timestamps, token counts, session boundary markers, subagent format. Adjust dataclasses and schema to match observed reality. |

**Verify**: Written field inventory matches what the parser will encounter. No assumptions about fields that don't exist.

### Phase 1: Foundation (Core extraction and storage)

| # | Task | Files | Details |
|---|------|-------|---------|
| 1 | Project scaffolding | `pyproject.toml`, `src/mem2skills/` | Python package with CLI entry point. Deps: `pyyaml`, no external LLM deps. |
| 2 | Session parser | `src/mem2skills/extractor.py` | Two-pass JSONL parser adapted from DataClaw. Handles Claude Code format. |
| 3 | Privacy module | `src/mem2skills/privacy.py` | Path anonymization, secret redaction (20+ regex patterns), entropy filter. |
| 4 | SQLite storage | `src/mem2skills/storage.py` | Single `mem2skills.db`: schema creation with WAL mode, `schema_version` table, FTS5 with `content=` linkage and sync triggers. |
| 5 | Incremental processing | `src/mem2skills/extractor.py` | Two-layer: mtime fast-path + byte offset incremental. `tracked_files` table. |
| 6 | CLI skeleton | `src/mem2skills/cli.py` | `m2s extract`, `m2s status`, `m2s config` commands. |
| 7 | Tests | `tests/` | Unit tests with fixture JSONL files. Include `test_storage.py` for schema, migrations, FTS sync. |

**Verify**: `m2s extract` successfully parses all sessions in `~/.claude/projects/` and populates `mem2skills.db`. Spot-check 3 sessions for correct tool_use extraction. FTS search returns linked results.

### Phase 2: Analysis & Memory Discovery (Pattern discovery)

| # | Task | Files | Details |
|---|------|-------|---------|
| 8 | Tool sequence mining | `src/mem2skills/analyzer.py` | N-gram extraction with ISF weighting, default-behavior exclusion, novelty scoring. |
| 9 | Error-recovery detection | `src/mem2skills/analyzer.py` | Find `status=error` → subsequent edits → `status=success` chains. |
| 10 | Memory discovery | `src/mem2skills/memory_discovery.py` | Scan `~/.claude/projects/*/memory/*.md`. Parse into knowledge entries. Classify (rule/pattern/preference/reference). |
| 11 | Memory → pattern promotion | `src/mem2skills/memory_discovery.py` | Cluster similar entries, promote cross-project knowledge to patterns with confidence boost. |
| 12 | Pattern scoring | `src/mem2skills/analyzer.py` | Composite score: frequency + recency + complexity + cross-project + success_rate + novelty. |
| 13 | Pattern storage | `src/mem2skills/storage.py` | `patterns` + `memory_entries` tables, deduplication by signature hash. |
| 14 | CLI analyze | `src/mem2skills/cli.py` | `m2s analyze`, `m2s status --patterns`. |
| 15 | Tests | `tests/` | `test_analyzer.py` (synthetic sessions with known patterns), `test_memory_discovery.py` (fixture memory files). |

**Verify**: `m2s analyze` on real session data finds at least 3 meaningful, novel patterns. Memory-derived patterns appear alongside session-derived ones. Manual inspection confirms they are real.

### Phase 3: Synthesis & Registry (Skill generation)

| # | Task | Files | Details |
|---|------|-------|---------|
| 16 | Skill templates | `src/mem2skills/templates/` | Jinja2 templates for each pattern type (incl. `memory_knowledge.md.j2`). |
| 17 | SKILL.md generator | `src/mem2skills/synthesizer.py` | Pattern → SKILL.md with valid frontmatter. Smart allowed-tools inference. |
| 18 | Preference → memory | `src/mem2skills/synthesizer.py` | Route preferences to `memory/preferences-m2s.md` topic file (never directly to MEMORY.md). |
| 19 | Skill registry | `src/mem2skills/registry.py` | SQLite-backed `skill_registry` + `skill_transitions` tables. Registration, state transitions, conflict detection. |
| 20 | Staging management | `src/mem2skills/staging.py` | Write to staging dir, promote/reject/diff operations. |
| 21 | Skill registration flow | `src/mem2skills/registry.py` | `register_new_skill()`: conflict check → merge detection → synthesize → stage → auto-promote if score >= threshold. |
| 22 | CLI synthesize | `src/mem2skills/cli.py` | `m2s synthesize`, `m2s promote`, `m2s review`, `m2s diff`. |
| 23 | Tests | `tests/` | `test_synthesizer.py` (valid SKILL.md output), `test_registry.py` (registration, promotion, state machine, merge proposals). |

**Verify**: `m2s synthesize` produces valid SKILL.md files that Claude Code can load. Skills are registered in `skill_registry`. Test by placing one in `~/.claude/skills/` and confirming it appears in `/context`.

### Phase 4: Lifecycle (Decay, refresh, automation)

| # | Task | Files | Details |
|---|------|-------|---------|
| 24 | Decay engine | `src/mem2skills/updater.py` | Compute decay tier per skill via registry metadata. Never modify installed SKILL.md in-place. |
| 25 | Refresh logic | `src/mem2skills/updater.py` | Match new patterns to existing skills (via registry), bump tier, flag if evolved. |
| 26 | Merge detection | `src/mem2skills/updater.py` | Jaccard similarity on tool sequences, create `skill_merge_proposals`. |
| 27 | Auto-retire | `src/mem2skills/updater.py` | Move stale + low-score skills to archive. Respect content_hash (skip user-modified). |
| 28 | Max skills enforcement | `src/mem2skills/registry.py` | Evict lowest-scoring non-pinned skill when cap reached during promotion. |
| 29 | Full pipeline | `src/mem2skills/cli.py` | `m2s run` chains extract → analyze (incl. memory) → synthesize → register → update. |
| 30 | Hook integration | docs | Document PostSessionEnd hook setup for automatic runs. |
| 31 | Claude Code skill | `~/.claude/skills/mem2skills/SKILL.md` | `/mem2skills` invocable skill for in-session management. |

**Verify**: Run `m2s run` end-to-end. Confirm a skill progresses through Fresh → Active → Aging → Stale over simulated time. Confirm auto-promote works. Confirm max_active_skills cap is enforced. Confirm user-modified SKILL.md files are not overwritten.

### Phase 5: Polish

| # | Task | Details |
|---|------|---------|
| 32 | Context budget awareness | Check total skill description size against 16K budget. Warn if near limit. Enforce during promotion. |
| 33 | Pipeline run logging | `pipeline_runs` table in `mem2skills.db`. Structured per-run stats. |
| 34 | Export/import | `m2s export` and `m2s import` for sharing skill sets between machines. |
| 35 | Dry-run mode | All commands support `--dry-run` showing what would happen without changes. |
| 36 | Schema migrations | `src/mem2skills/storage.py` migration runner. Check `schema_version`, apply incremental migrations. |

---

## 9. Key Design Decisions

### 9.1 No LLM Dependency for Core Pipeline

The extraction, analysis, and synthesis pipeline runs entirely offline using deterministic algorithms (sequence mining, frequency counting, template generation). This ensures:
- Zero cost per run
- Deterministic, reproducible results
- Works on air-gapped machines
- No API keys or network required

**Future option**: An optional `--llm-refine` flag could post-process generated skills through Claude for more natural language, but this is non-essential.

### 9.2 Staging Before Promotion

Generated skills always go to staging first (unless score >= `auto_promote_threshold`). This prevents the system from polluting the skill namespace with low-quality or incorrect patterns. The user maintains control.

### 9.3 Skills for Procedures, Memory for Preferences

Clear separation: repeatable multi-step workflows become skills. User preferences and one-off corrections go to auto-memory. This respects Claude Code's native architecture where skills provide capabilities and memory provides context.

### 9.4 Privacy by Default

All data stays local. Secrets are redacted before storage. No network calls. No telemetry. The session database contains anonymized data only.

### 9.5 Incremental Processing

The system tracks what it has already processed. Running `m2s run` daily on a developer with 50+ sessions per day should complete in under 5 seconds for the incremental case.

### 9.6 Respect Context Budget

Claude Code allocates ~2% of context window for skill descriptions (~16K chars). With `max_active_skills: 20` and an average description of ~200 chars, we use ~4K chars — well within budget. Stale-tier skills are excluded from the budget since they don't contribute to context. The `m2s status` command warns if approaching the limit. Promotion enforces the cap by evicting the lowest-scoring non-pinned skill only when the new skill's score exceeds the eviction candidate's score.

### 9.7 Single Database, WAL Mode, Schema Versioning

All data (sessions, patterns, registry, memory entries, run logs) lives in one `mem2skills.db` with WAL mode enabled. This avoids cross-file consistency issues, provides atomic transactions, and handles the concurrency scenario where PostSessionEnd hooks and manual `m2s run` execute simultaneously. A `schema_version` table enables future migrations without breaking existing databases.

### 9.8 Memory as a First-Class Knowledge Source

Auto-memory files are not just an output target (for preferences) — they are also an **input source** for pattern discovery. Memory entries represent already-curated, high-confidence knowledge. The system scans `~/.claude/projects/*/memory/*.md` and promotes cross-project memory entries to patterns, which can then become skills. This creates a virtuous cycle: agent memory → pattern → skill → better agent behavior → better memory.

### 9.9 Never Modify User-Edited Files In-Place

The Updater never overwrites an installed SKILL.md that the user may have hand-edited. Decay tier transitions are tracked in the registry. When a SKILL.md change is needed (e.g., for stale tier), the system compares content hashes — if the installed file differs from the registry's template, the change goes to staging for review instead.

### 9.10 Novelty Over Frequency

High-frequency patterns are not inherently valuable — `Read → Edit → Bash` appears constantly but teaches Claude nothing new. Similarly, trivial shell commands like `ls`, `cat`, and `grep` appear in nearly every session but carry zero skill value. The analyzer applies three layers of quality filtering: (1) `BASIC_TOOLS` gate for tool sequences, (2) `TRIVIAL_COMMANDS` blocklist for command patterns (~50 universal shell commands), and (3) ISF weighting to prioritize patterns that represent *distinctive* user workflows over default Claude Code behavior.

### 9.11 Skill Recall: FTS5 Over Embeddings, Shipped Disabled (v0.5.0)

v0.5.0 adds the first query-time retrieval path over the skill registry (schema v5: `skills_fts` + bitemporal `valid_from`/`valid_to`). Two decisions define it:

**FTS5 BM25, not embeddings.** SQLite FTS5 already powers three indexes in this database; adding a fourth costs zero new dependencies, stays deterministic and offline, and reuses the established trigger-sync pattern. An embedding retriever would add a model dependency, non-determinism, and a second unused vector column (`memory_entries.embedding_vector` already exists and is never read or written). Vocabulary mismatch — the real weakness of keyword retrieval — has a cheaper answer (HyDE-style query rewriting via the in-loop LLM) that stays behind a gate until justified.

**Ships disabled behind pre-registered falsifiers.** `recall.enabled` defaults to `false` deliberately. The latency gate (G8) has been demonstrated: p95 ≈ 13–35 ms at 20,000 skills, run-to-run, under the 50 ms gate, asserted in CI. The retrieval-quality gates (G1–G7, an A0–A7 ablation with pre-registered decision rules; opt-in `pytest -m eval` harness in `tests/eval/`, run against a frozen snapshot via `M2S_EVAL_DB`) have **not** been run — they first require a human-reviewed corpus of 20–50 active skills. And whether injected skills actually help the agent (G9) is a separate real-session question that no offline metric answers. Until G9 passes, the `UserPromptSubmit` hook stays opt-in and the `m2s_recall` MCP tool is the primary surface. Of the scoring keys, only `recall.lambda_recency` (with `recall.half_life_days`) is implemented: `recall_skills()` re-ranks a 50-row BM25 candidate pool by `1/(1 + position) + lambda_recency * exp(-age / half_life_days)`, taking age from `last_used` and falling back to `promoted_at`, then `created_at`, then 365 days. It ships at `0.0`, where the ranking is byte-identical to plain BM25, until ablation arm A2 clears the 0.02 nDCG@5 bar (gate G3). `recall.lambda_usage`, `lambda_verified`, `mmr_lambda`, and `rerank` are recorded placeholders awaiting the same verdict; nothing reads them yet.

**Deliberately not built** (rejected on review of the v1 memory-caching port proposal): epoch routing, the "skill soup" parameter-averaging analogue, and the eight `mc_*` tables — epochs are a `GROUP BY` column, not a capacity mechanism, and anti-unification is not parameter averaging. What that review *did* endorse is the residue the reduction leaves once the cache is removed: cluster retrieval (already shipped as BM25) plus a time prior. The time prior is therefore built — `recall.lambda_recency` — and ships at `0.0` behind its own ablation arm: deleting a branch on the strength of a reduction obliges one to implement what the reduction reduces to. The remaining scoring terms (usage, verified-score, MMR, LLM rerank) stay a menu whose scope is decided entirely by the pending ablation; the expected — and acceptable — outcome is that plain BM25 wins and they ship as zero lines.

### 9.12 Continual Learning: Evidence Over Score, Shipped Disabled (v0.5.0)

Recall made skills *retrievable*; it did not make the system *learn*. Before v0.5 nothing wrote `skill_usage`, `skills.score` was copied verbatim from `patterns.score` and never revised, and every lifecycle decision rested on age plus that frozen score. Schema v6 closes the loop — recall → impression → outcome attribution → evidence → promote/protect → recall — under one switch (`learning.enabled`, default `false`). Five decisions define it:

**Evidence, not a score threshold.** Promotion requires ≥ 2 *distinct* sessions of successful application **and** a Wilson score lower bound ≥ 0.6. Wilson was chosen over Laplace smoothing precisely because Laplace at n=1 yields 0.67 and would promote on a single lucky observation; the Wilson bound instead pays an explicit penalty for small n. Evidence is kept out of `skills.score`: no blended "effective score" is computed, because `updater`'s eviction paths order by `score` in SQL and forking that ordering would change decisions the switch is supposed to leave untouched. Evidence is consumed only as an explicit gate (promotion) and an explicit protection (retirement).

**Attribution over impressions.** "The skill was shown" is not a signal. An impression counts as an application only when the skill's `patterns.tool_sequence` recurs in the same session as a bounded-gap subsequence (gap ≤ 2) containing at least one non-`BASIC_TOOLS` tool, inside a 60-minute window; a plain whole-session subsequence check would match `Read|Edit` almost always. Success comes from `tool_uses.success` over the matched span. `user_thanks` is deliberately not a success outcome, and `episodes.success_signal` is consulted only when present, since `episodes` is written by `m2s abstract` rather than a default run. Skills with no attachable tool sequence (notably error-recovery patterns) resolve to `unattributable` and are **exempt from evidence-based retirement**, so the loop cannot preferentially kill the skills the project values most.

**Explore must be disclosed, not disguised.** Only active skills are recalled, so a staged skill could never accumulate evidence — a chicken-and-egg that would make the gate unsatisfiable. `learning.trial_slots` staged candidates therefore ride in the **last** slots of each recall, never displacing an earned result, and are rendered with an explicit `_(unverified trial candidate)_` marker. No new lifecycle state was introduced: trials remain `staged` and are audited through `recall_impressions.state_at_recall`, keeping the blast radius off every `state IN (...)` query in the codebase.

**A holdout arm, or the measurement is circular.** With probability `learning.holdout_rate` the impressions are logged with `rendered=0` and nothing is injected. Without a control arm, attribution measures only suggestibility — we injected the skill, then observed its tools — rather than usefulness. The holdout is what makes gate G10 (treatment vs holdout application rate over ≥ 30 sessions) a falsifiable claim rather than a self-confirming one.

**Ships disabled, and idempotent by construction.** With the switch off there are no spool writes, no trials, no evidence gate, and byte-identical lifecycle decisions (an explicit anti-fork test asserts `_auto_retire` and `_enforce_max_skills` select the same skills as v0.4). Counters are **recomputed** as aggregates over `recall_impressions` rather than incremented, so `m2s learn` can be replayed without drift; success is normalized by impressions (opportunity) rather than applications, so a self-sealing top-k cannot inflate itself. Impressions are spooled to a JSONL file rather than written inline, keeping the prompt path read-only and free of DDL and lock contention with a concurrent `m2s extract`; only a SHA-256 fingerprint of the sorted query terms is stored, never prompt text. `learning.enabled` cannot default to true until G10 is measured.

**Deliberately not built:** no bandit/Thompson sampling over the skill set (a fixed tail slot is enough to collect the evidence, and the exploration policy is not what is being tested), no learned ranker, no evidence-driven retirement reason, and no reordering of eviction — retirement moves files irreversibly, so evidence may only spare a skill, never condemn one.

### 9.13 The Knowledge Graph as a Structural Gate (v0.5.0)

Every assurance signal before this one is *per-skill and statistical* — the triviality gate, the RLVR pass rate, the verifier game, the Wilson lower bound. None of them can see that a skill's evidencing pattern row is gone, that its provenance chain is severed, or that it contradicts a rule the user wrote down. The Obsidian export already encodes exactly those facts as a graph, and until v0.5.0 it was write-only: a presentation layer nothing in the loop consumed. Schema v7 adds `graph_audits` and five named checks (KG1–KG5, `core/graph_audit.py`, documented in `docs/obsidian_integration.md` §4.1). Three decisions define it:

**A pure function of the exported graph.** The audit consumes the note set `m2s obsidian sync` *would* write — built in memory by `ObsidianVaultExporter.build_graph()` — not a vault file. So it needs no configured vault, it cannot be perturbed by a user's hand edits, and what the gate walked is exactly what a human walks in Obsidian. The cost is that export-layer breakage surfaces as audit failures; that is accepted as the price of one artifact with one truth. Reachability skips `kind: index`, because `Home.md` links to every note and counting it would put every node two hops from every other.

**A filter on Promote, not a fifth operator.** `promote_by_evidence()` consults one audit per call, *after* the Wilson and distinct-session checks (so the graph is only rendered for candidates that already cleared the statistical bar) and *before* the state change. Formally `Audit ⊆ id`: it can only withhold a candidate, never create one, so no capacity, single-writer, or monotone-retirement invariant needs restating. It runs in `m2s learn` (Stop hook), never on the prompt path, so the 50 ms recall latency budget is untouched. Manual `m2s promote` deliberately bypasses it — `/m2s-review` runs `m2s graph audit` so the human path sees the same verdicts.

**Sound, not complete, and off by default.** Redaction runs before the checks see the graph, so KG3 can miss a contradiction whose token was scrubbed; it can never invent one. Verdicts are recomputed rather than accumulated (`UNIQUE (skill_id, check_id)`, `skill_id = ''` for corpus-level rows), matching `learner`'s idempotence rule. The whole gate lives under `learning.graph_gate` inside `learning.enabled`, which ships `false`, and carries a pre-committed removal: if KG1–KG3 veto no true positive across N audits, delete the gate.

**Deliberately not built:** no read-back of vault edits (that half of "closing the loop" is still future work), no graph-derived *score* feeding `skills.score` or eviction order, and no switch for the advisory checks — KG4 and KG5 are reported, never enforced.

---

## 10. File Structure

```
mem2skills/
├── pyproject.toml
├── README.md
├── CLAUDE.md                              # Project instructions for Claude Code
├── .claude/
│   └── skills/
│       └── mem2skills-dev/SKILL.md        # Dev skill for working on this project
├── src/
│   └── mem2skills/
│       ├── __init__.py
│       ├── cli.py                         # Click-based CLI
│       ├── extractor.py                   # Session parser (two-pass JSONL)
│       ├── privacy.py                     # Anonymization + secret redaction
│       ├── storage.py                     # SQLite schema + queries + migrations
│       ├── analyzer.py                    # Pattern discovery + scoring
│       ├── memory_discovery.py            # Auto-memory scanning + knowledge extraction
│       ├── synthesizer.py                 # Pattern → SKILL.md generation
│       ├── updater.py                     # Decay, refresh, merge, retire
│       ├── registry.py                    # Skill registry (SQLite-backed)
│       ├── staging.py                     # Staging directory operations
│       ├── config.py                      # YAML config management
│       └── templates/
│           ├── tool_sequence.md.j2
│           ├── error_recovery.md.j2
│           ├── workflow.md.j2
│           ├── command_reference.md.j2
│           └── file_association.md.j2
└── tests/
    ├── conftest.py
    ├── fixtures/
    │   ├── sample_session.jsonl           # Realistic Claude Code session
    │   ├── sample_session_with_errors.jsonl
    │   ├── sample_session_subagent.jsonl
    │   └── sample_memory/                 # Realistic auto-memory files
    │       ├── MEMORY.md
    │       ├── debugging.md
    │       └── patterns.md
    ├── test_extractor.py
    ├── test_privacy.py
    ├── test_storage.py                    # Schema creation, migrations, FTS sync
    ├── test_analyzer.py
    ├── test_memory_discovery.py           # Memory scanning + knowledge extraction
    ├── test_synthesizer.py
    ├── test_updater.py
    └── test_registry.py                   # Skill registration, promotion, decay, merges
```

---

## 11. Dependencies

Minimal by design:

```toml
[project]
name = "mem2skills"
version = "0.1.0"
requires-python = ">=3.10"
dependencies = [
    "click>=8.0",
    "pyyaml>=6.0",
    "jinja2>=3.1",
]

[project.optional-dependencies]
dev = ["pytest>=7.0", "pytest-tmp-files>=0.0.2"]

[project.scripts]
m2s = "mem2skills.cli:main"
mem2skills = "mem2skills.cli:main"
```

No LLM SDKs. No vector databases. No heavy ML libraries. SQLite is in the Python stdlib.

---

## 12. Success Criteria

| Metric | Target |
|--------|--------|
| Parse all Claude Code session formats (including subagents) | 100% compatibility |
| Incremental extraction on 1000+ sessions | < 5s for no-change case |
| Zero secrets leaked into mem2skills.db | Validated by secret scanner test suite |
| Discover real patterns from real sessions | >= 3 meaningful, novel patterns from 50+ sessions |
| Memory discovery finds cross-project knowledge | >= 1 memory-derived pattern from 3+ projects |
| Generated SKILL.md files load in Claude Code | Valid YAML frontmatter, appears in `/context` |
| Skill registry tracks full lifecycle | Registration → promotion → decay transitions logged |
| Full pipeline `m2s run` end-to-end | < 30s on 500 sessions |
| Context budget usage | < 50% of 16K character budget with 20 active skills |
| Max active skills cap enforced | Promotion evicts lowest-scoring when cap reached |
| Decay lifecycle works correctly | Skills transition tiers via registry (no in-place SKILL.md modification) |
| Concurrent safety | PostSessionEnd hook + manual run don't corrupt DB |

---

## 13. Future Extensions (Out of Scope for v1)

- **Intent-based workflow clustering**: Group sessions by user intent using LLM-assisted classification or vector embeddings. Deferred from v1 because keyword extraction alone produces noisy clusters.
- **Vector search**: Add `sqlite-vec` embeddings for semantic pattern similarity (following Clawdbot's hybrid search model)
- **LLM refinement**: Optional pass to improve generated skill language using Claude
- **Cross-machine sync**: Export/import skills + registry for multi-device workflows
- **DataClaw integration**: Import sessions from Codex, Gemini CLI, and other sources via DataClaw's multi-source parser
- **Skill marketplace**: Publish anonymized skill templates to a shared registry
- **MCP server**: Expose pattern analysis and skill management as MCP tools
- **Watch mode**: `m2s watch` — file watcher that triggers extraction on new session files (like Clawdbot's indexing pipeline)
