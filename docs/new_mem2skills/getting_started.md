# Getting Started — mem2skills v0.4

This is the operator's quickstart for **v0.4**: install, configure, and run the five-stage Mine → Abstract → Verify-RLVR → Verify-Game → Curate pipeline end to end. If you are upgrading from v0.1.1, also read [`MIGRATION.md`](./MIGRATION.md).

> **Implementation status (v0.4.0-dev).** This guide is the design-level user
> contract. The CLI shipped in `0.4.0-dev` covers the full offline pipeline; some
> operator conveniences are still on the roadmap. Run `m2s <command> --help` for
> the authoritative surface.
>
> **Shipped (current `0.5.1-dev`):**
> `m2s init`, `m2s extract`, `m2s abstract`, `m2s verify [--enable-game]`,
> `m2s curate`, `m2s compile --framework {claude_code|mcp|langgraph|crewai|letta|obsidian|all}`,
> `m2s skill {show,validate,list [--status <state>]}`, `m2s run [--dry-run]`,
> `m2s config --set <key> <value>`, plus all v0.1.1 legacy commands
> (`analyze`, `synthesize`, `update`, `promote`, `retire`, `list`, `status`).
> `m2s export` exists but is a stub that prints "not yet implemented".
>
> **Roadmap (this doc anticipates):**
> `m2s init --upgrade`, positional
> `m2s compile <framework>`, `m2s verify --rlvr`, `m2s verify --skill`,
> `m2s status --cost`, `m2s drift report|quarantine|unquarantine`,
> `m2s mcp serve`, and the `m2s config set` subcommand form.
> Until those land, use the flag-style equivalents below (e.g.
> `m2s compile --framework claude_code`, `m2s verify --enable-game`,
> `m2s config --set`). The shipped code keeps its data under
> `~/.claude/mem2skills/` (not `~/.mem2skills/` as written below): edit
> `~/.claude/mem2skills/config.yaml` directly, and use `sqlite3
> ~/.claude/mem2skills/mem2skills.db` for ad-hoc skill listing and drift queries.

## 0. Prerequisites

- Python 3.10+
- A Claude Code installation with sessions in `~/.claude/projects/<proj>/*.jsonl`
- ~500 MB free disk for `~/.mem2skills/` (db + compiled artefacts)
- (Optional, for Stage 4) API access to **at least three different model families** — e.g. Anthropic + OpenAI + an open-weight endpoint (vLLM/Ollama/Bedrock/etc.). The judge panel **requires** family diversity (Wu et al. 2025 — see DESIGN.md §4.3).

## 1. Install

```bash
git clone https://github.com/<you>/mem2skills.git
cd mem2skills
git checkout v0.4.0          # or main once shipped
uv sync --dev                # or: pip install -e ".[dev,mcp]"
```

Verify:

```bash
m2s --version                # → mem2skills 0.4.0
m2s --help
```

## 2. Initialise

```bash
m2s init
```

This creates:

```
~/.mem2skills/
├── config.yaml              # see §3
├── mem2skills.db            # SQLite (WAL), schema v2
├── staging/                 # candidate skills
├── archive/                 # retired / rejected skills
├── compiled/                # per-target compiler outputs
│   ├── claude_code/
│   ├── langgraph/
│   ├── crewai/
│   ├── letta/
│   └── mcp/
└── logs/
```

If you have a v0.1.1 install, run `m2s init --upgrade` instead and see [`MIGRATION.md`](./MIGRATION.md).

## 3. Configure

The default `~/.mem2skills/config.yaml` is conservative — Stages 3 and 4 are **off** by default so the first run stays offline-deterministic. Open it and customise:

```yaml
pipeline:
  stages: [mine, abstract, curate]      # add 'rlvr' and 'game' to opt in

mine:
  privacy_mode: strict
  amemguard_consensus: true

abstract:
  intent_clusters_min_episodes: 5       # cold-start floor; raise on noisy traces
  prefer_program_form: true

verifier:
  enabled: false                        # global gate for stages 3 & 4

  rlvr:
    group_size: 8
    pass_threshold: 0.70
    gap_threshold: 0.15

  game:
    proposer_rounds_max: 20
    sgs_guard: true
    judges:
      - {provider: anthropic,  model: claude-sonnet-4-6}
      - {provider: openai,     model: gpt-5}
      - {provider: openweight, model: qwen3-32b-instruct, base_url: http://localhost:8000/v1}

curator:
  mmr_lambda: 0.65
  drift_window_invocations: 50
  drift_alarm_threshold: 0.50

compilers:
  enabled: [claude_code]                # add others as needed
```

## 4. First run — offline pipeline (Stages 1, 2, 5)

Recommended for the first session — proves the pipeline works on your data before any LLM cost is incurred.

```bash
m2s extract        # Stage 1: mine episodes from ~/.claude/projects/
m2s abstract       # Stage 2: episodes → candidate Skill IR
m2s curate         # Stage 5: MMR + correlated-equilibrium curation
m2s status         # see counts per stage and any drift alarms
```

