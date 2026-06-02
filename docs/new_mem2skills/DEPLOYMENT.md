# mem2skills v0.3 — Deployment Plan

**Audience:** engineers shipping v0.3 on top of v0.1.1.
**Authority:** binding. Every change in v0.3 lands as one of the phases below; no out-of-band edits.
**Pre-reads:** [`DESIGN.md`](./DESIGN.md), [`ARCHITECTURE.md`](./ARCHITECTURE.md), [`SKILL_IR_SPEC.md`](./SKILL_IR_SPEC.md).

---

## 0. Why a deployment plan, not a wish list

v0.1.1 already ships a working extractor, analyzer, synthesizer, updater, SQLite store, CLI, and MCP server. The novel parts of v0.3 — the **Skill IR**, the **two-stage verifier**, the **drift-monitored curator**, and the **five framework compilers** — must graft onto that working substrate without breaking it. This plan is structured so:

1. Each phase ships a vertical slice that is independently useful.
2. No phase touches code that a later phase will rewrite.
3. Every phase has an explicit acceptance gate. A phase is *not* "done" when code exists — it is done when the gate is green and a rollback path is documented.
4. The pipeline stays **offline-deterministic by default**. LLM-dependent stages (3 and 4) are opt-in via config and feature-flag.

This is the discipline the design's QA section calls for ("the contribution is composition, not components"): we land each component as a verified seam, then compose.

---

## 1. Topology — what runs where

```
┌────────────────────────────────────────────────────────────────────────┐
│                              Operator host                             │
│                                                                        │
│   ~/.claude/projects/<proj>/*.jsonl     (READ-ONLY input)              │
│   ~/.claude/projects/<proj>/memory/MEMORY.md                           │
│        │                                                                │
│        ▼                                                                │
│   ┌─────────────────────────────────────────────────────────────────┐  │
│   │                      mem2skills.db (SQLite, WAL)                │  │
│   │  episodes  │ candidates │ skill_ir │ verification │ drift_kpis  │  │
│   └─────────────────────────────────────────────────────────────────┘  │
│        │                                                                │
│        ▼                                                                │
│   ┌──────────────────────────────────┐    ┌──────────────────────────┐ │
│   │   m2s pipeline (stages 1–5)      │◄──►│  judge panel (opt-in)    │ │
│   │   click CLI / MCP server         │    │  Claude / GPT / OW model │ │
│   └──────────────────────────────────┘    └──────────────────────────┘ │
│        │                                                                │
│        ▼                                                                │
│   ~/.claude/skills/<name>/SKILL.md     (Claude Code compiler)          │
│   ~/.mem2skills/compiled/langgraph/    (LangGraph compiler)            │
│   ~/.mem2skills/compiled/crewai/       (CrewAI compiler)               │
│   ~/.mem2skills/compiled/letta/        (Letta compiler)                │
│   ~/.mem2skills/compiled/mcp/          (MCP server compiler)           │
└────────────────────────────────────────────────────────────────────────┘
```

Everything is single-host, single-user, offline. The judge panel is the only network egress and is opt-in.

---

## 2. Phased rollout

Six phases, each landing a vertical slice. You can ship after any phase and have a working system; later phases enhance, not replace.

### Phase 0 — Foundations (preconditions for everything else)

**Deliverable.** A clean v0.3-track branch with the Skill IR data model, schema migration, and a feature-flag scaffold.

**Files added.**
```
src/mem2skills/core/skill_ir.py          # dataclasses + JSON Schema validator
src/mem2skills/db/migrations/0002_skill_ir.sql
src/mem2skills/config.py                 # extended: pipeline.stages, verifier.*, curator.*
tests/unit/test_skill_ir.py
tests/fixtures/skill_ir/valid/*.yaml
tests/fixtures/skill_ir/invalid/*.yaml
docs/new_mem2skills/SKILL_IR_SPEC.md     # already in this set
```

**Schema migration (`0002_skill_ir.sql`).**

