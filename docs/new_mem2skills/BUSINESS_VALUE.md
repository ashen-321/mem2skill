# mem2skills v0.3 — Business Value

**Audience.** Product, engineering leadership, security/compliance reviewers, ecosystem partners.
**Pre-reads (optional).** [`DESIGN.md`](./DESIGN.md), [`README.md`](./README.md). This document does **not** require reading the design — it summarises the business case.

---

## 1. The problem in one paragraph

Every developer using an AI agent leaves behind a trail of valuable, hard-won experience: which tool sequences worked, how a flaky test was actually stabilised, which schema migrations need a shadow-DB pass. Today that experience is **lost between sessions**. Memory systems remember conversations; they do not promote them into reusable, verified skills. The result is a productivity ceiling: every developer (and every agent the developer drives) re-discovers the same procedures forever.

mem2skills is the missing compiler. It turns episodic agent memory into a curated library of typed, verified, framework-portable **Skills** that any compatible agent can pick up and run.

---

## 2. Why the timing is right

Three forces hit simultaneously in 2025–2026:

1. **Skills became a first-class artefact.** Anthropic released Agent Skills as a deployment surface (`SKILL.md`, progressive disclosure). LangGraph, CrewAI, Letta, and MCP all have analogous abstractions. Skills are now a real interoperability target.
2. **Verification became feasible.** RLVR (Agent-RLVR, DCPO, RLPR), prover-verifier games (SPC, STP, SGS), and 3-judge debate panels with model-family diversity (Wu et al., 2025) provide concrete techniques to **prove a skill works** before it ships.
3. **The naive approach is documented to fail.** Liu et al. (2026, "Skills-in-the-Wild") showed that hand-curated skills "approach no-skill baselines in the most challenging scenarios." Without a verified pipeline, more skills make agents *worse*, not better.

mem2skills is the first system that exploits all three forces together: it **induces** skills (skill-induction lineage), **verifies** them with a two-stage adversarial pipeline (RLVR + game-theoretic), and **emits** them into the deployment surface that's actually shipping (`SKILL.md` plus four other targets).

---

## 3. What v0.3 unlocks (versus v0.1.1)

| Capability | v0.1.1 | v0.3 | What changes for the user |
|---|---|---|---|
| Pattern extraction from sessions | ✓ | ✓ | Same |
| Privacy-preserving redaction | ✓ | ✓ + A-MemGuard consensus | Catches injected/poisoned memory |
| Skill output | `SKILL.md` only | 5 framework targets | Same skill works in Claude Code, LangGraph, CrewAI, Letta, MCP |
| Quality gate | offline heuristic score | RLVR + adversarial game | Skills shipping have *measured* pass-rates and survive an adversary |
| Library health | static | drift-monitored, auto-quarantine | Library quality holds up under continued use |
| Library composition | best-effort dedup | MMR + correlated equilibrium | No two near-duplicate skills race to fire on the same query |

---

## 4. Sophistication — the technical wedge

What makes mem2skills technically defensible (not "yet another memory tool"):

### 4.1 A typed, portable Skill IR with five compilers
No published alternative ships a typed IR with cross-framework compilers. The closest neighbours:
- **SkillNet** (Liang et al., 2026) provides a unified ontology, but on a single platform.
- **Agent KB** (Tang et al., 2025) transfers experience between agents, but as a flat hierarchical store.
- **AWM, ASI, Trace2Skill, SkillWeaver** each define a representation tied to their own framework.

mem2skills' IR adds **typed pre/post-conditions, parameter schema, provenance, verification fields**, and **explicit emitters** to Claude Code SKILL.md, LangGraph subgraph, CrewAI BaseTool, Letta block, and MCP tool. The framework wars are no longer a tax on the user.

### 4.2 Two-stage adversarial verification with reward-hacking guard
RLVR alone overfits to its verifier — Liu et al. (2026) is the empirical receipt. mem2skills composes:
- **GRPO + DCPO + noisy-verifier correction** (Stage 3) to filter at the execution level.
- **SGS-guarded Proposer/Defender game + 3-judge diverse-family debate panel** (Stage 4) to filter at the adversarial level.

