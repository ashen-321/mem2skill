# mem2skills v0.4 — Deployment Documentation

**Status:** deployment plan, written before implementation. Much of it has since shipped (current version `0.5.1-dev`), but some commands and paths below are still planned; run `m2s <command> --help` for the shipped surface. Shipped data lives under `~/.claude/mem2skills/`.
**Target version:** `mem2skills==0.4.0`
**Builds on:** `mem2skills==0.1.1` (shipped)
**Design source of truth:** [`DESIGN.md`](./DESIGN.md)

---

## What this directory is

This is the deployment blueprint that turns the v0.4 design (`DESIGN.md`) into shippable code on top of the existing `mem2skills` v0.1.1 codebase.

v0.1.1 already ships an offline pattern miner with redaction, a SQLite store, a synthesizer, a CLI (`m2s`), and an MCP server. v0.4 adds the parts that make those patterns into **verified, portable, drift-monitored skills**: a typed Skill IR, GRPO-RLVR verification, an adversarial prover-verifier game with a 3-judge debate panel, a correlated-equilibrium curator, and five framework compilers.

The five-stage pipeline:

```
Mine  ──►  Abstract  ──►  Verify-RLVR  ──►  Verify-Game  ──►  Curate
(§3.3)     (§3.4)        (§3.5)            (§3.6)            (§3.7)
```

Section references are to [`DESIGN.md`](./DESIGN.md).

---

## Document map

Read in this order if you are new to the project:

| # | Doc | Audience | What you get |
|---|---|---|---|
| 1 | [`README.md`](./README.md) | Everyone | This file. Orientation. |
| 2 | [`getting_started.md`](./getting_started.md) | Operators / first-time users | Install, configure, run the v0.4 pipeline end to end. |
| 3 | [`ARCHITECTURE.md`](./ARCHITECTURE.md) | Engineers | How the five stages map onto Python modules and data stores. |
| 4 | [`DEPLOYMENT.md`](./DEPLOYMENT.md) | Engineers shipping v0.4 | The phased implementation plan with every file path, schema migration, and acceptance gate. |
| 5 | [`SKILL_IR_SPEC.md`](./SKILL_IR_SPEC.md) | Engineers + integrators | Formal Skill IR v1 spec, JSON Schema, and the five compiler contracts. |
| 6 | [`QA_TESTING.md`](./QA_TESTING.md) | QA / SREs | Unit / integration / e2e / RLVR / adversarial tiers with success thresholds. |
| 7 | [`BUSINESS_VALUE.md`](./BUSINESS_VALUE.md) | PMs / leadership | Why automatic skill abstraction is valuable, what the validity argument looks like, and how it differentiates from the crowded 2024–2026 literature. |
| 8 | [`MIGRATION.md`](./MIGRATION.md) | Existing v0.1.1 users | Schema migration, config upgrade, and how to opt into the new stages incrementally. |
| 9 | [`OPERATIONS.md`](./OPERATIONS.md) | SREs / platform owners | Runbook, drift monitoring, capacity planning, incident playbook. |
| 10 | [`DESIGN.md`](./DESIGN.md) | Researchers / reviewers | The "why" behind every choice; verified citations for §11. |

---

## TL;DR — what changes between v0.1.1 and v0.4

| Concern | v0.1.1 (shipped) | v0.4 (this plan) |
|---|---|---|
| Output | `SKILL.md` files in staging | Typed **Skill IR** + 5 compiler targets |
| Verification | Offline scoring heuristic | **Stage 3 GRPO-RLVR** + **Stage 4 game** + 3-judge panel |
| Promotion | Score threshold | RLVR pass-rate ≥ 0.7 **AND** prover-verifier ≥ 0.8 **AND** non-redundant |
| Library health | Static | **Drift monitor** with quarantine + re-test triggers |
| Adversarial robustness | None | **SGS-guarded** Proposer + adversarial memory-injection defense (A-MemGuard) |
| Portability | Claude Code only | Claude Code, LangGraph, CrewAI, Letta, MCP |
| LLM dependency | Zero (offline) | Zero in v0.4-core; **opt-in** for the game stage and judge panel |

