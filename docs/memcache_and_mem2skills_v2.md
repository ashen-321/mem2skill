# Memory Caching → mem2skills, v2: Critical Review and Revised Recommendation

**Status:** supersedes `memcache_and_mem2skills.md` (v1, 2951 lines).
**Reviewer role:** adversarial technical strategist.
**Date:** 2026-07-25.

---

## Verdict, up front

> **Do not build the Memory Caching port.**
>
> The source paper is authentic and the port is internally coherent, but it rests on three premises
> that measurement refutes:
>
> 1. **The bottleneck it optimizes does not exist.** Exhaustive pure-Python TF-IDF scoring of every
>    skill takes **1.9 ms at 1 000 skills and 37 ms at 20 000** (measured, §3.1). The real library
>    holds **1 640 skills**. Routing, segmentation, and top-$k$ epoch selection are approximations of
>    a computation that already completes faster than one SQLite page fault.
> 2. **The information loss it repairs does not occur.** mem2skills already retires
>    non-destructively — `UPDATE skills SET state='retired', retired_at=?` (`updater.py:119,201,360,400,564`).
>    Every row is retained with a full audit trail. There is nothing to "recover."
> 3. **The expressiveness argument is invalid.** v1 §3.5's "Cache Non-Degeneracy Proposition" proves
>    that non-linear query-dependent scoring beats linear scoring, then misattributes the gain to
>    *caching*. Caching buys capacity only when state is **size-bounded**. SQLite rows are not. §4
>    gives the refutation.
>
> **What the measurement actually found is a different and more serious problem.** The live database
> holds 1 640 skills of which **1 544 are retired, 95 staged, and exactly 1 is active** — and skills
> are never retrieved by query at all; they are *installed as files* and selected by the host agent's
> own LLM (`code-check` item 18). The failure is a **promotion/retirement policy defect plus a missing
> retrieval path**, not a memory-capacity limit.
>
> **Recommendation:** ship **R0–R5** (§7) — roughly **400 LOC, 2 columns, 1 FTS5 table, 0 new
> dependencies** — instead of v1's 11 modules, 7 tables, and 8 evaluation suites.

---

## Table of Contents

