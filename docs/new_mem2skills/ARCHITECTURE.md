# mem2skills v0.4 — Architecture

This document maps the design (`DESIGN.md`) onto code. Read [`DESIGN.md`](./DESIGN.md) for *why*; this document covers *how*.

---

## 1. Module map

```
src/mem2skills/
├── core/
│   ├── skill_ir.py             # Skill IR data model + JSON Schema
│   ├── episode.py              # EpisodeBundle dataclass
│   ├── extractor.py            # Stage 1 — sessions → EpisodeBundle    [extends v0.1.1]
│   ├── abstractor.py           # Stage 2 — bundles → candidate IR
│   │   ├── anti_unify.py
│   │   ├── program_induction.py
│   │   └── preconditions.py
│   ├── verifier_rlvr.py        # Stage 3 — RLVR
│   │   ├── rollout_sandbox.py
│   │   ├── grpo.py
│   │   └── noisy_verifier.py
│   ├── verifier_game.py        # Stage 4 — adversarial game
│   ├── curator.py              # Stage 5 — MMR + correlated equilibrium
│   │   ├── mmr.py
│   │   ├── equilibrium.py
│   │   └── drift_monitor.py
│   ├── analyzer.py             # v0.1.1 (legacy patterns; still used as Stage-2 input)
│   ├── synthesizer.py          # v0.1.1 (now emits Skill IR, not raw SKILL.md)
│   └── updater.py              # v0.1.1 (now driven by drift_monitor)
├── adapters/                   # five compilers
│   ├── claude_code.py
│   ├── langgraph.py
│   ├── crewai.py
│   ├── letta.py
│   ├── mcp.py
│   └── _common.py
├── judge/
│   ├── panel.py
│   ├── providers.py
│   └── diversity.py
├── proposer/
│   └── sgs.py                  # SGS-guarded adversary
├── privacy/
│   ├── redactor.py             # v0.1.1
│   ├── patterns.py             # v0.1.1
│   └── amemguard.py            # NEW — consensus check
├── db/
│   ├── schema.py               # v2: skill_ir, verification, drift_kpis, provenance
│   ├── models.py
│   ├── queries.py
│   └── migrations/
│       ├── 0001_initial.sql        # v0.1.1
│       ├── 0002_skill_ir.sql       # v0.4 — adds 4 tables
│       ├── 0002_skill_ir.down.sql
│       └── ...
├── templates/                  # Jinja2 templates per compiler
├── cli.py                      # extended commands
├── config.py                   # extended schema
└── mcp_server.py               # exposes new pipeline over MCP
```

---

## 2. Data flow

```
┌──────────────────────┐
│ ~/.claude/projects/  │
│   *.jsonl            │
│   memory/MEMORY.md   │
└──────────┬───────────┘
           │
           ▼
   ┌───────────────┐         redaction (privacy/redactor)
   │  extractor    │◄──────  consensus (privacy/amemguard)
   │  (Stage 1)    │
   └───────┬───────┘
           │  EpisodeBundle[]
           ▼
   ┌───────────────┐         intent embedding (HDBSCAN)
   │  abstractor   │◄──────  anti-unification (anti_unify)
   │  (Stage 2)    │         program induction (program_induction)
   └───────┬───────┘
           │  SkillIR (status=candidate)
           ├──────────────► db/skill_ir
           ▼
   ┌───────────────┐         rollout sandbox (rollout_sandbox)
   │ verifier_rlvr │◄──────  GRPO + DCPO clip (grpo)
   │  (Stage 3)    │         noisy-verifier correction (noisy_verifier)
   └───────┬───────┘
           │  SkillIR (status=rlvr_passed)
           ├──────────────► db/verification
           ▼
   ┌───────────────┐         SGS-guarded Proposer (proposer/sgs)
   │ verifier_game │◄──────  3-judge debate panel (judge/panel)
   │  (Stage 4)    │         model-family diversity (judge/diversity)
   └───────┬───────┘
           │  SkillIR (status ∈ {admitted, rlvr_passed})
           ├──────────────► db/verification
           ▼
   ┌───────────────┐         MMR (mmr)
   │   curator     │◄──────  correlated equilibrium (equilibrium)
   │   (Stage 5)   │◄──────  drift monitor (drift_monitor)
   └───────┬───────┘
           │  active library
           ├──────────────► db/skill_ir + db/drift_kpis
           ▼
   ┌───────────────┐         claude_code | langgraph | crewai | letta | mcp
   │  compilers    │
   └───────┬───────┘
           │
           ▼
   ~/.mem2skills/compiled/<target>/
```