```sql
-- Skill IR core record (one row per induced skill, all versions)
CREATE TABLE IF NOT EXISTS skill_ir (
  skill_id        TEXT    PRIMARY KEY,        -- stable id, kebab-case
  version         INTEGER NOT NULL,
  ir_yaml         TEXT    NOT NULL,           -- canonical YAML serialization
  ir_hash         TEXT    NOT NULL,           -- sha256 of canonical YAML
  intent_cluster  TEXT    NOT NULL,           -- FK to clusters
  status          TEXT    NOT NULL CHECK(status IN
                    ('candidate','rlvr_passed','admitted','quarantined','retired')),
  created_at      INTEGER NOT NULL,
  updated_at      INTEGER NOT NULL,
  UNIQUE (skill_id, version)
);
CREATE INDEX idx_skill_ir_status ON skill_ir(status);
CREATE INDEX idx_skill_ir_cluster ON skill_ir(intent_cluster);

-- Verification record (Stage 3 + Stage 4 outputs)
CREATE TABLE IF NOT EXISTS verification (
  skill_id              TEXT NOT NULL,
  version               INTEGER NOT NULL,
  rlvr_pass_rate        REAL,
  generalization_gap    REAL,
  prover_verifier_score REAL,
  judges_json           TEXT,                 -- per-judge votes + confidence
  proposer_rounds       INTEGER,
  ran_at                INTEGER NOT NULL,
  PRIMARY KEY (skill_id, version, ran_at),
  FOREIGN KEY (skill_id, version) REFERENCES skill_ir(skill_id, version)
);

-- Drift KPIs (Stage 5 monitor)
CREATE TABLE IF NOT EXISTS drift_kpis (
  skill_id          TEXT NOT NULL,
  window_started_at INTEGER NOT NULL,
  invocations       INTEGER NOT NULL DEFAULT 0,
  successes         INTEGER NOT NULL DEFAULT 0,
  pass_rate         REAL,
  alarm             INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (skill_id, window_started_at)
);

-- Provenance: which episodes induced which skill version
CREATE TABLE IF NOT EXISTS skill_provenance (
  skill_id   TEXT NOT NULL,
  version    INTEGER NOT NULL,
  episode_id TEXT NOT NULL,
  PRIMARY KEY (skill_id, version, episode_id)
);
```

**Config schema additions (`~/.mem2skills/config.yaml`).**

```yaml
pipeline:
  stages: [mine, abstract, rlvr, game, curate]
  default_off: [rlvr, game]            # opt-in for v0.3.0
mine:
  privacy_mode: strict                  # strict | permissive
  amemguard_consensus: true             # cross-snapshot validation
abstract:
  intent_clusters_min_episodes: 5       # cold-start threshold (DESIGN.md §9.7)
  prefer_program_form: true
verifier:
  enabled: false                        # global opt-in
  rlvr:
    group_size: 8
    pass_threshold: 0.70
    gap_threshold: 0.15
    dcpo_clip_lo: 0.10
    dcpo_clip_hi: 0.30
  game:
    proposer_rounds_max: 20
    judges:
      - {provider: anthropic, model: claude-sonnet-4-6}
      - {provider: openai,    model: gpt-5}
      - {provider: openweight, model: qwen3-32b-instruct}
    sgs_guard: true
    epsilon_equilibrium: 0.05
curator:
  mmr_lambda: 0.65
  min_diversity_tau: 0.30
  drift_window_invocations: 50
  drift_alarm_threshold: 0.50           # pass-rate floor before quarantine
compilers:
  enabled: [claude_code]
  output_root: ~/.mem2skills/compiled
```

**Acceptance gate.**
- `pytest tests/unit/test_skill_ir.py -xvs` is green.
- `m2s init --upgrade` migrates an existing v0.1.1 db without data loss (covered in `tests/integration/test_migration.py`).
- `m2s --version` reports `0.3.0-dev`.
- All v0.1.1 tests still pass.

**Rollback.** Revert migration via `0002_skill_ir.down.sql`; feature-flagged code paths are gated by `pipeline.stages`.

---

### Phase 1 — Stage 1 hardening (Mine)

**Deliverable.** v0.1.1's extractor extended into a true Stage-1 mine: episode segmentation, intent recovery, critical-step extraction, A-MemGuard consensus redaction.

**Files touched.**
```
src/mem2skills/core/extractor.py         # adds episode segmentation + intent recovery
src/mem2skills/core/episode.py           # NEW — EpisodeBundle dataclass
src/mem2skills/privacy/redactor.py       # extended with consensus check
src/mem2skills/privacy/amemguard.py      # NEW — cross-session anomaly detector
tests/unit/test_episode.py
tests/unit/test_amemguard.py
tests/fixtures/sessions/episodes/*.jsonl
```

