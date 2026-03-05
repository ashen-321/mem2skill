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

Discover recurring patterns using:
- Tool sequence mining (e.g., "Read → Grep → Edit")
- Error-recovery detection (error → fix → success)
- Novelty filtering (exclude default behavior)
- Cross-project clustering

```bash
m2s analyze --include-memory
```

### 3. Synthesize

Generate SKILL.md files from high-scoring patterns:

```bash
m2s synthesize
```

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
- Secret redaction before storage (20+ patterns)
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
- [ ] Phase 1: Extraction & Privacy
- [ ] Phase 2: Pattern Analysis
- [ ] Phase 3: Skill Synthesis (MVP)
- [ ] Phase 4: Memory Discovery
- [ ] Phase 5: Lifecycle Management
- [ ] Phase 6: Framework Adapters
- [ ] Phase 7: CLI & Observability
- [ ] Phase 8: Documentation

## Documentation

- [Getting Started Guide](docs/getting_started.md)
- [Architecture Overview](docs/architecture.md)
- [Platform Adapters](docs/adapters.md)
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