---

## 3. Storage

Single SQLite database at `~/.mem2skills/mem2skills.db` (WAL mode). Schema-versioned migrations live in `db/migrations/`.

### v0.4 schema additions

| Table | Purpose | Key columns |
|---|---|---|
| `skill_ir` | One row per skill+version | `skill_id`, `version`, `ir_yaml`, `ir_hash`, `intent_cluster`, `status` |
| `verification` | Per-run verification results | `skill_id`, `version`, `rlvr_pass_rate`, `prover_verifier_score`, `judges_json` |
| `drift_kpis` | Rolling per-window pass rate | `skill_id`, `window_started_at`, `pass_rate`, `alarm` |
| `skill_provenance` | Episodes that induced each skill version | `skill_id`, `version`, `episode_id` |

Existing v0.1.1 tables (`sessions`, `tool_uses`, `patterns`, `skills_legacy`, `memory_updates`) are preserved untouched. Schema version stored in `pragma user_version`.

### File-system layout

```
~/.mem2skills/
├── config.yaml
├── mem2skills.db
├── staging/                    # IR YAML for status ∈ {candidate, rlvr_passed}
│   └── <skill_id>.v<n>.yaml
├── archive/                    # IR YAML for status ∈ {quarantined, retired}
├── compiled/                   # per-target outputs (regenerated from IR; safe to nuke)
│   ├── claude_code/<name>/SKILL.md
│   ├── langgraph/<name>.py
│   ├── crewai/<name>.py
│   ├── letta/<name>.json
│   └── mcp/<name>.tool.json
└── logs/
    ├── extract.log
    ├── rlvr.log
    ├── game.log
    └── curate.log
```

The DB is the source of truth. `staging/` and `compiled/` are caches and are safe to delete; `m2s curate` and `m2s compile` regenerate them.

---

## 4. Control plane

### 4.1 CLI surface

