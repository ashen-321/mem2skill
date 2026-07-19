# mem2skills

**Continuous learning from agent sessions to dynamic skills**

mem2skills is a local-first system that extracts patterns from agent session logs and automatically generates reusable skills. It bridges the gap between what your agent *does* and what it *knows*.

## Features

- 🔍 **Extract**: Parse session logs from Claude Code and other agents
- 🔬 **Analyze**: Discover recurring patterns and workflows
- ⚗️ **Synthesize**: Generate SKILL.md files automatically
- 🔄 **Lifecycle**: Manage skills with decay, refresh, and merge
- 🔒 **Privacy**: Local-only processing with secret redaction
- 📦 **Multi-platform**: Export skills to Cursor, Copilot, Windsurf, Aider

## Quick Start

### Installation

```bash
# Clone the repository
git clone https://github.com/yourusername/mem2skills.git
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
- **Semantic process steps** — tool names mapped to actions, reasoning prompts, and verification criteria via a 20-entry `TOOL_SEMANTICS` mapping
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
| `m2s list` | List all skills |
| `m2s export` | Export skills to other platforms |
| `m2s run` | Run full pipeline |

## Configuration

Configuration is stored in `~/.claude/mem2skills/config.yaml`. You can customize:

- Paths (database, staging, archive)
- Extraction settings (batch size, incremental mode)
- Privacy settings (redaction patterns, anonymization)
- Analysis thresholds (min frequency, score)
- Synthesis parameters (auto-promote threshold, max skills)
- Lifecycle settings (decay tiers, merge similarity)

See `docs/getting_started.md` for detailed configuration options.

## Architecture

mem2skills uses:

- **SQLite** with WAL mode for concurrent access
- **FTS5** for full-text search on patterns and tool uses
- **Jinja2** templates for deterministic skill generation (no LLM required)
- **TOOL_SEMANTICS** mapping — 20 entries converting raw tool names to semantic actions, reasoning, and verification
- **Intent classification** — workflow categorization from tool combinations
- **Platform adapters** for multi-framework support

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
- Secret redaction before storage (48 regex patterns)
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
- [x] Phase 1: Extraction & Privacy (2-pass parser, 48 redaction patterns, entropy filter)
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
- [Design Document](DESIGN.md)
- [Skills Registry Spec](SKILLS.md)

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for development guidelines.

## License

MIT License - see [LICENSE](LICENSE) for details.

## Acknowledgments

Inspired by:
- [Clawdbot](https://github.com/clawdbot) - Memory architecture
- Claude Code - Native skills and memory infrastructure
