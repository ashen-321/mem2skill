# mem2skills — Design Document

**Version:** 0.1 (design)
**Date:** 2026-05-18
**Working dir:** `/Users/alfred/codes/mem2skills`
**Status:** design proposal, pre-implementation

---

## 1. Executive summary

**Problem.** An agent accumulates valuable experience as it operates — successful tool sequences, debugging trajectories, recovery tactics — but most of this experience is trapped in episodic memory and discarded between sessions. Existing agentic-memory systems (Letta, Mem0, LangGraph store, CrewAI memory) **store traces but do not promote them into reusable, parameterised, verifiable skills**. The recent benchmark *How Well Do Agentic Skills Work in the Wild* (Liu et al., 2026) shows that even when skills exist, naive retrieval-and-refinement produces "fragile" gains that "degrade consistently as settings become more realistic, with pass rates approaching no-skill baselines in the most challenging scenarios" — a finding mem2skills must directly answer.

**Approach.** mem2skills is a memory→skills compiler with five stages — **Mine → Abstract → Verify (RLVR) → Verify (game-theoretic) → Curate** — that converts an agent's episodic memory into a curated library of high-quality, non-trivial Skills. It uses:
- **Procedural memory as substrate** (Memp, ReMe lineage), not raw trace replay.
- **Group Relative Policy Optimization (GRPO)** over candidate-skill rollouts to optimise toward verifiable execution rewards.
- **A two-player prover-verifier game** (SPC, STP, Propose-Solve-Verify lineage) as Goodhart-resistant authenticity check.
- **An agent-agnostic Skill Intermediate Representation (Skill IR)** with compilers to Claude Code `SKILL.md`, LangGraph subgraphs, CrewAI tools, and Letta blocks.

**Primary experiment surface.** Claude Code's `MEMORY.md`-indexed memory (per the format defined in `~/.claude/CLAUDE.md`) plus tool-call traces.

**Non-goal.** Replacing existing memory systems. mem2skills sits *above* them as a compiler.

---

## 2. State of the art (Nov 2025 → May 2026)

### 2.1 Industry agentic memory — empirical survey

I read the canonical docs for each system (URLs in §11). Headline finding: **none of the major frameworks ship a memory→skill induction pipeline**. They all store; none of them promote.