Inspect what you got:

```bash
m2s skill list --status candidate
m2s skill show <skill_id>
```

Compile the offline-curated set to Claude Code SKILL.md files:

```bash
m2s compile claude_code              # writes to ~/.mem2skills/compiled/claude_code/
ls ~/.claude/skills/                 # symlink or copy as your workflow prefers
```

At this point you have **deterministic, redacted, deduplicated skills** without any external API calls.

## 5. Opt into Stage 3 (RLVR)

Stage 3 runs each candidate against held-out tasks in a sandboxed git worktree and computes `rlvr_pass_rate` + `generalization_gap`.

```bash
# Enable in config:
m2s config set verifier.enabled true
m2s config set pipeline.stages '[mine, abstract, rlvr, curate]'

# Run only Stage 3:
m2s verify --rlvr

# Or run a single skill:
m2s verify --rlvr --skill incident-bisect
```

Stage 3 is **offline** by default — it uses your local sandbox and a deterministic verifier. It only goes online if a candidate skill explicitly declares `requires_network: true` in its IR.

After Stage 3, candidates with `rlvr_pass_rate ≥ 0.70` and `generalization_gap ≤ 0.15` advance to status `rlvr_passed`.

## 6. Opt into Stage 4 (Game)

Stage 4 is the adversarial verifier. **This is the only stage that consumes LLM API budget by default.**

```bash
# Configure judges (see §3) and set:
m2s config set verifier.game.sgs_guard true
m2s config set pipeline.stages '[mine, abstract, rlvr, game, curate]'

# Run:
m2s verify --game

# Or single skill with budget cap:
m2s verify --game --skill prompt-injection-redactor --max-rounds 10
```

Each skill is hard-capped at `proposer_rounds_max × len(judges)` API calls (default 60). `m2s status --cost` shows projected and actual spend.

Decision rule:
- `prover_verifier_score ≥ 0.8` → `admitted` (ready to compile and use).
- `0.6 ≤ score < 0.8` → re-enters Stage 2 with the failing tasks as new training input.
- `< 0.6` → rejected; keeps the `rlvr_passed` IR but never compiles.

## 7. Compile to your target framework

```bash
m2s compile claude_code              # ~/.mem2skills/compiled/claude_code/<name>/SKILL.md
m2s compile langgraph                # ~/.mem2skills/compiled/langgraph/<name>.py
m2s compile crewai
m2s compile letta
m2s compile mcp
```

For Claude Code specifically, install the compiled skills:

```bash
cp -r ~/.mem2skills/compiled/claude_code/* ~/.claude/skills/
# or symlink for live updates:
ln -s ~/.mem2skills/compiled/claude_code/<name> ~/.claude/skills/<name>
```

Restart Claude Code to pick them up.

## 8. End-to-end one-liner

Once you trust the configuration:

```bash
m2s run                              # all enabled stages, in order, with cost meter
```

`m2s run --dry-run` is supported and simulates the full run without committing or spending.

## 9. Drift monitor

Drift is checked automatically on each `m2s curate` run. Surface it any time:

```bash
m2s drift report                     # rolling pass-rates per skill
m2s status                           # alarms surface here too
```

If a skill drops below `drift_alarm_threshold` over the last `drift_window_invocations`, it is auto-quarantined and re-enters Stage 2. Manual override:

```bash
m2s drift quarantine <skill_id>      # forces quarantine
m2s drift unquarantine <skill_id>    # explicit override (logged)
```

## 10. The MCP server

To expose the v0.4 pipeline (and your skill library) over MCP for use from any compatible client:

```bash
m2s mcp serve                        # stdio mode
m2s mcp serve --http :7345           # http mode
```

The MCP server exposes tools for the entire CLI — `extract`, `abstract`, `verify`, `curate`, `compile`, `skill_list`, `skill_show`, `drift_report` — plus dynamic tool registration for every admitted skill (via the MCP compiler).

## 11. What to do if something goes wrong

| Symptom | First check | Fix |
|---|---|---|
| `m2s extract` finds 0 episodes | `~/.claude/projects/<proj>/*.jsonl` exists? | Set `--projects-dir` or check Claude Code session retention. |
| All candidates dropped at Stage 2 | Cluster size below floor | Lower `abstract.intent_clusters_min_episodes` (default 5) or accumulate more sessions. |
| Stage 3 stuck on a skill | Sandbox tool stub missing | Check `~/.mem2skills/logs/rlvr.log`; declare `requires_network: true` if the skill genuinely needs it. |
| Stage 4 panel wedged | Two judges on same family | `m2s verify --game --judges-diversity strict` enforces; pick different model providers. |
| Drift quarantining everything | Cold-start, not enough invocations | Increase `drift_window_invocations` floor or lower `drift_alarm_threshold` temporarily. |
| Migration from v0.1.1 fails | DB lock or non-WAL mode | Stop any running `m2s` and the MCP server; rerun `m2s init --upgrade`. |

Full ops guide in [`OPERATIONS.md`](./OPERATIONS.md).
