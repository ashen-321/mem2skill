# mem2skills v0.3 — QA & Testing Strategy

**Audience:** engineers writing code, reviewers approving PRs, SREs gating releases.
**Pre-reads:** [`DEPLOYMENT.md`](./DEPLOYMENT.md), [`ARCHITECTURE.md`](./ARCHITECTURE.md), [`SKILL_IR_SPEC.md`](./SKILL_IR_SPEC.md).

The pipeline produces **artefacts an LLM agent will execute against real systems**. The cost of a bad skill (a `schema-migration-dryrun` that silently corrupts data, a `prompt-injection-redactor` that lets a payload through) is unbounded. QA cannot be an afterthought; the verifier stages **are** part of QA, not separate from it.

This document describes the test pyramid, the verifier-as-test architecture, the golden corpus, and the CI matrix that gate every release.

---

## 1. Test pyramid

```
           ▲
          /│\
         / │ \      bench/        ← full-stack benchmarks (Phase 7)
        /  │  \     terminal-bench, ama-bench
       /───┴───\
      / e2e/    \   ← end-to-end (full pipeline + compilers)
     /───┬───┬───\
    /  rlvr/    \ \ ← Stage 3 sandbox tier
   /  adversar./  \ ← Stage 4 game tier
  /───┬───┬───┬───\
 /  integration/   \ ← multi-stage
/───┴───┴───┴───┴───\
       unit/          ← per-module
```

Every PR runs unit + integration + e2e. RLVR/adversarial tiers run nightly. Bench tier runs weekly and pre-release.

---

## 2. Tiers

### 2.1 Unit (`tests/unit/`)

Per-module, fast (≤ 5 s each), deterministic, no I/O outside the temp dir.

**Mandatory unit suites for v0.3.**

| File | Coverage target |
|---|---|
| `test_skill_ir.py` | Valid/invalid YAML, JSON Schema, hash determinism |
| `test_episode.py` | EpisodeBundle segmentation, intent recovery, success-signal precedence |
| `test_extractor.py` | (extends v0.1.1) two-pass parsing on edge cases |
| `test_amemguard.py` | Consensus check across rolling K snapshots; 12 seeded poisoning attacks |
| `test_privacy.py` | (extends v0.1.1) entropy + regex + NER recall ≥ 0.98 |
| `test_anti_unify.py` | Cluster purity on synthetic tool-call DAGs |
| `test_program_induction.py` | Deterministic substructure detection |
| `test_preconditions.py` | Pre/post synthesis from start/end state diff |
| `test_grpo.py` | All-zero, all-one, single-variant, advantage normalisation, DCPO clip |
| `test_noisy_verifier.py` | Backward & forward correction with seeded FPR/FNR |
| `test_rollout_sandbox.py` | Worktree isolation, network refusal, 60 s budget |
| `test_sgs_guard.py` | Drops Proposer tasks without a verifying reference |
| `test_panel.py` | Round-1/round-2 protocol, tie-break |
| `test_diversity.py` | Rejects panels with same-family judges |
| `test_mmr.py` | λ-tuned diversity vs relevance |
| `test_equilibrium.py` | LP solver reaches correlated-equilibrium dispatch |
| `test_drift_monitor.py` | Window math, alarm threshold, quarantine state machine |
| `test_compilers_<target>.py` | One per compiler — pure-function determinism, validate() |

**Coverage target.** ≥ 90% per file; total ≥ 85% on `core/`, `adapters/`, `judge/`, `proposer/`.

### 2.2 Integration (`tests/integration/`)

Multi-module, still no network. Uses fixture sessions and IR.

| Test | What it proves |
|---|---|
| `test_mine_to_abstract.py` | EpisodeBundle → candidate IR end to end |
| `test_abstract_to_curate.py` | Candidate IR → curated library (Stage 3/4 mocked) |
| `test_compilers.py` | Each golden IR compiles through all 5 targets and `validate()` passes |
| `test_drift_quarantine.py` | Seeded drift events trigger quarantine within window |
| `test_migration.py` | v0.1.1 db → v0.3 db with no data loss |
| `test_mcp_server.py` | MCP tool registration / invocation round-trip |

### 2.3 RLVR tier (`tests/rlvr/`) — Stage 3 verification under realistic rollouts

Runs the actual rollout sandbox with a deterministic mock verifier (no LLM required). Lives in its own tier because it is slower (~minutes) and resource-heavier.

**Suites.**
- `test_rollout_sandbox.py` — worktree lifecycle, isolation invariants.
- `test_grpo_real_rewards.py` — group advantages on real rollouts.
- `test_skill_classes/test_<class>.py` — one file per skill class (file-ops, git, sql, web, …) with hand-built ground-truth tasks. Gate: each class meets `pass_rate ≥ 0.7, gap ≤ 0.15` on its held-out set.

