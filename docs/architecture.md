# Architecture Overview

## System Overview

mem2skills is a local-first continuous learning system. It reads Claude Code session logs, extracts structured data into SQLite, discovers patterns, and generates reusable skills — all offline, all deterministic, no LLM required.

A current architecture diagram lives at `docs/mem2skills_v0.5_architecture.svg` (also `.png`) — it extends the v0.4 diagram (`docs/mem2skills_v0.4_architecture.svg`) with the Obsidian knowledge-graph export band (stage 6), the query-time recall read path (stage 7) and the evidence loop (stage 8). Stages 7 and 8 are drawn as shipped-but-default-off, with their pre-registered gate status (G8 measured; G1–G7, G9, G10 undecided) on the face of the diagram.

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

The pipeline runs in four sequential phases, plus an opt-in fifth (`Learn`, off by default):

```
Extract ──► Analyze ──► Synthesize ──► Update ──► [Learn]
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

### Learn (opt-in)

Attributes recall impressions to session outcomes and turns the result into per-skill evidence, which gates promotion and protects high-evidence skills from age-based retirement. No-ops with exit 0 unless `learning.enabled` is `true`. See [Continual Learning](#continual-learning-experimental-off-by-default).

## Skill Recall (experimental, off by default)

Schema v5 adds a query-time read path over the skill registry. When `recall.enabled` is `true`, the dataflow on every prompt is:

```
prompt ──► UserPromptSubmit hook ──► m2s recall ──► skills_fts (FTS5 BM25)
                                                        │
     injected context block ◄── render_context ◄── ranked rows
```

- **`recall_skills()`** (`db/queries.py`) sanitizes the raw prompt to alphanumeric terms (`[A-Za-z0-9_]{3,}`, capped at 32) before it reaches FTS5 `MATCH`, ranks by BM25 (`ORDER BY fts.rank`), and supports an optional project filter and an optional `as_of` timestamp evaluated against the skill's validity interval (time travel).
- **Optional recency re-rank**. `recall.lambda_recency` is the one scoring term that is implemented: at a non-zero weight, `recall_skills()` pulls a 50-row BM25 candidate pool and re-ranks by `1/(1 + position) + lambda_recency * exp(-age / recall.half_life_days)`, with age coalesced from `last_used` → `promoted_at` → `created_at` → 365 days and measured against `as_of`. It ships at `0.0`, where the returned rows are byte-identical to plain BM25 — the re-rank path is not entered at all, and no `recency_ref` key leaks into the row dicts (asserted in `tests/unit/test_queries.py::TestRecallRecency`), and it degrades to plain BM25 on a pre-v6 database with no `last_used` column. `recall.lambda_usage`, `lambda_verified`, `mmr_lambda`, and `rerank` remain recorded placeholders that nothing reads.
- **`render_context()`** (`core/curator.py`) renders ranked skills (header + description, no body) greedily under a token budget (default 800, estimated at ~len/4), stopping at the first overflow so a smaller budget always yields a prefix of a larger one. Every rendered field passes through the secret redactor.
- **Bitemporal validity**: v5 adds `skills.valid_from` (set at promotion) and `skills.valid_to` (set at every retirement path), so `as_of` queries reconstruct the active set at any point in time.
- **Fail-open contract**: the hook and `m2s recall` exit 0 silently when recall is disabled, the database is absent, or nothing matches — a prompt turn is never blocked.

The v4 → v5 migration is automatic, additive, and idempotent: `skills_fts` is an external-content FTS5 index kept in sync by three triggers, and a v4 database upgrades in place on first open with all pre-existing read paths intact. Recall ships disabled by default: the latency gate passes (p95 ≈ 13–35 ms at 20k skills, under the 50 ms gate) but the pre-registered retrieval-quality ablation is still pending.

## Continual Learning (experimental, off by default)

Recall is a read path — it suggests skills but observes nothing. Schema v6 adds the write-back half, gated behind a single switch (`learning.enabled`, default `false`):

```
prompt ──► recall ──► impressions.jsonl (spool, off the DB write path)
                                  │
   Stop hook: m2s extract ──► m2s learn ──► attribution ──► evidence counters
                                                                │
                    promote (staged→active) / protect from retirement
                                                                │
                                                          back into recall