The closest published two-component pipeline is **EvoSkills** (Zhang et al., 2026), but its verifier is a single LLM judge — vulnerable to the very Goodhart failure RLVR exhibits. mem2skills' panel diversity is a direct response to Wu et al. (2025)'s finding that majority pressure entrenches confirmation bias in single-judge setups.

### 4.3 Correlated-equilibrium curator with drift quarantine
When two skills overlap, naïve libraries let both fire — wasted compute, inconsistent failures, ambiguous attribution. mem2skills' curator solves a small LP for a **correlated-equilibrium dispatch** (one skill fires per query) and applies an MMR-style diversity floor.

A rolling **drift monitor** (responding to SkillLearnBench's "recursive drift" finding) demotes skills whose in-the-wild pass rate drops, and re-enters them at Stage 2. The library doesn't quietly rot.

### 4.4 Defense in depth against adversarial inputs
Two attack surfaces are addressed explicitly:
- **Memory poisoning** (Wei et al., 2025; Memory-Poisoning study 2601.05504) — an adversary plants false "skills" by editing MEMORY.md upstream. Stage 1's A-MemGuard consensus check rejects updates that don't agree with rolling snapshots.
- **Prompt injection in fetched content** — every shipped library can include a `prompt-injection-redactor` skill whose game-stage adversary is literally a prompt-injection attacker, ensuring the redactor's block-rate stays high.

---

## 5. Validity — why we believe it works

The composition is novel but every component is published and instrumented. The validity argument is therefore concrete, not hand-wavy:

| Component | Source | What it gives us |
|---|---|---|
| Episode segmentation | Fiorini et al., 2025 (arXiv 2511.17775) | Trace → coherent units |
| Anti-unification | Classical ILP | Variables vs constants |
| Procedural memory (script + trajectory) | Memp (Fang et al., 2025) | Combined form > either alone |
| GRPO / DCPO | Shao et al., 2024; Yang et al., 2025 | Stable RL on sparse rewards |
| Noisy-verifier correction | Cai et al., 2025 | Calibrated when judge is the reward source |
| SGS guard | Bailey et al., 2026 | Prevents Proposer reward-hacking |
| 3-judge debate panel | Wu et al., 2025 | Diverse + intrinsic strength → validity-aligned |
| MMR | Carbonell & Goldstein, 1998 | Diversity-relevance tradeoff |
| A-MemGuard | Wei et al., 2025 | Consensus defense vs poisoning |

**Acceptance criteria** (DESIGN.md §7 / DEPLOYMENT.md §7) are quantitative:
- Terminal-Bench 2.0 uplift ≥ +5 pp (target informed by Liu et al., 2026's +7.8 pp on Claude Opus 4.6).
- Cross-framework parity ≤ 2 pp delta.
- Drift monitor: zero unexpected quarantines on a 7-day soak.

When v0.3 ships, the validity claim is empirical, not aspirational.

---

## 6. ROI / economics

### 6.1 What it costs to operate

| Cost | v0.3 |
|---|---|
| Storage | < 500 MB / user (SQLite + compiled artefacts) |
| CPU (Stages 1, 2, 5) | < 5 minutes / 1000 episodes on a laptop |
| Stage 3 (RLVR) | offline-deterministic by default; cost dominated by sandbox runtime |
| Stage 4 (Game) — opt-in | hard-capped per skill at `proposer_rounds_max × len(judges)` API calls |
| Network egress | only Stage 4 judge calls |

A reasonable monthly Stage-4 budget on a single developer's library (≤ 50 skills, monthly re-verification) is **< $20** at current Claude/GPT pricing. Per-skill cap and `--budget USD` flag prevent surprise bills.

### 6.2 What it returns

- **Time saved per developer.** Liu et al.'s +7.8 pp on Terminal-Bench 2.0 translates to a measurable share of agent runs that succeed first-try instead of needing operator rescue. At ~10 agent runs per developer per day, even a +5 pp uplift saves single-digit hours per developer per week.
- **Quality floor for AI-driven engineering.** Skills that pass Stages 3–4 carry a *verified* pass-rate, not a hopeful one. This is the difference between "the agent has tried this before" and "this procedure has been adversarially tested."
- **Framework lock-in avoided.** Five compilers from one IR means the team isn't trapped if the chosen agent framework loses momentum (cf. AutoGen's transition to maintenance mode in 2025).
- **Audit trail.** Every shipped skill traces to specific episodes (provenance), specific verifier runs (verification block), and specific judge votes. Compliance reviewers can ask "why does this skill exist?" and get a defensible answer.

### 6.3 Risk if you don't deploy

- **Skill rot at scale.** Hand-authored skill libraries grow until retrieval mechanically dilutes them — Liu et al.'s collapse-in-the-wild finding. Without a verifier and drift monitor, every team that adopts agent skills walks into this.
- **Memory leak as security incident.** Mem0's docs warn memory is "retrievable by design"; CrewAI's docs warn it is "sent to the configured LLM for analysis." Without a redaction-and-consensus pipeline, the same convenience that enables skills enables exfiltration.
- **Re-platforming costs.** Without a portable IR, a framework migration is a hand-rewrite of the entire skill library.

---

## 7. Differentiation against the crowded 2024–2026 literature

The DESIGN.md §2.3 audit acknowledges the literature is crowded — AWM, ASI, SkillWeaver, Agent KB, Trace2Skill, SkillNet, SkillClaw, MemSkill, EvoSkills, Memento-Skills, SkillX, SkillRL, SAGE, SKILL0 all explore some axis of memory→skill induction.

mem2skills is **not** novel along the "induce skills from traces" axis (AWM did it in 2024). mem2skills is novel along **four explicit axes**:

- **(C1)** Typed Skill IR with five framework compilers — no published equivalent.
- **(C2)** Two-stage verifier composing RLVR + adversarial game with SGS reward-hacking guard + diverse-family judge panel — closest prior is EvoSkills' single surrogate verifier.
- **(C3)** Correlated-equilibrium curator with drift quarantine — composition not seen in published agentic-skill systems.
- **(C4)** Agent-agnostic compilation specifically targeting Claude Code's progressive-disclosure surface — engages a deployment surface the academic line has not.

In a market where skill induction is becoming table stakes, **portability + verification + curation** is the wedge.

---

## 8. Compliance & safety posture

- **Local-first.** Stages 1, 2, 5 run entirely on-device. No telemetry. No outbound traffic.
- **Opt-in network.** Stages 3 and 4 require explicit `verifier.enabled true`. A user can derive value from the offline pipeline alone.
- **Redaction before storage.** Privacy module runs *before* the SQLite store touches any episode bytes.
- **Consensus-validated memory.** A-MemGuard quarantines suspicious updates; surfaces to the operator instead of silently committing.
- **Provenance everywhere.** Every shipped skill names the episodes that induced it, the verifier runs that admitted it, and the judges that voted on it. SOC2 / ISO 27001 audits get a complete chain.
- **Cost cap.** Stage-4 spending is hard-capped per run and per skill; exceeding the cap halts the stage with a clear error.
- **Reversible.** Every schema migration has a `.down.sql`; every quarantine can be unwound; every compiled output can be regenerated from the IR.

---

## 9. Roadmap implication

A successful v0.3 launch positions the project for:

- **v0.3** — fleet mode (multi-user, federated curation). The redaction pipeline plus the IR's provenance fields are the precondition; SkillClaw's collective-evolution framing is the natural reference.
- **v0.4** — cost-aware dispatch. Add `cost_estimate` to the IR (DESIGN.md §9 open question 3) and use it in the correlated-equilibrium curator's payoff function.
- **v0.5** — first-class memory→skill compiler for Letta MemFS, LangGraph store, and Mem0; mem2skills becomes the agreed bridge between memory frameworks and skills frameworks.

Each future version stays compatible with v0.3's IR (which is why it's `skill-ir/v1`, not `v0`).

---

## 10. Decision-maker summary

mem2skills v0.3 is the missing layer between agent memory and the agent skill ecosystem. It is technically sophisticated (typed IR, two-stage adversarial verification, equilibrium curation), validly grounded in 30+ recent published primitives, economically sensible (offline by default, opt-in network, hard-capped costs), and operationally safe (local-first, privacy-redacted, drift-monitored, reversible). It ships with quantitative acceptance gates and a real cross-framework benchmark target (+5 pp Terminal-Bench 2.0 uplift). If your organisation is investing in agent skills, this is the layer that converts that investment from a hand-curated experiment into an audited, reusable asset.