- [Part 0 — How this review was conducted](#part-0--how-this-review-was-conducted)
- [Part 1 — Authenticity audit: the paper](#part-1--authenticity-audit-the-paper)
- [Part 2 — Authenticity audit: the codebase](#part-2--authenticity-audit-the-codebase)
- [Part 3 — Measurements](#part-3--measurements)
- [Part 4 — The fatal derivation error](#part-4--the-fatal-derivation-error)
- [Part 5 — Prior art v1 ignored](#part-5--prior-art-v1-ignored)
- [Part 6 — Structured debate](#part-6--structured-debate)
- [Part 7 — Converged recommendation: R0–R5](#part-7--converged-recommendation-r0r5)
- [Part 8 — Revised evaluation plan](#part-8--revised-evaluation-plan)
- [Part 9 — Disposition of every v1 component](#part-9--disposition-of-every-v1-component)
- [Part 10 — Revised risks and falsification](#part-10--revised-risks-and-falsification)
- [Appendix — What would revive the port](#appendix--what-would-revive-the-port)

---

# Part 0 — How this review was conducted

Four independent evidence streams, deliberately kept from contaminating each other:

| Stream | Method | Instruction |
|---|---|---|
| Paper authenticity | direct `arxiv.org/abs/2602.24281` fetch | title/authors/date verbatim |
| Paper fidelity | independent agent, 4 targeted fetches of the full HTML | **forbidden from reading v1** — verify 11 enumerated claims, quote-backed |
| Codebase fidelity | independent agent, `grep` over `src/` | **forbidden from reading v1** — verify 20 enumerated anchors |
| Prior art | independent agent, web search | asked to *attack* the design; told "a finding that my design is unnecessary is a valuable finding" |
| Scale | my own measurement | benchmark + live DB inspection |

The two fidelity agents were told to be adversarial and to prefer reporting an error over reassuring
me. Both did. Everything below that is labeled *[verified]* carries a quote or a line number;
everything labeled *[refuted]* is a v1 claim that did not survive.

---

# Part 1 — Authenticity audit: the paper

**The paper is real.** *[verified]*

> **arXiv:2602.24281** (cs.LG) — "Memory Caching: RNNs with Growing Memory" — Ali Behrouz, Zeman Li,
> Yuan Deng, Peilin Zhong, Meisam Razaviyayn, Vahab Mirrokni — submitted Fri, 27 Feb 2026 18:53:41 UTC.

v1's citation, author list, date, and general characterization are accurate. Its *specific* claims
are not. Six errors, three of them load-bearing.

| # | v1 claim | Verdict | Evidence |
|---|---|---|---|
| 1 | MC costs $\mathcal O(NL)$ instead of $\mathcal O(L^2)$ | **MISLEADING** | §4.2: constant-size segmentation is $\mathcal O(p L^2/C)$, *"similar to Transformers but with a smaller constant term."* Only log segmentation is $\mathcal O(pL\log L)$. MC does not escape quadratic cost; it shrinks the constant. |
| 2 | Four variants: Residual, GRM, Soup, SSC | VERIFIED | Eqs. 9–10 (GRM), 14–15 (Soup, parameter-space), 16–17 (SSC top-$k$) |
| 3 | Ordering GRM > SSC > Soup > Residual | **WRONG** | Table 3 retrieval (Titans): GRM **40.50**, Soup **38.43**, SSC **36.27**. Soup beats SSC. Residual is never a standalone row. v1's §7.7 predicted ordering and §4 method priority are both mis-grounded. |
| 4 | "Linear collapse ⇒ cache provably redundant / expressively useless" | **PARTIAL, overstated** | §3.1 (not §4.1): residual memory *"mathematically collapses into a standard fixed-size memory, as the cached memories can be pre-summed."* But the paper does **not** call caching useless — *"even this simple formulation can enhance the power of recurrent models"*; residual *"acts as a retention operator."* v1 built a proposition on a stronger reading than the text supports. |
| 5 | §4.1 hybrid equivalence | VERIFIED, with caveat v1 omitted | Eqs. 21–24. Paper itself hedges: *"demonstrates an equivalency only for an oversimplified version."* v1's §9.6 used this as its headline framing without the hedge. |
| 6 | Constant-size beats logarithmic segmentation | **PARTIAL** | Complexities verified. But the empirical comparison is against a *re-implemented Log-Linear++ baseline*, not a controlled same-architecture ablation. v1's E7 rung 8 treats it as a firm prior to bet against; it is weaker than that. |
| 7 | Checkpoint init > independent compressors | **NOT FOUND** | §3.4 is explicitly non-committal: *"each of these two choices has its own (dis)advantageous (see Section 5.6)"* — and §5.6/Table 5 contain no such numbers. v1 asserted this as *[paper]*. It is unsupported. |
| 8 | Ablation $40.5\to33.0\to32.4$ | VERIFIED, metric corrected | Table 5, **Retrieval accuracy**. Critically: perplexity barely moves ($13.3\to13.4\to13.5$). Gating matters for *recall*, not for general modeling. v1 cited the numbers without the metric. |
| 9 | Training-free "post-training MC" with unweighted moving average | VERIFIED as text, **but has no numbers** | §4.3: *"For decoding, we use moving average of the past cached memory without learnable weights"; "even this simple technique can enhance the length extrapolation capability."* No quantitative result anywhere. |
| 10 | Paper sanctions $\bm u_t=\bm q_t$ | **PARTIAL — evidentially empty** | One sentence: *"As an alternative parameterization, we can use $\bm u_t=\bm q_t$."* Table 5's `- Shared u and q` rows are **`00.0 / 00.0 / 00.0` placeholders** — the ablation is unfilled. |
| 11 | Titans momentum surprise, $\ell_2$ bias | VERIFIED | Eq. 34–35 |

## 1.1 The two findings that matter

**(a) MC does not beat attention.** *"While Transformers still achieve the best results in in-context
recall tasks"* — 41.00 (Transformer) vs 40.50 (GRM). v1 imported an architecture that is, in its own
paper, the *runner-up* to exhaustive attention. In the mem2skills domain, "exhaustive attention" is
the flat scan over all skills — which §3.1 shows costs 3 ms. **v1 chose the approximation over the
exact method in a setting where the exact method is free.**

**(b) The port's only empirical anchor is empty.** v1's training-free substitution rests on exactly
two sentences in the paper: the post-training moving average (§4.3) and $\bm u_t=\bm q_t$. The first
has **no quantitative result**; the second's ablation row is a **`00.0` placeholder**. Meanwhile the
paper's evidence about non-learned gating is *negative*: removing context-dependence costs
$40.5\to33.0$, removing gating costs $40.5\to32.4$, and removing non-linear memory costs
$40.5\to34.5$ — all three are precisely the axes a hand-built-statistics port must sacrifice.

> **Adjudication.** v1 tagged its training-free construction *[derived]* and treated the paper as
> licensing it. The correct tag is *[unsupported]*. The paper provides no evidence for the regime v1
> operates in, and three separate ablations arguing against it.

---

# Part 2 — Authenticity audit: the codebase

Twenty anchors checked against `src/`. **Eight v1 premises are false.** The three marked ★ are fatal.

| # | v1 claim | Verdict | Reality |
|---|---|---|---|
| ★1 | mem2skills *destructively* forgets old skills; retirement loses information | **REFUTED** | `UPDATE skills SET state='retired', retired_at=?` (`updater.py:119,201,360,400,564`). Rows retained; `skill_transitions` keeps a full audit trail. Retirement is **archival**, and "forgetting" is a *read filter* — `WHERE state='active'` appears 11× in `updater.py`, 6× in `synthesizer.py`. |
| ★2 | There is a query-time skill retrieval path to gate | **REFUTED** | Skills are **never** retrieved by query. `db/queries.py` references the `skills` table **0 times**. The only search is `queries.search_tool_uses` (`queries.py:11`), `ORDER BY fts.rank` over `tool_uses_fts`. Skills reach the agent by being **installed as files** (`skills.install_path`) and loaded by Claude Code's own skill mechanism. v1's entire Part VI read path hooks into something that does not exist. |
| ★3 | Blended skills can be "gated by RLVR verification" (E8.2, F10) | **REFUTED** | `verify_rlvr` (`verifier_rlvr.py:51`) is default-off. For any skill without shell commands it falls through to `_default_score` = `coverage * (1 - 0.05*(n_params-1))` + seeded jitter — it scores the *shape of the IR*, not behavior. `passes()` (`:118`) checks `rlvr_pass_rate ≥ 0.70` and `generalization_gap ≤ 0.15`, both derived from a 70/30 random split of **the same score**. This cannot fail for a non-shell skill. It is not a safety gate. |
| 4 | `anti_unify` can blend two *skills* (M3 Skill Soup) | **REFUTED** | `anti_unify(bundles: list[EpisodeBundle])` (`anti_unify.py:92`) consumes raw episodes via `difflib.SequenceMatcher` over tool-*name* lists, reading `.args/.exit_code/.error`. `SkillIR.procedure.steps` are plain `dict`. M3 requires a new adapter it claimed to already have. |
| 5 | `DriftMonitor` is a monitor to extend (N-1) | **REFUTED** | Dead code. `curator.py:108`, in-memory deques only, never persisted, never instantiated in `cli.py`; its **sole** importer is `tests/unit/test_curator.py:4`. The `drift_kpis` table exists and is never written. |
| 6 | ISF table available for query weighting (Alg 15) | **REFUTED** | `_compute_isf` (`analyzer.py:363`) returns `dict[tuple[str,...], float]` — keyed by **tuples of tool names**, not text tokens — is recomputed per run and **discarded**. Formula is `log(1 + N/df)` (`:386`), not the docstring's `log(N/df)`. Alg 15's `W.get(token)` has no table to read. |
| 7 | "One irreversible change: `skills.state` CHECK gains `'cached'`" | **REFUTED** | `skills.state` is `TEXT NOT NULL DEFAULT 'staged'` (`schema.py:452`) — **no CHECK constraint exists**. The CHECK at `schema.py:224` is on a different (Skill-IR) table. v1 invented a migration risk, which is itself evidence its code claims were unverified. |
| 8 | `src/mem2skills/mcp/` package | **WRONG PATH** | Two flat modules: `mcp_server.py`, `mcp_tools.py`. 5 tools, 1 resource. |
| 9 | `patterns_fts`, `tool_uses_fts` exist | VERIFIED | With sync triggers. **But there is no `skills_fts`.** |
| 10 | `SCHEMA_VERSION`, migration ladder, unconditional v4 call | VERIFIED | `schema.py:14`, ladder `:334-340`, unconditional `_migrate_v3_to_v4(conn)` at `:574` |
| 11 | No embeddings / vector substrate | VERIFIED (worse) | `memory_entries.embedding_vector BLOB` (`schema.py:502`) exists and is **never read or written**. Only similarity functions are token-set Jaccard (`updater.py:712`, `curator.py:21`). |
| 12 | `cli.run` hard-codes stages; `pipeline.stages` dead | VERIFIED | `cli.py:753`; `config.py:90` declares `["mine","abstract","curate"]` with **zero** code consumers |
| 13 | `Stop` hook exists; `UserPromptSubmit` seam | PARTIAL | `Stop` → `on-session-end.sh`, which `flock`s, enforces a 60 s cooldown, then `nohup m2s extract &`. **`UserPromptSubmit` appears nowhere in the repo** — the injection seam must be built, not reused. |
| 14 | Existing segmentation is temporal | **REFUTED** | `segmenter.segment_session` (`:137`) cuts on *events* — compaction, memory feedback, user message > 8 chars (`_is_boundary`, `:49`). No time gaps, no epochs. v1's "epoch" also **collides with the existing "segment" vocabulary**. |
| 15 | Scale of the change | — | Package is **11 442 LOC / 43 modules / 484 tests in 28 files**. v1 adds **20 modules** (11 `memcache/` + 9 `eval/`) and 7 tables — a **~47 % increase in module count for one feature**. |

## 2.1 What the codebase audit reframes

Premises ★1 and ★2 together dissolve v1's problem statement. v1 said: *old skills are destroyed, so
add a cache to preserve them, and gate the retrieval path.* Reality: **old skills are already
preserved, and there is no retrieval path at all.**

The actual mechanism by which a skill becomes reachable is **whether its file is installed on disk**,
after which selection is performed by the host agent's LLM reading `description` fields. So the real
levers are:

1. **the install set** — which skills are on disk, bounded by `_enforce_max_skills` (`updater.py:367`);
2. **description quality** — the only signal the host LLM routes on;
3. **the absence of any query-time ranking** — nothing in the system can answer "which of my 1 640
   skills is relevant to this task?"

None of the three is addressed by memory caching. All three are addressed by §7.

---

# Part 3 — Measurements

## 3.1 The cost of the thing v1 optimizes

Exhaustive sparse-cosine scoring of every skill, pure Python, no numpy, `|V| = 20 000`, 40 salient
terms per skill, 15-term query, including the final sort — i.e. **the flat scan v1's routing exists to
avoid**:

| Library size | Flat exhaustive scan + sort |
|---|---|
| 100 skills | **0.19 ms** |
| 1 000 skills | **1.87 ms** |
| 5 000 skills | **9.31 ms** |
| 20 000 skills | **37.34 ms** |

v1's own `gc.max_cached_skills` bound is **20 000** — precisely the point where the exhaustive scan
still costs 37 ms, against v1's own $\lambda_{95} < 150$ ms budget. **At every scale v1 contemplates,
the exact computation fits inside the latency budget v1 set for the approximation.**

For calibration: one LLM turn in the surrounding agent is 500–2 000 ms. Retrieval is **0.05–1 %** of
end-to-end latency.

## 3.2 The live database

`~/.claude/mem2skills/mem2skills.db`, 278 MB:

| Table | Rows |
|---|---|
| sessions | 538 |
| episodes | 760 |
| patterns | 2 195 |
| skills | **1 640** |

Skill states:

| State | Count |
|---|---|
| `retired` | **1 544** (94.1 %) |
| `staged` | 95 |
| **`active`** | **1** |

`created_at` range: **2026-03-06 → 2026-03-10** — four days, not a year of accumulated lifetime.

## 3.3 What these numbers do to v1

| v1 design element | Assumed scale | Actual | Consequence |
|---|---|---|---|
| Epoch count $N$ | $10^2$ (§3.4) | $760/64 \approx$ **12** | Softmax routing over 12 buckets |
| E2 SIAH sweep $\Delta\in\{10^2,10^3,10^4\}$ | up to $10^4$ episodes | 760 episodes | **$\Delta=10^3,10^4$ unmeasurable** |
| E3 MQSR $m\in\{4,...,256\}$ | large active library | **1 active skill** | Unmeasurable |
| E4 AUFC "≥300-session DB" | — | 538 sessions ✓ | Measurable — but over a **4-day** span, so "age" has almost no dynamic range |
| Latency optimization (M4, N-4, N-5) | must prune | 3 ms exhaustive | **Optimizing a 3 ms operation** |
| M1 "recover destroyed skills" | destroyed | 1 544 archived, queryable | **Nothing to recover** |

> **The single most important number in this review is `active = 1`.** A system that has synthesized
> 1 640 skills and installed one of them does not have a memory-capacity problem. It has a
> promotion-policy problem. v1 proposed a growing-memory architecture to route around a bug in
> `updater.py`.

---

# Part 4 — The fatal derivation error

v1 §3.5 is the keystone: it is what licenses the whole add-on, and it is what v1 itself called
"load-bearing." It is invalid.

## 4.1 The claim

> **Proposition (Cache Non-Degeneracy) [v1 §3.5].** *If (a) every $\mathcal M^{(i)}$ is linear in
> $\bm q$ and (b) gates are query-independent, then a single consolidated memory produces identical
> output; the cache is redundant. Conversely, MC strictly enlarges the representable
> retrieval-function class iff gates are query-dependent or some $\mathcal M^{(i)}$ is non-linear.*

with score function

$$
\mathrm{score}(\sigma\mid\bm q)=\sum_{i\in\mathcal R\cup\{s\}}\gamma^{(i)}(\bm q)\,
\big\langle\bm q,\hat{\bm\kappa}^{(i)}_\sigma\big\rangle\,\nu^{(i)}_\sigma\,
\mathbb 1\big[\sigma\in\Sigma^{(i)}\big]\,\pi^{(i)}_\sigma(\bm q)
$$

and the corollary that gates **must** be query-conditioned and reads **must** carry per-checkpoint
preconditions, *"otherwise the entire add-on is a provable no-op."*

## 4.2 The refutation

The proposition is true and irrelevant. It establishes that *non-linear, query-dependent scoring is
more expressive than linear, query-independent scoring* — which nobody disputes — and then silently
transfers that credit to **caching**. The transfer is invalid because the non-linearity is not a
property of the cache.

**Counter-construction.** Let $\Sigma_\cup=\{(\sigma,i):\sigma\in\Sigma^{(i)}\}$ be the flat multiset
of all (skill, epoch) pairs, stored as ordinary rows with $i$ as an ordinary column. Define the flat
scorer

$$
\mathrm{score}_{\rm flat}\big((\sigma,i)\mid\bm q\big)
=\gamma^{(i)}(\bm q)\,\big\langle\bm q,\hat{\bm\kappa}^{(i)}_\sigma\big\rangle\,\nu^{(i)}_\sigma\,\pi^{(i)}_\sigma(\bm q),
\qquad
\mathrm{score}(\sigma\mid\bm q)=\!\!\sum_{i:(\sigma,i)\in\Sigma_\cup}\!\!\mathrm{score}_{\rm flat}\big((\sigma,i)\mid\bm q\big)
$$

This is **bit-identical** to v1's boxed formula — the indicator $\mathbb 1[\sigma\in\Sigma^{(i)}]$ is
exactly what makes the sum a sum over $\Sigma_\cup$ — and it involves **no cache, no checkpoints, no
segmentation, and no routing**. It is a `GROUP BY skill_id` over a flat table with an epoch column.

$\blacksquare$

**Why the analogy breaks.** In the paper, caching genuinely adds capacity because each
$\mathcal M^{(i)}$ is a *distinct matrix produced by a distinct recurrent pass*, and a single
fixed-size state provably cannot hold $N$ matrices' worth of information. The bottleneck is
**state size**. That is the entire motivation, stated in the abstract: recurrent models *"lag on
recall-heavy tasks due to fixed-size memory."*

**mem2skills has no fixed-size state.** It has SQLite rows. The apparent bottleneck — `max_skills`,
retirement, decay tiers — is a **policy expressed in `updater.py`**, not an architectural constraint.
The correct response to a bad policy is to change the policy, not to import an architecture designed
to work around a hardware limit.

> **Adjudication.** v1 §3.5 is refuted, and with it v1's corollary, v1's F2/F3 falsification criteria
> (which test a proposition that does not support the design), and v1 §9.6's "mem2skills is
> mis-parameterized to both degenerate limits" framing. Epochs are a *data-layout* choice, not an
> expressiveness gain. Per the cluster-retrieval literature (§5.2), a layout choice that prunes
> candidates is a strict **approximation** of the flat scan: recall $< 1$ by construction.

## 4.3 Collateral: the temperature "derivation"

v1 §3.4.1 derived that gate temperature $\tau\in[0.05,0.15]$ is mandatory because
$\cos\in[0,1]$ makes plain softmax near-uniform. The arithmetic is right ($e^{0.3}\approx1.35$). Two
problems:

1. **It is not a derivation, it is standard practice.** Temperature-scaled softmax over cosine
   similarity is what every contrastive retrieval system does (CLIP's learned $\tau$, etc.). v1 called
   it *"a concrete, derived requirement that a naive port would miss."* It is the first thing anyone
   would do.
2. **It argues the opposite of what v1 concluded.** Epoch centroids are Rocchio means of ~64 episodes'
   TF-IDF vectors. Averaging washes out exactly the rare, discriminative terms and pulls every
   centroid toward the global centroid — so $\{r^{(i)}\}$ is near-constant with variance dominated by
   *which bucket happened to contain the query's rare terms*. Setting $\tau=0.05$ does not extract
   signal; it **sharpens noise into confident wrong routing**. A near-uniform gate would be the safer
   failure. v1 diagnosed the symptom and prescribed the amplifier.

## 4.4 Collateral: E1 is not scale-invariant

v1 §7.1's surprisal uses additive smoothing $\alpha_{\rm sm}=0.01$ on unnormalized scores. Under a
rescaling $\mathrm{score}\to c\cdot\mathrm{score}$,

$$
\hat p=\frac{c\,s+\alpha_{\rm sm}}{c\,S+\alpha_{\rm sm}|V_{\rm tool}|}
$$

which depends on $c$. Since GRM, Residual, and SSC produce scores of systematically different
magnitude, v1's headline E1 ordering prediction would partly measure **score scale rather than
retrieval quality**. Fix if E1 is ever used: set $\alpha_{\rm sm}=\alpha_0 S/|V_{\rm tool}|$.

---

# Part 5 — Prior art v1 ignored

v1 cited exactly one paper. The problem it addresses — long-term memory and skill reuse for LLM
agents — has an active literature, and **not one of eleven surveyed systems partitions memory into
time epochs and routes over per-epoch centroids.** Every one uses flat retrieval plus a scalar prior.

| System | Retrieval | Forgetting |
|---|---|---|
| **Voyager** ([2305.16291](https://arxiv.org/abs/2305.16291)) | kNN over embedded LLM-written skill descriptions | **none** — "ever-growing" library; composition, not pruning |
| **Generative Agents** ([2304.03442](https://arxiv.org/abs/2304.03442)) | $\alpha\cdot\mathrm{rel}+\beta\cdot\mathrm{recency}(0.99^{\Delta})+\gamma\cdot\mathrm{importance}$, $\alpha{=}\beta{=}\gamma{=}1$ | none; *reflection* consolidates upward |
| **MemGPT / Letta** ([2310.08560](https://arxiv.org/abs/2310.08560)) | LLM issues explicit search calls against recall/archival tiers | OS-style paging; nothing deleted |
| **Mem0** ([2504.19413](https://arxiv.org/abs/2504.19413)) | dense retrieval over extracted facts | LLM-decided ADD/UPDATE/DELETE/NOOP |
| **A-MEM** ([2502.12110](https://arxiv.org/abs/2502.12110)) | embedding kNN over Zettelkasten notes + link traversal | no deletion; notes rewritten |
| **HippoRAG** ([2405.14831](https://arxiv.org/abs/2405.14831)) | Personalized PageRank over an entity KG, damped by IDF-like node specificity | none |
| **ExpeL** ([2308.10144](https://arxiv.org/abs/2308.10144)) | kNN over task embeddings + insight list in prompt | LLM EDIT/DOWNVOTE/remove |
| **Reflexion** ([2303.11366](https://arxiv.org/abs/2303.11366)) | sliding window of last $k$ reflections | FIFO |
| **AWM** ([2409.07429](https://arxiv.org/abs/2409.07429)) | induced workflows selectively injected | none stated |
| **Memp** ([2508.06433](https://arxiv.org/abs/2508.06433)) | step-level + script-level procedural memory | explicitly *"updates, corrects, and deprecates"* |
| **Survey** ([2505.00675](https://arxiv.org/abs/2505.00675)) | canonicalizes six ops: consolidation, updating, indexing, forgetting, retrieval, condensation | — |

**Memp is the correct comparison paper.** It is procedural-memory induction for agents with explicit
deprecation — the same problem, same domain. v1 benchmarked against an RNN architecture paper instead.

## 5.1 What v1 actually built, in standard IR vocabulary

v1's score is $\mathrm{score}(\sigma)=\mathrm{softmax}_\tau\!\big(\cos(\bm q,\bm c_{e(\sigma)})\big)\cdot\cos(\bm q,\bm d_\sigma)\cdot\pi_\sigma$.
The gate depends on the skill **only through its epoch**. Therefore *within* an epoch the ranking is
identical to flat cosine, and the entire apparatus reduces to a per-epoch multiplicative prior:

$$
\mathrm{score}(\sigma\mid\bm q)\;=\;\cos(\bm q,\bm d_\sigma)\cdot P\big(\mathrm{epoch}\mid\bm q\big)
$$

This is textbook **cluster-based retrieval with time as the clustering variable** — Salton's centroid
pruning (1970s), formalized as $P(d\mid q)\propto\sum_c P(d\mid c)P(c\mid q)$ in Liu & Croft's
cluster-based language models ([SIGIR'04](https://ciir.cs.umass.edu/pubfiles/ir-345.pdf)) — composed
with **time-based language models** (Li & Croft, [CIKM'03](https://ciir.cs.umass.edu/pubfiles/ir-278.pdf)),
i.e. an exponential recency prior, with the query-conditioned refinement of Efron & Golovchinsky
([SIGIR'11](https://dl.acm.org/doi/10.1145/2009916.2010053)). Cross-epoch combination is CombSUM
score fusion (Fox & Shaw, TREC-2).

And $\tau$ interpolates between the two degenerate ends: $\tau\to\infty$ gives uniform gates, i.e.
**flat retrieval**; $\tau\to0$ gives hard single-epoch search. **Flat retrieval is a special case of
v1's design.** The maximum achievable gain from 11 modules and 7 tables is therefore whatever tuning
*one scalar* buys over a uniform prior.

## 5.2 Three literatures that predict v1 loses

1. **Clustered retrieval underperforms flat.** Voorhees, *The cluster hypothesis revisited*
   ([SIGIR'85](https://dl.acm.org/doi/10.1145/253495.253524)): cluster-based retrieval no better than
   nearest-neighbour and unstable. Tombros et al. ([2002](https://dl.acm.org/doi/10.1145/564376.564401)):
   cluster quality is query-sensitive. Liu & Croft got gains only by *smoothing* documents with
   cluster models — **never by pruning to selected clusters**, which is exactly what SSC does. The
   modern restatement: IVF coarse-quantizer ANN is a strict approximation of exhaustive scan,
   justified only when exhaustive is too slow. §3.1 shows it is not.
2. **Time is a poor clustering variable.** The cluster hypothesis needs *semantically coherent*
   clusters. A month of a developer's sessions mixes projects and languages, so epoch centroids
   converge to the global centroid. v1's own M6 (bi-axial time×project grid) concedes this — and
   "restrict to this project" is a `WHERE` clause, not a router.
3. **MoE routing gains do not come from router quality.** Hash Layers
   ([2106.04426](https://arxiv.org/abs/2106.04426)) shows non-learned *random hash* routing is
   competitive with learned Switch/BASE routing. The win in MoE is **conditional capacity under a
   fixed FLOP budget** — a budget mem2skills does not have. So there is no reason to expect v1's
   specific fixed statistic to confer benefit, and the learned version's benefit was never about
   routing intelligence in the first place.

## 5.3 And "Skill Soup" has no geometry

Model soups ([2203.05482](https://arxiv.org/abs/2203.05482)) work because of *linear mode
connectivity* in weight space. Natural-language skill documents have no such geometry. Anti-unification's
known failure mode is over-generalizing to a vacuous least-general generalization. M3 would produce
**vaguer skills and call it averaging** — and per §2 ★3 it cannot even be safety-gated, because RLVR
does not verify behavior for non-shell skills.

---

# Part 6 — Structured debate

Five rounds. I argue the Advocate case as strongly as the evidence permits, then adjudicate.

## Round 1 — "The paper is state-of-the-art and the architecture is principled"

**Advocate.** The paper is real, from Google Research, recent, and MC demonstrably improves recurrent
models on recall. Porting a principled architecture beats hand-rolled heuristics.

**Skeptic.** Three problems. (i) MC *loses* to attention on recall (40.50 vs 41.00) — v1 imported the
runner-up to exhaustive search, in a domain where exhaustive search costs 3 ms. (ii) The gains are
attributed by the paper's own ablations to *learned context-dependent gating* ($-7.5$ pts to remove)
and *non-linear neural memory* ($-6.0$ pts to remove) — both discarded by the port. (iii) The one
training-free variant has **no numbers at all**, and the $\bm u_t=\bm q_t$ ablation row is a `00.0`
placeholder.

**Adjudication: Skeptic.** Architectural principle does not transfer when the mechanism carrying the
gains is removed. Porting the *shape* of a method while deleting its *substance* is cargo-culting.

## Round 2 — "Caching adds expressiveness (v1 §3.5)"

**Advocate.** The proposition is formally correct: query-dependent gates over per-checkpoint
precondition masks realize a piecewise-linear map whose cell count grows multiplicatively; no single
linear operator matches it.

**Skeptic.** Correct and irrelevant. §4.2's counter-construction reproduces v1's boxed score
bit-identically as a flat `GROUP BY` over $(\sigma,i)$ rows. Caching contributes nothing; the epoch
index is a *column*. In the paper the argument works because state size is bounded — the entire
premise of the abstract. SQLite rows are unbounded.

**Adjudication: Skeptic, decisively.** This is the review's central finding. v1's keystone derivation
proves a true theorem about non-linear scoring and misattributes it to caching.

## Round 3 — "But mem2skills really does lose old skills"

**Advocate.** 1 544 of 1 640 skills are retired and only 1 is active. Old competence is plainly
unreachable. That is the forgetting curve v1 set out to fix.

**Skeptic.** The *diagnosis* is right and the *mechanism* is wrong. Retirement is a metadata update;
every row and a full `skill_transitions` audit trail survive (§2 ★1). Unreachability comes from
`WHERE state='active'` in the read path — one predicate. And the deeper issue is that 94 % retirement
with 1 survivor is a **policy defect in `updater.py`**, not a capacity limit. Adding 7 tables to
re-expose rows you already have, while leaving the policy that retired them untouched, treats the
symptom.

**Adjudication: both, and this is the productive synthesis.** The Advocate correctly identified a real
failure. The Skeptic correctly identified that its cause is upstream and its fix is small. **This
reframing is what v1 was groping toward and is worth keeping.**

## Round 4 — "Routing is needed for scale and context budget"

**Advocate.** Context windows are finite. Something must select a subset.

**Skeptic.** Agreed on the *problem*, wrong on the *solution*. Budgeted selection is a real need —
and it is **budgeted diverse selection**, for which MMR (Carbonell & Goldstein,
[SIGIR'98](https://dl.acm.org/doi/10.1145/290941.291025)) is the standard answer *and already exists
in this codebase* at `curator.py:49`. Top-$k$-per-epoch is a worse solution to a problem MMR solves,
and it is the one place v1's epochs actively hurt: pruning epochs discards candidates MMR could have
chosen. Latency, meanwhile, is a non-problem (§3.1).

**Adjudication: Skeptic.** Keep the budget; discard the router. Reuse `mmr_select`.

## Round 5 — "The design is flag-gated and phased, so the risk is low"

**Advocate.** Everything defaults off; Phase 2 is independently shippable; rollback is one config line.

**Skeptic.** Flag-gating bounds *behavioral* risk, not *cost*. v1 adds 20 modules to a 43-module
package — a 47 % increase for one feature — plus 8 evaluation suites whose headline metrics are
**unmeasurable on the real data** ($\Delta=10^4$ over 760 episodes; $m=256$ against 1 active skill;
an AUFC "age" axis spanning 4 days). And several phases rest on seams that do not exist: no
query-time skill retrieval (★2), no usable ISF table (#6), `anti_unify` cannot blend skills (#4),
`DriftMonitor` is dead (#5), RLVR is not a gate (★3). Phase 1 would begin by *building* what Phase 0
assumed.

**Adjudication: Skeptic.** Low behavioral risk, high and poorly-estimated engineering cost, against
benefits that cannot be measured on the available data.

## 6.1 Where the Advocate won

Three things survive and are carried into §7:

1. **The failure is real** (Round 3) — 1 active skill out of 1 640 is a genuine defect.
2. **The token budget is a real constraint** (Round 4) — selection must be budgeted.
3. **Write-side near-duplicate suppression is sound** (v1 M5) — though it is duplicate detection, not
   "Titans surprise."

---

# Part 7 — Converged recommendation: R0–R5

Total: **~400 LOC, 2 columns, 1 FTS5 virtual table, 0 new dependencies.** Compare v1: 20 modules,
7 tables, 8 eval suites.

Ordered by value/cost. **R0 and R2 are the ones that matter; R0 may make the rest unnecessary.**

| ID | Change | Cost | Fixes |
|---|---|---|---|
| **R0** | Diagnose the 94 %-retirement / 1-active policy defect | investigation | the actual bug |
| **R1** | Make archived skills queryable (`valid_from`/`valid_to`, drop the `active`-only filter from reads) | ~20 LOC | v1's M1, entirely |
| **R2** | Build the missing query-time skill retrieval: `skills_fts` + BM25 + recency + usage | ~150 LOC, 1 table | v1's Parts III–VI |
| **R3** | Usage feedback: hit count, last-used, success — retire by *non-use*, not by age | ~60 LOC, 2 columns | v1's M8, honestly |
| **R4** | Budget the result set with the existing `mmr_select` | ~40 LOC | v1's M4/SSC |
| **R5** | Let the in-loop LLM do query expansion and reranking | ~80 LOC | v1's M2 gating |

## 7.1 R0 — Diagnose before designing *(prerequisite, not optional)*

`1 640` synthesized, `1` active. Before any feature work, determine which mechanism is responsible:

- `_enforce_max_skills` (`updater.py:367`) — what is the bound, and is it being hit?
- `_compute_decay_tiers` (`updater.py:296`) — how fast does `fresh → stale`, and does the 4-day data
  span mean everything decayed at once?
- `updater.py:341` retires `state='active' AND tier='stale'` — is this the mass-retirement path?
- `synthesizer.py:323-331` gates promotion on active count and minimum score — is promotion starved?

**A single misconfigured threshold could explain the entire observed "forgetting curve."** If so, R1–R5
are optional and v1 was 2 951 lines of response to a config bug. This must be answered first.

## 7.2 R1 — Archived skills become queryable

Retirement already preserves rows (§2 ★1). Make them *reachable* by replacing state-filtering in the
read path with temporal validity — the standard bitemporal / SCD-Type-2 pattern:

```sql
ALTER TABLE skills ADD COLUMN valid_from TEXT;   -- = promoted_at
ALTER TABLE skills ADD COLUMN valid_to   TEXT;   -- = retired_at, NULL if live
```

Reads then filter `valid_to IS NULL OR valid_to > :as_of` instead of `state='active'`. No CHECK
constraint to widen (§2 #7), so **no migration risk**. This delivers all of v1's M1 — demotion,
resurrection, time-travel — in one predicate.

## 7.3 R2 — The retrieval path that does not exist

This is the genuinely new capability, and the honest reading of what v1 was reaching for. Today
nothing can answer *"which of my skills is relevant to this task?"* (§2 ★2).

Add `skills_fts` mirroring the existing `patterns_fts` / `tool_uses_fts` triggers, then rank with a
four-term score in the Generative-Agents / Li & Croft family:

$$
\boxed{\;
\mathrm{score}(\sigma\mid q)\;=\;
\underbrace{\mathrm{bm25}(q,\sigma)}_{\text{FTS5, free, in C}}
\;+\;\lambda_r\,e^{-\Delta_\sigma/h}
\;+\;\lambda_u\,\log\!\big(1+\mathrm{uses}_\sigma\big)
\;+\;\lambda_v\,\nu_\sigma
\;}
$$

$\Delta_\sigma$ = days since last use; $h$ = half-life; $\nu_\sigma$ = existing `skills.score`.
Defaults $\lambda_r{=}\lambda_u{=}\lambda_v{=}1$, following Generative Agents' unweighted sum — and
**tuning these three scalars spans strictly more of the useful hypothesis space than v1's $\tau$**,
because per §5.1 v1's epoch gate *is* a recency prior with fewer degrees of freedom.

```
════════════════════════════════════════════════════════════════════════════════
 Algorithm R2  RECALLSKILLS — query-time skill retrieval
════════════════════════════════════════════════════════════════════════════════
 Require: query text q; budget B tokens; as_of timestamp T; weights lambda_*
 Ensure:  ordered skill list S with TOKENS(S) <= B
────────────────────────────────────────────────────────────────────────────────
  1: C <- SELECT skill_id, bm25(skills_fts) AS b FROM skills_fts
          WHERE skills_fts MATCH :q  ORDER BY b  LIMIT 200        ▷ C-speed, ~1 ms
  2: C <- filter C to rows with valid_to IS NULL OR valid_to > T   ▷ R1
  3: if |C| = 0 then                                              ▷ lexical miss
  4:     C <- ALL skills valid at T                               ▷ 1.9 ms at 1k (measured)
  5: for each sigma in C do
  6:     s[sigma] <- b + lambda_r*exp(-age_days/h)
                       + lambda_u*log(1+uses) + lambda_v*score
  7: P <- sort C by s descending
  8: return MMRSELECT(P, budget=B, lam=0.65)                      ▷ curator.py:49, reused
────────────────────────────────────────────────────────────────────────────────
 Cost: ~1 ms typical (line 1), 1.9 ms worst case at 1k skills (line 4, measured
 §3.1). No epochs, no gates, no routing, no new tables beyond skills_fts.
 Line 4 is the important one: because exhaustive fallback is affordable, this
 achieves recall = 1 where any pruning router achieves recall < 1.
════════════════════════════════════════════════════════════════════════════════
```

Line 4 is the design's whole argument against v1: **when exhaustive is affordable, prefer exact.**

## 7.4 R3 — Usage feedback: retire by non-use, not by age

```sql
ALTER TABLE skills ADD COLUMN use_count  INTEGER NOT NULL DEFAULT 0;
ALTER TABLE skills ADD COLUMN last_used  TEXT;
```

Increment on observed invocation (detectable in extracted sessions — the `Stop` hook already runs
`m2s extract`). Then change `_compute_decay_tiers` (`updater.py:296`) to decay on **time since last
*use*** rather than time since last *refresh*.

This is what Voyager, ExpeL, and AWM effectively exploit, and it is far more discriminative than any
time-bucket centroid: a skill used twice last week is relevant in a way no epoch membership captures.
It also likely addresses R0 directly — age-based decay over a 4-day corpus plausibly retired
everything at once.

## 7.5 R4 — Budgeted diverse selection

Reuse `curator.mmr_select` (`curator.py:49`), already implemented and tested, wrapped in the
budget-monotone renderer from v1 Alg 16 (which was sound and is the one piece of v1 worth
transplanting verbatim). MMR over the *full* candidate set strictly dominates top-$k$-per-epoch,
which can only remove candidates MMR would have considered (§6 Round 4).

## 7.6 R5 — Use the LLM you are already running

The tool executes *inside* an LLM agent. Two free capabilities v1's no-dependency constraint obscured:

- **Query expansion (HyDE, [2212.10496](https://arxiv.org/abs/2212.10496)).** Have the agent draft a
  hypothetical skill document for the task, then BM25-search *that*. Fixes lexical mismatch — the
  actual weakness of keyword retrieval, and the thing v1's ISF cosine was trying and failing to fix
  (§4.3).
- **Listwise reranking (RankGPT, [2304.09542](https://arxiv.org/abs/2304.09542)).** Rerank R2's top
  ~20 with one prompt. Zero-shot LLM listwise reranking beats supervised rerankers, and it strictly
  dominates any hand-rolled TF-IDF gate.

> **This reframes the "no new dependencies" constraint.** It is defensible — but only if the in-loop
> LLM is used as the semantic engine. v1 honored the letter of the constraint (no numpy) while
> hand-building a weak substitute for semantics in pure Python. That was self-imposed harm.

## 7.7 Carried over from v1

| v1 element | Kept as |
|---|---|
| M5 surprise-gated write admission | **Near-duplicate suppression** by Jaccard threshold using the existing `updater._jaccard_similarity` (`updater.py:712`). ~15 LOC. Drop the Titans framing — it is shingling (Broder), not momentum. |
| Alg 16 `RENDERCONTEXT` | Verbatim. Budget monotonicity is a genuinely useful property. |
| §6.3 `as_of` time-travel | Verbatim, and now trivial — it is R1's `valid_to` predicate. |
| N-2 Obsidian export | Yes, but of *skills and their lineage*, not epochs. Independently valuable; `ObsidianVaultExporter.sync_to_files` (`obsidian.py:442`) already exists. |
| N-1 drift monitoring | Wire up the **dead** `DriftMonitor` (`curator.py:108`) to the `drift_kpis` table that already exists and is never written. Monitor *skill success rate*, not gate entropy — there are no gates. |
| `UserPromptSubmit` hook | Yes — this was v1's best idea. It just injects R2's output instead of gated epochs. Must be built (§2 #13); copy the fail-open discipline of `on-session-end.sh`. |

---

# Part 8 — Revised evaluation plan

v1 proposed eight evaluation suites (E1–E8). Six of them cannot be computed on the data that
exists. This is not a scheduling problem — the quantities they require are undefined at this
corpus size, or they measure the behaviour of components whose premises §2 refuted.

## 8.0 Why v1's suites fail

| v1 suite | Requires | Actual | Verdict |
|---|---|---|---|
| E1 Skill Retrieval Surprisal / PPL | A retrieval distribution over skills | No retrieval path exists (★2). Also not scale-invariant (§4.4). | **Unmeasurable as specified** |
| E2 SIAH tiers a/b/c | Haystacks of $\Delta = 10^3$–$10^4$ interleaved sessions | 538 sessions total, 4-day span | **Unmeasurable** — off by 1–2 orders of magnitude |
| E3 MQSR | $m = 256$ concurrent query streams | Single-user, single-stream, local | **Unmeasurable** |
| E4 ★ forgetting curve / AUFC | Skills that were *lost* and can be *recovered* | Retirement is archival (★1); nothing is lost, so the curve is flat by construction | **Vacuous** |
| E5 TCR + OSC@k | Gate outputs to correlate | No gates | **Unmeasurable** |
| E6 efficiency $\lambda_{95} < 150$ ms | A latency budget under pressure | Measured 37.34 ms at 20 k skills, flat exhaustive scan (§3.1) | **Already passed without the feature** |
| E7 8-rung ablation ladder | The 7 components the ladder ablates | 3 of the 7 are refuted; rung 6 was pre-declared null | **Retire** |
| E8 safety gates | RLVR as a pass/fail gate on blended skills | RLVR cannot fail for non-shell skills (★3) | **Not a gate** |

## 8.1 The prerequisite: R0 is the first measurement

Before any retrieval metric is meaningful, the corpus must contain more than one usable skill.
Current state (§3.2, live DB): **1 640 skills — 1 544 retired, 95 staged, 1 active.**

R0's instrumentation is therefore evaluation step zero, and its exit criterion is a *distribution*,
not a score:

| Quantity | Query | Target after R0 |
|---|---|---|
| State histogram | `SELECT state, COUNT(*) FROM skills GROUP BY state` | active $\ge$ 50; retired fraction $< 0.5$ |
| Retirement cause | Attribute each `retired_at` to `_compute_decay_tiers` (`updater.py:296`), the `tier='stale'` sweep (`:341`), or `_enforce_max_skills` (`:367`) | Every retirement attributable to exactly one cause |
| Staging dwell time | $\text{median}(t_{\text{now}} - \texttt{created\_at})$ over `state='staged'` | Bounded, and promotion actually fires |
| Tier transition matrix | Counts of (tier$_{t}$, tier$_{t+1}$) per run | No absorbing state other than `retired` |

> **Falsifier for R0.** If the histogram after the fix is still $\ge 90\%$ retired, the defect is in
> synthesis quality, not promotion policy, and R1–R5 should be deferred. This is a real stopping
> condition, not a formality.

## 8.2 The primary metric: recall@k against provenance oracles

The only ground truth available without human labelling is **provenance**: each skill row records
the episodes it was synthesized from, and each episode records its session and tool sequence. That
gives a free relevance judgement.

Construct the query set $Q$ by sampling held-out episodes. For episode $e$ with tool sequence
$\tau_e$ and originating session text $c_e$:

$$
q_e = \text{tokens}(c_e), \qquad
\mathcal{R}_e = \{\sigma : \tau_\sigma \sqsubseteq \tau_e \}
$$

where $\sqsubseteq$ is subsequence containment — a skill is *relevant* to an episode if the skill's
tool skeleton occurs in that episode's trace. `anti_unify._lcs_indices` (`anti_unify.py:50`) already
computes exactly this and can be reused, so no new matching code is needed.

$$
\text{recall@}k = \frac{1}{|Q|}\sum_{e \in Q}
\frac{\bigl|\,\text{top}_k(q_e) \cap \mathcal{R}_e\,\bigr|}{\min(k, |\mathcal{R}_e|)}
$$

$$
\text{nDCG@}k = \frac{1}{|Q|}\sum_{e \in Q} \frac{1}{Z_e}
\sum_{i=1}^{k} \frac{\mathbb{1}[\sigma_i \in \mathcal{R}_e]}{\log_2(i+1)}
$$

**Held-out discipline.** Skills synthesized *from* $e$ must be excluded from the index when $e$ is
the query, otherwise recall is trivially 1.0. Split by session, not by episode: all episodes of a
session go to the same side. With 538 sessions, use 5-fold grouped CV.

**Honest limitation.** This oracle rewards *lexical-structural* recall of skills whose tool skeleton
matches. It cannot measure whether the skill was *useful* to the agent. It is a necessary condition,
not a sufficient one, and should be reported as such.

## 8.3 The A/B that actually decides R2

R2 proposes the four-term score

$$
\text{score}(\sigma \mid q) = \text{bm25}(q,\sigma) + \lambda_r e^{-\Delta_\sigma / h}
+ \lambda_u \log(1 + u_\sigma) + \lambda_v \nu_\sigma .
$$

Each term must earn its place. Run a leave-one-term-out ablation, all against the same folds:

| Arm | Score | Tests |
|---|---|---|
| A0 | Random ordering | Sanity floor |
| A1 | `bm25` only (FTS5 `ORDER BY rank`) | **The baseline that must be beaten.** Requires only `skills_fts`. |
| A2 | A1 $+\ \lambda_r e^{-\Delta/h}$ | Does recency help? (Li & Croft CIKM'03 says yes for news; unknown for skills) |
| A3 | A1 $+\ \lambda_u \log(1+u)$ | Does usage-frequency help? Requires R3 |
| A4 | A1 $+\ \lambda_v \nu$ | Does verification score help? |
| A5 | Full four-term | Does the combination beat every subset? |
| A6 | A5 $+$ MMR ($\lambda = 0.65$, `curator.mmr_select`) | Does diversification help at $k=5$? |
| A7 | A5 $+$ RankGPT listwise rerank of top-20 | Upper bound from the in-loop LLM |

**Pre-registered decision rule.** A term is kept only if removing it costs
$\ge 0.02$ absolute nDCG@5 with a paired bootstrap 95% CI excluding 0 (10 000 resamples over
sessions). Otherwise the term is dropped and its column is not added. **If A1 is within 0.02 of A5,
ship A1 and delete R2's scoring code** — one FTS5 table and `ORDER BY rank`.

This is the single most important experiment in the plan, and it is cheap: no new dependencies, and
`search_tool_uses` (`queries.py:11`) is already the template for the A1 arm.

## 8.4 Latency: a regression guard, not a research question

Already measured (§3.1): pure-Python exhaustive cosine is 1.87 ms at 1 k skills and 37.34 ms at
20 k. FTS5 will be faster. Retrieval is 0.05–1 % of end-to-end turn latency.

So latency becomes a **CI assertion**, not an evaluation suite:

$$
\lambda_{95}\bigl(\texttt{recall}(q, k{=}5)\bigr) < 50\ \text{ms at } |\Sigma| = 20\,000
$$

One `pytest` test, seeded synthetic corpus, `time.perf_counter`. If it ever fails, *that* is the
signal to revisit routing — see the Appendix.

## 8.5 R5 (HyDE / rerank) evaluation

R5 introduces the in-loop LLM, so it needs its own guard rails:

| Metric | Definition | Threshold |
|---|---|---|
| Marginal nDCG@5 | $\text{nDCG}_{A7} - \text{nDCG}_{A5}$ | $\ge 0.05$ to justify an extra LLM call |
| Added latency | $\lambda_{95}$ of the rerank call | $< 800$ ms, and the call must be skippable |
| Fail-open rate | Fraction of turns where the LLM call errors and retrieval still returns | $= 1.0$ (must never block a turn) |
| Determinism | Same query, same corpus, 5 repeats — Kendall's $\tau$ of orderings | Report it; LLM reranking is stochastic and that is a real cost |

## 8.6 What is deliberately not measured

| Not measured | Why |
|---|---|
| Perplexity of anything | mem2skills has no language model of its own. v1's E1 borrowed the paper's metric without the paper's object. |
| Gate entropy / router load balance | No router (★2, §2). N-1's entropy monitor is repurposed to skill success rate (§7.7). |
| Epoch-count scaling curves | No epochs. §4.2 showed the epoch axis is a `GROUP BY` column, not a capacity dimension. |
| Recovery of retired skills | Retirement is archival (★1). `SELECT ... WHERE state='retired'` is 100 % recovery, trivially. |
| Long-context needle retrieval | Off by 1–2 orders of magnitude at 538 sessions (§8.0, E2). Revisit if the Appendix's threshold is crossed. |

## 8.7 Reporting format

One table, six rows (A1–A6 plus A7 if run), three columns (recall@5, nDCG@5, $\lambda_{95}$), with
paired-bootstrap CIs and the fold-level scatter in an appendix. No composite indices, no invented
acronyms. If the result is "A1 wins," report that as the headline.

---

# Part 9 — Disposition of every v1 component

Nothing from v1 is discarded silently. Every element gets a verdict and a reason. Verdicts:

- **KEEP** — survives review unchanged.
- **KEEP-RENAMED** — the mechanism is sound; the Memory-Caching framing is not. Ship the mechanism under its ordinary name.
- **DROP/premise** — rests on a codebase or paper claim that §1–§4 refuted.
- **DROP/scale** — correct in principle, but optimizes a 3 ms operation (§3.1, §8.4).
- **DROP/unmeasurable** — cannot be evaluated on 538 sessions / 4 days (§8.0).

## 9.1 Algorithms 1–17

| # | Name | Verdict | Reason |
|---|---|---|---|
| 1 | `MC-FORWARD` | **KEEP as exposition** | Faithful transcription of the paper's Eqs. 9–10. Belongs in a literature note, not in `src/`. |
| 2 | `MEMORYSOUP` | **KEEP as exposition** | Faithful to Eqs. 14–15. Not portable: skills have no parameter space to average in (§5.3). |
| 3 | `SPARSESELECTIVECACHING` | **KEEP as exposition** | Faithful to Eqs. 16–17. Also the paper's *weakest* retrieval variant (36.27, §1.1) — v1 mis-ordered it above Soup. |
| 4 | `SEGMENTATIONSCHEDULE` | **KEEP as exposition** | Complexity result $O(pL^2/C)$ vs $O(pL\log L)$ is correct and correctly derived. |
| 5 | `POST-TRAININGMC` | **KEEP as exposition** | This was the port's sole empirical anchor and the paper reports **no numbers** for it (§1.1). Cannot be cited as evidence. |
| 6 | `SEALEPOCH` | **DROP/premise** | Epochs are a `GROUP BY` column, not a capacity mechanism (§4.2). |
| 7 | `RESURRECT` | **DROP/premise** | ★1: retirement is `UPDATE skills SET state='retired'` (`updater.py:119,201,360,400,564`). Resurrection is `SET state='active'` — one statement, no algorithm. |
| 8 | `CALIBRATEGATETEMPERATURE` | **DROP/premise** | No gates (★2). Also §4.3: v1's own derivation argues *against* small $\tau$. |
| 9 | `SKILLSOUP` | **DROP/premise** | ★3 — RLVR cannot fail for non-shell skills (`verifier_rlvr.py:37`), so blending has no safety net. No linear mode connectivity for symbolic artifacts (§5.3). |
| 10 | `SSCSELECT` | **DROP/scale** | Top-$k$ routing over 20 k rows saves ~35 ms of a ~5 s turn. |
| 11 | `SURPRISEADMIT` | **KEEP-RENAMED** | → **near-duplicate suppression** via `updater._jaccard_similarity` (`updater.py:712`), ~15 LOC. It is shingling, not Titans momentum. |
| 12 | `GRSMAINTAIN` | **DROP/premise** | Geometric recency segmentation of an axis that does not exist. R1's `valid_from`/`valid_to` gives time-travel directly. |
| 13 | `RESIDUALSYNTHESIZE` | **DROP/premise** | "Learn only what the cache misses" presupposes a cache-hit signal. There is no retrieval path to produce one (★2). |
| 14 | `RECALL` | **KEEP-RENAMED** | → **Algorithm R2 `RECALLSKILLS`** (§7.3). The *need* for a query-time read path is v1's single most valuable finding; the epoch-gated implementation is not. |
| 15 | `BUILDQUERYVECTOR` | **DROP/premise** | Hand-rolled ISF cosine in pure Python (§4.3). Replaced by FTS5 BM25, which already exists (`queries.py:11`), plus optional HyDE (§7.6). |
| 16 | `RENDERCONTEXT` | **KEEP** | Verbatim. Budget monotonicity is a real, testable property and is independent of everything refuted. |
| 17 | `GATEENTROPYMONITOR` | **KEEP-RENAMED** | → wire the dead `DriftMonitor` (`curator.py:108`) to the never-written `drift_kpis` table; monitor **skill success rate**, not gate entropy. |

## 9.2 Methods M1–M9

| # | Method | Verdict | Reason |
|---|---|---|---|
| M1 | Skill Memory Checkpoints — retirement as demotion | **DROP/premise** | ★1. Already true in the code. v1 proposed 3 tables to achieve a property the schema has by default (`schema.py:447-459`, no CHECK constraint on `state`). |
| M2 | ISF-gated epoch routing | **DROP/premise** | The keystone. Refuted by counter-construction in §4.2: the boxed score is bit-identical to a flat `GROUP BY skill_id`. |
| M3 | Symbolic Skill Soup | **DROP/premise** | §5.3 — anti-unification is *not* parameter averaging. `anti_unify` (`anti_unify.py:92`) returns `None` on failure; averaging never does. The analogy inverts the operator's semantics. |
| M4 | Context-budget-derived top-$k$ | **KEEP-RENAMED** | → the $k$ argument of `recall()` plus Alg 16. The insight "the context window is the budget" is right; deriving it from accelerator-memory analogy adds nothing. |
| M5 | Surprise-gated write admission | **KEEP-RENAMED** | See Alg 11. |
| M6 | Bi-axial cache grid (time × project) with factorized gates | **DROP/premise** | Two `WHERE` predicates presented as a factorized gate product. `project` is already a column. |
| M7 | Geometric Recency Segmentation | **DROP/premise** | See Alg 12. Note also that `segment_session` (`segmenter.py:137`) is **event-based, not temporal** — v1 assumed otherwise. |
| M8 | Verified-utility attentional bias | **KEEP-RENAMED** | → the $\lambda_v \nu_\sigma$ term of R2's score (§7.3), subject to the §8.3 ablation. Drop "attentional." |
| M9 | Residual Synthesis | **DROP/premise** | See Alg 13. |

## 9.3 Novel integrations N-1 … N-6

| # | Integration | Verdict | Reason |
|---|---|---|---|
| N-1 | Gate entropy as drift signal | **KEEP-RENAMED** | → skill-success-rate drift on the existing `drift_kpis` table. Genuinely valuable: it activates ~100 lines of already-written dead code. |
| N-2 | Obsidian knowledge-graph export | **KEEP** | Independently valuable and independently true. `ObsidianVaultExporter.sync_to_files` (`obsidian.py:442`) exists; export skills and lineage rather than epochs. |
| N-3 | Cache-conditioned MMR | **KEEP-RENAMED** | → **query-conditioned MMR** = R4. `curator.mmr_select(pool, k=20, lam=0.65, min_diversity_tau=0.30)` (`curator.py:49`) already exists; it needs a query argument, not a cache. Arm A6 in §8.3. |
| N-4 | FTS5 as the free first-stage router | **KEEP-RENAMED** | → **FTS5 as the retriever**, i.e. R2's `skills_fts`. v1 had this right and then buried it under a hand-rolled second stage. Arm A1 in §8.3 — and A1 may well win outright. |
| N-5 | Speculative checkpoint prefetch | **DROP/scale** | Prefetching a 1.87 ms query. |
| N-6 | The §4.1 equivalence as the argument for the design | **DROP/premise** | The paper's Eqs. 21–24 establish equivalence between *hybrid attention* and *memory caching* in a bounded-state RNN. SQLite rows are unbounded, so the antecedent fails and the equivalence transfers nothing (§4.2). |

## 9.4 Evaluation suites E1–E8

Dispositions given in §8.0. Summary: **E1 unmeasurable-as-specified** (also carries a scale-invariance
bug, §4.4), **E2/E3/E5 unmeasurable**, **E4 vacuous**, **E6 already passed without the feature**,
**E7 retire**, **E8 not a gate**. Replaced by §8.1–§8.5: R0 diagnostics, provenance-oracle
recall@$k$/nDCG@$k$, the A0–A7 ablation with a pre-registered $\ge 0.02$ nDCG rule, one latency CI
assertion, and R5's fail-open guards.

## 9.5 Deployment phases 0–5

| v1 phase | Verdict | Replacement |
|---|---|---|
| Phase 0 — schema + feature flag | **KEEP-RENAMED** | Still needed, but for 2 columns + 1 FTS5 table, not 8 tables. One migration, `SCHEMA_VERSION 4 → 5` (`schema.py:14`), following the existing ladder at `schema.py:334-340`. Note v1 planned a *conditional* migration; the existing `_migrate_v3_to_v4` is called **unconditionally** (`schema.py:574`) — match the established pattern. |
| Phase 1 — epoch sealing | **DROP/premise** | M2. |
| Phase 2 — gate + recall | **KEEP-RENAMED** | → R2 only. Recall stays, gate goes. |
| Phase 3 — soup + resurrection | **DROP/premise** | M3, Alg 7. |
| Phase 4 — evaluation harness | **KEEP-RENAMED** | → §8. The harness is real work and should be built *before* R2's extra scoring terms, so A1 can be measured first. |
| Phase 5 — hooks + MCP surface | **KEEP-RENAMED** | → one `UserPromptSubmit` hook + one MCP tool (`m2s_recall`), not seven CLI subcommands and four MCP entry points. Follow `mcp_server.py:59` flat-module style and the fail-open `flock`/cooldown discipline of `on-session-end.sh`. |

The exit/rollback table structure from v1 §8.1–§8.5 is good practice and should be reused verbatim
for R0–R5.

## 9.6 Proposed schema — all eight `mc_*` tables

| v1 table | Verdict | Reason |
|---|---|---|
| `mc_epochs` | **DROP** | §4.2 — epoch is a column, not an entity. |
| `mc_checkpoints` | **DROP** | ★1 — `skills.retired_at` already is the checkpoint marker. |
| `mc_checkpoint_skills` | **DROP** | Join table for a dropped entity. |
| `mc_descriptors` | **DROP** | Stores ISF vectors for the refuted gate. `memory_entries.embedding_vector` already exists and is never read or written — adding a *second* unused vector column would be the second instance of the same mistake. |
| `mc_soups` | **DROP** | M3. |
| `mc_surprise` | **DROP** | Alg 11 needs no table; suppression is a synthesis-time decision. |
| `mc_recalls` | **KEEP-RENAMED** | → R3's `skills.use_count` / `skills.last_used` (2 columns). A full log table is justified only if §8.3 shows the $\lambda_u$ term earns its place. |
| `mc_eval_runs` | **KEEP-RENAMED** | → reuse the existing `drift_kpis` table (currently never written) plus a plain JSONL artifact per eval run. No new table. |

**Net schema delta:** `+2` columns on `skills`, `+1` FTS5 virtual table (`skills_fts`, mirroring the
existing `patterns_fts` / `tool_uses_fts` pattern), `+2` validity columns for R1. Versus v1's 8 tables.

## 9.7 Config surface (v1 Appendix B `memcache:` block)

**DROP the entire block.** Rationale: `config.py:90` already carries a dead `"stages"` key that
`cli.py:753` never reads — the project has a demonstrated history of config keys that outlive their
consumers. R0–R5 need at most four knobs, and three of them are provisional pending §8.3:

```yaml
recall:
  enabled: false          # feature flag, default off (Phase 0 discipline)
  k: 5                    # top-k returned to the hook
  lambda_recency: 0.0     # kept at 0 until arm A2 clears the 0.02 nDCG bar
  half_life_days: 14.0    # only read when lambda_recency > 0
```

Every additional weight ($\lambda_u$, $\lambda_v$, MMR $\lambda$, rerank on/off) is added **only if
and when** its arm in §8.3 passes. Default-zero weights mean the shipped default behaviour is
exactly arm A1 — FTS5 BM25 — which is also the arm most likely to win.

## 9.8 Module manifest (v1 Appendix C)

v1 proposed a `memcache/` package of ~20 modules. Verdict: **DROP the package.** The surviving work
is ~400 LOC that belongs in files that already exist:

| Work | Home | Approx. LOC |
|---|---|---|
| `skills_fts` table + migration v4→v5 | `db/schema.py` | 40 |
| `recall_skills()` query | `db/queries.py` (alongside `search_tool_uses`, `queries.py:11`) | 90 |
| `valid_from`/`valid_to` writes | `core/updater.py` | 30 |
| `use_count`/`last_used` bump | `db/queries.py` | 20 |
| Query-conditioned MMR | `core/curator.py` (extend `mmr_select`, `curator.py:49`) | 25 |
| Near-duplicate suppression | `core/synthesizer.py` | 15 |
| `RENDERCONTEXT` | `core/curator.py` | 45 |
| `m2s_recall` MCP tool | `mcp_server.py` | 25 |
| `UserPromptSubmit` hook | `plugin/hooks/` | 30 (shell) |
| Drift wiring | `core/curator.py` + `db/queries.py` | 35 |
| Eval harness | `tests/` + one script | 60 |

No new package, no new dependency, no new top-level namespace. This is the concrete form of the
verdict at the head of this document.

---

# Part 10 — Revised risks and falsification

## 10.1 v1's falsifiers, retired

v1 §10.2 listed ten falsification criteria F1–F10. Six of them test components that no longer exist,
and two of them test the refuted keystone. Retiring them explicitly matters: a plan whose falsifiers
have already fired but were never checked is worse than a plan with no falsifiers.

| v1 falsifier | Status |
|---|---|
| F1 — epoch sealing degrades synthesis quality | **Retired** — no sealing (M2). |
| F2 — gated recall does not beat flat recall | **Already fired, in the negative sense.** §4.2 proves the two are *bit-identical* by construction, so the experiment cannot distinguish them. F2 was untestable, not unfalsified. |
| F3 — cache non-degeneracy fails to hold | **Already fired.** §4.2 is the counter-construction. The proposition is false. |
| F4 — skill soup produces unverifiable skills | **Retired**, and note it could never have fired: ★3 means RLVR cannot fail for non-shell skills (`verifier_rlvr.py:37`), so the detector was blind. |
| F5 — resurrection recovers nothing useful | **Retired** — ★1, nothing was lost. |
| F6 — gate temperature has no stable optimum | **Retired** — no gate. §4.3 additionally shows v1's own derivation argued the opposite of its conclusion. |
| F7 — routing exceeds the 150 ms budget | **Retired** — the *un-routed* baseline is 37.34 ms at 20 k (§3.1). |
| F8 — surprise admission rejects useful skills | **Kept**, as the falsifier for near-duplicate suppression (§9.1, Alg 11). |
| F9 — ablation rung 6 is null | **Retired** — v1 pre-declared it null, which makes it a prediction, not a falsifier. |
| F10 — safety gates block legitimate skills | **Retired** — ★3, not a gate. |

## 10.2 Falsifiers for R0–R5

Each has a pre-registered threshold and a named owner statement. If one fires, the corresponding
recommendation is withdrawn — not patched.

| ID | Claim under test | Falsifier | If it fires |
|---|---|---|---|
| **G0** | The 1 544/1 640 retirement rate is a promotion-policy defect | After R0's fix, retired fraction is still $\ge 0.9$ | Defect is in *synthesis quality*, not policy. Halt R1–R5; open a synthesis investigation instead (§8.1). |
| **G1** | Skills are worth retrieving at query time at all | Arm A0 (random ordering) is within 0.02 nDCG@5 of arm A1 | The corpus has no exploitable signal at this size. Ship nothing beyond R0 and revisit after the corpus grows. |
| **G2** | The four-term score beats BM25 | A1 is within 0.02 nDCG@5 of A5 (paired bootstrap CI includes 0) | **Ship A1.** Delete R2's scoring code, the $\lambda$ config keys, and R3's two columns. This is the *expected* outcome and it is a success, not a failure. |
| **G3** | Recency helps for skills | Arm A2 $-$ A1 $< 0.02$ nDCG@5 | Drop $\lambda_r$ and `half_life_days`. Li & Croft's news-domain result does not transfer (§5.2). |
| **G4** | Usage frequency helps | Arm A3 $-$ A1 $< 0.02$ | Drop R3 entirely (2 columns, 20 LOC). |
| **G5** | Verification score helps | Arm A4 $-$ A1 $< 0.02$ | Drop $\lambda_v$. Note `_default_score` is `coverage * (1 - 0.05(n_params-1))` plus seeded jitter (`verifier_rlvr.py:37`) — a near-constant, so this arm firing is likely. |
| **G6** | Diversification helps at $k = 5$ | Arm A6 $-$ A5 $< 0.02$ | Drop R4. Voorhees SIGIR'85 and Tombros 2002 both document cluster-hypothesis failure; do not assume diversity pays. |
| **G7** | The LLM reranker earns its call | Arm A7 $-$ A5 $< 0.05$ nDCG@5, or $\lambda_{95} > 800$ ms, or fail-open rate $< 1.0$ | Drop R5. Keep the HyDE variant only if it clears the same bar independently. |
| **G8** | Retrieval latency stays negligible | $\lambda_{95} > 50$ ms at $|\Sigma| = 20\,000$ in CI | *Now* the routing literature becomes relevant — see the Appendix. |
| **G9** | Injected skills help the agent, not just the metric | Over $\ge 30$ real sessions with the hook enabled, no measurable change in task completion or turn count versus hook-disabled sessions | The provenance oracle (§8.2) is measuring a lexical proxy, not utility. This is the deepest risk in the plan and the hardest to test; it must be run before the hook is defaulted on. |

## 10.3 Risks of the revised plan

| ID | Risk | Severity | Mitigation |
|---|---|---|---|
| **S1** | **The provenance oracle is circular.** Skills are synthesized from episodes; scoring retrieval of skills against those same episodes rewards the synthesizer's lexical choices. | High | Session-grouped 5-fold CV with held-out exclusion (§8.2), plus G9's real-session check. Report the limitation in the headline, not a footnote. |
| **S2** | **Context pollution.** Injecting 5 skills per turn via `UserPromptSubmit` consumes budget and can crowd out the user's own content. | High | Alg 16's budget monotonicity (KEEP, §9.1); hard token cap; default `enabled: false`; G9 as the gate for defaulting on. |
| **S3** | **Fail-open discipline.** A hook that errors blocks every turn in the session. | High | Copy `on-session-end.sh` exactly: `flock`, cooldown, `|| exit 0`. The existing `test_hook_script_skips_when_m2s_is_unavailable` pattern in `tests/integration/test_plugin_structure.py:91` is the template — add the analogous test for the new hook. |
| **S4** | **R0 is a moving target.** Fixing promotion policy changes the corpus, which invalidates any retrieval measurement taken before it. | Medium | Strict ordering: R0 → freeze corpus snapshot → §8.3. Never interleave. |
| **S5** | **Privacy.** Retrieved skills are injected into prompts, potentially re-surfacing redacted content. | Medium | Route all injected text through `Redactor` (`privacy/redactor.py:18`, `create_redactor` at `:260`) at *render* time, not only at extract time. |
| **S6** | **The FTS5 index drifts from `skills`.** | Low | Triggers, mirroring how `patterns_fts` / `tool_uses_fts` are maintained. One consistency test. |
| **S7** | **This review is wrong.** Four evidence streams (§0) all pointed the same way, but they shared one author. | Medium | Every claim in this document is tagged *[verified]* / *[refuted]* / *[unsupported]* with a `path:line` or paper-section citation, so each can be independently rechecked. §6.1 records where the Advocate won. The Appendix states the conditions under which the port becomes correct. |
| **S8** | **Sunk-cost pressure.** v1 is 2 951 lines of detailed design. | Medium | §9 gives every v1 element an explicit disposition, so the surviving value is captured rather than thrown away with the framing. The paper analysis (Algs 1–5) is kept verbatim as a literature note. |

## 10.4 Limitations of this review

Stated plainly, because the v1 document's chief failure was insufficient scepticism about itself.

1. **Single-corpus.** All measurements come from one local database: 538 sessions, 760 episodes, 1 640 skills, 4-day span. A multi-month, multi-project corpus could invert the scale argument (§3.1) — that is exactly what the Appendix threshold is for.
2. **No implementation.** R0–R5 are unbuilt. The LOC estimates in §9.8 are estimates. The §8.3 ablation has not been run, so G1–G7 are open.
3. **The paper is not disputed.** §1 verified the paper's authenticity and internal consistency; it did **not** attempt to reproduce it. The claim here is narrow: MC is sound for bounded-state RNNs and does not transfer to unbounded SQLite rows. If the paper's results are wrong, that does not change this conclusion; if the *transfer* is somehow valid despite §4.2's counter-construction, the argument in §4.2 is where to attack it.
4. **G9 is unresolved and central.** Whether injected skills actually help the agent is not answered by any metric in §8. The provenance oracle is a necessary-condition proxy. Anyone reading this document as a licence to ship the hook by default has read it wrong.
5. **Adversarial framing may have overcorrected.** §6 was structured as a debate specifically to guard against this, and §6.1 records three items where the Advocate prevailed — the need for a read path (Alg 14), the FTS5 insight (N-4), and the `UserPromptSubmit` hook. If the Skeptic overreached anywhere, the most likely place is the flat dismissal of embeddings: `memory_entries.embedding_vector` exists, and once *any* vector backend is available, the routing literature is no longer irrelevant.

---

# Appendix — What would revive the port

The Memory Caching port is the wrong answer *now*, for this corpus, at this scale. It is not wrong
in principle. Below are the specific, checkable conditions under which each refutation dissolves. If
all four in the first block hold simultaneously, re-read v1 as a design document rather than as a
proposal — most of its machinery becomes appropriate.

## A.1 Conditions that revive the core argument

| # | Condition | Threshold | Which refutation it dissolves | How to detect |
|---|---|---|---|---|
| **C1** | **State becomes size-bounded.** The retrieval unit is a fixed-capacity object (a compressed summary, a fixed-dimension embedding, a bounded context block) rather than an unbounded set of SQLite rows. | Any hard cap $|h| = d$ independent of $|\Sigma|$ | §4.2 — the counter-construction depends on rows being unbounded. Under a bound, caching genuinely adds capacity, exactly as in the paper. | Design decision, not a measurement. This is the **load-bearing** condition. |
| **C2** | **Exhaustive scan exceeds the latency budget.** | $\lambda_{95} > 50$ ms at the live corpus size — extrapolating from §3.1's 1.87 ms @ 1 k / 37.34 ms @ 20 k, roughly $|\Sigma| \gtrsim 10^5$ for pure Python, higher with FTS5 | §3.1, §8.4 — DROP/scale for Algs 10, N-5 | Falsifier **G8**; it is already a CI assertion. |
| **C3** | **A real similarity function exists.** An embedding backend or a learned gate, not token-set Jaccard (`curator.py:21`, `updater.py:712`). | `memory_entries.embedding_vector` actually written and read | §4.3, §5.3 — routing over a weak similarity measure amplifies noise; routing over a good one does not | Grep for a single read of `embedding_vector`. Today: zero. |
| **C4** | **Retrieval sits on the critical path.** | Retrieval $> 10\%$ of end-to-end turn latency (today: 0.05–1 %) | Makes routing an optimization worth doing rather than a 3 ms micro-benefit | Instrument the hook once it exists. |

## A.2 Conditions that revive individual components

| v1 component | Revived when |
|---|---|
| **M2 ISF-gated epoch routing** | C1 **and** C3. Without C1 the gate is a `GROUP BY`; without C3 it routes on noise. |
| **M3 Symbolic Skill Soup** | Skills acquire a continuous parameter space — e.g. learned prompt prefixes or LoRA-style adapters per skill. Then linear mode connectivity ([2203.05482](https://arxiv.org/abs/2203.05482)) applies literally and Eqs. 14–15 port directly. Symbolic anti-unification will never qualify (§5.3). |
| **Alg 7 `RESURRECT`** | Retirement becomes destructive — i.e. someone adds `DELETE FROM skills` or a hard CHECK constraint that forbids the `retired → active` transition. Today `schema.py:447-459` has **no** CHECK on `skills.state`, so the transition is free. |
| **Alg 10 `SSCSELECT`** | C2. |
| **N-5 prefetch** | C2 **and** a measurable cache-miss cost, which requires the read path (R2) to exist first. |
| **Alg 8 gate temperature calibration** | C3, plus an actual gate to calibrate. |
| **E2 SIAH** | Corpus reaches $\Delta \ge 10^3$ interleaved sessions — roughly $2\times$ today's 538, so this is the *nearest* threshold in this appendix and worth re-checking within months rather than years. |
| **E3 MQSR** | Multi-user or server deployment, $m \gg 1$ concurrent streams. Contradicts the project's local-first stance (`plugin/.codex-plugin/plugin.json`: `"Local processing"`), so this is a product-direction change, not a scale event. |
| **N-6 §4.1 equivalence** | C1. The paper's Eqs. 21–24 are an identity about bounded-state recurrence; the antecedent must hold before the conclusion transfers. |

## A.3 The re-entry procedure

If C1–C4 hold, do not resurrect v1 wholesale. Run this order:

1. Re-verify §2's fifteen codebase premises against the code as it then stands. Eight were false in July 2026; some may have become true.
2. Re-check the paper's Table 3 ordering (GRM 40.50 > Soup 38.43 > SSC 36.27 > Transformer 41.00 for retrieval) and start from **GRM**, not SSC — v1's mis-ordering (§1.1) would otherwise lead to implementing the paper's weakest variant first.
3. Note that even GRM **loses to plain attention** on retrieval (40.50 vs 41.00). Whatever bounded-state design triggers C1 should be compared against a full-scan baseline, which remains the accuracy ceiling.
4. Establish arm A1 (FTS5 BM25) as the baseline *before* adding any routing. If §8.3 has already been run, that number exists; use it.
5. Only then port Algs 1–5, which §9.1 preserved verbatim for exactly this purpose.

## A.4 Standing recommendation

**Ship R0 first and measure.** The live database says 1 544 of 1 640 skills are retired and exactly
one is active. No retrieval architecture — cached, gated, routed, or otherwise — improves a corpus
with one usable item in it. Fix the policy defect, confirm the histogram, freeze a snapshot, run the
A0–A7 ablation, and let G1–G7 decide how much of R2–R5 gets built. The most likely outcome is one
FTS5 table, `ORDER BY rank`, and a fail-open hook — and that outcome should be reported as a win.