```

- **Impression spool** (`core/impressions.py`). The prompt path stays read-only (`?mode=ro`) so it cannot contend with a concurrent `m2s extract`. Each recalled skill is appended as one JSON line to `~/.claude/mem2skills/impressions.jsonl` — a single `os.write` under `PIPE_BUF` (4096) on an `O_APPEND` descriptor (mode 0600), so parallel sessions cannot interleave. Appends are refused past `learning.spool_max_bytes`.
- **Privacy**: only `query_hash = sha256(" ".join(sorted(terms)))` and `term_count` are recorded. The raw prompt — which may carry secrets, hostnames, or customer names — is never written to the spool.
- **Trials (explore)**. Only `active` skills are recalled, so a staged skill could never earn evidence. `recall_trial_candidates()` (`db/queries.py`) fills the **last** `learning.trial_slots` positions of `k` with staged candidates that pass the novelty gate, have an attached pattern, are under the impression cap, and are not retired. No new lifecycle state is introduced — trials are auditable via `recall_impressions.state_at_recall` — and `_render_skill` (`core/curator.py`) discloses them as `_(unverified trial candidate)_`.
- **Holdout (control arm)**. With probability `learning.holdout_rate` the impressions are logged with `rendered=0` and nothing is injected. Without it, attribution measures only suggestibility (we injected the skill, then observed its tools) rather than usefulness.
- **Attribution** (`core/learner.py`). `m2s learn` drains the spool by atomic `rename` to `.processing`, inserts rows (`INSERT OR IGNORE` against the UNIQUE key, so replays are safe), then for each unattributed impression tests whether the skill's `patterns.tool_sequence` occurs in that session's `tool_uses` as a **bounded-gap subsequence** (gap ≤ 2) containing at least one non-`BASIC_TOOLS` tool, within `learning.attribution_window_min` minutes of recall. Timestamps are parsed, not string-compared: transcripts write `...Z` while the package writes naive `%Y-%m-%dT%H:%M:%S`.
- **Outcomes**: `applied_success` / `applied_failure` (from `tool_uses.success` over the matched span; `episodes.success_signal` is used only when present, since `episodes` is written by `m2s abstract`, not by a default run), `not_applied`, `unattributable` (no pattern or no tool sequence — e.g. error-recovery skills, which are consequently **exempt** from evidence-based retirement), and `expired` past `learning.attribution_ttl_days`, which is excluded from both numerator and denominator.
- **Evidence, recomputed not incremented**. `skills.use_count / success_count / fail_count / last_used` are written as `SELECT COUNT(*)` aggregates over `recall_impressions`, so running `m2s learn` twice yields identical aggregates. Success is normalized by **impressions (opportunity)**, not applications, so a self-sealing top-k cannot inflate itself. One `skill_usage` row is written per confirmed application.
- **Evidence-gated promotion**. `wilson_lower_bound()` (`core/evidence.py`) is the only statistic (Laplace was rejected: n=1 → 0.67 would promote instantly). A staged skill promotes only with ≥ `learning.min_sessions` **distinct** sessions of `applied_success` **and** a Wilson lower bound ≥ `learning.min_success_rate`, and it goes through the existing single writer `_promote_skill()` so the transition is still logged and the `max_active` cap still applies.
- **Protection, never a new retirement reason**. Evidence is consumed in `updater._auto_retire` only to *skip* a stale skill whose Wilson bound clears the bar. `_enforce_max_skills` ordering is untouched, because retirement moves files irreversibly via `_archive_skill_file`.
- **Graceful degradation**: `has_evidence_columns()` lets every reader work against a v5 database that was never migrated; `recall_trial_candidates()` returns `[]` when `recall_impressions` is absent.

The v5 → v6 migration is additive and idempotent: a new `recall_impressions` table (deliberately **no FK to `sessions`** — at prompt time the session row does not exist yet; `session_key` is the transcript stem, exactly how `sessions.session_id` is derived), four evidence columns on `skills`, a `UNIQUE(skill_id, session_id, used_at)` index on `skill_usage`, and a narrowed `skills_fts_update` trigger (`AFTER UPDATE OF skill_name, display_name, description, template_content`) so counter bumps no longer reindex four text columns per write.

Learning ships **off**: with `learning.enabled: false` there are no spool writes, no trials, no evidence gate, and lifecycle decisions are identical to v0.4 (asserted by an anti-fork test in `tests/unit/test_updater.py`). The pre-registered gate **G10** — treatment vs holdout application rate over ≥ 30 sessions — has not been measured, so there is no evidence yet that the loop improves outcomes.

## Graph Assurance Gate (schema v7)

Every other assurance signal in the pipeline is per-skill and statistical. Schema v7 adds a *structural* one: `m2s graph audit` (`core/graph_audit.py`) runs five checks over the Obsidian note graph and can veto an autonomous promotion.

```
skills + patterns + memories ──► ObsidianVaultExporter.build_graph() ──► VaultGraph
                                                                            │
   promote_by_evidence ──► Wilson + distinct sessions ──► audit_graph() ──► promote / block
                                                                            │
                                                              graph_audits (--record)
