# mem2skills

**Continuous learning from agent sessions to dynamic skills**

mem2skills is a local-first system that extracts patterns from agent session logs and automatically generates reusable skills. It bridges the gap between what your agent *does* and what it *knows*.

## Features

- 🔍 **Extract**: Parse session logs from Claude Code and other agents
- 🔬 **Analyze**: Discover recurring patterns and workflows
- ⚗️ **Synthesize**: Generate SKILL.md files automatically
- 🔄 **Lifecycle**: Manage skills with decay, refresh, and merge
- 🧠 **Recall** (experimental, off by default): BM25 retrieval of active skills at prompt time
- 🔁 **Learn** (experimental, off by default): closes the loop — recall impressions, outcome attribution, evidence-gated promotion
- 🕸️ **Graph audit**: five structural checks (KG1–KG5) over the exported knowledge graph; read-only on its own, a blocking veto on evidence-based promotion
- 🔒 **Privacy**: Local-only processing with secret redaction
- 📦 **Multi-framework**: Compile Skill IR for Claude Code, MCP, LangGraph, CrewAI, Letta, and Obsidian (`m2s compile`)

## Quick Start

### Installation

```bash
# Clone the repository
git clone <repository-url> mem2skills
cd mem2skills

# Install with uv
uv sync --dev

# Or install in development mode with pip
pip install -e ".[dev]"
```

### First Run

```bash
# Initialize the system
m2s init

# Extract patterns from your sessions
m2s extract

# Analyze and discover patterns
m2s analyze

# Generate skills
m2s synthesize

# Check status
m2s status
```

### v0.4 — Skill IR pipeline (preview)

The v0.4 pipeline replaces the legacy `analyze → synthesize` flow with a five-stage,
agent-agnostic chain that emits a typed **Skill IR** and compiles it into the format
of your target framework. The legacy commands above remain stable; the new ones are
additive.

```bash
m2s extract                    # Stage 1 — Mine episodes (also writes the v0.4 `episodes` table)
m2s abstract --out ir/staging  # Stage 2 — Anti-unify into Skill IR YAMLs
m2s skill list --ir-dir ir/staging                    # inspect candidates
m2s verify   --ir-dir ir/staging  --out ir/verified   # Stages 3+4 (opt-in)
m2s curate   --ir-dir ir/verified --out ir/active     # Stage 5 — MMR + dedupe
m2s compile  --ir-dir ir/active   --out dist/ --framework claude_code
```

> **Staging directory tip.** v0.1.x `m2s synthesize` writes `<name>/SKILL.md` folders into
> `~/.claude/mem2skills/staging/`. v0.4 `m2s abstract --out` writes `<name>.yaml` Skill IR files.
> Keep them in separate dirs (e.g. `ir/staging`) to avoid mixing the two formats; `m2s list`
> shows v0.1 SKILL.md skills, `m2s skill list` shows v0.4 IRs.