**Episode segmentation rules (DESIGN.md §3.3).**
1. Boundary set `B = {explicit user request} ∪ {compaction event} ∪ {memory-update of type=feedback}`.
2. Sliding-window over `B` produces episodes; each episode is bounded `[b_i, b_{i+1})`.
3. Discard episodes with < 3 tool calls or no observable outcome.

**Intent recovery (per episode).**
- `task_intent`: bag-of-tokens summary of the user's request, embedded with a local sentence-transformers model (or sklearn TF-IDF if `--no-llm`).
- `observable_outcome`: last assistant message + tool-call exit codes.
- `success_signal` priority: `user_thanks > tests_passed > exit_zero > no_followup`.

**A-MemGuard consensus (DESIGN.md §6, Wei et al. 2025).**
- Maintain a rolling window of the last K MEMORY.md snapshots.
- Reject any update whose new line cannot be reproduced by ≥ ⌈K/2⌉ snapshots' linear-evolution prediction. (Implementation: simple LCS-anchored diff agreement check; details in `amemguard.py`.)
- Quarantine offending bundle, surface a CLI warning.

**Acceptance gate.**
- Redaction recall ≥ 0.98, precision ≥ 0.95 on `tests/fixtures/redaction/`.
- Episode segmentation purity ≥ 0.85 on `tests/fixtures/sessions/episodes/labeled.jsonl` (hand-labeled gold set; ship with 50 examples).
- A-MemGuard catches all 12 poisoning attacks in `tests/fixtures/poisoning/`.

**Rollback.** Stage 1 is fully feature-flagged via `pipeline.stages`; falling back to v0.1.1 extractor mode keeps the old code path live behind `--legacy-extract`.

---

### Phase 2 — Stage 2 (Abstract)

**Deliverable.** Episode bundles → candidate Skill IR via anti-unification + program induction.

**Files added.**
```
src/mem2skills/core/abstractor.py        # main entry
src/mem2skills/core/anti_unify.py        # tool-call sequence anti-unification
src/mem2skills/core/program_induction.py # prefer program: when deterministic
src/mem2skills/core/preconditions.py     # synthesize pre/post conditions
tests/unit/test_abstractor.py
tests/integration/test_mine_to_abstract.py
```