```

- **Pure function of the export.** `build_graph()` returns the `VaultGraph` (`notes`, `node_paths` keyed `skill:` / `pattern:` / `memory:` / `project:`, `links_from()`, `kind_of()`) that `m2s obsidian sync` *would* write; `build_notes()` is now `build_graph().notes`, so existing callers are unchanged. No vault file is read, so the audit works with no vault configured. Traversal skips `kind: index` — `Home.md` links to every note, which would make every reachability check pass trivially.
- **Checks**: KG1 provenance connectivity, KG2 resolvable wikilinks, KG3 `rule`-memory contradiction of a token in the skill's `tool_sequence` (blocking); KG4 corroboration breadth, KG5 monotone retirement lineage (advisory). Scope is `state IN ('staged','active')`. See [Obsidian integration §4.1](obsidian_integration.md#41-the-graph-as-an-assurance-factor-m2s-graph-audit) for the definitions and measured counts.
- **A filter on Promote.** `learner.promote_by_evidence()` consults one audit per call, after the statistical gate (so the graph is only built for candidates that already cleared it) and before the state change. It can only withhold a candidate, never create one. It runs in `m2s learn` (Stop hook), never on the prompt path, so the recall latency budget is untouched.
- **Idempotent records.** `record()` upserts into `graph_audits`, keyed `(skill_id, check_id)` with `skill_id = ''` for corpus-level rows, so re-auditing recomputes rather than accumulates.
- **Known limitation.** Redaction runs before the checks see the graph, so KG3 is sound but not complete: a scrubbed token can hide a contradiction, never invent one.

The v6 → v7 migration is additive and idempotent (`graph_audits` plus an index on `run_at`). The gate lives under `learning.graph_gate.*` inside `learning.enabled`, so it is inert on a default install; `m2s graph audit` remains runnable read-only at any time.

## Database

Single SQLite file (`mem2skills.db`) with WAL mode for concurrent read safety.

### Tables

| Table | Purpose |
|-------|---------|
| `sessions` | Session metadata (project, model, timestamps, counts) |
| `messages` | Individual messages within sessions |
| `tool_uses` | Tool invocations with input/output |
| `patterns` | Discovered patterns with scores |
| `skills` | Skill registry (lifecycle state, decay tier, score, bitemporal `valid_from`/`valid_to`, evidence counters; schema v6) |
| `skill_usage` | When skills are invoked (one row per attributed application) |
| `recall_impressions` | One row per recalled skill: query fingerprint, rank, rendered/holdout flag, attributed outcome (schema v6) |
| `graph_audits` | One row per `(skill_id, check_id)` graph-audit verdict; `skill_id = ''` is corpus-level (schema v7) |
| `memory_entries` | Extracted MEMORY.md content |
| `pipeline_runs` | Execution history |
| `processing_log` | Detailed operation logs |
| `schema_version` | Migration tracking |

### Full-Text Search (FTS5)

Four FTS5 virtual tables with automatic trigger-based sync:

| FTS Table | Indexed Columns |
|-----------|----------------|
| `tool_uses_fts` | tool_name, input_params, output |
| `patterns_fts` | description, tool_sequence, context_tags |
| `memory_entries_fts` | content |
| `skills_fts` | skill_name, display_name, description, template_content (external content; schema v5) |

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
├── hooks/                       # Stop hook (auto-extraction) + UserPromptSubmit hook (skill recall)
├── commands/                    # Slash commands (/m2s-status, etc.)
├── skills/                      # Model-invokable skill
└── agents/                      # Analyst subagent
```