The v0.4-core stays offline-deterministic: Stages 1–2 and Stage 5 require no LLM. Stages 3 and 4 are **opt-in**, gated by `m2s config --set verifier.enabled true`.

---

## Repository layout (after v0.4)

```
mem2skills/
├── docs/
│   ├── DESIGN.md                       # v0.1 design (shipped)
│   └── new_mem2skills/                 # v0.4 deployment docs (this directory)
├── src/mem2skills/
│   ├── core/
│   │   ├── extractor.py                # Stage 1 (extends v0.1.1)
│   │   ├── abstractor.py               # NEW — Stage 2 (anti-unification)
│   │   ├── verifier_rlvr.py            # NEW — Stage 3
│   │   ├── verifier_game.py            # NEW — Stage 4
│   │   ├── curator.py                  # NEW — Stage 5 (MMR + correlated eq.)
│   │   ├── skill_ir.py                 # NEW — Skill IR data model
│   │   ├── analyzer.py                 # v0.1.1 — kept for legacy patterns
│   │   ├── synthesizer.py              # v0.1.1 — adapted to emit Skill IR
│   │   └── updater.py                  # v0.1.1 — extended with drift monitor
│   ├── adapters/
│   │   ├── claude_code.py              # NEW — SKILL.md compiler
│   │   ├── langgraph.py                # NEW — StateGraph subgraph compiler
│   │   ├── crewai.py                   # NEW — BaseTool compiler
│   │   ├── letta.py                    # NEW — block + tool compiler
│   │   └── mcp.py                      # NEW — MCP tool spec compiler
│   ├── judge/
│   │   ├── panel.py                    # NEW — 3-judge debate
│   │   └── providers.py                # NEW — Claude / GPT / open-weight
│   ├── proposer/
│   │   └── sgs.py                      # NEW — SGS-guarded adversary
│   ├── privacy/                        # v0.1.1 — extended with A-MemGuard consensus
│   ├── db/
│   │   └── schema.py                   # MIGRATED — adds skill_ir, verification, drift
│   ├── cli.py                          # EXTENDED — new subcommands
│   └── mcp_server.py                   # v0.1.1 — exposes new pipeline
├── tests/
│   ├── unit/                           # per-module
│   ├── integration/                    # multi-stage
│   ├── e2e/                            # full pipeline + compilers
│   ├── rlvr/                           # NEW — Stage 3 sandbox tests
│   ├── adversarial/                    # NEW — Stage 4 game tests
│   └── fixtures/
└── scripts/
    └── bench/                          # NEW — Terminal-Bench / AMA-Bench harnesses
```

---

## Acceptance gates per stage

A stage is "deployment-ready" only when its gate is green. See [`DEPLOYMENT.md`](./DEPLOYMENT.md) for full criteria.

| Stage | Gate (from DESIGN.md) |
|---|---|
| 1. Mine | Redaction recall ≥ 0.98 on `tests/fixtures/redaction/`; episode→candidate yield ≥ 30%. |
| 2. Abstract | Anti-unification cluster purity ≥ 0.85; Skill IR validates against schema 100%. |
| 3. RLVR | `rlvr_pass_rate ≥ 0.7` and `generalization_gap ≤ 0.15` on the held-out set per skill class. |
| 4. Game | `prover_verifier_score ≥ 0.8` for "admit"; ≥ 0.6 for "refine"; <0.6 rejects. |
| 5. Curate | MMR diversity τ enforced; ≤ 1 active skill per (intent_cluster, parameter_signature). |
| End-to-end | On Terminal-Bench 2.0 replay: uplift ≥ +5 absolute pp over no-skill baseline. |

---

## Quick links

- Implement v0.4 today → [`DEPLOYMENT.md`](./DEPLOYMENT.md)
- Run it on your own memory → [`getting_started.md`](./getting_started.md)
- Sell it internally → [`BUSINESS_VALUE.md`](./BUSINESS_VALUE.md)
- Ship it safely → [`OPERATIONS.md`](./OPERATIONS.md)