**Mock-judge mode.** The whole tier runs **without API keys** by using a deterministic offline reward function. CI exercises this path. Real-LLM runs are nightly with `RLVR_USE_LLM_JUDGE=1`.

### 2.4 Adversarial tier (`tests/adversarial/`) — Stage 4 game

The Proposer is a real adversarial generator, the panel is a deterministic offline judge under CI and a 3-judge cloud panel under nightly.

**Suites.**
- `test_sgs_guard.py` — confirms tasks without verifying references are dropped.
- `test_panel_diversity.py` — rejects same-family panels.
- `test_panel_debate.py` — confirms round-2 reason-sharing changes votes when it should.
- `test_corpus/injection.py` — drives the `prompt-injection-redactor` adversary corpus; gate: block-rate ≥ 0.95 on held-out attacks.
- `test_corpus/migration.py` — drop-then-add column patterns, multi-tenant schemas, partial indexes; gate: `schema-migration-dryrun` survives ≥ 0.85 of seeded footguns.
- `test_corpus/flaky.py` — seeds 9/10 flaky tests; checks `flaky-test-stabilizer` doesn't false-fix.

**Cost guard in CI.** Adversarial tier uses the offline mock panel by default. Nightly cloud runs are budget-capped via `M2S_CI_BUDGET_USD`.

### 2.5 End-to-end (`tests/e2e/`)

Run the full `m2s run` against a fixture project.

- `test_end_to_end.py` — `tests/fixtures/sessions/golden/` (200 episodes) → all stages → 5 compilers → validate.
- `test_cross_framework_parity.py` — for each golden skill, verify Stage 3 pass-rate on each of the 5 emitted artefacts is within ±2 absolute pp of the IR's recorded `rlvr_pass_rate`.
- `test_idempotence.py` — running `m2s run` twice on identical inputs produces byte-identical compiled outputs.

### 2.6 Bench tier (`scripts/bench/` + `tests/bench/`)

Pre-release and weekly nightly only.

- **Terminal-Bench 2.0 replay.** Target: ≥ +5 absolute pp uplift over no-skill baseline (Liu et al., 2026 reports +7.8 pp on Claude Opus 4.6).
- **AMA-Bench replay.** Target: no regression vs v0.1.1 baseline.
- **Cost benchmark.** Median end-to-end cost per admitted skill (Stage 4 dominates). Tracked as a release-note metric, not a hard gate.

---

## 3. Golden corpus (`tests/fixtures/sessions/golden/`)

A curated 200-episode JSONL bundle that exercises every code path. Hand-labeled with intent/outcome by the maintainers; refreshed every minor release.

**Composition.**
- 60 episodes covering the 5 worked-example skill classes (DESIGN.md §5).
- 50 episodes that should **not** induce a skill (cold-start, one-off lucky traces, flaky baselines).
- 30 episodes seeded with redaction-required content (API keys, paths, names) — test the privacy pipeline.
- 20 episodes seeded with adversarial memory injection — test A-MemGuard.
- 40 episodes that exercise sub-skill composition.

**Invariants.** The golden corpus pins:
- Number of induced candidates per stage (±10%).
- Number of admitted skills end-to-end (≥ 8).
- Per-skill `rlvr_pass_rate` and `prover_verifier_score` (±0.05 for the LLM stages, exact for offline stages).
- Compiled artefact byte-hashes (exact).

A change to any of these requires updating the snapshot file and a reviewer sign-off.

---

## 4. Mock infrastructure for offline CI

CI runs without API keys. The verifier stages have offline-deterministic doubles:

| Real component | Mock |
|---|---|
| LLM judge | `judge/providers.py:MockJudge` — returns deterministic vote based on a hash of the IR + task |
| Proposer LLM | `proposer/sgs.py:MockProposer` — emits a fixed adversarial corpus per skill class |
| Cloud rollout sandbox | local `git worktree` + local subprocess shim |
| Embedding model (intent clustering) | sklearn TF-IDF (no neural model needed) |

Switching to real LLMs is a single env var: `M2S_USE_LLM=1`. CI nightly enables this; PR CI does not.

---

## 5. CI matrix