### MCP Server

Exposes seven tools over stdio transport:

| Tool | Type | Purpose |
|------|------|---------|
| `m2s_status` | Read-only | Pipeline health, counts, recent sessions, top tools |
| `m2s_search_sessions` | Read-only | FTS5 search over tool uses |
| `m2s_recall` | Read-only | BM25 skill retrieval (JSON) — the manual pull channel, available even while automatic injection is disabled |
| `m2s_run_pipeline` | Write | Trigger pipeline phases via subprocess |
| `m2s_obsidian_sync` | Write | Export the knowledge graph into an Obsidian vault |
| `m2s_obsidian_open` | Read-only | Open a synced note in a running Obsidian instance |
| `m2s_graph_audit` | Read-only | Run KG1–KG5 over the exported graph and report blocked skills (never records) |

Read-only tools open the database with `?mode=ro`. The pipeline runner shells out to the `m2s` CLI for safe isolation.

The tool logic lives in `src/mem2skills/mcp_tools.py` (pure functions, no fastmcp dependency) with `src/mem2skills/mcp_server.py` as a thin fastmcp wrapper. This separation allows testing without the MCP framework.

### Stop Hook

Fires after each Claude response. A 60-second throttle prevents redundant extraction — if the last run was < 60s ago, the hook exits immediately. Extraction runs in the background via `nohup`, chained as `m2s extract && m2s learn` inside a **single** backgrounded subshell holding the same lock, so attribution can never race the extraction it depends on. `m2s learn` self-no-ops when `learning.enabled` is false.

### UserPromptSubmit Hook

Fires on every prompt. `on-prompt-submit.sh` pipes the prompt (delivered on stdin) through `timeout 3 m2s recall ... || true` and writes the rendered skill block to stdout — the injection channel. It also parses the hook envelope for `transcript_path` and forwards `--session-key` (the transcript stem) and `--project`, which is what makes an impression attributable to a session. It is strictly fail-open: it exits 0 when `m2s` is missing, the database is absent, stdin is empty or malformed, recall is disabled, or the query times out. A prompt turn is never blocked.

## Source Layout

```
src/mem2skills/
├── __init__.py              # Version
├── cli.py                   # Click CLI (m2s command)
├── config.py                # YAML config with defaults
├── mcp_server.py            # FastMCP wrapper
├── mcp_tools.py             # MCP tool logic (testable)
├── core/
│   ├── extractor.py         # Two-pass JSONL parser
│   ├── analyzer.py          # Pattern discovery and scoring
│   ├── synthesizer.py       # Pattern → SKILL.md (Jinja2 templates)
│   ├── updater.py           # Lifecycle: decay, refresh, merge, retire
│   ├── memory.py            # Memory discovery
│   ├── segmenter.py, episode.py, episode_writer.py   # Stage 1 (Mine)
│   ├── abstractor.py, anti_unify.py, preconditions.py, program_induction.py  # Stage 2 (Abstract)
│   ├── verifier_rlvr.py, rollout_sandbox.py, verifier_game.py  # Stages 3–4 (opt-in)
│   ├── curator.py           # Stage 5 (Curate) and recall rendering
│   ├── skill_ir.py          # Skill IR data model
│   ├── impressions.py, learner.py, evidence.py  # Continual-learning loop
│   ├── graph_audit.py       # Graph assurance checks (KG1–KG5)
│   └── skill_value.py       # Value gates for candidate workflows
├── db/
│   ├── schema.py            # DDL, init_database, get_database_stats
│   ├── queries.py           # Shared query functions (FTS search, summaries)
│   └── models.py            # Dataclasses
├── privacy/
│   ├── redactor.py          # Redaction engine
│   ├── patterns.py          # Secret detection regexes
│   └── amemguard.py         # Cross-snapshot memory consensus check
├── adapters/                # Skill IR compilers (claude_code, mcp, langgraph, crewai, letta, obsidian) + codex_parser.py
└── templates/               # Jinja2 SKILL.md templates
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