`m2s compile --framework all` emits artefacts for **claude_code, mcp, langgraph, crewai, letta, obsidian**.
`m2s obsidian sync` additionally exports memories + patterns + skills into an
[Obsidian](https://obsidian.md/) vault as a wikilinked knowledge graph
(see `docs/obsidian_integration.md`).
See `docs/new_mem2skills/` for the full architecture, deployment plan, and ops runbook.

## How It Works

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

### 1. Extract

Parse session logs from `~/.claude/projects/` and store in SQLite:

```bash
m2s extract
```

### 2. Analyze

Discover meaningful patterns using:
- **Tool sequence mining** — only sequences with distinctive tools (Agent, WebFetch, etc.) become skills; basic tool permutations (Read → Edit → Bash) are filtered out
- **Error-recovery detection** — classified by error type (test-failure, import-error, file-not-found, etc.)
- **File co-edit analysis** — files frequently modified together
- **Command patterns** — frequently used Bash commands and flags (with trivial command filtering — `ls`, `cat`, `grep`, etc. are excluded)
- **Preference signals** — user corrections routed to memory

```bash
m2s analyze --include-memory
```

### 3. Synthesize

Generate SKILL.md files with process codes, reasoning, and self-learning:

```bash
m2s synthesize
```

Each generated skill includes:
- **Process code** (e.g., `WF-A3F2`, `ER-B1C4`) for traceability
- **Semantic process steps** — tool names mapped to actions, reasoning prompts, and verification criteria via a 16-entry `TOOL_SEMANTICS` mapping
- **Intent classification** — `subagent-orchestration`, `research-and-integration`, `parallel-task-orchestration`, etc.
- **Trigger conditions** — when to activate the skill
- **Reasoning guidelines** — pre-execution analysis steps
- **Verification checklist** — post-execution checks
- **Self-learning** — tracks success rates and flags underperforming skills for review

Skills are created in `~/.claude/mem2skills/staging/` for review before promotion.

### 4. Promote

Activate a staged skill:

```bash
m2s promote <skill-name>
```

This installs the skill to `~/.claude/skills/` where Claude Code will load it.

### 5. Skill recall (experimental, off by default)

Schema v5 adds a query-time retrieval path: an FTS5 index (`skills_fts`) over the
skill registry, ranked by BM25. When enabled, the Claude Code plugin's
`UserPromptSubmit` hook pipes each prompt through `m2s recall` and injects a
token-budgeted block of matching active-skill descriptions into the context. The
`m2s_recall` MCP tool provides the same lookup as an explicit pull channel.

```bash
# Inspect readiness (schema version, row counts, skills_fts, recall config)
m2s doctor

# Try a query manually (silent until enabled)
m2s recall "debug a failing docker build" --k 5 --format text

# Opt in
m2s config --set recall.enabled true
```

**Honest status:** recall ships disabled deliberately. The latency gate passes
(p95 ≈ 13–35 ms at 20,000 skills, run-to-run, under the 50 ms gate), but the pre-registered retrieval-quality ablation
has not yet been run — it first needs a human-reviewed corpus of 20–50 active
skills. Of the scoring keys, only `recall.lambda_recency` (with
`recall.half_life_days`) is implemented, and it ships at `0.0`, where the ranking is
byte-identical to plain BM25, until ablation arm A2 (`tests/eval/test_recall_ablation.py`,
opt-in via `pytest -m eval`) clears the 0.02 nDCG@5 bar.
`recall.lambda_usage`, `lambda_verified`, `mmr_lambda`, and `rerank` are still
recorded placeholders that nothing reads. Both the hook and the CLI are fail-open:
they exit 0 and stay silent when recall is disabled, the database is missing, or
nothing matches.

### 6. Continual learning (experimental, off by default)

Recall alone is a read path: skills are suggested but nothing observes whether the
suggestion helped. Schema v6 closes the loop:

```
recall ──► impression ──► outcome attribution ──► evidence ──► promote / protect ──┐
   ▲                                                                              │
   └──────────────────────────────────────────────────────────────────────────────┘
```

- **Impression** — every recalled skill is appended to a JSONL spool
  (`~/.claude/mem2skills/impressions.jsonl`), off the database write path so the
  prompt turn stays read-only. Only a `sha256` fingerprint of the sorted query
  terms and a term count are stored; **the raw prompt is never spooled.**
- **Attribution** — `m2s learn` drains the spool and, for each impression, checks
  whether the skill's `tool_sequence` recurred in that session as a bounded-gap
  subsequence (gap ≤ 2, requiring at least one non-trivial tool) within
  `learning.attribution_window_min` minutes, and whether those tool calls
  succeeded. Outcomes: `applied_success`, `applied_failure`, `not_applied`,
  `unattributable`, `expired`.
- **Evidence** — per-skill counters (`use_count`, `success_count`, `fail_count`,
  `last_used`) are **recomputed** as aggregates over the impression log, never
  incremented, so `m2s learn` is idempotent.
- **Promotion** — a staged skill activates only after ≥ `learning.min_sessions`
  *distinct* sessions of successful application **and** a Wilson lower bound
  ≥ `learning.min_success_rate`, normalized by impressions (opportunity) rather
  than applications, so a self-sealing top-k cannot inflate itself.
- **Structural veto** — before the state change, `m2s graph audit` reads the
  Obsidian export as a graph and refuses promotion when the skill's derivation is
  not on record, a provenance link does not resolve, or a `rule` memory prohibits
  a tool the skill runs (`docs/obsidian_integration.md` §4.1). It is a filter on
  promotion, so it can only withhold a candidate, never create one.
- **Protection, not retirement** — evidence can only *spare* a stale skill from
  age-based retirement. It never adds a retirement reason and never reorders
  eviction, because retirement moves files irreversibly.
- **Trials** — only active skills are recalled, so staged skills could never earn
  evidence. `learning.trial_slots` staged candidates therefore occupy the **last**
  slots of `k` (never displacing an earned result) and are disclosed inline as
  `_(unverified trial candidate)_`.
- **Holdout** — with probability `learning.holdout_rate` the impression is logged
  but nothing is injected. Without this control arm, attribution would only
  measure suggestibility, not usefulness.

```bash
# Inspect readiness (schema version, spool bytes, unattributed impressions, trials)
m2s doctor

# Opt in, then attribute outcomes and promote on evidence
m2s config --set learning.enabled true
m2s learn --dry-run
m2s learn
```

**Honest status:** learning ships disabled deliberately. `learning.enabled: false`
means byte-identical behaviour — no spool writes, no trials, no evidence gate, and
the same lifecycle decisions as v0.4 (covered by an explicit anti-fork test). The
pre-registered gate **G10** (treatment vs holdout application rate over ≥ 30
sessions) has not been measured, so there is no evidence yet that the loop
improves anything; see `docs/architecture.md`. When enabled, the plugin's
`Stop` hook chains `m2s extract && m2s learn` in a single locked background
subshell.

## Commands

| Command | Description |
|---------|-------------|
| `m2s init` | Initialize directories and database |
| `m2s extract` | Extract sessions from logs |
| `m2s analyze` | Discover patterns |
| `m2s synthesize` | Generate skills |
| `m2s promote <name>` | Activate a staged skill |
| `m2s retire <name>` | Archive a skill |
| `m2s update` | Run lifecycle management |
| `m2s status` | Show system statistics |
| `m2s doctor` | Corpus health: schema version, pipeline reach, skill states, recall + learning readiness |
| `m2s recall <query>` | Retrieve active skills relevant to a query (requires `recall.enabled`) |
| `m2s learn` | Attribute recall outcomes and promote on evidence (requires `learning.enabled`) |
| `m2s graph audit` | Structural checks (KG1–KG5) over the exported knowledge graph; read-only unless `--record` |
| `m2s list` | List all skills |
| `m2s review` | Show staged skills and pending merge proposals |
| `m2s diff <name>` | Diff a staged skill against its installed version |
| `m2s pin <name>` / `m2s unpin <name>` | Protect a skill from (or re-expose it to) auto-retirement |
| `m2s config` | Show (`--show`) or set (`--set KEY VALUE`) configuration |
| `m2s install-plugin` | Install mem2skills as a Claude Code plugin via marketplace |
| `m2s export` | Export skills to other platforms (not yet implemented; prints a notice) |
| `m2s run` | Run full pipeline |

## Configuration

Configuration is stored in `~/.claude/mem2skills/config.yaml`. You can customize:

- Paths (database, staging, archive)
- Extraction settings (batch size, incremental mode)
- Privacy settings (redaction patterns, anonymization)
- Analysis thresholds (min frequency, score)
- Synthesis parameters (auto-promote threshold, max skills)
- Lifecycle settings (decay tiers, merge similarity)
- Recall settings (enabled flag, top-k, token budget)
- Learning settings (enabled flag, trial slots, holdout rate, promotion evidence thresholds, attribution window)

See `docs/getting_started.md` for detailed configuration options.

## Architecture

mem2skills uses:

- **SQLite** with WAL mode for concurrent access
- **FTS5** for full-text search on patterns, tool uses, and skills (BM25 recall)
- **Jinja2** templates for deterministic skill generation (no LLM required)
- **TOOL_SEMANTICS** mapping — 16 entries converting raw tool names to semantic actions, reasoning, and verification
- **Intent classification** — workflow categorization from tool combinations
- **Framework adapters** (`src/mem2skills/adapters/`) for multi-framework support

Key directories:

```
~/.claude/mem2skills/
├── mem2skills.db          # SQLite database
├── config.yaml            # Configuration
├── staging/               # Generated skills (pre-promotion)
├── archive/               # Retired skills
└── mem2skills.log         # Operation logs
```

## Privacy & Security

mem2skills operates **entirely locally**:

- No cloud dependencies
- No data transmission
- Secret redaction before storage (34 regex patterns, plus 12 secret-filename patterns)
- Path anonymization
- Entropy filtering for high-entropy strings

## Development

### Running Tests

```bash
# Run all tests
uv run pytest

# Run with coverage
uv run pytest --cov=src/mem2skills --cov-report=html

# Run specific test suite
uv run pytest tests/unit/test_db.py -v

# Run in parallel
uv run pytest -n auto
```

### Code Quality

```bash
# Format code
uv run ruff format src/ tests/

# Lint
uv run ruff check src/ tests/

# Type checking
uv run mypy src/mem2skills
```

## Roadmap

- [x] Phase 0: Foundation (database, config, CLI)
- [x] Phase 1: Extraction & Privacy (2-pass parser, 34 secret-redaction patterns, entropy filter)
- [x] Phase 2: Pattern Analysis (5 types, BASIC_TOOLS filter, TRIVIAL_COMMANDS blocklist, error classification, ISF scoring)
- [x] Phase 3: Skill Synthesis (4 Jinja2 templates with process codes/reasoning/self-learning, TOOL_SEMANTICS, intent classification, Bash scope parsing, preference routing)
- [x] Phase 4: Memory Discovery (MEMORY.md scanning, deduplication)
- [x] Phase 5: Lifecycle Management (decay tiers, merge detection, auto-retire)
- [ ] Phase 6: Framework Adapters
- [ ] Phase 7: CLI & Observability
- [ ] Phase 8: Documentation

## Documentation

- [Getting Started Guide](docs/getting_started.md)
- [Architecture Overview](docs/architecture.md)
- [Platform Adapters](docs/adapters.md)
- [Obsidian User Guide](docs/obsidian_user_guide.md)
- [Design Document](docs/DESIGN.md)
- [Skills Registry Spec](docs/SKILLS.md)

## Contributing

See [Development](#development) for test, lint, and type-check commands.

## License

MIT License (as declared in `pyproject.toml`).

## Acknowledgments

Inspired by:
- [Clawdbot](https://github.com/clawdbot) - Memory architecture
- Claude Code - Native skills and memory infrastructure