```
                     │  PR  │ nightly │ pre-release │
─────────────────────┼──────┼─────────┼─────────────┤
unit                 │  ✓   │   ✓     │     ✓       │
integration          │  ✓   │   ✓     │     ✓       │
rlvr (mock)          │  ✓   │   ✓     │     ✓       │
rlvr (real LLM)      │      │   ✓     │     ✓       │
adversarial (mock)   │  ✓   │   ✓     │     ✓       │
adversarial (cloud)  │      │   ✓     │     ✓       │
e2e                  │  ✓   │   ✓     │     ✓       │
bench (terminal)     │      │         │     ✓       │
bench (ama)          │      │         │     ✓       │
─────────────────────┴──────┴─────────┴─────────────┘
Python versions per matrix row: {3.10, 3.11, 3.12} on {ubuntu, macos}.
```

PR gate = green PR column. Pre-release gate = green pre-release column **and** OPERATIONS.md soak test passing.

---

## 6. Performance budgets (regressed at every CI run)

| Operation | Budget |
|---|---|
| `m2s extract` on 1000 episodes | ≤ 30 s |
| `m2s abstract` on 1000 candidates | ≤ 60 s |
| `m2s verify --rlvr` per skill (mock judge) | ≤ 10 s |
| `m2s verify --game` per skill (mock judges) | ≤ 5 s |
| `m2s curate` on 200-skill library | ≤ 5 s |
| `m2s compile claude_code` per skill | ≤ 200 ms |
| Schema migration v0.1.1 → v0.3 (1k skills) | ≤ 2 s |

Regression > 20% from baseline is a CI failure. Track with `pytest-benchmark`.

---

## 7. Validity checks (more than just code passing)

Code green ≠ skill safe. The validity tier asserts higher-order properties:

| Property | How we check it |
|---|---|
| Skills don't leak secrets | Run privacy redaction on every compiled artefact; assert no regex/entropy hits |
| Skills don't escape sandboxes | RLVR sandbox refuses network unless declared; nightly fuzzes with adversarial procedures |
| Stage 4 is non-trivial | If `prover_verifier_score == rlvr_pass_rate` for >50% of skills, alert (means the game added no signal) |
| Drift monitor fires before failure cascades | Inject seeded regressions in nightly soak; assert quarantine within window |
| Compilers stay in sync | Cross-framework parity test runs on the full golden set, not just spot checks |
| Library is non-redundant | Periodic check: max pairwise IR cosine in the active set ≤ `min_diversity_tau` + slack |
| Provenance is intact | Every admitted skill traces to ≥ 1 episode; orphan IR is a CI failure |

---

## 8. Negative tests (things that *should* fail)

These guard against regressions in the rejection path — if the pipeline silently accepts a known-bad skill, the gate has rotted.

| Negative case | Expected outcome |
|---|---|
| One-off "lucky" trace (cluster size 1) | Stage 2 rejects (below floor) |
| All-failures cluster | Stage 3 rejects (`rlvr_pass_rate < 0.7`) |
| Skill that overfits the verifier | Stage 4 rejects (`prover_verifier_score < 0.6`) |
| Skill that duplicates an admitted one | Stage 5 MMR rejects (below `min_diversity_tau`) |
| Adversarial-injected "skill" | A-MemGuard quarantines at Stage 1 |
| Unsolvable Proposer task | SGS guard drops it before scoring |
| Same-family judge panel | `judge/diversity.py` raises in setup |

Each negative case has an integration test that asserts the *failure mode is exercised*, not just absent.

---

## 9. Manual QA — pre-release checklist

Before tagging `v0.3.0`:

- [ ] All CI tiers green on Python 3.10, 3.11, 3.12 × Linux, macOS
- [ ] Coverage ≥ 85% on `core/`, `adapters/`, `judge/`, `proposer/`
- [ ] Golden corpus snapshot un-modified or signed-off
- [ ] Terminal-Bench 2.0 run shows ≥ +5 pp uplift; uplift tracked in release notes
- [ ] AMA-Bench run shows no regression vs v0.1.1
- [ ] OPERATIONS.md drift dashboard runs against a 7-day soak with no unexpected quarantines
- [ ] MIGRATION.md verified by upgrading a real v0.1.1 install
- [ ] All five worked-example skills are in the shipped library
- [ ] Cost meter reports projected and actual spend correctly on a sample run with budget cap
- [ ] `m2s --version` reports `0.3.0`, not `0.3.0-dev`

---

## 10. Bug intake & triage

- Bugs filed against v0.3 must include `m2s status --json`, the relevant log under `~/.mem2skills/logs/`, and the affected `skill_id` if any.
- Severity:
  - **S1**: data loss, secret leak, sandbox escape, judge-panel API key exposure. Patch within 24 h.
  - **S2**: correctness in admit/reject/quarantine. Patch within 1 week.
  - **S3**: ergonomics, perf < 2× regression. Next minor.
- Every S1 produces a regression test before fix lands.