`m2s` is a Click-based CLI. Subcommands map 1:1 to stages plus the lifecycle ops (`init`, `status`, `drift`, `skill`, `compile`, `replay`, `mcp`). See [`DEPLOYMENT.md §4`](./DEPLOYMENT.md#4-cli-surface-extended).

### 4.2 MCP server

`m2s mcp serve` exposes the same surface over MCP. Tools:

- `m2s.extract`, `m2s.abstract`, `m2s.verify_rlvr`, `m2s.verify_game`, `m2s.curate`
- `m2s.compile(target, skill_id?)`
- `m2s.skill_list(status?)`, `m2s.skill_show(id, version?)`, `m2s.skill_diff(id, vA, vB)`
- `m2s.drift_report`, `m2s.drift_quarantine`
- Per-skill: every `admitted` skill auto-registers as an MCP tool via the MCP compiler (lifecycle synchronised with curator).

### 4.3 Configuration

All settings in `~/.mem2skills/config.yaml`. Layered overrides:

1. compiled-in defaults (`config.py:DEFAULTS`)
2. user file (`~/.mem2skills/config.yaml`)
3. env vars (`M2S_*`)
4. CLI flags (highest priority)

`m2s config set <key.path> <value>` writes layer 2.

---

## 5. Stage-by-stage internals

> **Implementation status (be honest about what runs).** This section describes
> the *target* design. The current code implements a deterministic, offline
> backbone; several learning/adversarial components are placeholders. Quick map:
>
> | Capability | Status |
> |---|---|
> | Two-pass parse, segmentation, **PII redaction of episodes** | **real** |
> | Anti-unification (LCS-based) | **real** |
> | Program induction → executable `program:`/`steps:` + 5 compilers emitting **runnable, guarded** code | **real** |
> | **RLVR sandbox rollout** (`core/rollout_sandbox.py`: tempdir + timeout + no-network, reward from real exit codes) | **real** (Stage 3) |
> | MMR selection + drift monitor | **real** |
> | DB-backed pipeline (`m2s run --v2`), deterministic verifier seeding | **real** |
> | GRPO/DCPO advantage updates; noisy-verifier correction | **placeholder** (config keys exist; no learning loop) |
> | Stage 4 game: real judge-model calls, SGS proposer, debate | **placeholder** (offline mock panel: coverage + family-bias + seeded noise) |
> | HDBSCAN intent clustering | **placeholder** (first-3-tokens string key in `cli.py`) |
> | Correlated-equilibrium LP dispatch | **placeholder** (per-cluster dedup, no solver) |
>
> The `judge/` and `proposer/` directories named below are **not present**; those
> concepts are inlined as functions/config in `verifier_game.py`. Treat any
> single-stage claim without a "real" above as roadmap.

### 5.1 Stage 1 — Mine

**Inputs.** `~/.claude/projects/<proj>/*.jsonl`, `memory/MEMORY.md` history.

**Algorithm.**
1. Two-pass parser (already in v0.1.1): pass 1 builds `{tool_use_id: result}`; pass 2 sequences entries with results attached.
2. Episode segmentation cuts the trace at boundary set `B = {explicit user request, compaction, feedback memory update}`.
3. Intent recovery emits `(task_intent, observable_outcome, success_signal)` per episode.
4. ATLaS-style critical-step extraction drops noise (typos, dead-ends).
5. Privacy redaction (entropy + regex + NER) before persistence.
6. A-MemGuard consensus check against the rolling K-snapshot window of MEMORY.md.

**Outputs.** `EpisodeBundle` rows, each redacted and intent-tagged.

### 5.2 Stage 2 — Abstract

**Inputs.** Bundles grouped by intent embedding (HDBSCAN).

**Algorithm.**
1. For each cluster ≥ `intent_clusters_min_episodes`, run anti-unification on the tool-call DAG.
2. Variables → `parameters`; constants surviving across all traces stay hardcoded.
3. Detect deterministic substructure → emit `program:` form (preferred); else `steps:`.
4. Synthesize pre/post-conditions from start/end-state diffs.
5. Render Memp-style hybrid (script + verbatim trajectory exemplar).

**Outputs.** Candidate `SkillIR` records with `confidence=0`, empty `verification` block.

### 5.3 Stage 3 — Verify-RLVR

**Inputs.** Candidate IRs.

**Algorithm (as implemented).**
1. If the skill is shell-executable (`program:` form, or `steps:` whose Bash
   commands are concrete), score it by a **real sandbox rollout** (below).
   Otherwise fall back to a heuristic (coverage-derived) score. The chosen path
   is recorded in `metadata['rlvr_method']` (`sandbox` | `heuristic`) so reports
   never conflate the two.
2. Derive `rlvr_pass_rate` (in-distribution) and `generalization_gap` from the
   70/30 split; seeds are stable across processes (`skill_ir.stable_seed`).
3. Status candidate → `rlvr_passed` when above threshold.

**Sandbox (`core/rollout_sandbox.py`, real).**
- Ephemeral `tempfile.mkdtemp` per rollout (cleaned in `finally`), hard 60 s
  timeout per command.
- Commands run via `subprocess` with a no-network env unless
  `requires_network: true`; **destructive commands are never executed** (the
  skill defers to the heuristic instead).
- Reward `r ∈ {0, 1}`: 1 iff every command exits 0 within budget.

**Placeholder (roadmap).** Group-relative advantages, DCPO clipping, N=8 variant
generation, and noisy-verifier correction are not implemented; the `dcpo_clip_*`
config keys are inert.

**Outputs.** `rlvr_pass_rate`, `generalization_gap`, `metadata['rlvr_method']`.

### 5.4 Stage 4 — Verify-Game

**Inputs.** RLVR-passed IRs.

**Algorithm.**
1. Defender = fixed agent equipped with the candidate skill in its system prompt.
2. Proposer (SGS-guarded) emits `(task, reference_solution)` pairs; tasks without a verifying reference are dropped.
3. For each round, Defender attempts the task; the 3-judge panel decides.
4. Panel = three judges from distinct model families (`judge/diversity.py` enforces); each emits `{vote, confidence, reason}`.
5. Round 2 of each task lets each judge see the others' reasons (debate primitive from Wu et al. 2025).
6. `prover_verifier_score = defender_wins / total_rounds`.
7. Decision: `≥ 0.8 admit | 0.6–0.8 refine | < 0.6 reject`.

**Cost guard.** Per skill cap = `proposer_rounds_max * len(judges)` API calls. Cache by `(ir_hash, task_hash)`.

**Outputs.** Updated status (`admitted` or back to Stage 2 for refinement).

### 5.5 Stage 5 — Curate

**Inputs.** `admitted` IRs.

**Algorithm.**
1. Score each admit: `utility * generality * non_redundancy`.
2. Greedy MMR selection respecting `min_diversity_tau`.
3. For overlapping skills, solve the correlated-equilibrium LP to pick the (skill, gating-rule) that maximises expected library utility — at most one fires per query.
4. Write the active set to `~/.mem2skills/staging/`.
5. Drift monitor: each invocation outcome rolls into a window; pass-rate dipping below `drift_alarm_threshold` triggers quarantine.

**Outputs.** Versioned, signed library manifest. Per-skill drift KPI rows.

---

## 6. Compilers

Each compiler is a pure function `compile(ir: SkillIR) -> CompiledArtefact` with a paired `validate(artefact) -> Result`. Determinism is part of the contract. Detail per target in [`SKILL_IR_SPEC.md`](./SKILL_IR_SPEC.md#5-compiler-contracts).

| Target | Output | Validation |
|---|---|---|
| `claude_code` | `<name>/SKILL.md` (frontmatter + body + `scripts/` if program) | YAML frontmatter parses; description ≤ 1024 chars |
| `langgraph` | `<name>.py` exporting `build_graph()` | `StateGraph.compile()` succeeds |
| `crewai` | `<name>.py` defining `BaseTool` subclass | Importable, instantiable, args_schema validates |
| `letta` | `<name>.json` with `tool` + `core_memory_block` | JSON Schema match |
| `mcp` | `<name>.tool.json` (MCP tool spec) | MCP tool-spec schema match |

---

## 7. Cross-cutting concerns

### 7.1 Privacy

- All redaction happens **before** any data is persisted — including the
  `episodes` table: `episode_writer` redacts every bundle (paths, free-text
  usernames, configurable project roots, secrets) prior to `bundle_json`, so no
  PII reaches episodes or the compiled artefacts derived from them.
- Compiler outputs inherit redacted IR content (no separate pass needed).
- A-MemGuard consensus quarantines suspicious memory updates.
- The mock judge panel sees IR + task only; never raw episode text.

### 7.2 Determinism

- Stages 1, 2, 5 are deterministic given the same inputs and config.
- Stage 3 seeds RNG via `skill_ir.stable_seed` (sha256-based, **not** the
  per-process-salted builtin `hash()`), so reruns are reproducible across
  processes; sandbox-scored skills are reproducible when their commands are.
- Stage 4 (mock panel) is likewise stable-seeded. With real judge models it
  would be non-deterministic; a `(ir_hash, task_hash) → result` cache is the
  planned idempotency mechanism (not yet implemented).

### 7.3 Observability

- Structured JSONL logs per stage (`~/.mem2skills/logs/<stage>.log`).
- `m2s status` is the single pane of glass.
- Optional Prometheus exporter (`m2s metrics serve :9100`) for dashboards.
- Stage timing histograms surface in `status --verbose`.

### 7.4 Cost control

- Stage 4 is the only paid stage; per-skill cap configurable.
- Cost meter: `m2s status --cost` reports projected and actual spend per provider.
- `--budget USD <amount>` enforces a hard spend cap on `m2s run`.

---

## 8. Concurrency model

- Single `m2s` invocation owns a SQLite write lock for its stage; concurrent stages on the same DB are blocked at the WAL level.
- Within a stage, **embarrassingly-parallel** units (per-skill RLVR rollouts, per-skill game rounds) run in a process pool with `pipeline.workers`.
- The MCP server serialises writes through a single in-process queue; reads (`skill_show`, `status`) are concurrent.

---

## 9. Failure modes & where they are caught

| Failure | Stage | Defense |
|---|---|---|
| Adversarial memory injection | 1 | A-MemGuard consensus quarantine |
| Trace contains secrets | 1 | redactor (entropy + regex + NER) |
| Spurious cluster from noisy traces | 2 | min episode count + cluster purity gate |
| Verifier overfits (Goodhart) | 3 → 4 | Stage 4 game with SGS guard |
| Reward hacking by Proposer | 4 | SGS-guarded Proposer requires reference solution |
| Single-judge bias | 4 | 3-judge panel with model-family diversity |
| Library drift | 5 | rolling window + auto-quarantine |
| Library bloat | 5 | MMR + correlated-equilibrium dispatch |
| Compiler emits framework-invalid output | 6 | per-target `validate()` step |
| Migration data loss | (init) | every migration has `.down.sql`; backup-then-migrate |