**Algorithm.**
1. Cluster `EpisodeBundle`s by intent embedding (HDBSCAN, min_cluster_size from config).
2. For each cluster of size ≥ 5:
   1. Run anti-unification over the tool-call DAGs: variables become parameters; constants stay fixed.
   2. Detect deterministic substructure (file ops, git, sql) and emit `program:`; otherwise emit `steps:`.
   3. Emit a verbatim trajectory exemplar alongside the script abstraction (Memp's combined "Proceduralization" form — DESIGN.md §3.4).
   4. Synthesize preconditions/postconditions from the diff between cluster start states and end states.
3. Persist as `skill_ir` rows with `status='candidate'`, `confidence=0`.

**Acceptance gate.**
- 100% of emitted IR validates against `skill_ir.schema.json`.
- Cluster purity ≥ 0.85 on the labeled fixture set.
- For each of the 5 worked-example skills (DESIGN.md §5), at least one candidate IR is induced from the matching fixture corpus.

---

### Phase 3 — Stage 3 (Verify-RLVR)

**Deliverable.** Candidate Skill IR → RLVR-verified IR with `rlvr_pass_rate` and `generalization_gap` populated. Default-off via `verifier.enabled`.

**Files added.**
```
src/mem2skills/core/verifier_rlvr.py
src/mem2skills/core/rollout_sandbox.py   # ephemeral worktree + tool stub harness
src/mem2skills/core/grpo.py              # group-relative advantage + DCPO clip
src/mem2skills/core/noisy_verifier.py    # backward/forward correction (Cai 2025)
tests/rlvr/                              # new tier
tests/rlvr/test_grpo.py
tests/rlvr/test_rollout_sandbox.py
tests/rlvr/test_skill_classes/*.py
```

**Sandbox contract.**
- Each rollout runs in a temp git worktree (`git worktree add`), with all writes sandboxed and a hard 60 s budget.
- Tool calls go through a thin shim that records actual exit codes; the shim refuses network calls unless the skill's IR declares `requires_network: true`.
- Reward `r ∈ {0, 1}` from a verifiable check: test pass / exit code / declared post-condition.

**RL formulation.**
- Generate **N=8** variants per held-out task by mutating: (a) parameter binding heuristics, (b) step ordering where partial-order respects dependencies, (c) recovery branch selection.
- Group-relative advantage: `A_i = (r_i - mean(r)) / (std(r) + ε)`.
- DCPO clipping: `clip(ratio, 1 - cl_lo - α·var(r), 1 + cl_hi + α·var(r))`. Defaults from config.
- Noisy-verifier correction (Cai et al., 2025): when the verifier itself is an LLM judge, calibrate per-class FPR/FNR on a 50-task labeled set and apply backward correction.
- Held-out tasks: 70% in-distribution (other episodes from the same intent cluster) + 30% OOD (LLM-mutated parameter swaps, verb substitutions, failure injections).

**Acceptance gate.**
- For the 5 worked-example skills (DESIGN.md §5): `rlvr_pass_rate ≥ 0.7` and `generalization_gap ≤ 0.15` on their respective held-out sets.
- `tests/rlvr/test_grpo.py` covers degenerate cases (all-zero, all-one, single-variant).
- A no-LLM mock verifier path passes the same gate on synthetic deterministic skills (so the stage is testable in CI without API keys).

---

### Phase 4 — Stage 4 (Verify-Game)

**Deliverable.** RLVR-passed IR → game-stage admit/refine/reject decisions backed by a 3-judge debate panel.

**Files added.**
```
src/mem2skills/core/verifier_game.py
src/mem2skills/proposer/sgs.py           # SGS-guarded Proposer
src/mem2skills/judge/panel.py            # debate orchestration
src/mem2skills/judge/providers.py        # Claude / OpenAI / open-weight HTTP clients
src/mem2skills/judge/diversity.py        # enforce model-family diversity
tests/adversarial/                       # new tier
tests/adversarial/test_sgs_guard.py
tests/adversarial/test_panel_diversity.py
tests/adversarial/corpus/injection_attacks/*
```

**Game protocol (DESIGN.md §3.6).**
1. Defender = a fixed agent with the candidate skill in its prompt.
2. Proposer generates ≤ `proposer_rounds_max` adversarial tasks. Each task must:
   - Claim to satisfy the skill's preconditions.
   - Have an **SGS-guard ground-truth solution** independently established before submission. Implementation: Proposer produces `(task, reference_solution)`; an automatic verifier confirms the reference solution succeeds before the task is admitted to the game. Tasks without a verifying reference are dropped (the central anti-reward-hacking move).
3. Defender attempts the task; an independent checker (the panel) decides who won.
4. Score = Defender win rate over the round budget.

**3-judge debate panel (Wu et al. 2025 constraints).**
- Three judges from **different model families** (enforced by `judge/diversity.py`).
- Each judge emits `{vote, confidence, reason}`. Judges see each other's reasons in round 2 only.
- Tie-break by formal post-condition check when available; otherwise `argmax(sum(confidence × vote))`.
- Reference-guided variant (Shi et al., 2026) when a known-good reference solution is in scope.

**Decision rule.**
- `prover_verifier_score ≥ 0.8` → admit (status `admitted`).
- `0.6 ≤ score < 0.8` → refine — return to Stage 2 with the failure tasks as new training episodes (Liu et al., 2026's query-specific refinement loop, recovered 7.8 pp on Terminal-Bench 2.0).
- `score < 0.6` → reject (status retained as `rlvr_passed`, never `admitted`).

**Cost guard.** Per skill, hard cap at `proposer_rounds_max × 3 judges = 60` API calls. Skill IR records actual usage. Cache by `(skill_ir_hash, task_hash)` to deduplicate across re-verifications.

**Acceptance gate.**
- For `prompt-injection-redactor` skill, panel block-rate on the held-out injection corpus ≥ 0.95.
- Diversity check rejects any panel where ≥ 2 judges share a base-model family.
- SGS guard catches 100% of seeded "unsolvable" Proposer tasks in `tests/adversarial/test_sgs_guard.py`.
- Mock-judge mode (deterministic offline judges) lets the full stage run in CI without API keys.

---

### Phase 5 — Stage 5 (Curate) + drift monitor

**Deliverable.** Admitted IR → versioned, MMR-deduplicated, equilibrium-curated library with rolling drift KPIs.

**Files added.**
```
src/mem2skills/core/curator.py
src/mem2skills/core/mmr.py
src/mem2skills/core/equilibrium.py       # correlated-equilibrium dispatch arbitration
src/mem2skills/core/drift_monitor.py
tests/integration/test_curator.py
tests/integration/test_drift_quarantine.py
```

**Scoring.**
- `utility = invocation_freq * (rlvr_pass_rate * 0.5 + prover_verifier_score * 0.5)`.
- `generality = 1 - generalization_gap`.
- `non_redundancy = 1 - max_cosine_to_existing_library`.
- Composite = `λ * (utility * generality) + (1 - λ) * non_redundancy`. λ from `curator.mmr_lambda`.

**MMR (Carbonell & Goldstein 1998).** Greedy selection of the next admit that maximises the composite while respecting `min_diversity_tau`.

**Correlated-equilibrium dispatcher.**
- For overlapping skills (cosine > τ_overlap), construct a 2x2 game on their utility vectors and choose the (skill, gating-rule) pair that maximises expected library utility under a usage prior — at most one of the two ever fires per query.
- Implementation: solve the LP for correlated equilibrium with `scipy.optimize.linprog` (added to deps).

**Drift monitor.**
- Each skill carries a rolling window of the last `drift_window_invocations` outcomes.
- If `pass_rate < drift_alarm_threshold`, set `status='quarantined'` and re-enter Stage 2 with the failure cases as new training episodes.

**Acceptance gate.**
- After curation on a fixture library of 50 candidates, the active set covers ≥ 85% of intent clusters with ≤ 0.30 inter-skill cosine.
- A seeded drift event in `tests/integration/test_drift_quarantine.py` triggers quarantine within `drift_window_invocations` invocations.

---

### Phase 6 — Compilers (agent-agnostic emission)

**Deliverable.** Five compilers, each emitting a framework-native artefact from a Skill IR.

**Files added.**
```
src/mem2skills/adapters/claude_code.py   # SKILL.md (frontmatter + body)
src/mem2skills/adapters/langgraph.py     # StateGraph subgraph (Python module)
src/mem2skills/adapters/crewai.py        # BaseTool subclass
src/mem2skills/adapters/letta.py         # tool + core_memory_block
src/mem2skills/adapters/mcp.py           # MCP tool spec (JSON Schema)
src/mem2skills/adapters/_common.py       # shared rendering helpers
tests/integration/test_compilers.py
tests/e2e/test_cross_framework_parity.py
```

**Compiler contract** (formal in `SKILL_IR_SPEC.md`):
- Pure function `compile(ir: SkillIR) -> CompiledArtefact`.
- Output is byte-for-byte deterministic given the same IR.
- Each compiler must surface a `validate(artefact) -> Result` that the framework would accept (for Claude Code: a parsing pass; for LangGraph: `StateGraph.compile()` succeeds; for CrewAI: instantiable; for Letta: passes their tool registration; for MCP: validates against the tool-spec schema).

**Acceptance gate.**
- For each of the 5 worked-example skills, all 5 compilers produce artefacts that pass their `validate()`.
- **Cross-framework parity**: same skill's verification-stage pass-rate across all 5 emitted artefacts differs by ≤ 2 absolute pp (DESIGN.md Phase γ requirement).

---

### Phase 7 — Hardening, benchmarks, GA

**Deliverable.** v0.3.0 GA cut.

**Tasks.**
1. Run the full pipeline against `tests/fixtures/sessions/golden/` (a curated 200-episode corpus), persist a snapshot in `tests/fixtures/golden_skills/`.
2. Terminal-Bench 2.0 replay harness (`scripts/bench/terminal_bench.py`) — target uplift ≥ +5 pp over no-skill baseline (DESIGN.md §7 Phase δ; Liu et al., 2026 reports +7.8 pp).
3. AMA-Bench replay harness for memory regression.
4. Operations runbook ([`OPERATIONS.md`](./OPERATIONS.md)) populated with real numbers from the golden corpus.
5. Cut `0.3.0` release; tag `v0.3.0`; publish wheels.

**Acceptance gate.** Terminal-Bench uplift ≥ +5 pp; AMA-Bench no regressions vs v0.1.1; all CI tiers green; OPERATIONS.md drift dashboard reports zero unexpected quarantines on the golden corpus.

---

## 3. Sequencing & dependencies

```
Phase 0 ──► Phase 1 ──► Phase 2 ──► Phase 3 ──► Phase 4 ──► Phase 5 ──► Phase 6 ──► Phase 7
                                                                ▲
                                                                │
                                                        Phase 6 may begin
                                                        in parallel after
                                                        Phase 2 (compilers
                                                        only need IR, not
                                                        verification)
```

The only real fork is Phase 6 (compilers) which depends only on the Skill IR shape (Phase 0 + Phase 2). A second engineer can pick up Phase 6 once Phase 2 ships.

---

## 4. CLI surface (extended)

v0.1.1 commands stay backwards compatible. New v0.3 commands:

```
m2s init [--upgrade]                    # initialise / migrate db + config
m2s extract                             # Stage 1 (already in v0.1.1, extended)
m2s abstract                            # Stage 2  [NEW]
m2s verify --rlvr [--skill <id>]        # Stage 3  [NEW, opt-in]
m2s verify --game [--skill <id>]        # Stage 4  [NEW, opt-in]
m2s curate                              # Stage 5  [NEW]
m2s compile <target> [--skill <id>]     # target ∈ {claude_code,langgraph,crewai,letta,mcp}  [NEW]
m2s run                                 # all stages, end to end (existing in v0.1.1, retargeted)
m2s status                              # extended: per-stage counts, drift alarms
m2s drift report                        # emit the drift dashboard
m2s drift quarantine <skill_id>         # manual quarantine
m2s skill list [--status admitted]      # list IR records
m2s skill show <id> [--version N]       # full IR dump
m2s skill diff <id> <vA> <vB>           # IR-level diff between versions
m2s replay <bench>                      # bench ∈ {terminal,ama}
```

All commands respect `--dry-run`, `--json`, and `--config <path>`.

---

## 5. Configuration matrix per environment

| Setting | Dev (offline) | Staging (judges on) | Prod (autonomous) |
|---|---|---|---|
| `pipeline.stages` | `[mine, abstract, curate]` | `[mine, abstract, rlvr, curate]` | `[mine, abstract, rlvr, game, curate]` |
| `verifier.enabled` | `false` | `true` | `true` |
| `verifier.game.judges` | mock (offline) | 2 cloud + 1 local | 3 cloud, model-family-diverse |
| `compilers.enabled` | `[claude_code]` | `[claude_code, mcp]` | all 5 |
| `mine.amemguard_consensus` | optional | `true` | `true` |
| `curator.drift_alarm_threshold` | 0.4 (loose) | 0.5 | 0.5 |

---

## 6. Risks & mitigations (deployment-specific)

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Schema migration corrupts a v0.1.1 db | low | high | All migrations have an explicit `.down.sql`; `m2s init --upgrade` operates on a `db.bak` first. |
| Stage 4 API costs blow budget | medium | medium | Per-skill cap (60 calls), per-run cap, cost meter in `m2s status`. Default-off. |
| Judge panel returns wedged 1-1-1 | low | medium | Tie-break by formal post-condition; if undecidable, route to Stage 2 refine. |
| Compilers diverge from upstream framework APIs | high | low | Each compiler is a pure function with a `validate()` step the framework would accept; CI re-runs against pinned upstream versions weekly. |
| Drift monitor over-quarantines on cold-start | medium | medium | `drift_window_invocations` floor before alarms can fire; first-N grace window. |
| Adversarial memory injection bypasses A-MemGuard | low | high | Defense-in-depth: Stage 4 game's `prompt-injection-redactor` adversary stress-tests survivors. |
| Library bloat from too-permissive admission | medium | medium | Hard cap `max_active_skills` per intent cluster; MMR + correlated-equilibrium dispatch. |

---

## 7. Definition of Done for v0.3.0

A v0.3.0 release ships when **all** of these hold:

1. All seven phase gates above are green.
2. CI matrix passes on Python 3.10, 3.11, 3.12 and Linux + macOS.
3. Coverage ≥ 85% on `src/mem2skills/core/`, `adapters/`, `judge/`, `proposer/`.
4. End-to-end: `m2s run` on `tests/fixtures/sessions/golden/` produces ≥ 8 admitted skills, all IR-valid, all five compilers emit valid artefacts.
5. Terminal-Bench 2.0 uplift ≥ +5 pp.
6. [`OPERATIONS.md`](./OPERATIONS.md) drift dashboard runs against a 7-day soak on a real Claude Code project with no unexpected quarantines.
7. [`MIGRATION.md`](./MIGRATION.md) verified by upgrading a v0.1.1 install with at least 50 staged skills.
8. The five worked-example skills from DESIGN.md §5 are all in the shipped library.

If any item slips, we ship a `0.3.0-rc.N` with a clear gap list and re-run the gate.