| System | Memory primitives | Skills/induction? | Verified limitation (quoted) |
|---|---|---|---|
| **LangGraph** ([docs](https://docs.langchain.com/oss/python/langgraph/add-memory)) | `checkpointer` (thread/episodic), `store` (cross-session, vector-indexed) | **No.** "Memory retrieval is manual — nodes explicitly call `store.search()` and inject results into prompts." | Long conversations "exceed the LLM's context window"; deletion must preserve provider-valid history. |
| **CrewAI** ([docs](https://docs.crewai.com/concepts/memory)) | Unified `Memory` class with hierarchical scope tree | **No.** Zero mention of skill/tool induction. | "Memory content is sent to the configured LLM for analysis"; on LLM failure, "memories default to scope `/`, empty categories"; "deeply nested scopes become too sparse". |
| **Letta** (formerly MemGPT) ([repo](https://github.com/letta-ai/letta)) | `memory_blocks` (e.g. `human`, `persona`); MemFS (git-tracked) | **Partial.** Letta Code SDK "bundles pre-built skills/subagents" but "no mechanism explaining *how* skills are induced from memory is described." | Letta Code SDK is "TypeScript only"; bare API lacks skill/tool execution support. |
| **Mem0** ([docs](https://docs.mem0.ai/core-concepts/memory-types)) | Factual, episodic, semantic memory types | **No.** Procedural memory is *not* mentioned. Focus is "conversational continuity." | "Mem0 is retrievable by design" — secrets/PII must be redacted before storage. |
| **AutoGen / AG2** ([repo](https://github.com/microsoft/autogen)) | Tool wrapping via `AgentTool`; MCP via `McpWorkbench` | **No.** No persistent skill-saving system. | "Now in maintenance mode — will not receive new features or enhancements." |
| **Anthropic Agent Skills** ([docs](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/overview)) | N/A — skills are filesystem artefacts, not memory | **Skills exist but are authored, not induced.** | "Custom Skills do not sync across surfaces"; on the API "no network access, no runtime package installation"; "treat like installing software". |

**Synthesis.** The industry stops at retrieval. Skills, where they exist, are hand-authored. The closest concept to "memory→skill" is **procedural memory** in Memp (Fang et al., 2025) and ReMe (Cao et al., 2025), but both are research prototypes that operate inside a single agent's prompt budget, not as a compiler producing portable Skill artefacts.

**Community signal.** A search of GitHub (May 2026) returns multiple user-authored "memory skill" packages for Claude Code — `claude-memory-skill`, `obsidian-agent-memory-skills`, `fireworks-skill-memory`, `memory-layers-skill`, `agent-skill-memories-off` — confirming demand for the bridge mem2skills proposes. None of these implement *induction*; all are hand-curated retrieval/storage packages. The official `anthropics/skills` repo (137k stars) treats skills as authored artefacts.

### 2.2 Academic landscape — verified citations from the last six months

I clustered 30+ recent (Nov 2025 → May 2026) papers into four pillars relevant to mem2skills. All `hf.co/papers/*` and `arxiv.org/abs/*` URLs in §11 were verified by HF paper-search and direct fetch.

**Pillar A — Procedural / agentic memory**
- **Memp** (Fang et al., 2025, arXiv 2508.06433): formalises procedural memory as Build/Retrieve/Update; combined `Trajectory + Script` (concrete + abstract) > either alone; **reflexion-based update wins**; transfers from GPT-4o → Qwen2.5-14B with +5% completion rate.
- **A-MEM** (Xu et al., 2025, arXiv 2502.12110): Zettelkasten-style dynamic linking instead of flat RAG.
- **ReMe** (Cao et al., 2025, arXiv 2512.10696): multi-faceted distillation, context-adaptive reuse, utility-based refinement; outperforms larger memoryless models on BFCL-V3, AppWorld.
- **MemFactory / Memory-R1** (Guo et al., 2026, arXiv 2603.29493): GRPO-trained memory operations as atomic Lego components.
- **MemSkill** (Zhang et al., 2026, arXiv 2602.02474): controller / executor / designer triad that **dynamically learns and evolves memory operations as "skills"**. Closest-named adjacent work; differs from mem2skills because its "skills" are *memory ops* (extract / consolidate / prune), not externally compiled procedural artefacts. We cite this as the most explicit naming overlap and clarify scope in §2.3.
- **MemGen** (Zhang et al., 2025, arXiv 2509.24704): generative latent memory weaver; emergent procedural / planning / working memory faculties.
- **Mem-T** (Yue et al., 2026, arXiv 2601.23014): tree-guided RL densifies sparse rewards for long-horizon memory agents — directly relevant to Stage 3 reward shaping.
- **Towards Autonomous Memory Agents** (Wu et al., 2026, arXiv 2602.22406): cost-aware extraction cascades + Thompson sampling; relevant precedent for Stage 1 active acquisition.
- **A-MemGuard** (Wei et al., 2025, arXiv 2510.02373): proactive defense against adversarial memory injection via consensus validation + dual-memory structure. Mitigation we adopt for Stage 1 (see §6).
- **AgeMem** (Yu et al., 2026, arXiv 2601.01885): unifies short/long-term memory with progressive RL; explicitly handles "sparse, discontinuous rewards".
- **The AI Hippocampus** (Jia et al., 2026, arXiv 2601.09113): taxonomy = implicit / explicit / agentic memory.
- **Anatomy of Agentic Memory** (Jiang et al., 2026, arXiv 2602.19320): empirical study; calls out "inadequate benchmarks, misaligned metrics, performance variability" as systemic issues.
- **AMA-Bench** (Zhao et al., 2026, arXiv 2602.22769): long-horizon memory benchmark with causal graphs.

**Pillar B — Skill induction / library learning**
- **Reflexion** (Shinn et al., 2023, arXiv 2303.11366): foundational verbal-RL reflection paper that justifies the *induction* primitive used by every later skill-induction system, including ours.
- **LATM – LLMs as Tool Makers** (Cai et al., 2023, arXiv 2305.17126): foundational tool-induction paper. Differentiates from mem2skills: LATM induces *tools* (Python utility functions) without verification; we induce *skills* (parameterised procedures) with two-stage verification.
- **AWM – Agent Workflow Memory** (Wang et al., 2024, arXiv 2409.07429): Wang/Mao/Fried/Neubig — induces reusable workflows from execution traces on Mind2Web, WebArena. **Direct ancestor of Trace2Skill and the closest neighbour in the workflow-induction line.** Differs from mem2skills: no adversarial verification stage, no portable IR, single-framework.
- **ASI – Agent Skill Induction** (Wang et al., 2025, arXiv 2504.06821): programmatic skills induced on WebArena from primitive actions.
- **SkillWeaver** (Zheng et al., 2025, arXiv 2504.07079): autonomous skill synthesis as APIs for web agents; explicitly demonstrates skill *transferability* between agents.
- **Agent KB** (Tang et al., 2025, arXiv 2507.06229): hierarchical experience framework with Reason-Retrieve-Refine pipeline for **cross-agent knowledge transfer** — relevant precedent for cross-framework portability, but operates on a flat experience store, not a typed IR.
- **Trace2Skill** (Ni et al., 2026, arXiv 2603.25158): parallel sub-agents distill execution traces into "transferable, declarative skills without parameter updates."
- **Memp** (also Pillar A) — the most directly aligned paper; mem2skills extends it with a portable IR and game-theoretic verifier.
- **SkillNet** (Liang et al., 2026, arXiv 2603.04448): open infrastructure for accumulating and transferring AI skills via a **unified ontology**, multi-dimensional evaluation. Closest cousin to our Skill IR — but SkillNet is a single-platform ontology, not a portable IR with cross-framework compilers.
- **SkillClaw** (Ma et al., 2026, arXiv 2604.08377): collective skill evolution across multi-user agent ecosystems via shared repository — orthogonal to our verifier; complementary if combined.
- **EvoSkills** (Zhang et al., 2026, arXiv 2604.01687): self-evolving skills through co-evolutionary verification with a *surrogate verifier*. **Closest published two-component pipeline to ours.** Differs: surrogate verifier is a single LLM judge, not an adversarial Proposer + 3-judge debate panel; no SGS-style anti-reward-hacking guard; no correlated-equilibrium curator.
- **Memento-Skills** (Zhou et al., 2026, arXiv 2603.18743): "agents designing agents" — Read-Write Reflective Learning + behaviour-trainable skill router. Differs: scope is full-agent design, not memory→skill compilation; no portable IR.
- **SkillX** (Wang et al., 2026, arXiv 2604.04804): hierarchical skill design + iterative refinement + exploratory expansion.
- **SkillRL / SAGE** (Xia et al., 2026, arXiv 2602.08234; Wang et al., 2025, arXiv 2512.17102): RL-driven recursive evolution of skill libraries.
- **SKILL0** (Lu et al., 2026, arXiv 2604.02268): in-context agentic RL for skill internalization.
- **SSL representation** (Liang et al., 2026, arXiv 2604.24026): scheduling-structural-logical decomposition of skill structure.
- **Optimizing Agentic Workflows using Meta-tools** (Abuzakuk et al., 2026, arXiv 2601.22037): identifies redundant tool patterns and bundles them into deterministic meta-tools — precedent for the `program:` form in our Skill IR.
- **Agent Skills survey** (Xu & Yan, 2026, arXiv 2602.12430): published survey of agent-skills architecture, acquisition, security, and lifecycle. Contemporary statement of the problem space; mem2skills is one instantiation of the path-forward they outline.
- **Skills-in-the-Wild** (Liu et al., 2026, arXiv 2604.04323): the negative result. From a 34k-skill pool, naive use approaches no-skill baselines; query-specific refinement on Terminal-Bench 2.0 raises Claude Opus 4.6 from **57.7% → 65.5%**.
- **SkillLearnBench** (Zhong et al., 2026, arXiv 2604.20087): identifies "recursive drift" as a continual-skill-learning failure mode.

**Pillar C — RL with verifiable rewards (RLVR family)**
- **Agent-RLVR** (Da et al., 2025, arXiv 2506.11425): RLVR + agent guidance for SWE-Bench Verified; demonstrates feasibility on real software-engineering tasks.
- **RLPR** (Yu et al., 2025, arXiv 2506.18254): extends RLVR to general domains *without* explicit verifiers, using LLM token probabilities as reward.
- **DCPO** (Yang et al., 2025, arXiv 2509.02333): dynamic clipping for GRPO stability.
- **G²RPO-A** (Guo et al., 2025, arXiv 2508.13023): adaptive guidance for small-model RLVR.
- **RLVR with noisy verifiers** (Cai et al., 2025, arXiv 2510.00915): backward/forward correction for asymmetric verifier noise — directly relevant to mem2skills' multi-stage verifier pipeline.
- **GRPO-VPS** (Wang et al., 2026, arXiv 2604.20659): verifiable process supervision via segment-wise progress.

**Pillar D — Game-theoretic verification**
- **SPC – Self-Play Critic** (Chen et al., 2025, arXiv 2504.19162): adversarial self-play for error detection on reasoning steps.
- **STP – Self-play Theorem Prover** (Dong & Ma, 2025, arXiv 2502.00212): conjecturer/prover self-play with sparse rewards.
- **Propose-Solve-Verify** (Wilf et al., 2025, arXiv 2512.18160): formal verification as the third leg of self-play.
- **SGS – Self-Guided Self-play** (Bailey et al., 2026, arXiv 2604.20209): explicitly addresses **reward hacking** in self-play.
- **DeepSeekMath-V2** (Shao et al., 2025, arXiv 2511.22570): "self-verifiable mathematical reasoning" trained by allocating verification compute.
- **MARCH** (Li et al., 2026, arXiv 2603.24579): multi-agent self-check with information asymmetry to break confirmation bias.
- **AgentV-RL** (Zhang et al., 2026, arXiv 2604.16004): scaling reward modelling with an agentic verifier (forward + backward agents).
- **Multi-agent debate, controlled study** (Wu et al., 2025, arXiv 2511.07784): debate works only with **diversity + intrinsic strength**; majority pressure can entrench wrong consensus — a quantitative warning against naive ensembling.

### 2.3 The gap mem2skills fills

The surveyed literature is *crowded* — 2024–2026 saw AWM, ASI, SkillWeaver, Agent KB, Trace2Skill, SkillNet, SkillClaw, MemSkill, EvoSkills, Memento-Skills, SkillX, SkillRL, SAGE, SKILL0 all explore some axis of memory→skill induction. **The gap is narrower than v0.0 of this design suggested**, and we restate it precisely against each direct neighbour:

1. **Storage ≠ promotion** (vs. industry — LangGraph/CrewAI/Letta/Mem0/AutoGen). Industry stores; **none** ship a memory→skill compiler. Anthropic Skills are authored, not induced. *Still a clean gap.*
2. **No portable, typed Skill IR with cross-framework compilers.**
   - SkillNet (2603.04448) provides a *unified ontology* but on a single platform.
   - Agent KB (2507.06229) transfers experience across agents but as a flat hierarchical store, not typed/parameterised.
   - AWM, ASI, Trace2Skill, SkillWeaver each define a representation tied to their own framework.
   - mem2skills adds: typed pre/post-conditions, parameter schema, provenance, verification fields, and **explicit emitters to Claude Code SKILL.md, LangGraph subgraph, CrewAI BaseTool, Letta block, and MCP tool**.
3. **No two-stage adversarial verification combining RLVR + game theory with reward-hacking guards.**
   - EvoSkills (2604.01687) is the closest: it has a *surrogate verifier* coupled to a generator. But the verifier is a single LLM judge — vulnerable to the very Goodhart failure RLVR exhibits.
   - SkillRL/SAGE/SkillX use RL-style refinement loops but no adversarial Proposer.
   - mem2skills adds: GRPO-RLVR (Stage 3) + adversarial Proposer/Defender game with **SGS-style ground-truth guard** (Stage 4) + 3-judge diverse-family debate panel. This is the direct response to Liu et al. 2026's "skills collapse in the wild" finding.
4. **No correlated-equilibrium curator** for library composition.
   - SkillClaw (2604.08377) handles collective evolution but no published agentic-skill system uses an explicit equilibrium framing for dispatch arbitration. We claim this as a design contribution (§4.4), not a citation.
5. **Naming-overlap clarification.** *MemSkill* (2602.02474) by Zhang et al. uses "skill" to mean *memory operation* (extract / consolidate / prune). mem2skills uses "skill" in the Anthropic sense — a portable procedural artefact. The two systems are complementary: MemSkill optimises *how memory works internally*; mem2skills *promotes memory into externally compilable artefacts*.

**Summary of distinct contributions** (after this audit):
- **(C1)** Typed Skill IR with five framework compilers — no published equivalent.
- **(C2)** Two-stage verifier composing RLVR + adversarial game with SGS reward-hacking guard + diverse-family judge panel — closest prior is EvoSkills' surrogate verifier (single judge, no adversary).
- **(C3)** Correlated-equilibrium-based library curator with drift quarantine — novel composition.
- **(C4)** Agent-agnostic compilation specifically targeting Claude Code's progressive-disclosure model — addresses a deployment surface the academic line has not engaged with.

mem2skills is **not** novel along the axis of "induce skills from traces" (AWM did that in 2024, and 6+ groups have iterated since). It is novel along the axis of **portable, two-stage verified, equilibrium-curated** skill libraries.

---

## 3. Architecture

### 3.1 Skill Intermediate Representation (Skill IR)

A Skill IR is a portable artefact with five fields. It maps onto Claude Code's SKILL.md format directly and compiles into other targets.

```yaml
# skill-ir/v1
name: <kebab-case, ≤64 chars>           # mirrors Anthropic spec
description: <≤1024 chars>              # routing signal
preconditions:                          # invariants checked before run
  - "<typed predicate over agent state>"
postconditions:                         # invariants checked after run
  - "<typed predicate over agent state>"
parameters:                             # typed slots
  <name>:
    type: <string|path|json|...>
    required: <bool>
procedure:                              # one of:
  steps: [<ordered tool calls / sub-skills>]      # declarative
  program: |
    <code that the executing agent can run>      # programmatic (ASI-style)
provenance:
  source_episodes: [<episode_id>...]    # which traces it was induced from
  induction_method: anti-unification|trace2skill|llm-abstraction
  confidence: <0..1>                    # from verifier panel (§3.5)
verification:
  rlvr_pass_rate: <0..1>                # held-out execution success
  prover_verifier_score: <0..1>         # adversarial pass rate
  generalization_gap: <delta>           # train→OOD evaluation
  drift_alarms: <int>                   # rolling SkillLearnBench-style monitor
examples:                               # ≤3 concrete sample values per parameter
  <param_name>: [<value>, ...]
resources: [<file_path>, ...]           # file paths referenced by source episodes
observed_traces: [[<tool>, ...], ...]   # per-episode tool sequences (broader view)
```

The body of the artefact (what Claude Code's progressive-disclosure system reads at Level 2) is rendered from `procedure` plus a short rationale block.

### 3.2 Pipeline overview

```
   Agent memory (MEMORY.md + tool-call log + outcomes)
                │
                ▼
   ┌──────── 1. MINE ─────────┐   episode segmentation, intent recovery
   ▼                          ▼
 candidate episodes       discarded (low signal)
                │
                ▼
   ┌──────── 2. ABSTRACT ─────┐   anti-unification + program induction
                │                 (Memp "Proceduralization": script + traj)
                ▼
   candidate Skill IR
                │
                ▼
   ┌──────── 3. VERIFY-RLVR ──┐   replay on held-out tasks; GRPO over
                │                 N skill variants per task; score by
                │                 verifiable execution reward
                ▼
   filtered candidates
                │
                ▼
   ┌──────── 4. VERIFY-GAME ──┐   prover-verifier game (§3.6)
                │                 SGS-style self-guided proposer
                ▼                 to prevent reward hacking
   admitted skills
                │
                ▼
   ┌──────── 5. CURATE ───────┐   utility × generality × non-redundancy
                │                 (MMR-style); drift monitor demotes
                ▼                 stale skills
   skill library
                │
                ▼
   compilers → SKILL.md / LangGraph node / CrewAI tool / Letta block
```

### 3.3 Stage 1 — Mine

**Input.** `~/.claude/projects/<proj>/memory/MEMORY.md` index plus its referenced files; tool-call log (timestamps, args, results, exit-codes); user feedback/correction signals.

**Operations.**
- **Episode segmentation.** Cut the trace into goal-bounded episodes using (a) explicit user requests as boundaries, (b) compaction events, (c) feedback-type memory updates as terminal markers. Cf. *Episodic Memory in Agentic Frameworks* (Fiorini et al., 2025, arXiv 2511.17775).
- **Intent recovery.** For each episode, extract `(task_intent, observable_outcome, success_signal)`. Success signal hierarchy: explicit user thanks/correction > tests passing > exit code 0 > absence of follow-up edits within N turns.
- **Critical-step extraction.** Apply ATLaS-style (Chen et al., 2025, arXiv 2503.02197) identification of load-bearing steps; drop noise (typos, dead-ends).
- **Privacy redaction.** Run an entropy/regex-based scrubber over secrets, paths, PII before any cross-session use, addressing Mem0's documented "retrievable by design" warning and CrewAI's "memory sent to LLM for analysis" caveat.

**Output.** A queue of `EpisodeBundle` records, each a compact, redacted, intent-tagged trace.

### 3.4 Stage 2 — Abstract

**Input.** A cluster of `EpisodeBundle`s grouped by intent similarity (cosine on intent embedding).

**Operations.**
- **Anti-unification over traces.** Find the most-specific generalisation: the variable slots become `parameters`; constants that survive all traces become hardcoded. This is the classical inductive logic programming primitive applied to tool-call sequences.
- **Union-of-tools recovery.** The LCS skeleton keeps only tools present in *every* episode. To avoid dropping unique-but-load-bearing calls (`WebFetch`, `Agent`, MCP invocations), tools that appear in only some episodes are emitted as `steps[*].optional: true` rather than discarded.
- **Per-step concrete enrichment.** Every step also carries the captured content the placeholders hide: `examples` (≤3 sample values per varying arg), `exit_codes`, `error_excerpts`, `output_excerpt_sample`. This turns `${p0_command}` from an opaque slot into an executable starting point and unlocks meaningful error-recovery skills.
- **Single-episode `trace2skill`.** Clusters of size 1 — a one-off rich session, the most concrete data we have — are no longer rejected. They produce an IR with literal args, zero parameters, and `provenance.induction_method = "trace2skill"`. Anti-unification still requires ≥ 2 episodes.
- **Hybrid representation (Memp's winner).** Emit *both* a verbatim trajectory exemplar *and* a high-level script abstraction. Memp Table 1 demonstrates the combined form ("Proceduralization") dominates either alone.
- **Program-of-thought induction.** For procedures with deterministic substructure (file ops, git, SQL), prefer compiled `program:` form over `steps:`. Following ASI (Wang et al., 2025), programs reduce token cost at execution and pin the procedure against prompt drift. A degenerate program made entirely of `${param}` substitutions is rejected — the abstractor falls back to `steps:` so the per-step `examples` remain visible.
- **Pre/post-condition synthesis.** Use an LLM-as-judge with a structured prompt to extract typed pre/post conditions from the contrast between starting and ending states across episodes.

**Output.** A *candidate* Skill IR with empty verification fields and `confidence = 0`. Top-level fields `examples` / `resources` / `observed_traces` carry the episode-grounded concrete content (see [SKILL_IR_SPEC §3](./SKILL_IR_SPEC.md#3-field-by-field-semantics)).

### 3.5 Stage 3 — Verify-RLVR (execution-grounded)

This stage answers: **does the candidate skill actually work on tasks it claims to handle?**

**Setup.** For each candidate, generate a small held-out test set by:
- Sampling never-seen episodes from the same intent cluster (within-distribution).
- Using an LLM to synthesise OOD variants by mutating parameters (path swap, verb substitution, failure-mode injection).

**RL formulation.** GRPO over a *group* of N=8 skill variants per held-out task:
- Variants differ in `procedure` ordering, parameter binding heuristics, and recovery branches.
- Reward `r ∈ {0, 1}` from a verifiable check (test pass, exit code, post-condition validation), following Agent-RLVR (Da et al., 2025).
- Group-relative advantage avoids needing a separate critic and is robust on sparse, discontinuous rewards (AgeMem, Yu et al., 2026).
- Use **DCPO**'s dynamic clipping (Yang et al., 2025, arXiv 2509.02333) to stabilise training when many variants score 0.
- Apply **noisy-verifier correction** (Cai et al., 2025, arXiv 2510.00915) when the verifier itself is an LLM-judge: backward correction for false-negative-dominant verifiers, forward correction otherwise.

**Outputs written to Skill IR.** `rlvr_pass_rate`, `generalization_gap` (in-distribution minus OOD), and the *best* variant promoted as the canonical `procedure`.

**Promotion threshold (default).** `rlvr_pass_rate ≥ 0.7 ∧ generalization_gap ≤ 0.15`. Tunable per skill class.

### 3.6 Stage 4 — Verify-game (Goodhart-resistant)

This stage answers: **does the skill survive an adversary that explicitly tries to break it?** RLVR alone overfits to the verifier; the game-theoretic stage closes that loophole.

**Two-player zero-sum game** (Proposer vs Defender), echoing SPC (Chen et al., 2025), STP (Dong & Ma, 2025), and Propose-Solve-Verify (Wilf et al., 2025):

- **Defender** = a fixed agent equipped with the candidate skill.
- **Proposer** = an adversarial generator producing tasks that:
  - claim to satisfy the skill's preconditions, but
  - are designed to expose violated postconditions, hidden state assumptions, or off-distribution parameter combinations.
- **Reward**: Proposer wins on a Defender failure verified by an *independent* checker; Defender wins on success.
- **Self-Guided Self-play (SGS, Bailey et al., 2026, arXiv 2604.20209)**: Proposer is constrained to generate tasks whose *ground-truth* solvability is independently established before the game starts. This prevents the Proposer from gaming the metric by emitting unsolvable inputs — the central failure mode of vanilla self-play in 2025 work.
- **Solution concept.** We seek a (skill, adversary) pair near a Nash equilibrium in this restricted game. A skill is "robust" when the Proposer cannot exceed a small ε advantage given a fixed compute budget.

**Verifier panel & debate.** The independent checker is a **3-judge debate panel** under Wu et al., 2025 (arXiv 2511.07784) constraints: judges with provably *diverse* base models (e.g., one Claude, one GPT, one open-weight) and confidence visibility — the configuration empirically associated with collective correctness. Tie-breaking by formal post-condition check whenever available.

**Output.** `prover_verifier_score`. Skills below `0.6` are rejected, above `0.8` admitted, and `0.6–0.8` are routed back to Stage 2 for refinement (Liu et al., 2026's "query-specific refinement" loop, which recovered 7.8 absolute points on Terminal-Bench 2.0).

### 3.7 Stage 5 — Curate

**Input.** Admitted skills.

**Operations.**
- **Utility score.** Estimated win-rate × invocation frequency on past episodes.
- **Generality score.** `1 − generalization_gap`.
- **Non-redundancy score.** MMR (maximal marginal relevance — the classical IR diversification primitive, Carbonell & Goldstein, SIGIR 1998) against the current library: a candidate must add capability not covered by existing skills above threshold τ.
- **Drift monitor.** Each skill has a rolling KPI: in-the-wild pass rate over last K invocations. Triggers from SkillLearnBench's "recursive drift" diagnosis (Zhong et al., 2026) demote a skill into quarantine, where it re-enters at Stage 2.
- **Library composition as correlated equilibrium.** When two skills overlap, the curator chooses the (skill, gating-rule) pair that maximises *expected* library utility under a usage prior — a correlated-equilibrium framing that prevents both from being invoked simultaneously and racing.

**Output.** A versioned, signed library manifest. Each skill has a stable id and a deprecation policy.

### 3.8 Compilers (agent-agnostic)

The Skill IR is the source of truth; compilers emit framework-specific artefacts.

| Target | Compilation rule |
|---|---|
| **Claude Code** (`SKILL.md`) | Directly: frontmatter `name`/`description`; body = rationale + rendered `procedure`; bundled `scripts/` derived from `program:`. |
| **LangGraph** | Skill IR → a `StateGraph` subgraph: `preconditions` → entry guard node; `steps` → tool nodes; `postconditions` → exit validator. Stored as a Python module. |
| **CrewAI** | Skill IR → a `BaseTool` subclass; `parameters` → `args_schema`; preconditions enforced in `_run`. |
| **Letta** | Skill IR → a Letta `tool` plus a `core_memory_block` capturing rationale and exemplar trajectory (Memp's combined format). |
| **MCP server** | Skill IR → MCP tool spec for use in any MCP-compatible client. |

The IR keeps mem2skills decoupled from churn in any single ecosystem (e.g. AutoGen entered maintenance mode in 2025; CrewAI replaced its memory types with a unified API). When an ecosystem moves, only its compiler changes.

---

## 4. Advanced reasoning, RL, and game theory — design rationale

This section justifies *why* each technique is in the design, against the alternatives.

### 4.1 Why GRPO and not PPO

GRPO (Shao et al., 2024, arXiv 2402.03300 — DeepSeekMath) and its 2025–2026 variants (DCPO, G²RPO-A, GRPO-VPS) avoid a learned critic by computing advantages relative to a *group* of rollouts. For skill verification this is decisive:
- Skill rollouts are expensive (each runs tools); we cannot afford a separate critic head's data appetite.
- Rewards are sparse and discontinuous (success/fail). Group-relative normalisation handles that gracefully (AgeMem 2026).
- DCPO's dynamic clipping addresses the common case where most variants score zero, which would otherwise destabilise PPO.

### 4.2 Why a prover-verifier game on top of RLVR

RLVR alone is **vulnerable to verifier overfitting**: the policy learns to game whatever signal we use as "reward". Liu et al. 2026 (Skills-in-the-Wild) shows this empirically — handcrafted skills look great until the retrieval and refinement loop is realistic. The prover-verifier game (SPC, STP, Propose-Solve-Verify, AgentV-RL) replaces a single reward signal with an *adversarial equilibrium*: the skill must beat an opponent whose only objective is to expose its weaknesses. This is the formal version of "stress-testing before merge".

The risk in self-play is **reward hacking** — the Proposer producing unsolvable tasks. SGS (Bailey et al., 2026) is the published mitigation; we adopt it.

### 4.3 Why a 3-judge debate panel and not LLM-as-judge

Wu et al., 2025 (arXiv 2511.07784) ran a controlled study of multi-agent debate on logical reasoning. Two findings translate directly:
1. Single-judge LLM evaluators suffer **majority pressure** and **confirmation bias**.
2. Effective panels require **group diversity** and **intrinsic strength**.

We require judges to come from *different model families* and surface *confidence* — the exact configuration that Wu et al. found necessary for "validity-aligned reasoning". Reference-guided judges (Shi et al., 2026, arXiv 2602.16802) further reduce judge variance in non-verifiable domains.

### 4.4 Why correlated-equilibrium framing for the library *(design contribution, not a citation)*

Two near-duplicate skills both invoked on the same query causes (a) wasted compute, (b) inconsistent behaviour, (c) inconsistent failure attribution. Treating the library as a *recommender device* that emits a correlated action plan, rather than two independent policies, gives a single coherent dispatch decision. We adopt this framing as a design choice; we are not aware of a published agentic-skill system that uses it, and we therefore flag it as one of the novel composition contributions of mem2skills (alongside the Skill IR and the two-stage verifier).

### 4.5 What we deliberately **don't** do

- **No fine-tuning of the host LLM.** Skills live in the prompt+filesystem layer (Anthropic's progressive-disclosure model); this keeps mem2skills a pure compiler with no model-weight side-effects.
- **No global self-rewarding loop on free-form text.** Where reward is non-verifiable, we fall back to the debate panel; we do *not* let the agent reward itself.
- **No "promote everything that worked once".** The default Stage 3 + Stage 4 thresholds reject the long tail of one-off lucky traces.

---

## 5. Concrete induced skills (worked examples)

These are the kinds of **non-trivial** skills mem2skills is designed to produce from a Claude Code user's actual memory. Each solves a meaningful problem, has a verifiable success criterion, and is unrealistic to author by hand because the optimal procedure depends on the user's repo conventions.

### 5.1 `incident-bisect` — automated regression bisection

- **Problem.** A user reports "this test was passing yesterday." The agent must locate the introducing commit.
- **Why non-trivial.** Requires planning over external state (git history, worktree creation, test execution), recovery from spurious test-flakes, and a verifiable success criterion.
- **Induced from.** Episodes where the user said "this used to work" or "find which commit broke X" and the agent eventually identified a SHA.
- **Skill IR sketch.**
  - `parameters`: `{failing_test, last_known_good_ref?}`
  - `preconditions`: clean working tree; test reproducible under default invocation.
  - `procedure`: hybrid — `program:` for git plumbing (`git log --first-parent`, worktree create), `steps:` for failure classification.
  - `postconditions`: returns `{commit, hunk_evidence}`; `git bisect log` validates the search was monotone.
- **Verification.** RLVR on real bug-fix commits in the repo's history; game stage's Proposer injects flaky tests, bisects across merge commits, etc.

### 5.2 `schema-migration-dryrun`

- **Problem.** Validate a database migration against a shadow DB before merge.
- **Why non-trivial.** State changes, rollback safety, foreign-key reasoning, and data-volume-dependent timing.
- **Induced from.** Episodes containing `alembic`, `prisma migrate`, or manual SQL diffs that ended in a successful production rollout.
- **Game stage's role.** Proposer generates migrations with subtle drop-then-add column patterns, multi-tenant schemas, partial indexes — known footguns. A skill that survives this gets shipped.

### 5.3 `flaky-test-stabilizer`

- **Problem.** Detect statistical flakiness, classify cause (timing / resource / order-dependence), propose a stabilising fix, verify by re-running.
- **Why non-trivial.** Requires statistical reasoning over re-run results and a *hypothesis-driven* fix loop, not trial-and-error.
- **Verifier sensitivity.** False positives are costly (bad fix); the noisy-verifier correction (Cai et al., 2025) is essential here because "test passes 9/10 times" is genuinely ambiguous.

### 5.4 `dependency-bump-impact`

- **Problem.** Given a proposed `package.json`/`pyproject.toml` bump, predict and verify breaking-change impact across a monorepo.
- **Why non-trivial.** Cross-package reasoning, semver semantics that often don't match upstream changelog reality, transitive resolution.
- **Composition.** This skill *uses* `incident-bisect` as a sub-skill if a downstream test fails — exercises mem2skills' nested-skill machinery.

### 5.5 `prompt-injection-redactor`

- **Problem.** Before an agent ingests a fetched web page, issue, or PR description, neutralise prompt-injection patterns.
- **Why non-trivial.** Adversarial setting *by definition*; a perfect fit for the prover-verifier game (the Proposer literally is a prompt-injection attacker).
- **Verification.** Game stage uses an injection corpus + held-out novel attacks; a skill ships only when its block-rate stays above threshold even when the Proposer is allowed to read the skill itself.

These examples are deliberately drawn from typical Claude Code workflows so the system can be exercised against a real user's `MEMORY.md` rather than synthetic data.

---

## 6. Failure modes & mitigations

| Failure mode | Source / evidence | Mitigation in mem2skills |
|---|---|---|
| Skill quality collapses in real retrieval/refinement | Liu et al., 2026 (arXiv 2604.04323) | Stage 4 game + Stage 5 drift monitor; query-specific refinement loop. |
| Recursive drift from continual updates | Zhong et al., 2026 (arXiv 2604.20087) | Drift KPI per skill; quarantine on alarm; hold-out replay before promotion. |
| Reward hacking in self-play | SGS (Bailey et al., 2026) | Self-guided Proposer constrained to ground-truth-solvable tasks. |
| Verifier noise (false positives/negatives) | Cai et al., 2025 (arXiv 2510.00915) | Backward/forward correction in Stage 3; debate panel cross-check in Stage 4. |
| Memory-induced PII/secret leakage | Mem0 docs ("retrievable by design"); CrewAI ("sent to LLM for analysis") | Stage 1 redaction; on-device-only mode for sensitive corpora. |
| **Adversarial memory injection** (poisoning the upstream MEMORY.md to plant malicious "skills") | A-MemGuard (Wei et al., 2025, arXiv 2510.02373); Memory Poisoning study (2601.05504) | Stage 1 adopts A-MemGuard's **consensus-based validation** across cross-session memory snapshots; the Stage 4 game's `prompt-injection-redactor`-style adversaries also stress-test against poisoned-trace-induced skills. |
| Library bloat / overlapping skills | Memp note that excessive retrieval *hurts* | MMR-based curation; correlated-equilibrium dispatcher. |
| Catastrophic forgetting of base agent capabilities | Memp limitations section | mem2skills writes only filesystem skills; never modifies model weights. |
| Benchmark/metric saturation | Anatomy of Agentic Memory (Jiang et al., 2026) | Use **multiple** benchmarks (AMA-Bench, Terminal-Bench 2.0, BFCL-V3, AppWorld) and report disaggregated metrics, not a composite. |

---

## 7. Experimental plan

**Phase α — Bootstrap on Claude Code memory.**
1. Implement Stages 1–2 against `~/.claude/projects/<proj>/memory/` and a local tool-call log scrubbed via `claude_log_export` (to be built).
2. Hand-label 100 episodes with intent + outcome to seed evaluation.
3. Measure: episode→candidate yield rate, redaction recall, anti-unification cluster purity.

**Phase β — Verification stages.**
1. Implement Stage 3 with a small RLVR stub: run skill variants in a sandboxed worktree, score by tests/exit-code.
2. Implement Stage 4 with a Proposer LLM and 3-judge debate panel (Claude + GPT + open-weight; the user already has DOVA/judge-agent infrastructure to reuse).
3. Measure: pass-rate uplift on held-out, agreement rate across judges, resistance to `prompt-injection-redactor` adversarial set.

**Phase γ — Cross-framework portability.**
1. Compile the same Skill IR to Claude Code SKILL.md, a LangGraph subgraph, and a CrewAI tool.
2. Run the same evaluation suite on each compiled artefact; gap should be ≤2 absolute points (compilation should not change skill quality).

**Phase δ — Public benchmark.**
1. Run the curated library on Terminal-Bench 2.0 and AMA-Bench; target uplift comparable to Liu et al., 2026's 7.8-point Terminal-Bench gain on Claude Opus 4.6.

---

## 8. QA — validity & authenticity

**Validity (does the design work?).** Each pipeline stage is a recognised primitive with published instantiations: episode segmentation (Fiorini et al., 2025), anti-unification (classical ILP), GRPO/DCPO (Shao et al., 2024; Yang et al., 2025), prover-verifier game (Chen et al., 2025; Dong & Ma, 2025), debate panel (Wu et al., 2025), MMR curation (Carbonell & Goldstein, 1998 — well-established). The novel contribution is *composition*, not the components.

The design has known weaknesses I want to flag:
- The Stage 4 game requires a competent Proposer; bootstrapping it from the same family as the Defender may produce blind spots. Mitigation: rotate Proposer model families per epoch.
- The drift monitor (Stage 5) needs in-the-wild traffic that a dev environment may not generate. Mitigation: include offline replay against new episodes as a synthetic traffic source.
- The 3-judge debate panel costs ~3× per verification call. Mitigation: only invoke for skills above the Stage 3 threshold; cache by skill+task hash.

**Authenticity (citations real, claims grounded).** Every numbered URL in §11 was verified by either Hugging Face paper-search or direct fetch during research. Quoted phrases from industry docs (CrewAI, LangGraph, Anthropic Skills) are traceable to the specific URLs cited. The Memp procedural-memory framing (Build/Retrieve/Update with Trajectory + Script combined) is taken directly from Fang et al., 2025 §"Memory Storage & Retrieval". The 57.7→65.5 Terminal-Bench number is from Liu et al., 2026's abstract.

**What I deliberately did not claim:**
- I do not claim mem2skills has been implemented or measured. This is a design proposal.
- I do not claim novelty for any single technique; the contribution is the IR + game-theoretic verifier + drift-monitor combination.
- I do not claim cross-framework parity until measured (see Phase γ).

---

## 9. Open questions

1. **Optimal episode segmentation granularity.** Too coarse → noisy abstractions; too fine → no generalisation. Probably needs to be a learnable hyperparameter conditioned on intent type.
2. **Game-stage compute budget.** What is the ε-equilibrium tolerance that balances skill quality vs verification cost? Likely scales with skill blast-radius — a `prompt-injection-redactor` deserves more compute than a `format-currency` skill.
3. **Should the IR include explicit cost models?** Procedure execution cost (time, tokens, $) is known per episode but currently not in the IR. Adding it enables cost-aware dispatch but bloats the spec.
4. **Lifecycle for deprecated skills.** Quarantine forever? Re-introduce after upstream changes (e.g. tool API revision)? Probably needs a "re-test on environment change" trigger.
5. **Privacy posture for cross-user memory mining.** Out of scope for v1 (single-user only) but the redaction pipeline is the obvious anchor point.
6. **Concrete redaction algorithm.** §3.3 describes redaction conceptually only; a v0.2 of this doc must specify the actual scrubber (entropy + regex + NER) and an evaluation harness for redaction recall/precision.
7. **Cold-start behaviour.** When MEMORY.md is fresh and the tool-call log holds <N episodes, mem2skills cannot produce useful skills. Default behaviour: **idle observe** until a per-intent-cluster minimum of ~5 successful episodes accumulates, then begin Stage 2. This is a practical bound, not a theoretical one — should be calibrated empirically.
8. **Prover-verifier compute budget.** §3.6 is qualitative ("only invoke for skills above Stage 3 threshold"). v0.2 should set explicit per-skill compute caps (e.g. ≤20 Proposer rounds, ≤3 judge calls per round) and measure cost-per-admitted-skill in Phase β.

---

## 10. Summary

mem2skills converts agent memory into a curated library of verified, portable skills. After a thorough audit of the 2024–2026 literature (AWM, ASI, SkillWeaver, Trace2Skill, Agent KB, MemSkill, SkillNet, SkillClaw, EvoSkills, Memento-Skills, plus the broader Memp / ReMe / MemFactory memory line), our distinct contributions are:

- **(C1) Typed Skill IR with five framework compilers** — Claude Code, LangGraph, CrewAI, Letta, MCP. Closest prior art (SkillNet, Agent KB) is single-platform or untyped.
- **(C2) Two-stage verifier**: GRPO-RLVR followed by adversarial Proposer/Defender game with SGS reward-hacking guard and 3-judge diverse-family debate panel. Closest prior art (EvoSkills) uses a single surrogate verifier.
- **(C3) Correlated-equilibrium curator** with drift quarantine — design contribution; no published agentic-skill system uses this framing.
- **(C4) Agent-agnostic compilation** targeting Claude Code's progressive-disclosure deployment surface — engages a deployment surface the academic line has not.

The components mem2skills *uses* are individually published — Memp procedural memory, GRPO/DCPO/noisy-verifier-correction, SPC/STP/SGS prover-verifier games, Wu et al. debate-panel constraints, MMR curation, A-MemGuard memory defense. The novelty is in their composition behind C1–C4.

---

## 11. References (verified URLs)

### Industry docs
- [LangGraph memory — add-memory](https://docs.langchain.com/oss/python/langgraph/add-memory)
- [CrewAI memory concepts](https://docs.crewai.com/concepts/memory)
- [Letta GitHub README](https://github.com/letta-ai/letta)
- [Mem0 memory types](https://docs.mem0.ai/core-concepts/memory-types)
- [AutoGen GitHub README](https://github.com/microsoft/autogen)
- [Anthropic Agent Skills overview](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/overview)
- [Anthropic engineering blog: equipping agents for the real world with Agent Skills](https://www.anthropic.com/engineering/equipping-agents-for-the-real-world-with-agent-skills) — *URL referenced from the Anthropic Skills docs page; not directly fetched during this design pass.*

### Memory architectures
- Fang et al., 2025. *Memp: Exploring Agent Procedural Memory.* arXiv 2508.06433. https://hf.co/papers/2508.06433
- Xu et al., 2025. *A-MEM: Agentic Memory for LLM Agents.* arXiv 2502.12110. https://hf.co/papers/2502.12110
- Cao et al., 2025. *Remember Me, Refine Me (ReMe).* arXiv 2512.10696. https://hf.co/papers/2512.10696
- Guo et al., 2026. *MemFactory.* arXiv 2603.29493. https://hf.co/papers/2603.29493
- Zhang et al., 2026. *MemSkill: Learning and Evolving Memory Skills for Self-Evolving Agents.* arXiv 2602.02474. https://hf.co/papers/2602.02474 — repo: https://github.com/ViktorAxelsen/MemSkill
- Zhang et al., 2025. *MemGen: Weaving Generative Latent Memory.* arXiv 2509.24704. https://hf.co/papers/2509.24704
- Yue et al., 2026. *Mem-T: Densifying Rewards for Long-Horizon Memory Agents.* arXiv 2601.23014. https://hf.co/papers/2601.23014
- Wu et al., 2026. *Towards Autonomous Memory Agents.* arXiv 2602.22406. https://hf.co/papers/2602.22406
- Wei et al., 2025. *A-MemGuard: Proactive Defense for LLM Agent Memory.* arXiv 2510.02373. https://hf.co/papers/2510.02373
- Devarangadi Sunil et al., 2026. *Memory Poisoning Attack and Defense on Memory-Based LLM Agents.* arXiv 2601.05504. https://hf.co/papers/2601.05504
- Yu et al., 2026. *AgeMem.* arXiv 2601.01885. https://hf.co/papers/2601.01885
- Jia et al., 2026. *The AI Hippocampus.* arXiv 2601.09113. https://hf.co/papers/2601.09113
- Jiang et al., 2026. *Anatomy of Agentic Memory.* arXiv 2602.19320. https://hf.co/papers/2602.19320
- Zhao et al., 2026. *AMA-Bench.* arXiv 2602.22769. https://hf.co/papers/2602.22769
- Sun & Zeng, 2025. *H-MEM: Hierarchical Memory.* arXiv 2507.22925. https://hf.co/papers/2507.22925
- Fiorini et al., 2025. *Episodic Memory in Agentic Frameworks.* arXiv 2511.17775. https://hf.co/papers/2511.17775

### Skill induction / library learning
- Shinn et al., 2023. *Reflexion: Language Agents with Verbal Reinforcement Learning.* arXiv 2303.11366. https://hf.co/papers/2303.11366
- Cai et al., 2023. *Large Language Models as Tool Makers (LATM).* arXiv 2305.17126. https://hf.co/papers/2305.17126
- Wang et al., 2024. *Agent Workflow Memory (AWM).* arXiv 2409.07429. https://hf.co/papers/2409.07429 — repo: https://github.com/zorazrw/agent-workflow-memory
- Wang et al., 2025. *Inducing Programmatic Skills for Agentic Tasks (ASI).* arXiv 2504.06821. https://hf.co/papers/2504.06821 — repo: https://github.com/zorazrw/agent-skill-induction
- Zheng et al., 2025. *SkillWeaver: Web Agents Self-Improve by Discovering and Honing Skills.* arXiv 2504.07079. https://hf.co/papers/2504.07079
- Tang et al., 2025. *Agent KB: Cross-Domain Experience for Agentic Problem Solving.* arXiv 2507.06229. https://hf.co/papers/2507.06229
- Ni et al., 2026. *Trace2Skill.* arXiv 2603.25158. https://hf.co/papers/2603.25158
- Liang et al., 2026. *SkillNet: Create, Evaluate, and Connect AI Skills.* arXiv 2603.04448. https://hf.co/papers/2603.04448
- Ma et al., 2026. *SkillClaw: Let Skills Evolve Collectively with Agentic Evolver.* arXiv 2604.08377. https://hf.co/papers/2604.08377
- Zhang et al., 2026. *EvoSkills: Self-Evolving Agent Skills via Co-Evolutionary Verification.* arXiv 2604.01687. https://hf.co/papers/2604.01687
- Zhou et al., 2026. *Memento-Skills: Let Agents Design Agents.* arXiv 2603.18743. https://hf.co/papers/2603.18743 — repo: https://github.com/Memento-Teams/Memento-Skills
- Wang et al., 2026. *SkillX.* arXiv 2604.04804. https://hf.co/papers/2604.04804
- Xia et al., 2026. *SkillRL.* arXiv 2602.08234. https://hf.co/papers/2602.08234
- Wang et al., 2025. *SAGE.* arXiv 2512.17102. https://hf.co/papers/2512.17102
- Lu et al., 2026. *SKILL0.* arXiv 2604.02268. https://hf.co/papers/2604.02268
- Liang et al., 2026. *SSL Representation for Agent Skills.* arXiv 2604.24026. https://hf.co/papers/2604.24026
- Abuzakuk et al., 2026. *Optimizing Agentic Workflows using Meta-tools.* arXiv 2601.22037. https://hf.co/papers/2601.22037
- Xu & Yan, 2026. *Agent Skills for LLMs: Architecture, Acquisition, Security, and the Path Forward* (survey). arXiv 2602.12430. https://hf.co/papers/2602.12430
- Liu et al., 2026. *How Well Do Agentic Skills Work in the Wild.* arXiv 2604.04323. https://hf.co/papers/2604.04323
- Zhong et al., 2026. *SkillLearnBench.* arXiv 2604.20087. https://hf.co/papers/2604.20087
- Chen et al., 2025. *ATLaS.* arXiv 2503.02197. https://hf.co/papers/2503.02197

### RL with verifiable rewards
- Shao et al., 2024. *DeepSeekMath: Pushing the Limits of Mathematical Reasoning in Open Language Models* (introduces GRPO). arXiv 2402.03300.
- Da et al., 2025. *Agent-RLVR.* arXiv 2506.11425. https://hf.co/papers/2506.11425
- Yu et al., 2025. *RLPR.* arXiv 2506.18254. https://hf.co/papers/2506.18254
- Yang et al., 2025. *DCPO.* arXiv 2509.02333. https://hf.co/papers/2509.02333
- Guo et al., 2025. *G²RPO-A.* arXiv 2508.13023. https://hf.co/papers/2508.13023
- Cai et al., 2025. *RLVR with noisy verifiers.* arXiv 2510.00915. https://hf.co/papers/2510.00915
- Wang et al., 2026. *GRPO-VPS.* arXiv 2604.20659. https://hf.co/papers/2604.20659

### Game-theoretic verification
- Chen et al., 2025. *SPC: Self-Play Critic.* arXiv 2504.19162. https://hf.co/papers/2504.19162
- Dong & Ma, 2025. *STP: Self-play Theorem Prover.* arXiv 2502.00212. https://hf.co/papers/2502.00212
- Wilf et al., 2025. *Propose, Solve, Verify.* arXiv 2512.18160. https://hf.co/papers/2512.18160
- Bailey et al., 2026. *Scaling Self-Play with Self-Guidance (SGS).* arXiv 2604.20209. https://hf.co/papers/2604.20209
- Shao et al., 2025. *DeepSeekMath-V2.* arXiv 2511.22570. https://hf.co/papers/2511.22570
- Li et al., 2026. *MARCH.* arXiv 2603.24579. https://hf.co/papers/2603.24579
- Zhang et al., 2026. *AgentV-RL.* arXiv 2604.16004. https://hf.co/papers/2604.16004
- Wu et al., 2025. *Can LLM Agents Really Debate?* arXiv 2511.07784. https://hf.co/papers/2511.07784
- Shi et al., 2026. *References Improve LLM Alignment in Non-Verifiable Domains.* arXiv 2602.16802. https://hf.co/papers/2602.16802
