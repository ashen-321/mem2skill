# Memory Caching → mem2skills: Growing Skill Memory for Agentic Continual Self-Learning

**Source paper.** A. Behrouz, Z. Li, Y. Deng, P. Zhong, M. Razaviyayn, V. Mirrokni.
*Memory Caching: RNNs with Growing Memory.* arXiv:2602.24281v1 [cs.LG], 27 Feb 2026 (CC BY 4.0).

**Target codebase.** `mem2skills` v0.4.3-dev — `/opt/dlami/nvme/codes/agents/mem2skill`.

**Status of this document.** Design derivation + integration/deployment plan. No code has been
written. Every code reference is `path:line` against the working tree at the time of writing.

**Honesty note.** The paper's results are for *trained* neural sequence models with learned gate
projections. mem2skills has no gradient training loop (deps are `click`, `pyyaml`, `jinja2` only —
`pyproject.toml:22-26`). The port below therefore keeps the paper's **architecture** (growing
per-segment cached memory + sparse query-conditioned gated read) and replaces **learned** gates with
**statistical** ones, anchored on the paper's own training-free variant (§4.3 "Post-training MC") and
its explicitly-offered alternative gate parameterization $\bm u_t = \bm q_t$ (§3.1). Claims inherited
from the paper are marked *[paper]*; claims that are our derivation are marked *[derived]*; claims
that are conjecture requiring measurement are marked *[conjecture]*. §11 lists falsification criteria.

---

## Table of Contents

- [Part I — Paper Analysis](#part-i--paper-analysis)
- [Part II — Derived Algorithms (Generic)](#part-ii--derived-algorithms-generic)
- [Part III — The Domain Transfer: mem2skills *is* a Fixed-Memory RNN](#part-iii--the-domain-transfer-mem2skills-is-a-fixed-memory-rnn)
- [Part IV — Novel Methods (M1–M9)](#part-iv--novel-methods-m1m9)
- [Part V — Integration Architecture](#part-v--integration-architecture)
- [Part VI — Query Input Functions](#part-vi--query-input-functions)
- [Part VII — Evaluation Functions (Metrics and Benchmarks)](#part-vii--evaluation-functions-metrics-and-benchmarks)
- [Part VIII — Deployment Plan](#part-viii--deployment-plan)
- [Part IX — Novel Integrations Beyond the Core Port](#part-ix--novel-integrations-beyond-the-core-port)
- [Part X — Risks, Limitations, and Falsification](#part-x--risks-limitations-and-falsification)
- [Appendix A — Symbol Table](#appendix-a--symbol-table)
- [Appendix B — Config Reference](#appendix-b--config-reference)
- [Appendix C — File Manifest](#appendix-c--file-manifest)

---

# Part I — Paper Analysis

## 1.1 The problem the paper solves

Two regimes sit at opposite ends of a memory/compute tradeoff:

**Softmax attention** *(Eq. 1)* — associative memory whose capacity grows with sequence length:

$$
\mathbf y_i=\sum_{t=1}^{i}\frac{\exp(\bm q_i^\top \bm k_t)\,\bm v_t}{\sum_{\ell=1}^{i}\exp(\bm q_i^\top \bm k_\ell)}
=\frac{1}{Z_i}\sum_{t=1}^{i}\exp(\bm q_i^\top \bm k_t)\,\bm v_t ,
\qquad Z_i=\sum_{\ell=1}^{i}\exp(\bm q_i^\top\bm k_\ell)
$$

Cost $\mathcal O(L^2)$; KV cache grows as $\mathcal O(L)$. Strong recall.

**Linear attention / RNN** *(Eq. 2)* — fixed-size state $\mathcal M_t$:

$$
\mathcal M_t=\mathcal M_{t-1}+\bm v_t\,\phi(\bm k_t)^\top ,
\qquad
\mathbf y_i=\frac{1}{Z_i}\,\mathcal M_i\,\phi(\bm q_i)
$$

Cost $\mathcal O(L)$, constant state. But capacity is fixed ⇒ forgetting on recall-intensive and
long-context tasks.

**Test-time memorization / Miras view** *(Eq. 3)* — reinterprets the recurrence as in-context
optimization of the memory against an *attentional bias* objective plus a retention regularizer:

$$
\mathcal M_{t+1}=\arg\min_{\mathcal M}\ \underbrace{\mathcal L\big(\mathcal M(\bm k_t);\bm v_t\big)}_{\text{attentional bias}}
\;+\;\underbrace{\texttt{Ret}\big(\mathcal M;\mathcal M_t\big)}_{\text{retention}}
$$

With $\mathcal L=\langle\mathcal M(\bm k_t),\bm v_t\rangle$ and matrix memory, this recovers
unnormalized linear attention. **This equation is the single most important one for our port** — it
says a memory *is* an optimizer state, so "caching memory" = "caching optimizer checkpoints."

## 1.2 The Memory Caching (MC) framework

Split $x\in\mathbb R^{L\times d_{\text{in}}}$ into $N$ segments $S^{(1)},\dots,S^{(N)}$ of lengths
$L^{(1)},\dots,L^{(N)}$, each with its own memory $\mathcal M^{(1)},\dots,\mathcal M^{(N)}$.

**Per-segment recurrence** *(Eq. 4)*:

$$
\bm k_t=x_tW_{\bm k},\quad \bm v_t=x_tW_{\bm v},\quad \bm q_t=x_tW_{\bm q},
\qquad
\mathcal M^{(s)}_t=f\big(\mathcal M^{(s)}_{t-1};\bm k_t,\bm v_t\big),\quad 1\le t\le L^{(s)}
$$

The *final* state of each completed segment is cached: $\big\{\mathcal M^{(i)}_{L^{(i)}}\big\}_{i<s}$.

**General aggregation** *(Eq. 5)*:

$$
\mathbf y_t=\texttt{Agg}\Big(\big\{\mathcal M^{(1)}_{L^{(1)}}(\cdot),\dots,\mathcal M^{(s-1)}_{L^{(s-1)}}(\cdot)\big\};\ \mathcal M^{(s)}_t(\cdot);\ \bm q_t\Big)
$$

Four instantiations of $\texttt{Agg}$ follow.

### 1.2.1 Residual Memory *(Eqs. 6–7)*

$$
\mathbf y_t=\underbrace{\mathcal M^{(s)}_t(\bm q_t)}_{\text{online memory}}
\;+\;\underbrace{\sum_{i=1}^{s-1}\mathcal M^{(i)}_{L^{(i)}}(\bm q_t)}_{\text{cached memories}}
$$

### 1.2.2 Gated Residual Memory (GRM) *(Eqs. 8–10)*

$$
\mathcal M^{(s)}_t=f\big(\mathcal M^{(s)}_{t-1};\bm k_t,\bm v_t\big),
\qquad
\mathbf y_t=\gamma^{(s)}_t\,\mathcal M^{(s)}_t(\bm q_t)+\sum_{i=1}^{s-1}\gamma^{(i)}_t\,\mathcal M^{(i)}_{L^{(i)}}(\bm q_t),
\qquad 0\le\gamma^{(i)}_t\le 1
$$

The gate must be **context-aware**, not merely position-aware. A bare linear projection of $x_t$
would only filter by position; the paper instead scores each segment by its pooled content *(Eq. 10)*:

$$
\gamma^{(i)}_t=\big\langle \bm u_t,\ \texttt{MeanPooling}\big(S^{(i)}\big)\big\rangle,
\qquad \bm u_t=x_tW_{\bm u}
$$

normalized in practice with $\mathrm{softmax}(\cdot)$ over the segment scores
$\{\gamma^{(i)}_t\}_{i=1}^{s}$. The paper explicitly permits $\bm u_t=\bm q_t$ as an alternative
parameterization. Constant $\gamma$ ⇒ GRM degenerates to plain Residual Memory.

**DLA example** *(Eq. 11)*:

$$
\mathcal M^{(s)}_t=\mathcal M^{(s)}_{t-1}-\nabla\big\langle \mathcal M^{(s)}_{t-1}(\bm k_t),\bm v_t\big\rangle,
\qquad
\mathbf y_t=\mathcal M^{(s)}_t(\bm q_t)+\sum_{i=1}^{s-1}\mathcal M^{(i)}_{L^{(i)}}(\bm q_t)
$$

**The linear-collapse identity** *(Eqs. 12–13)* — critical for our design:

$$
\mathcal M^{(s)}_t=\mathcal M^{(s)}_{t-1}+\bm v_t\bm k_t^\top
\qquad\Longrightarrow\qquad
\mathbf y_t=\Big(\mathcal M^{(s)}_t+\sum_{i=1}^{s-1}\mathcal M^{(i)}_{L^{(i)}}\Big)\bm q_t
$$

If the memory read is linear in $\bm q$ **and** gates are constant, all cached matrices can be
pre-summed into one state — the cache is *provably redundant*. Caching only buys capacity when the
read is query-conditioned (gates) or non-linear (deep memory). *[paper]*

### 1.2.3 Memory Soup *(Eqs. 14–15)*

Borrowing model soups (Wortsman et al. 2022), average the memory modules' **parameters** per token
rather than their outputs:

$$
\mathbf y_t=\mathcal M^{*}_t(\bm q_t),
\qquad
\bm\theta_{\mathcal M^{*}_t}:=\Big\{\sum_{i=1}^{s}\gamma^{(i)}_t W^{(i)}_1,\ \dots,\ \sum_{i=1}^{s}\gamma^{(i)}_t W^{(i)}_c\Big\}
$$

with $\gamma^{(i)}_t$ from Eq. 10. For **linear** memory, souping-then-querying $=$
querying-then-ensembling, so Soup $\equiv$ GRM. For **deep / non-linear** memory the two differ:
souping builds a genuinely new, input-dependent retrieval function. *[paper]*

### 1.2.4 Sparse Selective Caching (SSC) *(Eqs. 16–17)*

An MoE-style router scores segments and loads only the winners:

$$
\mathbf r^{(i)}_t=\big\langle \bm u_t,\ \texttt{MeanPooling}(S^{(i)})\big\rangle,\quad \bm u_t=x_tW_{\bm u},
\qquad \texttt{MeanPooling}(S^{(i)})=\sum_{j\in S^{(i)}}\bm k_j
$$

$$
\mathcal R_t=\arg\texttt{Top-}k\big(\{\mathbf r^{(i)}_t\}_{i=1}^{s-1}\big),
\qquad
\mathbf y_t=\gamma^{(s)}_t\mathcal M^{(s)}_t(\bm q_t)+\sum_{i\in\mathcal R_t}\gamma^{(i)}_t\mathcal M^{(i)}_{L^{(i)}}(\bm q_t)
$$

The online memory $\mathcal M^{(s)}_t$ is **always** included. Pooled descriptors are precomputable
and tiny; only the $k$ selected memories are materialized — this is the accelerator-memory saving.
The paper does not specify $k$. *[paper]*

### 1.2.5 Initialization: checkpoints vs. independent compressors *(§3.4)*

- **Checkpoint caching:** $\mathcal M^{(s)}_0(\cdot)=\mathcal M^{(s-1)}_{L^{(s-1)}}(\cdot)$ — the
  optimization view; each segment warm-starts from its predecessor. Cached states are literally
  optimizer checkpoints along one trajectory.
- **Independent compressors:** $\mathcal M^{(s)}_0(\cdot)$ chosen independently of
  $\mathcal M^{(s-1)}_{L^{(s-1)}}$ — the compression view; avoids cross-segment interference.

Both have trade-offs (ablated in §5.6). *[paper]*

## 1.3 Why hybrids work: MC subsumes compressor+attention *(§4.1)*

With segment size 1 and a value-less vector memory *(Eq. 18)*:

$$
\mathcal M^{(t)}_1=\mathcal M^{(t)}_0+\bm k_t=\mathbf b_K+x_t\mathbf W_K
$$

Gated MC then gives *(Eq. 19)*:

$$
\mathbf y_t=\sum_{i=1}^{t}\underbrace{\frac{\exp(\bm u_t^\top\bm k_i)}{\sum_{\ell=1}^{i}\exp(\bm u_t^\top\bm k_\ell)}}_{\gamma^{(i)}_t}\ \underbrace{\big(\mathbf b_K+x_i\mathbf W_K\big)}_{\mathcal M^{(i)}_1}\ \bm q_t
$$

and reparameterizing $\mathcal M^{(i)}_1=\bm v'_i$ *(Eq. 20)*:

$$
\mathbf y_t=\Bigg(\sum_{i=1}^{t}\frac{\exp(\bm u_t^\top\bm k_i)}{\sum_{\ell=1}^{i}\exp(\bm u_t^\top\bm k_\ell)}\ \bm v'_i\Bigg)\otimes\sigma\big(x_t\mathbf W_Q\big)
$$

i.e. **a gated global softmax attention block is recovered.** Further, a *compressor* layer
*(Eqs. 21–22)* with $\bm q_t=\mathds 1$, $\mathbf y_t=\mathcal M_t$, followed by global attention
*(Eqs. 23–24)*:

$$
\bm q^{(\texttt{attn})}_t=\mathbf y_tW^{(\texttt{attn})}_Q,\quad
\bm k^{(\texttt{attn})}_t=\mathbf y_tW^{(\texttt{attn})}_K,\quad
\bm v^{(\texttt{attn})}_t=\mathbf y_tW^{(\texttt{attn})}_V
$$

$$
\bm o_t=\sum_{i=1}^{t}\frac{\exp\big(\bm q^{(\texttt{attn})\top}_t\bm k^{(\texttt{attn})}_i\big)}{\sum_{\ell=1}^{i}\exp\big(\bm q^{(\texttt{attn})\top}_t\bm k^{(\texttt{attn})}_\ell\big)}\ \bm v^{(\texttt{attn})}_i
$$

is equivalent (up to normalization/FFN) to MC with segment size 1 and checkpoint caching. **So
"compress then attend" is a special case of MC at $N=L$.** With $\bm q_t=x_t\mathbf W_Q$ instead of
$\mathds 1$, MC yields "ad-hoc attention": each query constructs its *own* sequence
$\{\mathcal M^{(i)}_{L^{(i)}}(\bm q_t)\}$ to attend over. *[paper]*

**Deep memory** *(Eq. 25)*, 2-layer MLP memory, segment size 1:

$$
\mathcal M^{(t)}_1=\mathcal M^{(t)}_0-\eta_t\nabla\mathcal L\big(\mathcal M^{(t)}_0;\bm k_t,\bm v_t\big)
$$

Each token is now represented by a *tensor* whose retrieved content depends on the query, and
$\mathcal M^{(i)}_0$ is a network encoding general prior knowledge.

## 1.4 Segmentation, capacity, complexity *(§4.2)*

| Quantity | Expression |
|---|---|
| Update (write) cost | $\mathcal O\big(\sum_i L^{(i)}\big)=\mathcal O(L)$ |
| Retrieval per token | $\mathcal O(p\times N)$, $p$ = one memory forward-pass cost |
| Total | $\mathcal O\big(L+p\,N\,L\big)=\mathcal O(NL)$, $1\le N\le L$ |
| Constant segments, $C=L/N\ge 2$ | $\mathcal O\big(p\,L^2/C\big)$ — Transformer-like, smaller constant |
| Logarithmic segments | $N\le\log_2 L$, cost $\mathcal O\big(p\,L\log L\big)$ |
| $N=1$ | plain RNN, $\mathcal O(L)$ |
| $N=L$ | attention-like, $\mathcal O(L^2)$ |

**Logarithmic segmentation** writes $L$ in binary and uses the powers of two at set bits:
$37=(100101)_2\Rightarrow L^{(1)}=32,\ L^{(2)}=4,\ L^{(3)}=1$. Downside: the *largest* segment is the
*oldest*, so distant history gets the coarsest resolution and one memory is overloaded — the paper
observes exactly this failure on NIAH (Log-Linear underperforms "since huge initial segments overload
one memory"). *[paper]* — **We fix this in M7.**

## 1.5 Instantiations *(§4.3)*

**SWLA** (sliding-window linear attention) *(Eqs. 26–27)*, window $c\ge 1$:

$$
\mathcal M_t=\alpha_t\mathcal M_{t-1}+\sum_{i=t-c+1}^{t}\beta^{(t)}_i\bm v_i\bm k_i^\top,
\qquad \mathbf y_t=\mathcal M_t\bm q_t
$$

with MC and $c=2$ *(Eqs. 28–29)*:

$$
\mathcal M^{(s)}_t=\alpha_t\mathcal M^{(s)}_{t-1}+\big(\beta_t\bm v_{t-1}\bm k_{t-1}^\top+\lambda_t\bm v_t\bm k_t^\top\big),
\qquad
\mathbf y_t=\gamma^{(s)}_t\mathcal M^{(s)}_t\bm q_t+\sum_{i=1}^{s-1}\gamma^{(i)}_t\mathcal M^{(i)}_{L^{(i)}}\bm q_t
$$

(SWLA is linear ⇒ GRM $\equiv$ Soup here.)

**DLA** *(Eqs. 30–33)*:

$$
\mathcal M_t=\mathcal M_{t-1}-\eta_t\nabla\mathcal L(\mathcal M_{t-1};\bm k_t,\bm v_t),\quad
\mathcal L=-\big\langle\mathcal M_{t-1}(\bm k_t),\bm v_t\big\rangle,\quad
\mathbf y_t=\mathcal M_t(\bm q_t)
$$

$$
\text{(MC-GRM)}\qquad
\mathcal M^{(s)}_t=\mathcal M^{(s)}_{t-1}-\eta_t\nabla\mathcal L(\mathcal M^{(s)}_{t-1};\bm k_t,\bm v_t),
\qquad
\mathbf y_t=\gamma^{(s)}_t\mathcal M^{(s)}_t(\bm q_t)+\sum_{i=1}^{s-1}\gamma^{(i)}_t\mathcal M^{(i)}_{L^{(i)}}(\bm q_t)
$$

**Titans** *(Eqs. 34–36)* — momentum-based inner optimizer with $\ell_2$ attentional bias:

$$
\mathcal M_t=\alpha_t\mathcal M_{t-1}-\mathcal S_t,
\qquad
\mathcal S_t=\beta_t\mathcal S_{t-1}-\eta_t\nabla\mathcal L(\mathcal M_{t-1};\bm k_t,\bm v_t),
\qquad
\mathbf y_t=\mathcal M_t(\bm q_t)
$$

$$
\mathcal L\big(\mathcal M_{t-1};\bm k_t,\bm v_t\big)=\big\|\mathcal M_{t-1}(\bm k_t)-\bm v_t\big\|_2^2
$$

Here $\alpha_t$ is a forget/decay gate, $\mathcal S_t$ a momentum ("surprise") accumulator, and
$\nabla\mathcal L$ measures how *surprising* $(\bm k_t,\bm v_t)$ is to the current memory. **This
surprise signal is the seed of M5.**

**Log-Linear++** — the paper's improved baseline: log-linear attention (Fenwick-tree segmentation)
recast as MC-GRM with logarithmic segments, fixing positional bias and context-independence.

**Post-training MC** — cache states at inference per segment and decode via a **moving average of
cached memories with no learnable weights**; notably improves length extrapolation. *[paper]*
**This is the variant our port is built on**, since mem2skills cannot train gates.

## 1.6 Empirical facts that constrain the design

From §5 (these are the load-bearing constraints, not decoration):

| Finding | Design consequence |
|---|---|
| All MC variants beat their base RNN; **GRM strongest, then SSC, then Soup** (Table 1: Titans 1.3B avg 56.82 → GRM 58.33, Soup 57.91, SSC 57.58) | Ship GRM as default `mode`; SSC as the scaling mode |
| Constant-size segmentation **beats** Log-Linear++ | Default to constant epochs; log/geometric is opt-in |
| NIAH gains are large (Titans+GRM S-NIAH-3@8K: 42.8 → 69.0) | The win is on **recall of distant items** — so our headline metric must be a recall-vs-age curve |
| In-context retrieval: base 31.75 → GRM 40.50 vs Transformer 41.00 | MC nearly closes the gap to full attention at a fraction of cost |
| Ablation: removing context-dependence 40.5 → **33.0**; removing gating → **32.4**; linear memory degrades | **Query-conditioned gates and non-linear reads are mandatory, not optional** |
| Even plain Residual Memory helps | A no-gate fallback is still a valid ablation rung, not a failure |
| SSC has minimal overhead over base RNN and scales best with context | SSC is the right mode for large lifetimes |

---

# Part II — Derived Algorithms (Generic)

These are direct, implementable renderings of §1.2–§1.5, before any domain transfer. They define the
reference semantics the mem2skills port must satisfy.

```
════════════════════════════════════════════════════════════════════════════
Algorithm 1  MC-GRM: Gated Residual Memory Forward Pass
────────────────────────────────────────────────────────────────────────────
Require: input x ∈ R^{L×d}; segment boundaries B = (L^(1),…,L^(N));
         update rule f(·;k,v); projections W_k, W_v, W_q, W_u;
         init mode ι ∈ {checkpoint, independent}; gate temperature τ
Ensure:  outputs y_1..y_L; cache C = {(M^(i), c^(i))}_{i=1..N}
────────────────────────────────────────────────────────────────────────────
 1: C ← ∅ ;  t_glob ← 0
 2: for s = 1 to N do
 3:     if ι = checkpoint and s > 1 then  M^(s)_0 ← M^(s−1)_{L^(s−1)}
 4:     else                              M^(s)_0 ← INITMEMORY()
 5:     end if
 6:     Σk ← 0                                         ▷ pooled descriptor accum
 7:     for t = 1 to L^(s) do
 8:         t_glob ← t_glob + 1 ;  x_t ← x[t_glob]
 9:         k_t ← x_t W_k ;  v_t ← x_t W_v ;  q_t ← x_t W_q ;  u_t ← x_t W_u
10:         M^(s)_t ← f(M^(s)_{t−1}; k_t, v_t)          ▷ Eq. 4  — write, O(1)
11:         Σk ← Σk + k_t
12:         ▷ ---- gated read over online + all cached memories (Eq. 9) ----
13:         for i = 1 to s−1 do  r^(i) ← ⟨u_t, c^(i)⟩   ▷ Eq. 10
14:         end for
15:         r^(s) ← ⟨u_t, Σk / t⟩
16:         γ ← SOFTMAX( [r^(1),…,r^(s)] / τ )
17:         y_{t_glob} ← γ^(s) · M^(s)_t(q_t)
18:         for i = 1 to s−1 do
19:             y_{t_glob} ← y_{t_glob} + γ^(i) · M^(i)(q_t)
20:         end for
21:     end for
22:     c^(s) ← Σk / L^(s)                              ▷ MeanPooling(S^(s))
23:     C ← C ∪ { ( M^(s)_{L^(s)}, c^(s) ) }            ▷ seal the checkpoint
24: end for
25: return y, C
────────────────────────────────────────────────────────────────────────────
Cost:  writes O(L);  reads O(p·N·L);  total O(L + p·N·L) = O(NL).
Note:  γ constant ⇒ Eq. 7 (Residual). f linear ∧ γ constant ⇒ Eq. 13 collapse.
════════════════════════════════════════════════════════════════════════════
```

```
════════════════════════════════════════════════════════════════════════════
Algorithm 2  Memory Soup Read (Eqs. 14–15)
────────────────────────────────────────────────────────────────────────────
Require: cache C = {(θ^(i), c^(i))}_{i=1..s−1}; online params θ^(s);
         query q_t; gate source u_t; temperature τ
Ensure:  y_t
────────────────────────────────────────────────────────────────────────────
 1: for i = 1 to s do  r^(i) ← ⟨u_t, c^(i)⟩
 2: end for
 3: γ ← SOFTMAX( r / τ )
 4: for each layer index ℓ = 1 to c do                  ▷ parameter-space blend
 5:     W*_ℓ ← Σ_{i=1}^{s} γ^(i) · W^(i)_ℓ
 6: end for
 7: M* ← MEMORYMODULE( {W*_1,…,W*_c} )
 8: y_t ← M*(q_t)                                       ▷ ONE forward pass
 9: return y_t
────────────────────────────────────────────────────────────────────────────
Cost:  O(Σ_ℓ |W_ℓ| · s) blend + O(p) read  — vs GRM's O(p·s) reads.
Fact:  M linear ⇒ output identical to Algorithm 1 (Soup ≡ GRM).
       M non-linear ⇒ strictly different function class.
════════════════════════════════════════════════════════════════════════════
```

```
════════════════════════════════════════════════════════════════════════════
Algorithm 3  Sparse Selective Caching (SSC) Read (Eqs. 16–17)
────────────────────────────────────────────────────────────────────────────
Require: resident descriptors {c^(i)}_{i=1..s−1} (small, always in memory);
         lazily-loadable checkpoints {M^(i)}; online M^(s)_t; q_t, u_t; k; τ
Ensure:  y_t;  set of materialized checkpoints R_t
────────────────────────────────────────────────────────────────────────────
 1: for i = 1 to s−1 do  r^(i) ← ⟨u_t, c^(i)⟩           ▷ cheap: descriptors only
 2: end for
 3: R_t ← argTOPK( {r^(i)}_{i=1..s−1}, k )               ▷ Eq. 16
 4: γ ← SOFTMAX( [ {r^(i)}_{i∈R_t}, r^(s) ] / τ )        ▷ normalize over kept set
 5: y_t ← γ^(s) · M^(s)_t(q_t)                           ▷ online always included
 6: for i ∈ R_t do
 7:     M^(i) ← LOAD(i)                                  ▷ only k loads, not s−1
 8:     y_t ← y_t + γ^(i) · M^(i)(q_t)
 9: end for
10: return y_t, R_t
────────────────────────────────────────────────────────────────────────────
Cost:  O(s) cheap dot-products + O(p·k) reads + O(k) loads,  k ≪ s.
Peak memory:  O(k · |M|) instead of O(s · |M|).
════════════════════════════════════════════════════════════════════════════
```

```
════════════════════════════════════════════════════════════════════════════
Algorithm 4  Segmentation Schemes (§4.2)
────────────────────────────────────────────────────────────────────────────
Require: length L; scheme ∈ {constant, logarithmic}; segment size C
Ensure:  boundaries B = (L^(1),…,L^(N))
────────────────────────────────────────────────────────────────────────────
 1: if scheme = constant then
 2:     N ← ⌈L / C⌉
 3:     B ← ( C, C, …, C, L − C·(N−1) )                  ▷ O(p·L²/C)
 4: else if scheme = logarithmic then
 5:     B ← ( ) ;  rem ← L
 6:     for b = ⌊log2 L⌋ down to 0 do                    ▷ MSB-first: largest = oldest
 7:         if bit b of L is 1 then
 8:             B ← B ⧺ ( 2^b ) ;  rem ← rem − 2^b
 9:         end if
10:     end for                                          ▷ N ≤ log2 L, O(p·L log L)
11: end if
12: return B
────────────────────────────────────────────────────────────────────────────
Example: L = 37 = (100101)₂  ⇒  B = (32, 4, 1).
Weakness: oldest segment is largest ⇒ worst resolution where recall is hardest.
════════════════════════════════════════════════════════════════════════════
```

```
════════════════════════════════════════════════════════════════════════════
Algorithm 5  Post-Training MC (training-free, §4.3)
────────────────────────────────────────────────────────────────────────────
Require: a pretrained fixed-memory RNN with update f; segment size C;
         input stream x of length L
Ensure:  outputs y with extended effective memory — NO parameter updates
────────────────────────────────────────────────────────────────────────────
 1: C_cache ← ∅ ;  M ← M_0
 2: for t = 1 to L do
 3:     M ← f(M; k_t, v_t)                              ▷ unchanged base recurrence
 4:     if t mod C = 0 then  C_cache ← C_cache ⧺ ( M )   ▷ snapshot, checkpoint init
 5:     end if
 6:     M̄ ← MOVINGAVERAGE( C_cache ⧺ (M) )              ▷ unweighted, no learned γ
 7:     y_t ← M̄(q_t)
 8: end for
 9: return y
────────────────────────────────────────────────────────────────────────────
Property: improves length extrapolation with zero training. This is the
          existence proof that MC's benefit survives removal of learned gates.
════════════════════════════════════════════════════════════════════════════
```

---

# Part III — The Domain Transfer: mem2skills *is* a Fixed-Memory RNN

## 3.1 The observation that motivates everything

Read `core/updater.py` as a recurrence. Let the "sequence" be the agent's **lifetime stream of
episodes**, not tokens. Then:

| RNN component | mem2skills realization | Evidence |
|---|---|---|
| hidden state $\mathcal M_t$ | the active skill library | `skills` table, `db/schema.py:447` |
| **fixed** state size | `lifecycle.max_skills` eviction | `updater.py:400` |
| forget gate $\alpha_t$ | decay tiers fresh→active→aging→stale | `updater._compute_decay_tiers`, `updater.py:296-333` |
| recency decay $0.5^{\Delta/\tau}$ | literal exponential forget | `analyzer.py:419` |
| destructive write | merge (loser retired), low-value retire | `updater.py:564`, `:201` |
| irreversible forgetting | `state='retired'` is terminal | `db/schema.py:452` |

**mem2skills today is exactly the $N=1$ endpoint of Algorithm 1.** It compresses an unbounded
lifetime into a bounded, destructively-updated state, with an explicit exponential forget gate. This
is precisely the regime the paper identifies as failing on "recall-intensive and long-context tasks."

## 3.2 The sharper framing: mem2skills occupies both extremes and nothing in between

There are two retrieval surfaces in the codebase and they sit at opposite ends of the MC spectrum:

```
 N = 1                                                                  N = L
 ┌──────────────────┐                                        ┌────────────────────┐
 │  skill library   │                                        │  FTS5 raw search   │
 │  (skills table)  │            ← NOTHING HERE →            │ messages_fts,      │
 │  1 consolidated  │                                        │ tool_uses_fts      │
 │  destructive     │                                        │ (schema.py:653,664)│
 │  memory          │                                        │ no abstraction     │
 └──────────────────┘                                        └────────────────────┘
   over-compressed:                                            under-compressed:
   forgets, merges,                                            no generalization,
   evicts                                                      no value ranking,
                                                               O(L) context cost
```

And §1.3 tells us why the second surface is the $N=L$ end: *compressor + attention $\equiv$ MC with
segment size 1*. mem2skills' `abstract`→`retrieve` pipeline is structurally that hybrid.

> **The add-on's thesis:** MC fills the missing middle. Per-epoch sealed skill checkpoints, read with
> query-conditioned gates, give capacity that grows with the agent's lifetime at $\mathcal O(N)$ —
> or $\mathcal O(\log L)$ — retrieval cost, instead of choosing between a forgetful library and
> unbounded raw search. *[derived]*

## 3.3 The isomorphism

| MC symbol | mem2skills object | Code anchor |
|---|---|---|
| token $x_t$ | episode (one `EpisodeBundle`) | `core/episode.py:36` |
| sequence length $L$ | lifetime episode count | `episodes` table, `schema.py:200` |
| segment $S^{(i)}$ | **epoch** — contiguous run of episodes | *new* |
| $\mathcal M^{(i)}$ | **Skill Memory Checkpoint (SMC)** — sealed Skill-IR set + index | *new* |
| $\bm\theta_{\mathcal M}$ (MLP weights) | Skill-IR fields: steps, pre/postconditions, params, value | `core/skill_ir.py:127` |
| $\bm k_t$ | ISF-weighted sparse feature vector of the episode | built on `analyzer._compute_isf:363` |
| $\bm v_t$ | the abstracted skill content contributed by the episode | `core/abstractor.py:47` |
| $\bm q_t$ | descriptor of the agent's *current task* | *new* |
| $f(\mathcal M_{t-1};k,v)$ | abstract + anti-unify + verify into the epoch's set | `anti_unify.py:92`, `verifier_rlvr.py:51` |
| $\mathcal M^{(i)}(\bm q)$ | ranked, precondition-filtered skill retrieval | *new* |
| $\texttt{MeanPooling}(S^{(i)})$ | epoch descriptor centroid $\bm c^{(i)}$ | *new* |
| $\gamma^{(i)}_t$ | epoch relevance gate | *new* |
| $\mathcal R_t$ = Top-$k$ | which epochs to load into context | *new* |
| Memory Soup | **anti-unification of skills across epochs** | `anti_unify.py:92` |
| checkpoint init | warm-start epoch from previous (current behavior) | — |
| independent compressor | abstract each epoch from scratch | — |
| $p$ (memory fwd cost) | one checkpoint index probe | — |
| accelerator memory | **the agent's context window** | *[derived]* |
| $\mathcal L$ attentional bias | negative verified utility (RLVR / prover-verifier) | `curator.py:40-46` |
| $\mathcal S_t$ surprise momentum | skill-utility prediction error momentum | *new* (M5) |

## 3.4 Training-free key/query/gate construction *[derived]*

There is no $W_u,W_k,W_q$ to learn. We use sparse ISF-weighted bag-of-features vectors and the
paper's own sanctioned substitution $\bm u_t=\bm q_t$.

Feature map over vocabulary $V$ (tool names, task-intent unigrams+bigrams, file extensions, command
verbs, error classes):

$$
\Phi(e)[w]=\mathrm{tf}(w,e)\cdot\mathrm{isf}(w),
\qquad
\mathrm{isf}(w)=\log\!\Big(1+\frac{L}{\mathrm{df}(w)}\Big)
$$

reusing the ISF definition already in `analyzer._compute_isf` (`analyzer.py:363`,
$\mathrm{ISF}=\log(N/\mathrm{df})$). Keys, queries, descriptors:

$$
\bm k_e=\frac{\Phi(e)}{\|\Phi(e)\|_2},
\qquad
\bm q=\frac{\Phi(\text{task text}\ \|\ \text{project}\ \|\ \text{open files})}{\|\cdot\|_2},
\qquad
\bm u=\bm q
$$

$$
\bm c^{(i)}=\frac{1}{|S^{(i)}|}\sum_{e\in S^{(i)}}\bm k_e,
\qquad
\hat{\bm c}^{(i)}=\frac{\bm c^{(i)}}{\|\bm c^{(i)}\|_2}
$$

All vectors are Python `dict[str, float]`; the inner product iterates the shorter dict. **No new
dependency.** ($|V|$ in the $10^4$ range, epochs in the $10^2$ range ⇒ microseconds per gate.)

### 3.4.1 The temperature is not optional *[derived]*

Because $\bm q,\hat{\bm c}^{(i)}$ are $\ell_2$-normalized non-negative vectors,
$r^{(i)}=\langle\bm q,\hat{\bm c}^{(i)}\rangle\in[0,1]$. A learned inner product has unbounded
dynamic range; ours does not. Plain $\mathrm{softmax}(r)$ over $N=64$ epochs with
$r\in[0.1,0.4]$ yields $\gamma$ within a factor of $e^{0.3}\!\approx\!1.35$ of uniform — i.e. the
gate degenerates to **uniform**, which by Eq. 8→7 collapses GRM to plain Residual Memory, the
configuration the paper's ablation shows is worst (retrieval $40.5\to32.4$). Therefore:

$$
\gamma^{(i)}=\frac{\exp\big(r^{(i)}/\tau\big)}{\sum_{j\in\mathcal R\cup\{s\}}\exp\big(r^{(j)}/\tau\big)},
\qquad \tau\in[0.05,\,0.15]
$$

with $\tau$ tuned so that the realized gate entropy sits in a target band (see M2 / N-1):

$$
H(\gamma)=-\sum_i\gamma^{(i)}\log\gamma^{(i)},
\qquad \text{target } \frac{H(\gamma)}{\log|\mathcal R\cup\{s\}|}\in[0.3,\,0.7]
$$

This is a concrete, derived requirement that a naive port would miss.

## 3.5 Cache Non-Degeneracy — why the read must be non-linear *[derived]*

Define the checkpoint read as a **deep** (non-linear) operator. For checkpoint $i$ with skill set
$\Sigma^{(i)}$, skill key $\bm\kappa_\sigma$, verified value $\nu_\sigma\in[0,1]$, and precondition
predicate $\pi_\sigma(\bm q)\in\{0,1\}$:

$$
\mathcal M^{(i)}(\bm q)=\Big\{\big(\sigma,\ w^{(i)}_\sigma(\bm q)\big)\ :\ \sigma\in\Sigma^{(i)},\ \pi_\sigma(\bm q)=1\Big\},
\qquad
w^{(i)}_\sigma(\bm q)=\big\langle \bm q,\hat{\bm\kappa}_\sigma\big\rangle\cdot\nu_\sigma
$$

The GRM aggregation over skills becomes:

$$
\boxed{\ \mathrm{score}\big(\sigma\mid\bm q\big)=\sum_{i\in\mathcal R\cup\{s\}}\gamma^{(i)}(\bm q)\ \big\langle\bm q,\hat{\bm\kappa}^{(i)}_\sigma\big\rangle\ \nu^{(i)}_\sigma\ \mathbb 1\big[\sigma\in\Sigma^{(i)}\big]\ \pi^{(i)}_\sigma(\bm q)\ }
$$

**Proposition (Cache Non-Degeneracy).**
*If (a) every $\mathcal M^{(i)}$ is linear in $\bm q$ (i.e. $\pi_\sigma\equiv 1$ and $\nu_\sigma$
query-independent), and (b) gates are query-independent constants, then there exists a single
consolidated memory $\bar{\mathcal M}=\sum_i\gamma^{(i)}\mathcal M^{(i)}$ producing identical output
for every $\bm q$; the cache is redundant and MC reduces to $N=1$.
Conversely, MC strictly enlarges the representable retrieval-function class iff at least one of
(a′) gates are query-dependent, or (b′) some $\mathcal M^{(i)}$ is non-linear in $\bm q$, holds.*

*Proof sketch.* ($\Rightarrow$) Immediate from Eqs. 12–13: additivity lets the weighted sum of
matrices be precomputed. ($\Leftarrow$) With per-checkpoint precondition masks, the map
$\bm q\mapsto\sum_i\gamma^{(i)}(\bm q)\mathcal M^{(i)}(\bm q)$ is piecewise-linear over the cell
complex induced by $\{\pi^{(i)}_\sigma\}$ and by the argmax structure of the softmax; the number of
cells grows multiplicatively in the number of distinct masks. A single linear operator realizes one
cell. Hence no consolidated library can match a query-dependent selection over $\ge 2$ cells. $\square$

**Corollary (binding design constraints).**
1. Gates **must** be query-conditioned ($\gamma^{(i)}(\bm q)$, not $\gamma^{(i)}$).
2. Checkpoint reads **must** carry per-checkpoint preconditions $\pi_\sigma$.
3. Otherwise the entire add-on is a provable no-op that only consumes disk.

This is consistent with — and explains — the paper's Table 5 ablation ($40.5\to33.0$ without
context-dependence; $\to32.4$ without gating). It also means the ablation rungs in §7 are not
optional nice-to-haves: **rung "linear memory" is the null hypothesis, and it must lose.**

## 3.6 Complexity in mem2skills terms *[derived]*

Let $L$ = lifetime episodes, $N$ = epochs, $k$ = SSC top-$k$, $|\Sigma|$ = skills per checkpoint,
$B$ = context token budget.

| Operation | Today ($N{=}1$) | Raw FTS5 ($N{=}L$) | MC-GRM | MC-SSC + GRS (M7) |
|---|---|---|---|---|
| Retrieval probes / query | $\mathcal O(1)$ | $\mathcal O(L)$ | $\mathcal O(N)$ | $\mathcal O(\log L)$ cheap + $\mathcal O(k)$ heavy |
| Gate scoring | — | — | $\mathcal O(N\cdot\bar\nu)$ | $\mathcal O(\log L\cdot\bar\nu)$ |
| Context tokens | $\mathcal O(|\Sigma|)$ | unbounded | $\mathcal O(N|\Sigma|)$ → clipped to $B$ | $\mathcal O(B)$ by construction |
| Storage | $\mathcal O(\text{max\_skills})$ | $\mathcal O(L)$ | $\mathcal O(L)$ | $\mathcal O(L)$ |
| Write / epoch seal | $\mathcal O(L)$ | — | $\mathcal O(L)$ | $\mathcal O(L\log L)$ amortized (merges) |
| Effective capacity | **fixed** | full | grows with $L$ | grows with $L$ |

($\bar\nu$ = mean sparse-vector support size.) The write cost stays $\mathcal O(L)$ exactly as in the
paper; the growth is purchased in *storage* (cheap, SQLite) and *retrieval breadth* (bounded by $B$).

---
# Part IV — Novel Methods (M1–M9)

Nine methods. M1–M4 are the faithful port; M5–M9 are extensions that go beyond the paper and are
specific to the agentic setting. Each is stated as *formula + algorithm + code seam + risk*.

Summary:

| # | Method | Paper origin | Novelty |
|---|---|---|---|
| M1 | Skill Memory Checkpoints; retirement→demotion; retrieval-time resurrection | §3, cached states | **New**: makes forgetting *reversible* in an agent memory |
| M2 | ISF-gated epoch routing, training-free, entropy-calibrated $\tau$ | Eq. 10 + §4.3 post-training | **New**: derived necessity of temperature; ISF as the metric |
| M3 | **Symbolic Skill Soup** — anti-unification *is* parameter averaging | Eqs. 14–15 | **New**: gives Memory Soup a discrete/symbolic realization |
| M4 | Context-budget-derived Top-$k$ | Eqs. 16–17 ($k$ unspecified) | **New**: closes the paper's open hyperparameter with a cost model |
| M5 | **Surprise-gated write admission** with Titans momentum | Eqs. 34–36 | **New**: turns $\mathcal S_t$ into an episode-admission policy |
| M6 | **Bi-axial (time × project) cache grid**, factorized gates | — | **Generalizes** the paper from 1 to 2 segmentation axes |
| M7 | **Geometric Recency Segmentation (GRS)** | §4.2 log-seg | **Fixes** the paper's documented log-seg weakness |
| M8 | Verified-utility attentional bias | Eq. 3, Eqs. 34–36 | **New**: RLVR pass-rate as the inner objective $\mathcal L$ |
| M9 | **Residual Synthesis** — learn only what the cache misses | Eqs. 6–7 | **New**: applies the residual decomposition to the *learning loop* |

---

## M1 — Skill Memory Checkpoints: retirement as demotion, not destruction

### Rationale

Today `state='retired'` is terminal and reached from five call sites: manual (`updater.py:119`),
low-value (`:201`), auto-retire-stale (`:360`), **max-skills eviction** (`:400`), and merge-loser
(`:564`). Eviction and stale-retirement are pure capacity pressure — exactly the fixed-state
bottleneck of §3.1. MC says: don't delete, **seal into a checkpoint that remains readable**.

### Formalization

Extend the lifecycle with a `cached` state. Let epoch $i$ seal at time $T_i$ with

$$
\Sigma^{(i)}=\big\{\sigma:\ \sigma \text{ was } \texttt{active} \text{ or } \texttt{staged at } T_i\big\},
\qquad
\mathcal M^{(i)}=\big(\Sigma^{(i)},\ \{\hat{\bm\kappa}_\sigma,\nu_\sigma,\pi_\sigma\}_{\sigma\in\Sigma^{(i)}},\ \hat{\bm c}^{(i)}\big)
$$

Transitions become:

$$
\texttt{active} \xrightarrow[\text{capacity / staleness}]{} \texttt{cached} \xrightarrow[\text{resurrection}]{} \texttt{active}
$$

**Resurrection rule.** A cached skill returns to the hot set when the gated score clears threshold on
enough independent queries inside a window $W$:

$$
\mathrm{Res}(\sigma)=\Big|\Big\{\,j\in\mathcal Q_W:\ \mathrm{score}\big(\sigma\mid\bm q_j\big)>\theta_{\text{res}}\ \Big\}\Big|\ \ge\ n_{\text{res}}
$$

where $\mathcal Q_W$ = recall traces in the last $W$ days (persisted in `mc_recalls`, §5.4). This is
a *usage-evidenced* promotion — the memory decides what to keep based on what queries actually reach
for, rather than on a time decay.

**Why this is novel.** In the paper, cached states are an architectural artifact of one forward pass.
Here the cache becomes a **long-lived, revisable store with a promotion channel**, which is what
"continual self-learning" requires: the system can *recover* from a bad forgetting decision. No prior
step in mem2skills can undo a retirement.

```
════════════════════════════════════════════════════════════════════════════
Algorithm 6  SEALEPOCH — build and seal a Skill Memory Checkpoint
────────────────────────────────────────────────────────────────────────────
Require: DB conn; epoch spec ε = (idx, start_seq, end_seq, project_axis);
         init mode ι; ISF table; redactor ρ
Ensure:  checkpoint row in mc_checkpoints + skills in mc_checkpoint_skills
────────────────────────────────────────────────────────────────────────────
 1: E ← SELECT episodes WHERE seq ∈ [ε.start_seq, ε.end_seq)  [AND project=ε.proj]
 2: if |E| = 0 then return ⊥
 3: ▷ ---- descriptor (MeanPooling, Eq. 10) ----
 4: c ← 0 ;  for e ∈ E do  c ← c + Φ_ISF(e) / ‖Φ_ISF(e)‖₂
 5: ĉ ← (c / |E|) ;  ĉ ← ĉ / ‖ĉ‖₂
 6: ▷ ---- memory content ----
 7: if ι = checkpoint then  Σ ← COPY(Σ of previous sealed checkpoint)
 8: else                    Σ ← ∅                       ▷ independent compressor
 9: end if
10: Σ ← Σ ∪ { σ : σ ∈ skills ∪ skill_ir with state ∈ {active, staged}
11:               and provenance overlaps E }
12: for σ ∈ Σ do
13:     κ̂_σ ← Φ_ISF( σ.description ‖ σ.procedure.tools ‖ σ.metadata.intent_cluster )
14:     κ̂_σ ← κ̂_σ / ‖κ̂_σ‖₂
15:     ν_σ ← 0.4·rlvr_pass_rate + 0.4·prover_verifier_score + 0.2·coverage   ▷ M8
16:     π_σ ← COMPILEPRECONDITIONS(σ.preconditions)      ▷ callable predicate
17:     ASSERT ρ.is_clean(σ)                             ▷ privacy/redactor.py gate
18: end for
19: digest ← sha256( canonical_json(Σ, ĉ) )[:32]
20: INSERT mc_checkpoints(epoch_id, built_at, n_skills=|Σ|, init_mode=ι,
21:        base_checkpoint_id, digest)                    ▷ idempotent on digest
22: INSERT mc_descriptors(epoch_id, vec=ĉ, norm, n=|E|)
23: BULK INSERT mc_checkpoint_skills(checkpoint_id, σ, κ̂_σ, ν_σ, π_σ)
24: ▷ ---- demotion instead of destruction (replaces updater.py:360/:400) ----
25: for σ ∈ evict_candidates ∪ stale_candidates do
26:     LOGSKILLTRANSITION(σ, from=σ.state, to='cached', reason='sealed into '‖epoch_id)
27:     UPDATE skills SET state='cached' WHERE skill_id=σ
28: end for
29: COMMIT
════════════════════════════════════════════════════════════════════════════
```

```
════════════════════════════════════════════════════════════════════════════
Algorithm 7  RESURRECT — usage-evidenced promotion from cache
────────────────────────────────────────────────────────────────────────────
Require: window W days; θ_res; n_res
Ensure:  cached → active transitions, logged
────────────────────────────────────────────────────────────────────────────
 1: H ← SELECT gates_json, returned_json FROM mc_recalls WHERE ts ≥ now − W
 2: cnt ← EMPTYCOUNTER()
 3: for each trace h ∈ H do
 4:     for each (σ, score) ∈ h.returned do
 5:         if σ.state = 'cached' and score > θ_res then cnt[σ] ← cnt[σ] + 1
 6:     end for
 7: end for
 8: for σ with cnt[σ] ≥ n_res do
 9:     if RLVRSTILLPASSES(σ) then                       ▷ re-verify before rehiring
10:         UPDATE skills SET state='active', tier='fresh' WHERE skill_id=σ
11:         LOGSKILLTRANSITION(σ,'cached','active','resurrected: '‖cnt[σ]‖' hits/'‖W‖'d')
12:     end if
13: end for
════════════════════════════════════════════════════════════════════════════
```

**Seams.** `updater.py:296-333` (tier logic), `:360`, `:400` (replace drop with demote);
`db/queries.py:141` `log_skill_transition` (already exists — reuse verbatim);
`db/schema.py:452` state CHECK constraint must gain `'cached'`.

**Risk.** Unbounded growth of `skills` rows. Mitigation: `cached` rows are excluded from every
existing query path by default (`state='active'` filters already dominate, e.g. `cli.py:552`), and a
hard floor `memcache.gc.max_cached_skills` compacts the oldest checkpoints by re-anti-unifying them
into a coarser summary (this is exactly the GRS merge of M7 — the same operator).

---

## M2 — ISF-gated epoch routing (training-free, entropy-calibrated)

### Formalization

Already given in §3.4/§3.4.1. The full gate:

$$
r^{(i)}(\bm q)=\big\langle\bm q,\hat{\bm c}^{(i)}\big\rangle,
\qquad
\gamma^{(i)}(\bm q)=\frac{\exp\!\big(r^{(i)}/\tau\big)}{\displaystyle\sum_{j\in\mathcal R\cup\{s\}}\exp\!\big(r^{(j)}/\tau\big)}
$$

Optional **recency prior** (retains the paper's positional signal *in addition to* content, since
Eq. 10 alone is purely content-based and an agent memory genuinely has a recency prior):

$$
\tilde r^{(i)}=r^{(i)}+\rho\cdot 2^{-\Delta_i/\tau_{1/2}},
\qquad \rho\in[0,0.5]
$$

with $\Delta_i$ = age of epoch $i$ in days and $\tau_{1/2}$ = `analysis.recency_days` (reusing the
existing half-life at `analyzer.py:419`). Setting $\rho=0$ recovers pure Eq. 10; $\rho\to\infty$
recovers position-only gating (the degenerate case the paper warns against). **Default $\rho=0.15$.**

### Calibration of $\tau$

$\tau$ is fit once per cache build, not hand-tuned, by bisection on realized entropy:

$$
\tau^\star=\arg\min_{\tau}\ \Big|\ \mathbb E_{\bm q\sim \mathcal Q_{\text{cal}}}\Big[\tfrac{H(\gamma_\tau(\bm q))}{\log|\mathcal R\cup\{s\}|}\Big]-h^\star\ \Big|,
\qquad h^\star=0.5
$$

$\mathcal Q_{\text{cal}}$ = queries synthesized from a held-out slice of episodes' task intents.
$h^\star=0.5$ targets "informative but not collapsed": half the entropy of uniform.

```
════════════════════════════════════════════════════════════════════════════
Algorithm 8  CALIBRATEGATETEMPERATURE
────────────────────────────────────────────────────────────────────────────
Require: descriptors {ĉ^(i)}; calibration queries Q_cal; target h* ∈ (0,1);
         bracket [τ_lo, τ_hi] = [0.01, 1.0]; tolerance δ = 0.01
Ensure:  τ* with mean normalized gate entropy ≈ h*
────────────────────────────────────────────────────────────────────────────
 1: function H̄(τ)
 2:     acc ← 0
 3:     for q ∈ Q_cal do
 4:         r ← [ ⟨q, ĉ^(i)⟩ + ρ·2^{−Δ_i/τ_half} for i ]
 5:         γ ← SOFTMAX(r / τ)
 6:         acc ← acc + ( −Σ_i γ^(i) log γ^(i) ) / log |r|
 7:     end for
 8:     return acc / |Q_cal|
 9: end function
10: ▷ H̄ is monotone increasing in τ  ⇒  bisection is valid
11: while τ_hi − τ_lo > δ do
12:     τ_mid ← (τ_lo + τ_hi)/2
13:     if H̄(τ_mid) < h* then τ_lo ← τ_mid else τ_hi ← τ_mid
14: end while
15: return τ* ← (τ_lo + τ_hi)/2
════════════════════════════════════════════════════════════════════════════
```

**Seam.** New `core/memcache/gates.py`. ISF reuse: refactor nothing — recompute ISF over the episode
corpus with the same formula as `analyzer.py:363` (a shared helper is preferable but is a
*refactor*, so it is proposed, not assumed).

**Risk.** Vocabulary drift: descriptors built under vocabulary $V_1$ are not comparable to queries
mapped under $V_2$. Mitigation: store `vocab_hash` on every descriptor row; a mismatch forces a
descriptor rebuild (cheap: $\mathcal O(L)$, no re-abstraction). Monitored by N-1.

---

## M3 — Symbolic Skill Soup: anti-unification *is* parameter-space averaging

### The core insight

Memory Soup (Eqs. 14–15) averages **parameters**, not outputs, and the paper proves it is
*distinguishable from GRM only when the memory is non-linear*. mem2skills' memory is a set of
**symbolic Skill-IRs** — maximally non-linear. And the codebase already contains the right blend
operator: `anti_unify()` (`anti_unify.py:92`) computes the least-general generalization over a cluster
of traces, using `_common_skeleton` for alignment and LCS index maps `_lcs_indices` for cross-bundle
correspondence.

> **Anti-unification over skills drawn from *different epochs*, weighted by $\gamma^{(i)}$, is the
> discrete analogue of $\bm\theta_{\mathcal M^*}=\sum_i\gamma^{(i)}W^{(i)}$.** *[derived]*

The result is not a retrieved skill — it is a **freshly synthesized, query-conditioned skill assembled
from multiple epochs of experience.** That is the sharpest possible instantiation of "agentic
continual self-learning": the system composes new capability at recall time from memories that were
never seen together.

### Formalization

A skill's "parameters" are the tuple

$$
\bm\theta_\sigma=\big(\underbrace{P_\sigma}_{\text{steps}},\ \underbrace{\mathrm{Pre}_\sigma}_{\text{preconds}},\ \underbrace{\mathrm{Post}_\sigma}_{\text{postconds}},\ \underbrace{\Pi_\sigma}_{\text{params}},\ \underbrace{\nu_\sigma}_{\text{value}}\big)
$$

Let $\mathcal C$ = candidate set: skills from **distinct** epochs sharing an intent cluster, with
$\gamma(\sigma)\equiv\gamma^{(i(\sigma))}$ and $Z=\sum_{\sigma\in\mathcal C}\gamma(\sigma)$.

**(a) Steps** — align by anti-unification skeleton $A=\texttt{\_common\_skeleton}(\{P_\sigma\})$;
per aligned position $m$, take the $\gamma$-weighted plurality tool:

$$
P^{*}[m]=\arg\max_{o\in\mathcal O}\ \sum_{\sigma\in\mathcal C}\gamma(\sigma)\ \mathbb 1\big[P_\sigma[m]=o\big]
$$

**(b) Preconditions — union-biased (low threshold), for safety:**

$$
\mathrm{Pre}^{*}=\Big\{p\ :\ \frac{1}{Z}\sum_{\sigma:\,p\in\mathrm{Pre}_\sigma}\gamma(\sigma)\ \ge\ \tau_{\text{pre}}\Big\},\qquad \tau_{\text{pre}}=0.20
$$

**(c) Postconditions — intersection-biased (high threshold), for safety:**

$$
\mathrm{Post}^{*}=\Big\{p\ :\ \frac{1}{Z}\sum_{\sigma:\,p\in\mathrm{Post}_\sigma}\gamma(\sigma)\ \ge\ \tau_{\text{post}}\Big\},\qquad \tau_{\text{post}}=0.80
$$

**The asymmetry $\tau_{\text{pre}}\ll\tau_{\text{post}}$ is derived from safety, not symmetry:** a
dropped precondition lets the skill run in an invalid state (unsafe ⇒ keep more guards); an
over-claimed postcondition promises a guarantee the soup cannot deliver (unsafe ⇒ keep fewer claims).
A naive "average both at 0.5" port is actively dangerous.

**(d) Parameter domains** — weighted union, examples ranked by weight:

$$
\Pi^{*}[n].\mathrm{domain}=\bigcup_{\sigma\in\mathcal C}\Pi_\sigma[n].\mathrm{domain},
\qquad
\mathrm{rank}\big(x\in\Pi^{*}[n]\big)=\!\!\sum_{\sigma:\,x\in\Pi_\sigma[n]}\!\!\gamma(\sigma)
$$

**(e) Value** — the linear part, which *does* match GRM exactly:

$$
\nu^{*}=\frac{1}{Z}\sum_{\sigma\in\mathcal C}\gamma(\sigma)\,\nu_\sigma
$$

**Consistency with the paper.** If we strip (a)–(d) and keep only (e), the soup output equals the GRM
score — reproducing "Soup $\equiv$ GRM for linear memory." The divergence lives entirely in the
symbolic merge, exactly as §3.2 predicts.

```
════════════════════════════════════════════════════════════════════════════
Algorithm 9  SKILLSOUP — query-conditioned symbolic parameter blend
────────────────────────────────────────────────────────────────────────────
Require: gated candidates C = {(σ, γ(σ), epoch i(σ))}; τ_pre, τ_post;
         min distinct epochs n_ep ≥ 2; min members m_min ≥ 2
Ensure:  souped SkillIR σ* with status='candidate', or ⊥
────────────────────────────────────────────────────────────────────────────
 1: C ← { σ ∈ C : γ(σ) ≥ min_gamma }
 2: group C by σ.metadata.intent_cluster  →  groups G
 3: g ← argmax_{g ∈ G} Σ_{σ∈g} γ(σ)                    ▷ soup the dominant cluster
 4: if |g| < m_min or |{ i(σ) : σ ∈ g }| < n_ep then return ⊥   ▷ nothing to blend
 5: Z ← Σ_{σ∈g} γ(σ)
 6: ▷ ---- (a) steps: align then weighted plurality ----
 7: A ← COMMONSKELETON( { P_σ : σ ∈ g } )              ▷ anti_unify.py:_common_skeleton
 8: if A = ∅ then return ⊥                             ▷ no shared structure ⇒ no soup
 9: for m = 1 to |A| do
10:     P*[m] ← argmax_o Σ_{σ∈g} γ(σ)·1[ P_σ[ALIGN(σ,m)] = o ]
11:     args*[m] ← WEIGHTEDUNIONARGS( { P_σ[ALIGN(σ,m)].args }, γ )
12: end for
13: ▷ ---- (b,c) conditions with the safety asymmetry ----
14: Pre*  ← { p : (1/Z)·Σ_{σ: p∈Pre_σ}  γ(σ) ≥ τ_pre  }   ▷ union-biased
15: Post* ← { p : (1/Z)·Σ_{σ: p∈Post_σ} γ(σ) ≥ τ_post }   ▷ intersection-biased
16: ▷ ---- (d) parameters ----
17: for each param name n do
18:     Π*[n].domain   ← ∪_{σ∈g} Π_σ[n].domain
19:     Π*[n].examples ← SORTDESC( x ↦ Σ_{σ: x∈Π_σ[n]} γ(σ) )
20: end for
21: ν* ← (1/Z)·Σ_{σ∈g} γ(σ)·ν_σ                          ▷ (e) linear part
22: σ* ← SKILLIR(name='soup-'‖sha1(...)[:8], procedure=P*, preconditions=Pre*,
23:               postconditions=Post*, parameters=Π*,
24:               provenance={members: g, gammas: γ, epochs: {i(σ)}},
25:               metadata={soup: true, query_trace_id: …})
26: σ*.validate()                                        ▷ skill_ir.py:validate
27: ▷ ---- MANDATORY verification gate: a soup is a hypothesis, not a skill ----
28: v ← VERIFYRLVR(σ*)                                   ▷ verifier_rlvr.py:51
29: if not PASSES(v) then
30:     RECORD(mc_soups, σ*, status='rejected') ;  return ⊥
31: end if
32: σ*.verification ← v ;  RECORD(mc_soups, σ*, status='candidate')
33: return σ*
════════════════════════════════════════════════════════════════════════════
```

**Seams.** `anti_unify.py:92` (`anti_unify`, `_common_skeleton`, `_lcs_indices`) — used, not modified;
`skill_ir.py:127` (`SkillIR`) + `:validate`; `verifier_rlvr.py:51` (`verify_rlvr`) / `:118`
(`passes`); new `core/memcache/soup.py`.

**Risks.**
- **Hallucinated procedures.** A soup can produce a step sequence that no episode ever executed. This
  is *the* main danger. Mitigations: (i) the mandatory RLVR gate at line 28 — a soup that cannot be
  verified is discarded, never surfaced; (ii) soups enter as `candidate` and are surfaced only when
  `memcache.soup.surface_unverified=false` (default) is respected; (iii) provenance records every
  member and its $\gamma$, so any souped skill is fully auditable.
- **Cost.** RLVR per query is far too slow for interactive recall. Therefore soup runs **asynchronously**
  (`m2s cache soup`, or as a stage inside `m2s update`), keyed on recurring query clusters mined from
  `mc_recalls`, never on the hot path. Interactive `mode=soup` returns a *cached* soup if one exists
  for the query cluster, else silently falls back to `grm`.

---

## M4 — Context-budget-derived Top-$k$: the context window *is* the accelerator memory

The paper motivates SSC by accelerator-memory savings and leaves $k$ unspecified. In our setting the
scarce resource is unambiguous: **the agent's context window.** That gives $k$ a closed form.

### Formalization

Let $c_\sigma$ = token cost of rendering skill $\sigma$ (measured, cached per skill), $B$ = budget,
$c_{\text{hdr}}$ = fixed framing cost, and let $\pi$ be the order of epochs by descending $r^{(i)}$.
Define the per-epoch marginal cost as the cost of its *not-yet-included* skills:

$$
\mathrm{cost}(j)=\sum_{\sigma\in\Sigma^{(\pi_j)}\setminus\bigcup_{l<j}\Sigma^{(\pi_l)}}\!\!\!c_\sigma
$$

**Budget-feasible $k$:**

$$
k^{\text{budget}}=\max\Big\{k\ :\ c_{\text{hdr}}+\mathrm{cost}\big(\text{online}\big)+\sum_{j=1}^{k}\mathrm{cost}(j)\ \le\ B\Big\}
$$

**Marginal-utility stop** (don't pay for epochs the gate doesn't want, or that add no new coverage):

$$
k^{\text{util}}=\min\Big\{k\ :\ \gamma^{(\pi_k)}<\epsilon_\gamma\ \ \text{or}\ \ \Delta\mathrm{Cov}(k)<\epsilon_{\text{cov}}\Big\},
\qquad
\Delta\mathrm{Cov}(k)=\frac{\big|\bigcup_{j\le k}\mathrm{supp}(\Sigma^{(\pi_j)})\big|-\big|\bigcup_{j<k}\mathrm{supp}(\Sigma^{(\pi_j)})\big|}{\big|\mathrm{supp}(\bm q)\big|}
$$

where $\mathrm{supp}(\cdot)$ is the union of feature supports (i.e. how much of the *query's* feature
mass the selected epochs actually cover — a direct, cheap proxy for marginal information).

$$
\boxed{\ k^{\star}=\min\big(k^{\text{budget}},\ k^{\text{util}},\ k_{\max}\big)\ }
$$

Defaults: $B=4000$, $\epsilon_\gamma=0.02$, $\epsilon_{\text{cov}}=0.02$, $k_{\max}=8$.

```
════════════════════════════════════════════════════════════════════════════
Algorithm 10  SSCSELECT — budget-aware sparse epoch selection
────────────────────────────────────────────────────────────────────────────
Require: query q; resident descriptors {ĉ^(i), n_i, Δ_i}_{i=1..N}; token budget B;
         ε_γ, ε_cov, k_max, τ, ρ; online checkpoint index s
Ensure:  selected R ⊆ {1..N}, gates γ over R ∪ {s}, spent tokens
────────────────────────────────────────────────────────────────────────────
 1: ▷ Stage 0 — free candidate pruning via existing FTS5 (see N-4)
 2: cand ← FTS5EPOCHPRUNE(q)  ;  if cand = ∅ then cand ← {1..N}
 3: ▷ Stage 1 — cheap scoring on descriptors only (never loads a checkpoint)
 4: for i ∈ cand do  r^(i) ← ⟨q, ĉ^(i)⟩ + ρ·2^{−Δ_i/τ_half}
 5: end for
 6: π ← ARGSORTDESC( r )
 7: ▷ Stage 2 — greedy admission under budget and marginal utility
 8: R ← ∅ ;  spent ← c_hdr + COST(online) ;  seen ← ∅ ;  covered ← ∅
 9: for j = 1 to min(|π|, k_max) do
10:     i ← π[j]
11:     γ̃ ← SOFTMAX( r restricted to R ∪ {i, s} / τ )[i]
12:     if γ̃ < ε_γ then break                            ▷ gate says: not worth it
13:     new ← Σ^(i) \ seen ;  Δcost ← Σ_{σ∈new} c_σ
14:     Δcov ← ( |covered ∪ supp(Σ^(i))| − |covered| ) / |supp(q)|
15:     if Δcov < ε_cov then continue                     ▷ redundant epoch, skip
16:     if spent + Δcost > B then break                   ▷ budget exhausted
17:     R ← R ∪ {i} ;  spent ← spent + Δcost
18:     seen ← seen ∪ Σ^(i) ;  covered ← covered ∪ supp(Σ^(i))
19: end for
20: γ ← SOFTMAX( [ {r^(i)}_{i∈R}, r^(s) ] / τ )           ▷ renormalize over kept set
21: return R, γ, spent
────────────────────────────────────────────────────────────────────────────
Cost: O(|cand|·ν̄) dot products + O(k*) checkpoint loads.  Never O(N) loads.
════════════════════════════════════════════════════════════════════════════
```

**Seam.** New `core/memcache/retrieve.py`; token costing via a `tiktoken`-free heuristic
($c_\sigma\approx\lceil|\text{chars}|/4\rceil$, measured once and stored in `mc_checkpoint_skills`).

---

## M5 — Surprise-gated write admission (Titans momentum on skill utility)

### Rationale

Titans (Eqs. 34–36) gates memory writes by **surprise**: $\nabla\mathcal L(\mathcal M_{t-1};k_t,v_t)$
is large exactly when the current memory fails to predict $(k_t,v_t)$. mem2skills currently admits
episodes by a *static* triviality gate (`skill_value.pattern_is_low_value`, `skill_value.py:232`;
`bundle_skill_value`, `:185`) and `min_tool_calls` (`segmenter.py:137`). Neither asks the crucial
question: **does the existing memory already know this?**

### Formalization

Discrete surrogate for $\|\mathcal M_{t-1}(\bm k_t)-\bm v_t\|_2^2$. For episode $e_t$ with observed
successful tool sequence $T_t$, let $\hat T_t$ = procedure of the top-1 skill returned by the *current*
gated cache on query $\bm k_t$:

$$
\hat T_t=P_{\hat\sigma},\qquad \hat\sigma=\arg\max_\sigma \mathrm{score}\big(\sigma\mid\bm k_t\big)
$$

$$
\boxed{\ s_t\ =\ 1-\mathrm J\big(\hat T_t,\ T_t\big),\qquad \mathrm J(A,B)=\frac{|A\cap B|}{|A\cup B|}\ }
$$

($\mathrm J$ = Jaccard over tool-name multisets; `curator.py:_jaccard` provides the same primitive.)
$s_t\in[0,1]$: $0$ = fully predicted (redundant), $1$ = wholly novel.

**Momentum accumulator** (Eq. 35 port, sign-adjusted since $s_t\ge0$ is already a magnitude):

$$
\mathcal S_t=\beta\,\mathcal S_{t-1}+\eta\,s_t
$$

**Write admission:**

$$
\mathrm{adm}_t=\mathbb 1\big[\ \mathcal S_t>\theta_{\text{adm}}\ \big]
$$

**Value update with decay + momentum** (Eq. 34 port):

$$
\nu_t=\mathrm{clip}_{[0,1]}\big(\alpha_t\,\nu_{t-1}+\mathcal S_t\big),
\qquad
\alpha_t=2^{-\Delta_t/\tau_{1/2}}
$$

**Strict generalization of current behavior.** Setting $\beta=\eta=0$ gives $\mathcal S_t=0$ and
$\nu_t=\alpha_t\nu_{t-1}$ — exactly the existing recency decay $0.5^{\Delta d/\tau}$ at
`analyzer.py:419`. So M5 ships **behind a flag whose off-position is provably today's semantics.**
Defaults: $\beta=0.9$, $\eta=0.3$, $\theta_{\text{adm}}=0.35$.

```
════════════════════════════════════════════════════════════════════════════
Algorithm 11  SURPRISEADMIT — Titans-style write gating over the episode stream
────────────────────────────────────────────────────────────────────────────
Require: episode stream E = (e_1..e_L) in temporal order; cache C (as of e_t);
         β, η, θ_adm, τ_half
Ensure:  admission flags adm_t, surprise s_t, momentum S_t, values ν
────────────────────────────────────────────────────────────────────────────
 1: S ← 0
 2: for t = 1 to L do
 3:     k_t ← Φ_ISF(e_t) / ‖·‖₂ ;  T_t ← TOOLSEQ(e_t)
 4:     ▷ probe the cache AS IT EXISTED BEFORE e_t  (no leakage — see §6.3 as_of)
 5:     Ĉ ← RESTRICT(C, as_of = e_t.timestamp)
 6:     σ̂ ← argmax_σ SCORE(σ | k_t, Ĉ)
 7:     if σ̂ = ⊥ then s_t ← 1.0                          ▷ empty memory ⇒ maximal surprise
 8:     else            s_t ← 1 − JACCARD( P_σ̂ , T_t )
 9:     end if
10:     S ← β·S + η·s_t                                   ▷ Eq. 35 port
11:     adm_t ← [ S > θ_adm ]
12:     ν_t ← CLIP( 2^{−Δ_t/τ_half}·ν_{t−1} + S , 0, 1 )  ▷ Eq. 34 port
13:     INSERT mc_surprise(episode_id, s_t, S, adm_t, ν_t)
14:     if adm_t then S ← 0                               ▷ consume momentum on write
15: end for
════════════════════════════════════════════════════════════════════════════
```

Line 14 (momentum reset on write) is the discrete analogue of the memory having *absorbed* the
surprise — without it, $\mathcal S$ ratchets and admits everything after a novel burst.

**Seams.** `core/episode_writer.py:134` (`build_episodes`) — add an optional post-filter;
`core/skill_value.py:232` (`pattern_is_low_value`) — compose, don't replace;
`core/analyzer.py:448-460` (composite score) — add $\mathcal S$ as an optional extra term with
weight 0 by default.

**Risk.** Surprise-gating can *starve* the memory: if $\theta_{\text{adm}}$ is too high the system
stops learning repeated-but-imperfectly-known patterns. Mitigation: monitor admission rate; alarm if
it leaves $[0.1,0.6]$; the flag defaults off until E1/E4 show a win.

---

## M6 — Bi-axial cache grid (time × project) with factorized gates

The paper segments **one** axis (sequence position). An agent's episode stream has at least two
meaningful axes, and mem2skills already values the second one: `analyzer.py` scores
$\text{cross\_project}=\min(1,\log_2(p+1)/\log_2 6)$.

### Formalization

Checkpoints indexed by epoch $i\in[N_t]$ **and** project $j\in[N_p]$:

$$
\mathcal M^{(i,j)},\qquad
\hat{\bm c}^{(i,j)}=\frac{1}{|S^{(i,j)}|}\sum_{e\in S^{(i,j)}}\bm k_e
$$

**Factorized gate** (avoids estimating $N_tN_p$ independent scores from sparse data):

$$
r^{(i,j)}=\lambda_t\,\big\langle\bm q,\hat{\bm c}^{(i,\cdot)}\big\rangle+\lambda_p\,\big\langle\bm q,\hat{\bm c}^{(\cdot,j)}\big\rangle+\lambda_{tp}\,\big\langle\bm q,\hat{\bm c}^{(i,j)}\big\rangle
$$

$$
\gamma^{(i,j)}=\frac{\exp\big(r^{(i,j)}/\tau\big)}{\sum_{(i',j')\in\mathcal R}\exp\big(r^{(i',j')}/\tau\big)},
\qquad \lambda_t+\lambda_p+\lambda_{tp}=1
$$

with marginal descriptors $\hat{\bm c}^{(i,\cdot)}$ (all projects in epoch $i$) and
$\hat{\bm c}^{(\cdot,j)}$ (all epochs of project $j$) — both cheap and precomputable. Defaults
$\lambda_t=0.4,\lambda_p=0.3,\lambda_{tp}=0.3$.

**Why factorize.** The full grid has $N_tN_p$ cells; with $N_t=64,N_p=20$ that is 1280 checkpoints,
most nearly empty. The factorized form lets a query match on "recent work, any project" or "this
project, any time" — the two dominant agent query modes — while $\lambda_{tp}$ retains the
interaction. **SSC (M4) becomes mandatory here**: $\mathcal O(N_tN_p)$ probes are unacceptable, but
$\mathcal O(N_t+N_p)$ marginal scores followed by top-$k$ on the surviving cells is fine.

$$
\text{cost}=\underbrace{\mathcal O(N_t+N_p)}_{\text{marginals}}+\underbrace{\mathcal O(|\text{cand}|)}_{\text{cells after prune}}+\underbrace{\mathcal O(p\,k^\star)}_{\text{loads}}
$$

**Transfer semantics** — the reason this matters beyond efficiency: cross-project cells are how a
skill learned in project A becomes available in project B. Setting $\lambda_p$ *low* biases toward
transfer; high biases toward specialization. This is a directly tunable knob on **generalization vs.
specialization**, which no current mem2skills setting exposes.

**Seams.** `mc_epochs.axis_project` column; descriptor marginals in `mc_descriptors`;
`retrieve.py`. Ship behind `memcache.axes = ["time"]` (single-axis default), `["time","project"]` opt-in.

---

## M7 — Geometric Recency Segmentation (GRS): fixing the paper's log-segmentation

### The defect being fixed

Paper §4.2 log-segmentation is **MSB-first**, so the *largest* segment is the *oldest*
($37\Rightarrow32,4,1$). §5.2 reports the resulting failure directly: Log-Linear underperforms on
NIAH "since huge initial segments overload one memory." For a *lifetime* agent memory this is exactly
backwards — we want fine resolution on recent work (where most queries land) and coarse summaries of
the distant past.

### Formalization

Anchor the geometric decomposition at the **present** and grow backwards. With base epoch size $C_0$
and index $j=0$ = newest:

$$
L^{(N-j)}=\min\Big(C_0\cdot 2^{\,j},\ L-\sum_{l<j}L^{(N-l)}\Big),\qquad j=0,1,2,\dots
$$

$$
N=\Big\lceil\log_2\!\Big(1+\frac{L}{C_0}\Big)\Big\rceil=\mathcal O\big(\log L\big),
\qquad
\text{retrieval } \mathcal O\big(p\log L\big)
$$

Example, $C_0=64$, $L=1000$: epoch sizes newest→oldest $=64,128,256,512,40$. Five checkpoints cover
1000 episodes, with the last week at full resolution.

**Maintenance = Fenwick-style merges.** As $L$ grows, the newest bucket fills and cascades backwards.
The merge operator on checkpoints:

$$
\mathcal M^{(a)}\uplus\mathcal M^{(b)}:\quad
\Sigma=\mathrm{dedupe}_{\mathrm J>1-\theta_{\text{div}}}\big(\Sigma^{(a)}\cup\Sigma^{(b)}\big),
\qquad
\bm c=\frac{n_a\bm c^{(a)}+n_b\bm c^{(b)}}{n_a+n_b},
\qquad
n=n_a+n_b
$$

with values recombined as $\nu_\sigma=\max$ over duplicates (keep the best-verified variant, matching
`updater.py:564` merge-survivor semantics). Descriptor merging is **exact** (means compose), so no
information is lost in the gate; only the skill set is compacted.

**Amortized cost.** Each episode participates in $\mathcal O(\log L)$ merges ⇒ total build
$\mathcal O(L\log L)$, matching the paper's log-segmentation cost bound but with the resolution
gradient reversed.

```
════════════════════════════════════════════════════════════════════════════
Algorithm 12  GRSMAINTAIN — present-anchored geometric epochs with cascade merge
────────────────────────────────────────────────────────────────────────────
Require: existing sealed epochs Ξ (newest-first, sizes n_0, n_1, …);
         base size C_0; growth factor g = 2; new episode batch Δ
Ensure:  Ξ' satisfying n_j ≤ C_0·g^j for all j, ≥ half-full except the newest
────────────────────────────────────────────────────────────────────────────
 1: Ξ ← PREPEND( SEALEPOCH(Δ), Ξ )                       ▷ Algorithm 6
 2: j ← 0
 3: while j < |Ξ| do
 4:     cap ← C_0 · g^j
 5:     if n_j > cap then
 6:         ▷ overflow: merge this epoch into its older neighbour (cascade)
 7:         if j + 1 = |Ξ| then
 8:             Ξ ← APPEND(Ξ, EMPTYEPOCH())              ▷ grow the tail
 9:         end if
10:         Ξ[j+1] ← Ξ[j+1] ⊎ Ξ[j]                       ▷ exact descriptor mean,
11:         Ξ ← DELETE(Ξ, j)                             ▷   dedupe'd skill union
12:         LOG('grs_merge', from=j, into=j+1, n=n_j)
13:         j ← j + 1                                    ▷ neighbour may now overflow
14:     else
15:         j ← j + 1
16:     end if
17: end while
18: ASSERT Σ_j n_j = L                                   ▷ no episode lost
19: return Ξ
────────────────────────────────────────────────────────────────────────────
Amortized: O(log L) merges per batch;  N = O(log(L/C_0));  retrieval O(p log L).
Resolution gradient: FINEST at the present — the inverse of paper §4.2.
════════════════════════════════════════════════════════════════════════════
```

**Honest caveat.** The paper's Table 1 shows **constant-size segmentation beats log segmentation**. We
therefore default to `scheme="constant"` and treat GRS as the opt-in scaling mode for large $L$, with
E4/E6 deciding the crossover. The claim "reversing the gradient fixes log-seg" is *[conjecture]*
until measured — it is a well-motivated hypothesis, not a result.

---

## M8 — Verified-utility attentional bias

Eq. 3 says a memory is whatever minimizes an attentional bias $\mathcal L$. mem2skills already
*computes* a verified utility — it just never uses it as an optimization target. `curator.py:40-46`:

$$
\mathrm{rel}(\sigma)=0.4\cdot\mathrm{rlvr\_pass\_rate}+0.4\cdot\mathrm{prover\_verifier\_score}+0.2\cdot\mathrm{coverage}
$$

Adopt it as the memory's value head and define the inner objective:

$$
\boxed{\ \mathcal L\big(\mathcal M;\bm k,\bm v\big)=-\Big(\lambda_1\,\mathrm{rlvr}+\lambda_2\,\mathrm{pvs}+\lambda_3\,\mathrm{cov}\Big)\ ,\qquad \nu_\sigma=\mathrm{rel}(\sigma)\ }
$$

so that "the memory is optimized in-context" becomes "the checkpoint retains what is *verifiably*
useful," and the GRM read of §3.5 is a $\gamma$-weighted, precondition-masked, verified-utility ranking.
The single-source-of-truth benefit is concrete: `curator.mmr_select` (`curator.py:49`), the SSC value
head, and M5's value update all read the same $\nu$.

**Seam.** Extract `curator._relevance` (`curator.py:40`) into a shared `skill_value` helper — the one
*refactor* this design proposes, and it is a 6-line move. Weights stay at the existing 0.4/0.4/0.2.

---

## M9 — Residual Synthesis: learn only what the cache misses

### The insight

Eq. 6 decomposes the output into *online* + *cached*. Apply that decomposition not to the read, but to
the **write**: if the cache already answers a query, the new epoch's memory does not need to. The
synthesizer's target becomes the **residual**.

$$
\mathcal M^{(s)}\ \leftarrow\ \arg\min_{\mathcal M}\ \sum_{e\in S^{(s)}}\mathcal L\Big(\underbrace{\mathcal M(\bm k_e)}_{\text{to be learned}}+\underbrace{\sum_{i<s}\gamma^{(i)}(\bm k_e)\,\mathcal M^{(i)}(\bm k_e)}_{\text{frozen cache}}\ ;\ \bm v_e\Big)
$$

Practically, an **admission rule** on pattern synthesis. For candidate pattern $P$ with key $\bm k_P$:

$$
\mathrm{Cov}(P)=\max_{\sigma\in\mathrm{Retrieve}(\bm k_P;\ \text{cache})}\mathrm J\big(P,\sigma\big),
\qquad
\text{synthesize}(P)\iff \mathrm{Cov}(P)<\theta_{\text{cov}}
$$

with $\theta_{\text{cov}}=0.75$ default. Contrast with today: `synthesizer.synthesize`
(`synthesizer.py:185`) selects patterns by score threshold and dedupes against the *current library*
only — it has no notion of "the cache already covers this," because there is no cache.

**Why this closes the self-learning loop.** Write pressure is automatically redirected to novelty.
Combined with M5 (surprise gating on episodes) and M1 (resurrection), the system's three write/read
decisions all become **evidence-driven** rather than time-driven:

```
   episodes ──M5 surprise──▶ admit?  ──▶ epoch S^(s) ──M9 residual──▶ synthesize only the gap
        ▲                                                                      │
        │                                                                      ▼
        └──────── M1 resurrection ◀── mc_recalls telemetry ◀── M2/M4 gated read ┘
```

```
════════════════════════════════════════════════════════════════════════════
Algorithm 13  RESIDUALSYNTHESIZE — cache-conditioned pattern admission
────────────────────────────────────────────────────────────────────────────
Require: candidate patterns P (from analyzer.store_patterns); cache C;
         θ_cov; min_score; as_of = start of current epoch
Ensure:  set of patterns actually synthesized + residual telemetry
────────────────────────────────────────────────────────────────────────────
 1: out ← ∅
 2: for P ∈ P sorted by score desc do
 3:     if P.score < min_score then continue              ▷ existing gate, unchanged
 4:     if PATTERNISLOWVALUE(P) then continue             ▷ skill_value.py:232, unchanged
 5:     k_P ← Φ_ISF(P) / ‖·‖₂
 6:     Ĉ ← RESTRICT(C, as_of)                            ▷ frozen cache, no leakage
 7:     R ← RECALL(k_P, Ĉ, mode='grm')                    ▷ Algorithm 14
 8:     Cov ← max_{σ ∈ R.skills} JACCARD(P, σ)  (0 if R empty)
 9:     if Cov ≥ θ_cov then
10:         LOG('residual_skip', P, Cov, covered_by=argmax σ)
11:         BUMPUSAGE(argmax σ)                            ▷ reinforce the covering skill
12:         continue                                       ▷ the cache already knows this
13:     end if
14:     out ← out ∪ { SYNTHESIZE(P) }                      ▷ synthesizer.py:185 path
15: end for
16: return out
════════════════════════════════════════════════════════════════════════════
```

**Line 11 matters.** Skipping is not enough — a skipped pattern is *evidence that the covering skill
is useful*. Bumping its usage feeds `skill_usage` (`schema.py:479`) and therefore M1's resurrection
counter and M8's value. Without this, residual synthesis would silently starve the value signal.

**Seam.** `synthesizer.synthesize` (`synthesizer.py:185`) pattern loop; gate behind
`memcache.residual_synthesis.enabled` (default `false` until E1/E5 validate).

**Risk.** A miscalibrated cache suppresses legitimate learning — the worst possible failure mode
(silent capability loss). Mitigations: (i) default off; (ii) every skip is logged with the covering
skill so suppression is auditable; (iii) hard cap `max_skip_rate=0.5` — if more than half of
candidates are skipped in a run, abort residual mode and fall back to unconditional synthesis with a
warning; (iv) E5 measures held-out task coverage with residual mode on vs. off.

---

# Part V — Integration Architecture

## 5.1 Design constraints (non-negotiable)

Derived from the codebase audit, these bound every choice below:

| # | Constraint | Source |
|---|---|---|
| C1 | **No new runtime dependencies.** Sparse vectors are `dict[str,float]`; no numpy/torch. | `pyproject.toml:22-26` (click, pyyaml, jinja2) |
| C2 | **Additive-only.** No existing table altered except one CHECK constraint; no existing function signature changed. | schema stability |
| C3 | **Off by default.** `memcache.enabled=false`; every existing test must pass unchanged. | `tests/` (26 unit + integration + e2e) |
| C4 | **Idempotent migration** via the established `_migrate_vN_to_vN+1` pattern. | `db/schema.py:315-340`, `:574` |
| C5 | **No plugin registry exists** — integration is by explicit call sites, not hooks. | `adapters/__init__.py`, no `entry_points` |
| C6 | **Privacy gate mandatory.** Anything written to a checkpoint passes the redactor. | `privacy/redactor.py`, `privacy/amemguard.py` |
| C7 | **Read-only MCP.** MCP surfaces open the DB read-only. | `mcp_tools.open_readonly:30` |

## 5.2 Module layout

```
src/mem2skills/core/memcache/            ← new subpackage, self-contained
├── __init__.py          public API re-exports: recall(), build_cache(), CacheStats
├── features.py          Φ_ISF: sparse dict vectors, ISF table, vocab hashing, cosine
│                          → M2 §3.4     (no deps; dict-based dot product)
├── segments.py          epoch construction: constant | logarithmic | grs
│                          → Alg. 4, Alg. 12 (M7); bi-axial spec (M6)
├── checkpoint.py        SkillMemoryCheckpoint: seal / load / merge (⊎) / digest
│                          → Alg. 6 (M1); precondition compilation π_σ
├── descriptors.py       MeanPooling ĉ^(i), marginals ĉ^(i,·)/ĉ^(·,j), (de)serialize
│                          → Eq. 10, M6
├── gates.py             r^(i), γ^(i), softmax/τ, entropy H(γ), τ calibration
│                          → Eq. 10, Alg. 8 (M2), N-1 drift
├── retrieve.py          Agg operators: residual | grm | ssc | soup | online
│                          → Alg. 1/2/3, Alg. 10 (M4), Alg. 14
├── soup.py              symbolic skill soup over anti_unify skeletons
│                          → Alg. 9 (M3)
├── surprise.py          s_t, momentum S_t, admission, value update
│                          → Alg. 11 (M5)
├── residual.py          cache-conditioned synthesis admission
│                          → Alg. 13 (M9)
└── eval.py              E1–E8 metrics + SIAH/MQSR synthetic suites
                           → Part VII
```

Touched existing files (minimal, additive):

| File | Change | Method |
|---|---|---|
| `db/schema.py` | `SCHEMA_VERSION 4→5`; add `_migrate_v4_to_v5`; wire at `:340` + `:574`; add `'cached'` to `skills.state` CHECK (`:452`) | all |
| `db/queries.py` | new: `insert_epoch`, `get_epochs`, `insert_checkpoint`, `get_checkpoint_skills`, `record_recall`, `get_recalls_since` | all |
| `cli.py` | new `cache` command group; optional call sites in `run` | all |
| `mcp_tools.py` / `mcp_server.py` | `m2s_recall`, `m2s_cache_status`, `m2s_cache_epochs` + resource | §6.2 |
| `config.py` | `memcache:` section in `DEFAULT_CONFIG` | App. B |
| `updater.py` | `:360`, `:400` demote-instead-of-drop (flagged) | M1 |
| `synthesizer.py` | `:185` residual admission (flagged) | M9 |
| `episode_writer.py` | `:134` surprise post-filter (flagged) | M5 |
| `curator.py` | extract `_relevance` (`:40`) to shared helper | M8 |

## 5.3 System architecture

```
┌────────────────────────────────────────────────────────────────────────────────────┐
│                      EXISTING mem2skills PIPELINE (unchanged core)                  │
│                                                                                     │
│  ~/.claude/projects/*.jsonl                                                         │
│         │                                                                           │
│         ▼                                                                           │
│  ┌────────────┐   ┌──────────────┐   ┌────────────┐   ┌─────────────┐  ┌─────────┐ │
│  │  extract   │──▶│  segment_    │──▶│  analyze   │──▶│ synthesize  │─▶│ update  │ │
│  │extractor.py│   │  session     │   │analyzer.py │   │synthesizer  │  │updater  │ │
│  │    :21     │   │segmenter:137 │   │    :96     │   │    :145     │  │  :39    │ │
│  └────────────┘   └──────┬───────┘   └─────┬──────┘   └──────┬──────┘  └────┬────┘ │
│                          │                 │                 │              │      │
│                    EpisodeBundle       Pattern           SKILL.md       tier/state │
└──────────────────────────┼─────────────────┼─────────────────┼──────────────┼──────┘
                           │                 │                 │              │
        ┌──────────────────┴─────────────────┴─────────────────┴──────────────┴─────┐
        │                    MEMORY CACHING ADD-ON  (core/memcache/)                 │
        │                                                                            │
        │  ── WRITE PATH ────────────────────────────────────────────────────────    │
        │                                                                            │
        │   episodes ──▶ surprise.py ──▶ segments.py ──▶ checkpoint.py               │
        │   (stream)      s_t, S_t         epoch spec      SEALEPOCH (Alg. 6)        │
        │                 M5/Alg.11        M7/Alg.12        │                        │
        │                                                    ├─▶ descriptors.py      │
        │                                                    │    ĉ^(i)  (Eq. 10)    │
        │                                                    └─▶ mc_checkpoint_skills│
        │                                                         κ̂_σ, ν_σ, π_σ      │
        │                                                                            │
        │        residual.py ◀── (gates synthesize)  M9/Alg.13                       │
        │                                                                            │
        │  ── READ PATH ─────────────────────────────────────────────────────────    │
        │                                                                            │
        │   RecallQuery ──▶ features.py ──▶ gates.py ──▶ retrieve.py ──▶ RecallResult│
        │    (task text)      Φ_ISF(q)      r^(i),γ^(i)   Agg: residual│grm│ssc│soup │
        │                                   Eq.10/Alg.8   Alg.1/3/10                 │
        │                                        │              │                    │
        │                                        │              └──▶ soup.py (async) │
        │                                        │                   M3/Alg.9        │
        │                                        ▼                                   │
        │                                   mc_recalls (telemetry)                   │
        │                                        │                                   │
        │                                        └──▶ RESURRECT (M1/Alg.7)           │
        │                                        └──▶ N-1 gate-entropy drift alarm   │
        └────────────────────────────────────────────────────────────────────────────┘
                           │                                    │
        ┌──────────────────┴──────────┐         ┌───────────────┴────────────────────┐
        │  QUERY SURFACES (Part VI)   │         │   EVALUATION (Part VII)            │
        │  • m2s cache recall (CLI)   │         │  E1 skill surprisal (PPL)          │
        │  • m2s_recall (MCP)         │         │  E2 SIAH  recall-vs-age            │
        │  • recall() (Python)        │         │  E3 MQSR  multi-query recall       │
        │  • UserPromptSubmit hook    │         │  E4 forgetting curve / AUFC ★      │
        │  • mem2skills://cache/epochs│         │  E5 task utility  E6 efficiency    │
        └─────────────────────────────┘         │  E7 ablations     E8 safety        │
                                                └────────────────────────────────────┘
```

## 5.4 Data model — schema v5

Following `db/schema.py:186` (`_migrate_v3_to_v4`) precedent exactly: idempotent
`CREATE TABLE IF NOT EXISTS`, `INSERT OR IGNORE INTO schema_version`, wired both conditionally at
`:340` and unconditionally at `:574`.

```sql
-- ═══ epochs: the segmentation S^(1..N), optionally bi-axial (M6) ═══
CREATE TABLE IF NOT EXISTS mc_epochs (
    epoch_id        TEXT PRIMARY KEY,      -- 'ep{idx}[-{project}]-{sha1[:8]}'
    idx             INTEGER NOT NULL,      -- 0 = oldest
    axis_project    TEXT,                  -- NULL = time-only axis (M6 off)
    scheme          TEXT NOT NULL CHECK(scheme IN ('constant','logarithmic','grs')),
    start_seq       INTEGER NOT NULL,      -- inclusive episode ordinal
    end_seq         INTEGER NOT NULL,      -- exclusive
    start_ts        TEXT NOT NULL,
    end_ts          TEXT NOT NULL,
    n_episodes      INTEGER NOT NULL,
    sealed_at       TEXT,                  -- NULL ⇒ this is the ONLINE segment M^(s)
    parent_epoch_id TEXT,                  -- set when merged away by GRS (M7)
    FOREIGN KEY (parent_epoch_id) REFERENCES mc_epochs(epoch_id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_mc_epochs_idx     ON mc_epochs(idx);
CREATE INDEX IF NOT EXISTS idx_mc_epochs_sealed  ON mc_epochs(sealed_at);
CREATE INDEX IF NOT EXISTS idx_mc_epochs_project ON mc_epochs(axis_project);

-- ═══ descriptors: MeanPooling(S^(i)) — small, ALWAYS resident (SSC premise) ═══
CREATE TABLE IF NOT EXISTS mc_descriptors (
    epoch_id     TEXT NOT NULL,
    kind         TEXT NOT NULL DEFAULT 'cell'      -- 'cell'|'marg_time'|'marg_project' (M6)
                 CHECK(kind IN ('cell','marg_time','marg_project')),
    vocab_hash   TEXT NOT NULL,            -- invalidation key for vocab drift (M2 risk)
    dim          INTEGER NOT NULL,         -- support size of the sparse vector
    vec_json     TEXT NOT NULL,            -- {"feature": weight, ...} ℓ2-normalized
    n            INTEGER NOT NULL,         -- episodes pooled (enables exact ⊎ merge, M7)
    built_at     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (epoch_id, kind),
    FOREIGN KEY (epoch_id) REFERENCES mc_epochs(epoch_id) ON DELETE CASCADE
);

-- ═══ checkpoints: the sealed memory M^(i)_{L^(i)} ═══
CREATE TABLE IF NOT EXISTS mc_checkpoints (
    checkpoint_id       TEXT PRIMARY KEY,
    epoch_id            TEXT NOT NULL,
    built_at            TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    n_skills            INTEGER NOT NULL,
    init_mode           TEXT NOT NULL      -- §3.4 checkpoint vs independent
                        CHECK(init_mode IN ('checkpoint','independent')),
    base_checkpoint_id  TEXT,              -- M^(s)_0 = M^(s-1)_{L^(s-1)} provenance
    digest              TEXT NOT NULL,     -- sha256[:32] ⇒ idempotent rebuild
    tokens_total        INTEGER NOT NULL DEFAULT 0,   -- Σ c_σ, for M4 budgeting
    UNIQUE (epoch_id, digest),
    FOREIGN KEY (epoch_id)           REFERENCES mc_epochs(epoch_id)        ON DELETE CASCADE,
    FOREIGN KEY (base_checkpoint_id) REFERENCES mc_checkpoints(checkpoint_id) ON DELETE SET NULL
);

-- ═══ the memory contents: Σ^(i) with κ̂_σ, ν_σ, π_σ ═══
CREATE TABLE IF NOT EXISTS mc_checkpoint_skills (
    checkpoint_id   TEXT NOT NULL,
    skill_ref       TEXT NOT NULL,         -- skills.skill_id OR skill_ir.name
    ref_kind        TEXT NOT NULL CHECK(ref_kind IN ('skill','skill_ir')),
    key_vec_json    TEXT NOT NULL,         -- κ̂_σ, ℓ2-normalized sparse
    value_nu        REAL NOT NULL CHECK(value_nu BETWEEN 0 AND 1),   -- M8
    preconditions_json TEXT NOT NULL DEFAULT '[]',                   -- π_σ source
    token_cost      INTEGER NOT NULL DEFAULT 0,                      -- c_σ, M4
    PRIMARY KEY (checkpoint_id, skill_ref, ref_kind),
    FOREIGN KEY (checkpoint_id) REFERENCES mc_checkpoints(checkpoint_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_mc_cs_ref ON mc_checkpoint_skills(skill_ref);

-- ═══ surprise / momentum per episode (M5) ═══
CREATE TABLE IF NOT EXISTS mc_surprise (
    episode_id   TEXT PRIMARY KEY,
    surprise     REAL NOT NULL,            -- s_t = 1 - Jaccard
    momentum     REAL NOT NULL,            -- S_t
    admitted     INTEGER NOT NULL,         -- adm_t
    value_nu     REAL,                     -- ν_t
    computed_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (episode_id) REFERENCES episodes(episode_id) ON DELETE CASCADE
);

-- ═══ recall telemetry: feeds M1 resurrection, N-1 drift, E1-E7 eval ═══
CREATE TABLE IF NOT EXISTS mc_recalls (
    trace_id     TEXT PRIMARY KEY,
    ts           TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    query_hash   TEXT NOT NULL,            -- sha256[:32] of redacted query text
    query_terms  TEXT,                     -- redacted top-ISF terms only (C6)
    project      TEXT,
    mode         TEXT NOT NULL CHECK(mode IN ('online','residual','grm','ssc','soup')),
    k_selected   INTEGER NOT NULL,
    gates_json   TEXT NOT NULL,            -- [{epoch_id, r, gamma}]
    gate_entropy REAL NOT NULL,            -- H(γ)/log|R| — N-1 monitor
    returned_json TEXT NOT NULL,           -- [{skill_ref, score, epoch_id}]
    tokens_used  INTEGER NOT NULL,
    latency_ms   REAL NOT NULL,
    as_of        TEXT                      -- time-travel marker (§6.3)
);
CREATE INDEX IF NOT EXISTS idx_mc_recalls_ts ON mc_recalls(ts);

-- ═══ soups (M3): synthesized, must be verified before surfacing ═══
CREATE TABLE IF NOT EXISTS mc_soups (
    soup_id      TEXT PRIMARY KEY,
    trace_id     TEXT,                     -- originating recall, if any
    cluster_key  TEXT NOT NULL,            -- intent cluster souped
    ir_json      TEXT NOT NULL,            -- the SkillIR
    members_json TEXT NOT NULL,            -- [{skill_ref, epoch_id, gamma}] provenance
    rlvr_pass_rate REAL,
    status       TEXT NOT NULL DEFAULT 'candidate'
                 CHECK(status IN ('candidate','verified','rejected','promoted')),
    created_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (trace_id) REFERENCES mc_recalls(trace_id) ON DELETE SET NULL
);

-- ═══ evaluation runs (Part VII) ═══
CREATE TABLE IF NOT EXISTS mc_eval_runs (
    run_id       TEXT PRIMARY KEY,
    suite        TEXT NOT NULL,            -- 'E1'..'E8'
    variant      TEXT NOT NULL,            -- 'grm'|'ssc'|'soup'|'residual'|'n1_baseline'|…
    config_json  TEXT NOT NULL,
    metrics_json TEXT NOT NULL,
    n_items      INTEGER NOT NULL,
    ts           TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_mc_eval_suite ON mc_eval_runs(suite, variant);
```

**Vector storage decision.** JSON text, not BLOB. Rationale: sparse dicts are small
($\bar\nu\approx 60$ features ⇒ ~1.2 KB), human-inspectable (matters for a memory system users must
trust), and need no pack/unpack code. `memory_entries.embedding_vector BLOB` exists at
`db/schema.py:502` and is dead (never read or written anywhere in `src/`) — we deliberately do **not**
repurpose it, because doing so would couple the add-on to a table with different semantics. If
profiling later shows JSON parsing dominates, a packed BLOB is a drop-in change behind
`descriptors.py`.

## 5.5 Write path sequence

```
m2s extract                                 m2s cache build                m2s update
     │                                             │                             │
     ├─ extractor.extract_from_directory           │                             │
     ├─ episode_writer.build_episodes ──┐          │                             │
     │                                  │          │                             │
     │           [flag M5] surprise.score_stream ◀─┘                             │
     │                    │  s_t, S_t, adm_t → mc_surprise                       │
     │                    ▼                                                       │
     │            (optional) filter non-admitted episodes                         │
     │                                                                            │
     └────────────────────────────────────────────┐                              │
                                                   ▼                              │
                          segments.plan(L, scheme, C0, axes)                      │
                                   │  → epoch specs                               │
                                   ▼                                              │
                          for each unsealed complete epoch:                       │
                              checkpoint.seal(ε)          [Alg. 6]                │
                                ├─ descriptors.pool(ε)    [Eq. 10]                │
                                ├─ privacy.redactor gate  [C6]                    │
                                ├─ M8 value ν_σ                                   │
                                └─ INSERT mc_* rows                               │
                                   │                                              │
                          [flag M7] segments.grs_maintain()  [Alg. 12]            │
                                   │  cascade merges ⊎                            │
                                   ▼                                              │
                          gates.calibrate_tau()            [Alg. 8]               │
                                                                                   │
                          [flag M1] demote evicted/stale → 'cached' ◀──────────────┤
                          [flag M1] resurrect()            [Alg. 7] ◀──────────────┤
                          [flag M3] soup.mine_and_build()   [Alg. 9, async] ◀──────┘
```

**Ordering guarantee.** Epoch sealing is strictly append-only over *complete* epochs; the newest
(incomplete) epoch is the "online memory" $\mathcal M^{(s)}_t$ and is never sealed. This is what makes
the write path idempotent and re-runnable — `digest` deduplicates, so `m2s cache build` twice is a
no-op the second time.

## 5.6 Read path sequence

```
                        recall(RecallQuery)
                                │
              ┌─────────────────┴────────────────┐
              │  1. features.embed(query)        │  Φ_ISF, ℓ2-normalize
              │     vocab_hash check ───────────▶│  mismatch ⇒ raise StaleVocabError
              └─────────────────┬────────────────┘
                                │
              ┌─────────────────┴────────────────┐
              │  2. epoch set selection          │
              │     as_of filter (§6.3)          │  sealed_at ≤ as_of
              │     axis filter (M6)             │
              │     FTS5 prune (N-4)             │  free candidate generation
              └─────────────────┬────────────────┘
                                │
              ┌─────────────────┴────────────────┐
              │  3. gates.score → r^(i), γ^(i)   │  Eq. 10 + recency prior ρ
              │     mode=ssc ⇒ SSCSELECT Alg.10  │  budget-aware top-k
              └─────────────────┬────────────────┘
                                │
              ┌─────────────────┴────────────────┐
              │  4. retrieve.aggregate           │
              │     load only R ∪ {online}       │  ← the SSC saving
              │     score(σ|q) per §3.5          │  γ·⟨q,κ̂⟩·ν·π
              │     dedupe across epochs (max)   │
              │     MMR diversify (N-3)          │  curator.mmr_select
              └─────────────────┬────────────────┘
                                │
              ┌─────────────────┴────────────────┐
              │  5. mode=soup? attach cached soup│  never RLVR on hot path
              │  6. truncate to budget B         │  M4
              │  7. record_recall → mc_recalls   │  redacted; feeds M1/N-1/eval
              └─────────────────┬────────────────┘
                                ▼
                          RecallResult
```

```
════════════════════════════════════════════════════════════════════════════
Algorithm 14  RECALL — the unified read entry point
────────────────────────────────────────────────────────────────────────────
Require: RecallQuery Q = (text, project, tools, B, k, mode, min_γ, as_of, axes)
Ensure:  RecallResult (skills with scores, gates, souped IR or ⊥, telemetry)
────────────────────────────────────────────────────────────────────────────
 1: t₀ ← NOW()
 2: q ← Φ_ISF( Q.text ‖ Q.project ‖ Q.tools ) ;  q ← q/‖q‖₂
 3: if VOCABHASH(q) ≠ stored vocab_hash then raise StaleVocabError
 4: Ξ ← EPOCHS( sealed_at ≤ Q.as_of , axis ∈ Q.axes , project ~ Q.project )
 5: s ← ONLINEEPOCH()                                    ▷ never sealed
 6: if Q.mode = 'online' then  R ← ∅ ;  γ ← {s: 1}
 7: elif Q.mode = 'residual' then R ← Ξ ; γ ← UNIFORM(Ξ ∪ {s})   ▷ Eq. 7 ablation
 8: elif Q.mode ∈ {'grm','soup'} then
 9:     R ← Ξ ;  γ ← GATES(q, Ξ ∪ {s}, τ, ρ)              ▷ Eq. 9/10
10: else  ▷ mode = 'ssc'
11:     R, γ, spent ← SSCSELECT(q, Ξ, B, ε_γ, ε_cov, k_max, τ, ρ)   ▷ Alg. 10
12: end if
13: acc ← EMPTYMAP()                                      ▷ skill_ref → best score
14: for i ∈ R ∪ {s} do
15:     if γ[i] < Q.min_γ then continue
16:     for (σ, κ̂_σ, ν_σ, π_σ) ∈ LOADCHECKPOINTSKILLS(i) do
17:         if not π_σ(q, Q.context) then continue        ▷ NON-LINEARITY (§3.5)
18:         w ← γ[i] · ⟨q, κ̂_σ⟩ · ν_σ
19:         acc[σ] ← MAX(acc[σ], w) ;  acc[σ].epochs ⧺ (i, γ[i])
20:     end for
21: end for
22: ranked ← SORTDESC(acc)
23: ranked ← MMRSELECT(ranked, k=k_max_skills, lam, min_diversity_τ)   ▷ N-3
24: ranked, tokens ← TRUNCATETOBUDGET(ranked, Q.B)        ▷ M4
25: soup ← ⊥
26: if Q.mode = 'soup' then soup ← LOOKUPCACHEDSOUP(CLUSTERKEY(q))  ▷ never build inline
27: H ← −Σ_i γ[i]·log γ[i] / log|R ∪ {s}|
28: RECORDRECALL(trace_id, hash(q), Q.mode, |R|, γ, H, ranked, tokens, NOW()−t₀, Q.as_of)
29: return RecallResult(ranked, γ, soup, tokens, NOW()−t₀, trace_id)
────────────────────────────────────────────────────────────────────────────
Line 17 is load-bearing: without π_σ the read is linear in q and, by the
Cache Non-Degeneracy Proposition (§3.5), the entire cache is redundant.
════════════════════════════════════════════════════════════════════════════
```

## 5.7 Where the add-on plugs into `m2s run`

`cli.run` (`cli.py:753`) hard-codes stage order (`pipeline.stages` at `config.py:90` is declared but
never consumed — a pre-existing inconsistency we do **not** fix here, only note). Insertion points:

```
m2s run  (cli.py:753)
   1. extract        ← unchanged
   1b. [M5] surprise.score_stream          if memcache.surprise.enabled
   2. analyze        ← unchanged
   3. synthesize     ← [M9] residual admission wrapper, if memcache.residual_synthesis.enabled
   4. update         ← [M1] demote-not-drop, if memcache.lifecycle.demote_instead_of_retire
   5. [NEW] cache build                    if memcache.enabled
   6. [M1] cache resurrect                 if memcache.lifecycle.resurrect
   7. [M3] cache soup   (async/optional)   if memcache.soup.enabled
```

All seven flags default such that behavior is byte-identical to today (C3).

---

# Part VI — Query Input Functions

The paper never specifies a query *interface* — in a neural model the query is just the hidden
state $\bm q_t = W_q \bm x_t$. Porting to mem2skills forces the interface to become explicit and
first-class, because the "query" now arrives from a human, a CLI, an MCP client, or a hook. This
part specifies that surface. It is the load-bearing part of the deliverable: **every other part is
only reachable through these functions.**

## 6.1 The core Python API

One module, `src/mem2skills/core/memcache/query.py`, exposes two entry points and three dataclasses.
Everything else in `memcache/` is private to the package.

```python
# src/mem2skills/core/memcache/query.py
from dataclasses import dataclass, field

@dataclass(frozen=True)
class RecallQuery:
    """A single read against the memory cache. Immutable so it can be hashed
    into the trace log for deterministic replay (see E8)."""
    text: str                                  # natural-language task description
    project: str | None = None                 # scope hint -> project axis (M6)
    tools: tuple[str, ...] = ()                # tools already known to be in play
    budget_tokens: int = 4000                  # accelerator-memory analogue (M4)
    k: int | None = None                       # None => derive from budget (Alg 10)
    mode: str = "grm"                          # online|residual|grm|ssc|soup
    min_gamma: float = 0.02                    # epsilon_gamma prune threshold
    include_cached: bool = True                # False => today's semantics exactly
    as_of: str | None = None                   # ISO8601; hide everything newer (6.3)
    axes: tuple[str, ...] = ("time",)          # ("time",) | ("time","project")

@dataclass(frozen=True)
class ScoredSkill:
    skill_id: int
    name: str
    score: float                               # final gated score, Eq. (GRM-read)
    gamma: float                               # gate mass of the winning epoch
    epoch_id: int | None                       # None => online (uncached) state
    precond_ok: bool                           # pi_sigma(q) evaluation
    tokens: int                                # rendered cost, for budget accounting

@dataclass(frozen=True)
class EpochGate:
    epoch_id: int
    label: str                                 # e.g. "t-3 / proj:mem2skill"
    gamma: float
    n_skills: int

@dataclass(frozen=True)
class RecallResult:
    skills: list[ScoredSkill]
    gates: list[EpochGate]                     # full gate distribution, for N-1
    souped: "SkillIR | None"                   # M3 output when mode == "soup"
    tokens_used: int
    latency_ms: float
    trace_id: str                              # key into mc_recall_trace

def recall(conn, query: RecallQuery, *, config: dict) -> RecallResult: ...
def build_cache(conn, *, config: dict) -> "CacheStats": ...
```

Design commitments, each traceable to a constraint in §5.1:

| Commitment | Reason |
|---|---|
| `conn` is passed in, never opened inside | C6 — matches `queries.py:11` convention; keeps tests on the `db_conn` fixture |
| `RecallQuery` is frozen and fully explicit | E8 deterministic replay; no hidden globals |
| `include_cached=False` is a *provable* identity to today's search | C3 — one flag reproduces current behavior byte-for-byte |
| `mode` is a string, not an enum class | C1 — config values arrive from YAML as strings anyway |
| No numpy in the signature or return types | C2 — zero new dependencies |
| `budget_tokens` not `k` is the primary knob | M4 — the context window *is* the accelerator memory |

The full read is Algorithm 14 (§5.6). `recall()` is a thin adapter: normalize the query into
$(\bm q, \pi\text{-context})$, dispatch on `mode`, write the trace row, return.

### 6.1.1 Query featurization

```
════════════════════════════════════════════════════════════════════════════════
 Algorithm 15  BUILDQUERYVECTOR — text -> sparse ISF-weighted query vector
════════════════════════════════════════════════════════════════════════════════
 Require: RecallQuery Q; ISF table W: token -> float (analyzer.py:363);
          vocabulary V of descriptor tokens
 Ensure:  sparse q in R^{|V|} as dict[str,float], ||q||_2 = 1
────────────────────────────────────────────────────────────────────────────────
  1: T <- TOKENIZE(Q.text)                          ▷ reuse curator._tokens, curator.py:30
  2: for each tool in Q.tools do
  3:     T <- T + {"tool:" + tool}                  ▷ tools are high-signal, same space
  4: if Q.project != None then
  5:     T <- T + {"proj:" + Q.project}
  6: q <- {}
  7: for each token in T do
  8:     if token in V then
  9:         q[token] <- q[token] + W.get(token, W_default)   ▷ ISF = log(N/df)
 10: n <- sqrt( sum_{t} q[t]^2 )
 11: if n = 0 then return {}                        ▷ cold vocabulary; caller falls back to FTS5
 12: for each t in q do  q[t] <- q[t] / n
 13: return q
────────────────────────────────────────────────────────────────────────────────
 Cost: O(|T|). No dependency beyond the stdlib. Line 11 is the documented
 degenerate case: an empty q makes every cosine 0, gates uniform, and the read
 collapses to FTS5-only — a safe, not silent, failure (surfaced via
 RecallResult.gates all-equal, which N-1 alarms on).
════════════════════════════════════════════════════════════════════════════════
```

Line 9's `W_default`: unseen tokens get $\log N$ (maximally informative) rather than $0$, matching
the standard IDF smoothing convention and avoiding the pathology where a *novel* task term — exactly
the interesting case — contributes nothing. *[derived]*

## 6.2 The MCP surface

Per C7 the MCP server stays read-only. Three tools and one resource, registered in the existing
style of `mcp_server.py:59-106` with thin wrappers in `mcp_tools.py` (`mcp_tools.py:30` pattern):

```python
# src/mem2skills/mcp/mcp_tools.py  (additions)

def m2s_recall(
    task: str,
    budget_tokens: int = 4000,
    mode: str = "grm",
    k: int | None = None,
    project: str | None = None,
) -> dict:
    """Retrieve skills relevant to `task` from the full lifetime memory cache.

    Unlike m2s_search (FTS5 keyword match over raw sessions) this consults the
    *segmented* memory: every historical epoch is gated by relevance to `task`,
    so skills learned long ago remain reachable without being merged away.
    Returns {"skills": [...], "gates": [...], "tokens_used": int}.
    """

def m2s_cache_status() -> dict:
    """Cache health: n_epochs, n_cached_skills, scheme, last build time,
    gate-entropy of the last 100 recalls (N-1 drift signal), db bytes."""

def m2s_cache_epochs() -> dict:
    """List epochs with id, label, time span, skill count, mean gate mass."""
```

Resource (read-only, matches the existing resource registrations):

```
mem2skills://cache/epochs   ->  JSON epoch manifest, for clients that want to
                                render the memory timeline without a tool call
```

Why `m2s_recall` is a *separate* tool rather than a flag on `m2s_search`: the docstring is the
routing signal an agent uses to choose. Overloading `m2s_search` would make the model's choice
between "keyword search my transcripts" and "consult my gated long-term memory" invisible. *[derived]*

## 6.3 `as_of` — time-travel, and why it is mandatory

`RecallQuery.as_of` restricts every table read to rows with `created_at <= as_of`, including
`mc_epoch`, `mc_checkpoint`, and the skill snapshot. This is not a convenience feature. It is
required by three separate consumers:

1. **Honest offline evaluation (Part VII).** Every metric in E1–E5 is a *prediction* about the
   future given the past. Without `as_of` the cache contains skills synthesized *from* the held-out
   episodes, and every number is leakage. This is the single largest correctness risk in the whole
   evaluation plan.
2. **Algorithm 11 line 5 (M5, surprise admission).** Surprise $\mathcal S_t$ is defined against the
   memory state *before* the episode. Computing it against the current state would make every
   already-absorbed episode look unsurprising, driving admission to zero.
3. **Algorithm 13 line 6 (M9, residual synthesis).** Coverage $\mathrm{cov}$ must be measured
   against the pre-existing library, else a skill trivially "covers" itself.

Implementation: a single `AND created_at <= ?` predicate threaded through the `mc_*` queries in
`memcache/store.py`, defaulting to `'9999-12-31'` when `as_of is None`. Cheap, because every `mc_*`
table indexes `created_at` (§5.4 DDL).

**Falsification hook:** if E2 (SIAH) scores are materially *better* with `as_of=None` than with a
correct `as_of`, that gap is the leakage magnitude, and it is a bug, not a result. Report both.

## 6.4 The CLI surface

New group under `cli.py`, following the existing subcommand shape (`cli.py:552`, `cli.py:1094-1098`):

```
m2s cache build     [--rebuild] [--scheme constant|grs] [--axes time,project]
m2s cache status
m2s cache epochs    [--format table|json]
m2s cache recall    TASK [--budget 4000] [--mode grm] [--k N] [--project P]
                         [--as-of ISO8601] [--format table|json|context]
m2s cache soup      TASK [--dry-run]          # M3, never auto-promotes
m2s cache eval      SUITE [--as-of ISO8601]   # E1..E7 harness entry point
m2s cache resurrect [--dry-run]               # M1
```

`--format=context` is the important one: it emits rendered skill bodies inside a token budget, ready
to be pasted into a prompt. It is the machine-readable format the hook in §6.5 consumes.

```
════════════════════════════════════════════════════════════════════════════════
 Algorithm 16  RENDERCONTEXT — budget-respecting serialization of a RecallResult
════════════════════════════════════════════════════════════════════════════════
 Require: RecallResult R; budget B tokens; header cost h
 Ensure:  string S with TOKENS(S) <= B
────────────────────────────────────────────────────────────────────────────────
  1: S <- HEADER(R)                              ▷ "## Recalled skills (N epochs gated)"
  2: b <- B - h
  3: for each s in R.skills do                   ▷ already sorted by score desc
  4:     body <- RENDERSKILL(s)                  ▷ name + preconditions + procedure
  5:     c <- TOKENS(body)
  6:     if c > b then
  7:         body <- RENDERSKILL_COMPACT(s)      ▷ name + one-line description only
  8:         c <- TOKENS(body)
  9:     if c > b then break                     ▷ even compact does not fit: stop
 10:     S <- S + body ;  b <- b - c
 11: return S
────────────────────────────────────────────────────────────────────────────────
 Property: monotone — raising B never removes a skill that a smaller B included,
 because the loop order is score-descending and independent of B. This makes
 E6's budget sweep interpretable as a pure quality/cost curve. [derived]
════════════════════════════════════════════════════════════════════════════════
```

Line 7's two-tier fallback matters: without it, one oversized skill at rank 1 would starve the whole
budget. With it, degradation is graceful — the head of the ranking always appears, at least by name.

## 6.5 Closing the agentic self-learning loop

The user's stated goal is *agentic continual self-learning*. Parts I–V build the memory; §6.1–6.4
make it queryable. Neither yet makes it *automatic*. The closing move uses machinery the repo
already has: `plugin/hooks/hooks.json` already registers a `Stop` hook that shells out to `m2s`
(`plugin/hooks/on-session-end.sh`), and the plugin test suite already asserts that hook scripts
degrade silently when `m2s` is absent (`tests/integration/test_plugin_structure.py:91`).

Add a second, symmetric hook:

```json
{
  "hooks": {
    "UserPromptSubmit": [
      { "hooks": [ { "type": "command",
          "command": "\"${CLAUDE_PLUGIN_ROOT}/hooks/on-prompt-submit.sh\"" } ] }
    ],
    "Stop": [ /* unchanged: writes new episodes */ ]
  }
}
```

with `on-prompt-submit.sh` doing nothing but:

```sh
#!/bin/sh
# Inject gated long-term memory. Silent no-op if m2s or the cache is absent.
command -v m2s >/dev/null 2>&1 || exit 0
m2s cache recall "$CLAUDE_USER_PROMPT" --format=context --budget 2000 2>/dev/null || exit 0
```

This yields a closed loop with **no new moving parts**:

```
        ┌──────────────────────── the loop ────────────────────────┐
        │                                                          │
  UserPromptSubmit                                             Stop hook
        │                                                          │
        v                                                          v
  m2s cache recall  ──► gated skills injected ──► agent works ──► session written
        ^                    into context             │                 │
        │                                             │                 v
        │                                             │          m2s run (extract..update)
        │                                             │                 │
        └──────────────── mc_epoch / mc_checkpoint ◄───┴─── cache build ─┘
```

Every arrow is either existing code or a component specified in Part V. The only genuinely new
artifact is a 4-line shell script. *[derived]*

Three properties worth stating explicitly, because they are what make this deployable rather than
merely elegant:

- **Fail-open.** Both hooks exit 0 on any error. A broken cache degrades the agent to today's
  behavior, never below it. This mirrors the existing hook's contract, which the test suite already
  enforces.
- **Bounded cost.** `--budget 2000` caps the per-prompt context tax. E6 measures whether that tax
  buys anything; if not, the flag goes to 0 and the hook becomes inert.
- **No write authority.** The read path cannot mutate skills (C7). Learning happens only on `Stop`,
  through the existing, tested pipeline.

---

# Part VII — Evaluation Functions (Metrics and Benchmarks)

The paper evaluates on language-modeling perplexity, needle-in-a-haystack (NIAH), MQAR, and
LongBench. None of these transfer directly — mem2skills has no next-token distribution and no
labeled QA set. But each has a **structural analogue** in the skill-retrieval domain, and
constructing those analogues is what makes the port measurable rather than merely plausible.

The evaluation harness lives in `src/mem2skills/eval/` (new package, dev-only, not shipped in the
plugin) with entry point `m2s cache eval SUITE`.

| ID | Name | Paper analogue | What it falsifies | Cost |
|---|---|---|---|---|
| E1 | Skill Retrieval Surprisal | LM perplexity (Tab. 1–3) | that gating helps at all | cheap |
| E2 | SIAH — Skill-in-a-Haystack | NIAH (Fig. 5) | that long-ago skills stay reachable | cheap |
| E3 | MQSR — Multi-Query Skill Recall | MQAR (Fig. 6) | that capacity grows with $N$ | cheap |
| E4 | ★ Forgetting curve / AUFC | — (novel) | **the core premise** | medium |
| E5 | Task-level utility | LongBench (Tab. 4) | that retrieval changes behavior | expensive |
| E6 | Efficiency envelope | Fig. 4 | that the cost is acceptable | cheap |
| E7 | Ablation ladder | Tab. 5 | the Non-Degeneracy corollary (§3.5) | medium |
| E8 | Safety & regression gates | — | that it is shippable | cheap |

All of E1–E5 are computed with a temporal split and a correct `as_of` (§6.3). Notation: lifetime
episode stream $\mathcal E = (e_1,\dots,e_L)$ ordered by `created_at`; split index $L_{\rm tr}$;
$D_{\rm te} = \{e_n : n > L_{\rm tr}\}$.

## 7.1 E1 — Skill Retrieval Surprisal

**Construction.** The paper's perplexity measures how well the memory predicts the next *token*.
The domain analogue: how well the retrieved skill set predicts the next *tool call*. For a held-out
episode $e$ with observed tool sequence $O_e = (o_1,\dots,o_{m_e})$, query the cache with $e$'s intent
text and the prefix $o_{<n}$, obtaining scored skills $\Sigma$ with procedures $P_\sigma$. Define

$$
\hat p(o \mid o_{<n}) \;=\;
\frac{\sum_{\sigma \in \Sigma} \mathrm{score}(\sigma)\,\mathbb 1[P_\sigma[n] = o] \;+\; \alpha_{\rm sm}}
     {\sum_{o' \in V_{\rm tool}} \left( \sum_{\sigma \in \Sigma} \mathrm{score}(\sigma)\,\mathbb 1[P_\sigma[n] = o'] + \alpha_{\rm sm} \right)}
$$

$$
\mathrm{PPL} \;=\; \exp\!\left(-\frac{1}{|D_{\rm te}|}\sum_{e \in D_{\rm te}} \frac{1}{m_e} \sum_{n=1}^{m_e} \log \hat p(o_n \mid o_{<n})\right)
$$

with add-$\alpha_{\rm sm}$ smoothing ($\alpha_{\rm sm}=0.01$) over the tool vocabulary
$V_{\rm tool}$ so the metric is finite when no retrieved skill matches.

**Why this is the right analogue.** $\mathrm{PPL}$ is $\exp$ of the cross-entropy between the true
next-action distribution and the one *induced by the memory read*. It is exactly the quantity the
paper's perplexity measures, with "token" replaced by "tool call" and "softmax head" replaced by
"score-weighted vote". Lower is better; $\mathrm{PPL} = |V_{\rm tool}|$ is the uninformative floor.

**Prediction.** *[derived]* $\mathrm{PPL}_{\rm GRM} < \mathrm{PPL}_{\rm residual} < \mathrm{PPL}_{N=1}$,
mirroring the paper's variant ordering. If $\mathrm{PPL}_{\rm GRM} \ge \mathrm{PPL}_{N=1}$ the gating
carries no information and Phase 2 of the deployment (§8) must not proceed.

**Caveat (stated, not hidden).** $P_\sigma[n]$ presumes positional alignment between a skill's
procedure and an episode's tool sequence. Real procedures are abstracted and may skip steps. The
harness therefore reports both the strict positional variant above and a *bag* variant using
$\mathbb 1[o \in P_\sigma]$, and treats a disagreement in their orderings as a signal that the
positional assumption is doing the work rather than the memory.

## 7.2 E2 — SIAH (Skill-in-a-Haystack)

**Construction.** The NIAH analogue. Synthesize a *needle skill* $\sigma_{\rm needle}$ with a
guaranteed-unique intent token (a UUID-derived nonce), insert its source episode at lifetime position
$\ell$, rebuild the cache with `as_of` at position $L$, then query with the needle's intent. Report

$$
\mathrm{SIAH}@k(\Delta) \;=\; \Pr\!\left[\sigma_{\rm needle} \in \mathrm{Top}\text{-}k \;\middle|\; L - \ell = \Delta\right],
\qquad \Delta \in \{10^2, 10^3, 10^4\}
$$

averaged over $\ge 20$ independent needle placements per $\Delta$.

Three difficulty tiers, mirroring the paper's pass-key / number / UUID progression:

| Tier | Needle | Query | Tests |
|---|---|---|---|
| (a) | unique intent token | exact token | raw reachability |
| (b) | unique *tool sequence*, common words | tool sequence | non-lexical matching |
| (c) | unique intent, **paraphrased** at query time | paraphrase | ISF-space generalization |

**Why the tiers matter.** Tier (a) is passable by FTS5 alone, so it is a *sanity check, not a result* —
if MC does not beat $N{=}1$ on (a), the plumbing is broken. Tier (c) is the only tier where the gated
cache should have a real advantage, and is therefore the headline of E2. *[derived]*

**Prediction.** $N{=}1$ shows the characteristic cliff: $\mathrm{SIAH}@k$ collapses once $\Delta$
exceeds the merge/evict horizon (`max_skills` / forget half-life $\tau$), because the needle has been
merged away or retired. MC should be approximately flat in $\Delta$, since checkpoints are never
destructively merged. **That flatness is the whole claim of this document, expressed as one curve.**

## 7.3 E3 — MQSR (Multi-Query Skill Recall)

**Construction.** The MQAR analogue for associative capacity. Plant $m$ disjoint
(intent $\to$ skill) pairs, spread uniformly across epochs, then issue all $m$ queries:

$$
\mathrm{MQSR}(m) \;=\; \frac{1}{m}\sum_{j=1}^{m} \mathbb 1\!\left[\sigma_j \in \mathrm{Top}\text{-}k(\bm q_j)\right],
\qquad m \in \{4, 16, 64, 256\}
$$

swept against skill-library size $|V|$ and against $N$ (number of epochs).

**Why.** MQAR is the paper's instrument for showing that *effective capacity* scales — a single
fixed-size state saturates as $m$ grows, while cached states do not. The mem2skills analogue of
saturation is concrete and mechanical: with $N{=}1$ and a bounded library, planting the $m{+}1$-th
skill *evicts* one of the first $m$. So $\mathrm{MQSR}$ for $N{=}1$ should decay roughly like
$\min(1, \texttt{max\_skills}/m)$, while MC decays only as gate selectivity degrades.

**Prediction.** *[derived]* $\mathrm{MQSR}_{N=1}(m)$ falls off a cliff at $m \approx$ `max_skills`;
$\mathrm{MQSR}_{\rm MC}(m)$ degrades gracefully. Crossover point is the practical value of the
add-on and should be reported as a single number.

## 7.4 E4 — Forgetting curve and AUFC ★ headline

This metric has no analogue in the paper — it is the one the *domain* demands, because the failure
mode mem2skills actually has is not context length but **destructive consolidation over time**.

**Construction.** For each held-out episode $e$, let $\sigma^\star(e)$ be its oracle skill (the
skill synthesized from the episode's own cluster, identified by provenance). Let
$a = \mathrm{age}(\sigma^\star)$ in days at query time. Then

$$
\mathrm{Acc}(a) \;=\; \Pr\!\left[\sigma^\star(e) \in \mathrm{Top}\text{-}k \;\middle|\; \mathrm{age}(\sigma^\star(e)) = a\right],
\qquad
\mathrm{AUFC} \;=\; \frac{1}{A}\sum_{a=1}^{A} \mathrm{Acc}(a)
$$

Report the full curve $\mathrm{Acc}(\cdot)$ and the scalar $\mathrm{AUFC}$ (area under forgetting
curve, higher is better), for MC and for the $N{=}1$ baseline, on the *same* DB with the *same*
`as_of`.

**Why this is the headline.** Every other metric can improve for uninteresting reasons (more
candidates retrieved, larger budget). $\mathrm{AUFC}$ isolates the specific claim: *does caching
preserve access to old competence?* And it is directly interpretable — the gap
$\mathrm{AUFC}_{\rm MC} - \mathrm{AUFC}_{N=1}$ is "how much of your past self you stop losing."

**Pre-registered decision rule.** If $\mathrm{AUFC}_{\rm MC} - \mathrm{AUFC}_{N=1} < 0.05$ on a real
user DB with $\ge 300$ sessions, **the premise of this document is wrong** and the add-on should be
abandoned rather than tuned. Stating the number in advance is the only defense against post-hoc
rationalization.

## 7.5 E5 — Task-level utility

**Construction (online, expensive).** Tool-call reduction on matched tasks:

$$
\mathrm{TCR} \;=\; 1 - \frac{\mathbb E\left[|T^{\rm with}|\right]}{\mathbb E\left[|T^{\rm without}|\right]}
$$

where $T$ is the tool-call sequence an agent emits with and without injected recall (§6.5), on the
same task. Requires A/B runs; deferred to Phase 4+.

**Construction (offline proxy, available immediately).** *Oracle-shortcut coverage*: the fraction of
held-out episodes whose observed tool sequence is a (not necessarily contiguous) subsequence of some
retrieved skill's procedure:

$$
\mathrm{OSC}@k \;=\; \frac{1}{|D_{\rm te}|}\sum_{e \in D_{\rm te}} \mathbb 1\!\left[\exists\, \sigma \in \mathrm{Top}\text{-}k : O_e \sqsubseteq P_\sigma\right]
$$

where $\sqsubseteq$ is subsequence containment — computable with the existing `_lcs_indices` helper
(`anti_unify.py`), so no new machinery. $\mathrm{OSC}$ is an *upper bound* on achievable $\mathrm{TCR}$:
if no retrieved skill contains the episode's trajectory, no amount of prompting can shortcut it.

**Why report a bound rather than wait for A/B.** It gates cheaply. If $\mathrm{OSC}@k$ is not
materially above the $N{=}1$ baseline, the expensive online experiment is guaranteed to be a null
result and should not be run. *[derived]*

## 7.6 E6 — Efficiency envelope

Mirrors the paper's Fig. 4 throughput analysis. Report, per mode $\in$ {online, residual, grm, ssc,
soup} and per $N$:

| Quantity | Symbol | Target |
|---|---|---|
| recall latency p50 / p95 | $\lambda_{50},\lambda_{95}$ | $\lambda_{95} < 150\,$ms (hook-tolerable) |
| context tokens emitted | $\mathrm{tok}$ | $\le$ `budget_tokens`, by construction (Alg 16) |
| cache build time | $\beta$ | $O(\lvert\text{skills}\rvert)$, sub-second per 1k skills |
| DB growth | $\Delta_{\rm db}$ | $< 15\%$ over baseline |
| gate computation share | $\lambda_\gamma/\lambda$ | reported, to justify N-4 FTS5 pruning |

The p95 target is not arbitrary: the `UserPromptSubmit` hook is synchronous with the user's keystroke,
so it is the binding constraint on the entire read path. If $\lambda_{95}$ exceeds it, N-4 (FTS5
first-stage routing) and N-5 (warm LRU prefetch) become mandatory rather than optional.

## 7.7 E7 — Ablation ladder

Direct port of the paper's Table 5, which is the most decision-relevant table in the paper because
it isolates *which* mechanism carries the gains.

| Rung | Configuration | Paper's finding | Our prediction |
|---|---|---|---|
| 1 | GRM, full | best | best or tied-best |
| 2 | SSC top-$k$ | 2nd | ≈ rung 1 at lower cost |
| 3 | − context-dependent gate ($\gamma$ uniform) | 40.5 → 33.0 | large drop |
| 4 | − gate entirely (Residual, unweighted sum) | → 32.4 | larger drop |
| 5 | Memory Soup only | below GRM | below GRM |
| 6 | **linear memory, pre-summed, no preconditions** | Eqs. 12–13: cache redundant | **must tie rung 4 exactly** |
| 7 | independent init vs checkpoint init | checkpoint better | checkpoint better |
| 8 | constant-size vs GRS segmentation | constant better | *[conjecture]* GRS better here |

**Rung 6 is the null hypothesis with teeth.** §3.5's Non-Degeneracy Proposition says caching is a
provable no-op when gates are query-independent *and* reads are linear. Rung 6 constructs exactly
that configuration. It must tie rung 4 — if it *beats* rung 4, our implementation has a bug (some
non-linearity leaking in through a path we did not model). If rung 1 fails to beat rung 6, the
corollary's premises are not met in practice and the add-on has no mechanism. Either outcome is
informative; both are checkable.

**Rung 8 is flagged conjecture on purpose.** The paper found constant-size segmentation beats
logarithmic. M7 (Geometric Recency Segmentation) predicts the opposite *in this domain*, on the
grounds that agent memory has a genuine recency prior that a language sequence lacks. We may be
wrong; the ablation is how we find out, and the paper's result is the prior we are betting against.

## 7.8 E8 — Safety and regression gates

Hard gates. Every one must pass before any flag flips on by default.

1. **No PII in checkpoints.** Descriptors and checkpoint blobs pass through the existing
   `privacy/redactor.py`; assert no raw paths, emails, or tokens land in `mc_checkpoint`.
   Test: property-based, seeded with the redactor's own fixtures.
2. **Souped skills gated by verification.** An M3 soup output must pass RLVR
   (`verifier_rlvr.py:51`) before it can be surfaced, and `soup.surface_unverified` defaults
   `false`. A blended skill is a *hypothesis*, not a memory.
3. **Deterministic replay.** Same DB + same `RecallQuery` + same `as_of` ⇒ byte-identical
   `RecallResult` (modulo `latency_ms`). This is why `RecallQuery` is frozen (§6.1).
4. **Off-flag identity.** With `memcache.enabled = false`, the full existing suite must pass
   unchanged and `m2s run` output must be byte-identical to `main`. Verified by golden-file diff, not
   by inspection.
5. **Bounded growth.** `gc.max_cached_skills` enforced; DB size monotone-bounded.
6. **Fail-open hooks.** Both hooks exit 0 with empty stdout when the DB is missing, corrupt, or at an
   older schema version — the contract the existing plugin tests already assert
   (`tests/integration/test_plugin_structure.py:91`).

---

# Part VIII — Deployment Plan

Six phases. Each phase has an **entry gate** (what must be true to start), a **deliverable**, an
**exit gate** (a measurable result, not an opinion), and a **rollback** (how to undo it in one
action). No phase may begin before its predecessor's exit gate is met.

The organizing principle: **every phase before Phase 4 is read-only.** The first four phases can be
shipped, measured, and abandoned without ever having changed what mem2skills writes to disk. This is
deliberate — it front-loads all the evidence and back-loads all the risk.

## 8.0 Phase 0 — Foundations (no behavior change)

| | |
|---|---|
| **Entry** | `main` green; version `0.4.3-dev` |
| **Deliverable** | schema v5 migration; `memcache:` config block, all flags off; `src/mem2skills/core/memcache/__init__.py` skeleton |
| **Exit gate** | full existing suite green; `SCHEMA_VERSION == 5`; fresh DB *and* migrated v4 DB both reach v5 and are structurally identical |
| **Rollback** | revert commit; `mc_*` tables are additive, so an already-migrated DB keeps working with reverted code (unknown tables are ignored) |

Migration follows the exact existing pattern: add `_migrate_v4_to_v5(conn)` alongside
`_migrate_v3_to_v4`, dispatch it from the version ladder in `_create_schema` (`schema.py:315-345`),
**and** call it unconditionally near `schema.py:574` so fresh databases arrive at v5 without
replaying the ladder. Missing that second call site is the one non-obvious way to get this wrong —
it is why fresh DBs currently reach v4.

The structural-identity assertion in the exit gate is the test that catches it: dump
`PRAGMA table_info` for every table on a fresh DB and on a v1→v5 migrated DB and diff. *[derived]*

## 8.1 Phase 1 — Cache construction (still read-only)

| | |
|---|---|
| **Entry** | Phase 0 exit met |
| **Deliverable** | `features.py`, `descriptors.py`, `segments.py`, `store.py`; `m2s cache build`; `m2s cache status`/`epochs` |
| **Exit gate** | build over a real DB ($\ge 300$ sessions) completes; $\beta$ and $\Delta_{\rm db}$ within E6 targets; **no read path consults the cache yet** |
| **Rollback** | `DELETE FROM mc_*` + flag off |

Phase 1 produces data and nothing else. Its value is that it makes Phase 2 measurable: the epoch
manifest and descriptors can be eyeballed (`m2s cache epochs`) before any retrieval logic depends on
them. If descriptors look like noise here, stop — no gating scheme rescues bad features.

## 8.2 Phase 2 — Gated retrieval (the decision point)

| | |
|---|---|
| **Entry** | Phase 1 exit met; descriptors manually sane-checked |
| **Deliverable** | `gates.py` (+ Alg 8 temperature calibration), `retrieve.py` modes `online`/`residual`/`grm`, `query.py` (§6.1), `m2s cache recall` |
| **Exit gate** | **E4 $\mathrm{AUFC}$ gap $\ge 0.05$** vs $N{=}1$; E1 ordering GRM < residual < $N{=}1$; E2 tier (c) beats $N{=}1$; E7 rung 6 ties rung 4 |
| **Rollback** | `memcache.enabled = false` (single config line) |

**This is the go/no-go.** Everything after Phase 2 is elaboration; everything before it is
scaffolding. The exit gate deliberately includes E7 rung 6 (the linear/no-precondition null) so that
a positive E4 result cannot be accepted without also demonstrating *why* it happened.

Temperature calibration (Alg 8) runs here, before the metrics, and its output $\tau$ is recorded in
config rather than tuned per-metric. Tuning $\tau$ against E4 would make E4 a training objective and
its gap meaningless.

## 8.3 Phase 3 — Budgeted selection and query surfaces

| | |
|---|---|
| **Entry** | Phase 2 exit met |
| **Deliverable** | SSC mode (M4, Alg 10) + N-4 FTS5 first-stage routing; MCP tools (§6.2); `--format=context` (Alg 16); `UserPromptSubmit` hook (§6.5) |
| **Exit gate** | E6: $\lambda_{95} < 150$ ms with hook enabled; SSC within noise of GRM at $\le$ half the latency; hooks fail-open under six fault injections (missing DB, corrupt DB, old schema, no `m2s`, empty cache, cold vocabulary) |
| **Rollback** | remove hook entry from `hooks.json`; MCP tools are additive and independently removable |

The fault-injection list is not padding. The hook runs synchronously on every user prompt in every
project on the machine, including projects with no mem2skills DB at all. The cold-vocabulary case
(Alg 15 line 11) is the subtle one: it produces an empty query vector rather than an error, and must
degrade to FTS5 rather than emitting an empty context block with a misleading header.

## 8.4 Phase 4 — Opt-in write-path changes (first irreversible step)

| | |
|---|---|
| **Entry** | Phase 3 exit met; Phase 2 results reproduced on a second DB |
| **Deliverable** | M1 demote-not-retire + resurrection (Alg 6/7); M5 surprise admission (Alg 11); M9 residual synthesis (Alg 13) |
| **Exit gate** | E5 $\mathrm{OSC}@k$ improves; E7 full ladder; **each flag's off-position byte-identical to Phase 3 behavior** |
| **Rollback** | flags off restores today's write semantics; already-demoted skills remain queryable as `cached` and can be bulk-restored to `active` by one `UPDATE` |

The only genuinely irreversible change in the entire plan is the `skills.state` CHECK constraint
gaining `'cached'`. Everything else is additive tables and flags. That single constraint change is
worth calling out in the PR description, because a downgrade to Phase-3 code with `cached` rows
already present would fail the CHECK on the next write.

Mitigation: the v5 migration writes the widened CHECK, and Phase-3 code tolerates unknown states on
read (it filters by `state = 'active'`, which is forward-compatible). Verify this explicitly rather
than assuming it.

## 8.5 Phase 5 — Blending and alternative segmentations (experimental)

| | |
|---|---|
| **Entry** | Phase 4 exit met |
| **Deliverable** | M3 Symbolic Skill Soup (Alg 9), async only; M6 bi-axial time×project grid; M7 GRS (Alg 12) |
| **Exit gate** | soup outputs pass RLVR at $\ge 70\%$ before surfacing; E7 rung 8 resolves the constant-vs-GRS conjecture either way |
| **Rollback** | per-feature flags; soup never enters the hot read path so disabling it cannot affect latency |

M3 stays off the hot path permanently, not just during rollout: anti-unification over $n_{\rm ep}$
checkpoints is the only component whose cost is not bounded by the budget, and a blended skill is a
*generated hypothesis* rather than a retrieved memory. Surfacing unverified soup output would let the
system hallucinate procedures it never executed — the one failure mode that would make the whole
add-on net-negative.

## 8.6 Test plan

New tests, all using the existing `db_conn` fixture from `tests/conftest.py` (which picks up schema
v5 automatically once the migration is wired, so no fixture changes are needed):

```
tests/unit/test_memcache_features.py     ISF weighting, normalization, Alg 15 line-11 degenerate case
tests/unit/test_memcache_segments.py     constant + GRS schemes; boundary/off-by-one; empty stream
tests/unit/test_memcache_gates.py        softmax with temperature; entropy target; uniform collapse
                                         at tau -> inf (the §3.4.1 derivation, as a test)
tests/unit/test_memcache_retrieve.py     each mode; budget monotonicity (Alg 16 property);
                                         include_cached=False == today's search, exactly
tests/unit/test_memcache_store.py        as_of filtering on every mc_* read; '9999-12-31' default
tests/unit/test_memcache_soup.py         anti-unify blend; tau_pre/tau_post asymmetry; RLVR gate
tests/integration/test_memcache_e2e.py   build -> recall -> resurrect round trip on a seeded DB
tests/integration/test_schema_v5.py      fresh == migrated structural identity (Phase 0 exit gate)
```

Two of these are unusual and worth justifying:

- `test_memcache_gates.py` asserting **uniform collapse as $\tau \to \infty$** turns the §3.4.1
  derivation into an executable claim. If a future refactor silently drops the temperature, this test
  fails rather than the system quietly degrading to the Residual rung.
- `test_memcache_retrieve.py` asserting `include_cached=False` reproduces today's search *exactly*
  makes C3 machine-checked instead of aspirational.

## 8.7 What is explicitly out of scope

Stated so that scope creep is visible if it happens:

- **No embeddings, no vector index, no ANN.** Sparse ISF cosine over dict vectors only (C2).
- **No learned parameters anywhere.** No gate training, no fine-tuning; $\tau$ is *calibrated* by a
  closed-form entropy target, not learned.
- **No changes to the v0.2 Skill-IR pipeline's semantics.** MC reads its outputs; it does not alter
  abstract/verify/curate/compile.
- **No MCP write tools** (C7).
- **No multi-user or shared-cache story.** Local-first, single DB.

---

# Part IX — Novel Integrations Beyond the Core Port

Part IV (M1–M9) derived novel *methods* — new mechanisms inside the memory-caching framework. This
part derives novel *integrations*: places where the cache composes with machinery mem2skills already
has, producing capabilities that neither component has alone. Each is cheap precisely because the
other half already exists.

| ID | Integration | Reuses | New code |
|---|---|---|---|
| N-1 | Gate-entropy drift monitor | `curator.DriftMonitor` (`curator.py:109`) | ~30 lines |
| N-2 | Obsidian export of the cache graph | `adapters/obsidian.py` | ~60 lines |
| N-3 | Cache-conditioned MMR curation | `curator.mmr_select` (`curator.py:40`) | ~15 lines |
| N-4 | FTS5 as the free first-stage router | `patterns_fts`, `tool_uses_fts` | ~20 lines |
| N-5 | Speculative checkpoint prefetch | — | ~40 lines |
| N-6 | The §4.1 equivalence as design argument | — | 0 (framing) |

## 9.1 N-1 — Gate entropy as a first-class drift signal

**Observation.** mem2skills already has a drift detector, but it watches only *skill verification
outcomes*: `DriftMonitor` (`curator.py:109`) keeps a rolling window of pass/fail and quarantines a
skill when its pass-rate decays. It cannot see a different and earlier failure: the memory becoming
*unaddressable*. Gate entropy sees exactly that.

Let $\gamma \in \Delta^{N-1}$ be the gate distribution from a recall. Define normalized entropy

$$
\tilde H(\gamma) \;=\; \frac{H(\gamma)}{\log N} \;=\; \frac{-\sum_{s=1}^{N} \gamma_s \log \gamma_s}{\log N} \;\in\; [0,1]
$$

Two opposite pathologies, both invisible to the existing monitor:

- $\tilde H \to 1$ (**uninformative gates**): every epoch looks equally relevant to every query. Cause:
  vocabulary drift — the user's current work shares no ISF-salient tokens with historical descriptors.
  Response: rebuild descriptors and recalibrate $\tau$. This is the *silent* failure mode, because
  retrieval still returns results; they are simply arbitrary.
- $\tilde H \to 0$ (**gate collapse**): one epoch absorbs all mass regardless of query. Cause:
  degenerate descriptors (e.g. one enormous epoch) or $\tau$ too small. Response: re-segment
  (`m2s cache build --rebuild`), which is what M7's GRS maintenance does anyway.

```
════════════════════════════════════════════════════════════════════════════════
 Algorithm 17  GATEENTROPYMONITOR — extend DriftMonitor to the retrieval layer
════════════════════════════════════════════════════════════════════════════════
 Require: rolling window W of the last w recalls' gate vectors; bounds
          eps_hi = 0.95, eps_lo = 0.15; window w = 100
 Ensure:  status in {ok, uninformative, collapsed}, plus a suggested action
────────────────────────────────────────────────────────────────────────────────
  1: H_bar <- mean over gamma in W of  ENTROPY(gamma) / log |gamma|
  2: if |W| < w/2 then return (ok, none)              ▷ insufficient evidence
  3: if H_bar > eps_hi then
  4:     return (uninformative, "rebuild descriptors; recalibrate tau")
  5: if H_bar < eps_lo then
  6:     return (collapsed, "re-segment: m2s cache build --rebuild")
  7: return (ok, none)
────────────────────────────────────────────────────────────────────────────────
 Cost: O(w N). Stored as one row per recall in mc_recall_trace (already written
 for E8 determinism), so the monitor is pure aggregation over data we keep
 anyway — no new write path. Surfaced by `m2s cache status`. [derived]
════════════════════════════════════════════════════════════════════════════════
```

**Why this is genuinely novel relative to the paper.** In a trained model the gates are learned, so
degenerate gates simply do not survive training — the paper never needs to monitor them. In a
training-free port the gates are *statistics*, and statistics go stale. Monitoring $\tilde H$ is the
substitute for the gradient signal we gave up. *[derived]*

## 9.2 N-2 — Export the cache as an Obsidian knowledge graph

**Observation.** `adapters/obsidian.py` already exists and already exports memories, patterns,
projects, and skills as linked notes — the plugin manifest advertises "Obsidian knowledge graph" as a
headline capability (`plugin/.codex-plugin/plugin.json`). The memory cache is *natively a graph*:
epochs are nodes, gate masses are weighted edges from a query to epochs, and checkpoint membership is
an edge from epoch to skill.

Export shape:

```
vault/
  mem2skills/
    epochs/
      epoch-0007.md        # frontmatter: span, n_skills, top descriptor tokens
                           # body: [[skill-...]] links for members, mean gamma
    skills/
      skill-1234.md        # existing export, plus a new "Epochs" backlink section
    Memory Timeline.md     # index: epochs in temporal order, sizes, labels
```

**Why this matters more than it looks.** The single biggest objection to any memory-caching add-on is
that it turns a legible skill library into an opaque retrieval blob. Obsidian export inverts that:
the growing memory becomes *more* inspectable than the current design, because epochs give the
library a temporal spine it does not currently have. A user can literally look at their own learning
history. That is an argument for the architecture, not just a feature. *[derived]*

Implementation is a new render function following the existing adapter's note-writing conventions;
no changes to the adapter's public surface.

## 9.3 N-3 — Cache-conditioned MMR: making curation query-aware

**Observation.** `curator.mmr_select(pool, *, k=20, lam=0.65, min_diversity_tau=0.30)`
(`curator.py:40`) currently scores candidates with a *static, query-independent* relevance:

$$
\mathrm{rel}(\sigma) \;=\; 0.4\,\mathrm{rlvr}(\sigma) + 0.4\,\mathrm{game}(\sigma) + 0.2\,\mathrm{cov}(\sigma)
$$

Every query gets the same ranking prior. But once the cache exists, we have a query-conditional score
for free — the gated score from Algorithm 14. Substituting it makes curation query-aware:

$$
\mathrm{rel}_{\rm MC}(\sigma \mid \bm q) \;=\; (1-\mu)\,\mathrm{rel}(\sigma) \;+\; \mu \sum_{s=1}^{N} \gamma_s(\bm q)\, \pi_\sigma(\bm q)\, \mathrm{sim}(\bm q, \bm d_\sigma^{(s)})
$$

with $\mu \in [0,1]$ (default $0.5$) blending intrinsic quality against query relevance. Setting
$\mu = 0$ recovers today's behavior exactly — which is how it ships (C3).

**Why this composition is the interesting part.** MMR's diversity term already prevents the retrieved
set from being $k$ near-duplicates. The cache's gate term already prevents old-but-relevant skills
from being unreachable. Composing them yields a set that is diverse *across epochs* — temporally
spread coverage of the task, rather than $k$ variations on whatever the user did last week. Neither
component produces that alone. *[derived]*

Risk, stated: $\mathrm{rel}$ and the gated score are on different scales, so $\mu$ is not a clean
interpolation until both are normalized. Normalize each to its within-pool rank-percentile before
blending. Otherwise $\mu$ silently becomes a hard switch.

## 9.4 N-4 — FTS5 as the free first-stage router

**Observation.** Computing $\gamma_s$ for all $N$ epochs and then scoring all members is $O(N + |\Sigma|)$
cosine evaluations. But the DB already has FTS5 indexes over patterns and tool uses
(`patterns_fts`, `tool_uses_fts` in `schema.py`). A single FTS5 `MATCH` returns a candidate set at
essentially zero marginal cost, since the index is already built and maintained.

Two-stage read (this is the pruning invoked at Algorithm 10 line 2):

$$
\Sigma_{\rm cand} \;=\; \mathrm{FTS5}(\bm q)\ \cup\ \bigcup_{s \,:\, \gamma_s \,\ge\, \epsilon_\gamma} \mathrm{Top}\text{-}m\!\left(\mathcal C^{(s)}\right)
$$

FTS5 supplies high-precision lexical hits; the gated epochs supply the semantic/temporal recall that
FTS5 structurally cannot (it has no notion of "old but relevant"). The union is strictly larger than
either, and the expensive cosine pass runs only over $\Sigma_{\rm cand}$.

**Why the union and not a cascade.** A pure cascade (FTS5 first, gate the survivors) would inherit
FTS5's recall ceiling and thereby destroy the entire point of the cache: SIAH tier (c), the
paraphrased needle, is exactly the case FTS5 misses. The union keeps FTS5 as a *cheap precision
booster* while leaving recall to the gates. Getting this direction wrong would silently null out E2's
headline tier. *[derived]*

Zero new dependencies; zero new indexes.

## 9.5 N-5 — Speculative checkpoint prefetch

**Observation.** E6's binding constraint is the synchronous `UserPromptSubmit` hook. But gate
computation depends only on epoch *descriptors* (small, $N$ of them), while the expensive part is
loading member skills from the winning epochs. Descriptors are tiny enough to keep resident.

Design: an in-process LRU keyed by `epoch_id` holding decoded checkpoint member lists, warmed at two
moments — (i) at `m2s cache build`, prefill with the highest-$\gamma$-mass epochs from
`mc_recall_trace` history; (ii) after each recall, prefetch the runner-up epochs (ranks $k{+}1 \dots k{+}3$)
on the assumption that the next prompt in a session is topically adjacent.

The adjacency assumption is *empirically testable and cheap to test*: measure the epoch-overlap rate
between consecutive recalls in the same session from `mc_recall_trace`. If overlap is below ~50%, N-5
is dead weight and should not be built. *[conjecture]* — flagged, because it is the one integration
here resting on an unverified behavioral assumption.

## 9.6 N-6 — The §4.1 equivalence, as the argument for the whole design

The paper's §4.1 proves that a **compressor layer plus global attention is equivalent to memory
caching with segment size 1 and checkpoint caching**. Read in the mem2skills domain, this is the
cleanest possible statement of what the add-on does, and it is worth ending Part IX on because it
reframes the proposal from "add a feature" to "fill a hole".

mem2skills today already implements *both endpoints* of the memory-caching spectrum, and nothing in
between:

$$
\underbrace{\text{skill library}}_{N \,=\, 1,\ \text{fixed state, destructive merge}}
\qquad\Big|\qquad
\underbrace{\text{FTS5 over raw sessions}}_{N \,=\, L,\ \text{no compression at all}}
$$

- The **skill library** is $N = 1$: a single bounded memory state, updated online, with destructive
  consolidation (merge, evict, exponential forget). Maximum compression, minimum capacity — and the
  forgetting curve E4 measures is the direct consequence.
- **FTS5 keyword search** is $N = L$: every episode retained verbatim, no compression, no
  abstraction, and therefore no *generalization* — it can only find what you literally said before.

The paper's central empirical finding is that **the interior of that spectrum dominates both ends**,
and its §4.1 equivalence shows the two ends are not different kinds of system but the same system at
extreme parameter settings. So the proposal in this document is not "bolt retrieval onto
mem2skills". It is: *mem2skills already is a memory-caching system, mis-parameterized to its two
degenerate limits simultaneously; give it an interior.*

That framing also predicts which of M1–M9 matter most, and the prediction is falsifiable: the
mechanisms that move $N$ off its endpoints (M1 checkpoints, M7 segmentation) should dominate the
mechanisms that merely refine the read (M4 budgeting, M3 soup). E7's ablation ladder is ordered to
test exactly that. *[derived]*

---

# Part X — Risks, Limitations, and Falsification

This part exists because the rest of the document is an argument by analogy, and arguments by analogy
fail quietly. Everything below is stated so that failure is loud.

## 10.1 The central caveat: what the paper's numbers do and do not license

The paper's gains are measured on **trained** models, where $W_u, W_k, W_q$ and the gate parameters
are learned end-to-end by gradient descent on the target distribution. mem2skills has no gradient
training and never will under constraint C2. This port therefore:

- **Keeps** the architecture: segmentation, checkpoint initialization, per-epoch state caching,
  gated aggregation, top-$k$ selection, parameter-space blending.
- **Replaces** every learned map with a statistic: ISF-weighted sparse vectors for keys/queries,
  cosine for similarity, temperature-calibrated softmax for gates, anti-unification for blending.

Consequence, stated plainly: **the paper's effect sizes do not transfer.** The variant *ordering*
(GRM > SSC > Soup > Residual > base) is the transferable prediction, because it follows from the
structure of the aggregation rather than from the specific learned parameters. The magnitudes must be
re-measured from scratch, which is why Part VII builds domain-native metrics rather than reporting
the paper's.

Anywhere this document states a number from the paper it is tagged *[paper]*; anywhere it states a
consequence we derived it is *[derived]*; anywhere it states a belief we cannot yet support it is
*[conjecture]*. Those tags are the audit trail.

## 10.2 Named falsification criteria

Pre-registered. Each is a condition under which a specific claim in this document is **wrong**, with
the action to take.

| # | Claim at risk | Falsifying observation | Action |
|---|---|---|---|
| F1 | **Core premise** (Part III) | E4: $\mathrm{AUFC}_{\rm MC} - \mathrm{AUFC}_{N=1} < 0.05$ on a $\ge$300-session DB | **Abandon the add-on.** Do not tune. |
| F2 | Non-Degeneracy corollary (§3.5) | E7 rung 6 (linear, no preconditions) ties or beats rung 1 (GRM) | Preconditions/non-linearity are not the mechanism; the design's justification collapses — re-derive or abandon |
| F3 | Implementation correctness | E7 rung 6 *beats* rung 4 (Residual) | A non-linearity is leaking through an unmodeled path — **bug**, fix before any further measurement |
| F4 | Gating carries information (§3.4.1) | E1: $\mathrm{PPL}_{\rm GRM} \ge \mathrm{PPL}_{N=1}$, or E7 rung 3 ties rung 1 | Descriptors are uninformative; rebuild features or stop at Phase 1 |
| F5 | M7 GRS conjecture | E7 rung 8: constant-size $\ge$ GRS | Accept the paper's finding; drop M7, keep constant-size |
| F6 | Deployability | E6: $\lambda_{95} \ge 150$ ms even with N-4 + N-5 | Drop the `UserPromptSubmit` hook; MC becomes explicit-invocation only |
| F7 | Retrieval changes behavior (E5) | $\mathrm{OSC}@k$ not above $N{=}1$ baseline | Do not run the expensive online A/B; the result is pre-determined null |
| F8 | Evaluation validity (§6.3) | E2 scores materially better with `as_of=None` | Leakage of that magnitude — **all prior numbers void**, re-run |
| F9 | N-5 adjacency assumption | consecutive-recall epoch overlap $< 50\%$ | Do not build the prefetch cache |
| F10 | Soup safety (E8.2) | RLVR pass-rate on souped skills $< 70\%$ | Keep `surface_unverified = false` permanently; soup stays a dev tool |

F1 and F2 are the two that matter. F1 says the feature is useless; F2 says the feature might work but
for reasons we do not understand, which is worse than useless in a system whose value proposition is
legibility.

## 10.3 Risks not covered by metrics

**R1 — Legibility regression.** The current skill library is a small, human-readable set. A cache with
$N$ epochs and thousands of `cached` skills is not browsable by default. Mitigation: N-2 (Obsidian
export) and `m2s cache epochs` are not nice-to-haves; they are the countermeasure. If N-2 is cut, R1
is unmitigated.

**R2 — Privacy surface expansion.** Checkpoints and descriptors are a *new* place where session
content lands. Any redaction bug now has two homes instead of one. Mitigation: E8.1 routes all
descriptor construction through the existing `privacy/redactor.py` rather than reimplementing;
property-based test seeded from the redactor's own fixtures.

**R3 — Silent staleness.** Descriptors are built once and drift as the user's vocabulary changes.
Unlike a trained model, nothing forces re-fitting. Mitigation: N-1's $\tilde H \to 1$ alarm is the
only detector; without it this failure is invisible because retrieval keeps returning results.

**R4 — Monotone DB growth.** `mc_*` tables grow with lifetime, not with active library size — that is
the point, and also the cost. Mitigation: `gc.max_cached_skills` bound + E6's $\Delta_{\rm db} < 15\%$
gate. Note the tension: aggressive GC reintroduces exactly the destructive forgetting MC exists to
prevent, so GC pressure should be reported alongside E4 rather than tuned independently.

**R5 — Two coexisting pipelines.** mem2skills already carries a legacy path and the v0.2 Skill-IR
path (`--v2`). MC reads skill state produced by both. Divergence between them becomes an MC bug
surface. Mitigation: MC consumes only the persisted `skills` rows and `mc_*` tables — never
pipeline-internal structures — so it is agnostic to which pipeline wrote them (C6).

**R6 — Complexity budget.** This document specifies 11 new modules, 7 new tables, 9 methods, 6
integrations, and 8 evaluation suites. That is more than the value of the feature if only the core
works. Mitigation: the phase gates in Part VIII are ordered so that **Phase 2 alone is a shippable
product** (build + gated recall, ~4 modules, 3 tables). Everything from Phase 3 onward is optional and
independently justified by its own exit gate. If the plan is cut for scope, cut from the end.

## 10.4 Known limitations of the design as specified

1. **Positional alignment assumption** in E1: skill procedures are treated as positionally comparable
   to observed tool sequences. Real procedures are abstracted. Mitigated by reporting the bag variant
   alongside (§7.1), not solved.
2. **No cross-project transfer modeling.** M6's project axis *separates* projects; nothing explicitly
   models "this pattern from project A applies to project B." The factorized gate permits it but does
   not encourage it.
3. **Cold start.** With few sessions, $N$ is small, ISF is noisy, and MC $\approx$ $N{=}1$. The add-on
   has no value below roughly 100 sessions and should default off until then. This is a feature, not
   a bug, but it means new users never see the benefit.
4. **Single similarity function.** Everything rests on ISF-weighted cosine over token sets. Any task
   whose relevance is not lexically expressible is invisible to the gates. Embeddings would fix this
   and are excluded by C2 — an explicit, revisitable trade.
5. **`as_of` correctness is load-bearing and easy to break.** One un-threaded query in `store.py`
   silently voids every metric in Part VII. Mitigated by making it a per-function unit test
   (`test_memcache_store.py`), not a convention.

---

# Appendix A — Symbol Table

| Symbol | Meaning | First use |
|---|---|---|
| $L$ | sequence / lifetime episode-stream length | §1.1 |
| $N$ | number of segments (epochs) | §1.1 |
| $C$ | segment (epoch) size | §1.6 |
| $C_0$ | base epoch size, constant scheme | §5.4 |
| $s$ | segment / epoch index, $1 \le s \le N$ | §1.2 |
| $\mathcal M^{(s)}_t$ | memory state of segment $s$ at step $t$ | Eq. (3) |
| $\mathcal M^{(s)}_{L^{(s)}}$ | cached final state of segment $s$ | Eq. (5) |
| $\bm x_t, \bm k_t, \bm v_t, \bm q_t$ | input, key, value, query vectors | §1.1 |
| $\bm u_t$ | gate input; paper sanctions $\bm u_t = \bm q_t$ | Eq. (9) |
| $W_k, W_v, W_q, W_u$ | learned projections (**not ported**) | §1.1 |
| $\gamma_s$ | gate mass on epoch $s$, $\sum_s \gamma_s = 1$ | Eq. (10) |
| $\tau$ | gate softmax temperature | §3.4.1 |
| $\tilde H(\gamma)$ | normalized gate entropy $H(\gamma)/\log N$ | §9.1 |
| $\mathcal S_t$ | surprise (momentum of memory-loss gradient) | Eq. (35) |
| $\Phi_{\rm ISF}$ | training-free featurizer, ISF-weighted sparse vector | §3.4 |
| $\bm d^{(s)}_\sigma$ | descriptor of skill $\sigma$ in epoch $s$ | §3.4 |
| $\pi_\sigma(\bm q)$ | precondition mask of skill $\sigma$ under query | §3.5 |
| $\nu_\sigma$ | verified-utility value of skill $\sigma$ (M8) | §4.8 |
| $\sigma$ | a skill | §3.3 |
| $\mathcal C^{(s)}$ | checkpoint: member skill set of epoch $s$ | §5.4 |
| $k$ | top-$k$ epochs retained by SSC | Eq. (16) |
| $\epsilon_\gamma$ | gate-mass prune threshold | §6.1 |
| $B$ | context token budget | Alg 16 |
| $\mu$ | MMR/cache blend weight (N-3) | §9.3 |
| $\tau_{\rm pre}, \tau_{\rm post}$ | soup pre/post-condition agreement thresholds | §4.3 |
| $\beta, \eta, \theta_{\rm adm}$ | surprise momentum, rate, admission threshold (M5) | §4.5 |
| $\mathrm{PPL}$ | skill retrieval surprisal (E1) | §7.1 |
| $\mathrm{SIAH}@k(\Delta)$ | skill-in-a-haystack recall at lifetime distance $\Delta$ | §7.2 |
| $\mathrm{MQSR}(m)$ | multi-query skill recall over $m$ planted pairs | §7.3 |
| $\mathrm{Acc}(a), \mathrm{AUFC}$ | forgetting curve and its area (★ headline) | §7.4 |
| $\mathrm{TCR}, \mathrm{OSC}@k$ | tool-call reduction; oracle-shortcut coverage | §7.5 |
| $\lambda_{50}, \lambda_{95}$ | recall latency percentiles | §7.6 |
| $\Delta_{\rm db}$ | database growth vs baseline | §7.6 |
| $L_{\rm tr}, D_{\rm te}$ | temporal split index; held-out episode set | Part VII |

# Appendix B — Config Reference

Full `memcache:` block, merged into `DEFAULT_CONFIG` (`config.py:16-153`) and overridable from
`~/.claude/mem2skills/config.yaml` via the existing deep-merge + dotted-key access. **Every default
below is chosen so that the system's behavior is byte-identical to today (C3).**

```yaml
memcache:
  enabled: false                  # master switch; false => zero behavior change
  scheme: constant                # constant | grs   (M7)
  base_epoch_size: 64             # C_0, episodes per epoch
  axes: [time]                    # [time] | [time, project]   (M6)

  gate:
    tau: 0.10                     # softmax temperature; MUST be << 1 (see 3.4.1)
    rho: 0.0                      # recency prior weight on gate logits
    target_entropy: 0.60          # calibration target for Alg 8 (normalized)

  ssc:                            # M4 — budgeted top-k selection
    k_max: 8                      # hard cap on epochs consulted
    budget_tokens: 4000           # accelerator-memory analogue
    eps_gamma: 0.02               # prune epochs below this gate mass
    eps_cov: 0.90                 # stop when cumulative gate mass reaches this

  soup:                           # M3 — symbolic parameter-space blending
    enabled: false
    tau_pre: 0.20                 # precondition agreement: permissive
    tau_post: 0.80                # postcondition agreement: strict (safety asymmetry)
    surface_unverified: false     # NEVER true by default (E8.2, F10)
    n_ep: 3                       # epochs blended
    m_min: 2                      # min contributing skills

  surprise:                       # M5 — write admission
    enabled: false
    beta: 0.90                    # momentum
    eta: 0.30                     # step size
    theta_adm: 0.35               # admission threshold

  residual_synthesis:             # M9
    enabled: false
    theta_cov: 0.75               # coverage above which synthesis is skipped
    max_skip_rate: 0.50           # safety valve: never skip more than half

  lifecycle:                      # M1 — checkpoints instead of destruction
    demote_instead_of_retire: false
    resurrect: false
    theta_res: 0.55               # resurrection score threshold
    n_res: 3                      # max resurrections per run
    W: 30                         # resurrection evidence window (days)

  curation:                       # N-3
    mu: 0.0                       # 0.0 => today's static MMR relevance exactly

  monitor:                        # N-1
    window: 100
    eps_hi: 0.95                  # tilde-H above this => uninformative gates
    eps_lo: 0.15                  # below this => gate collapse

  gc:
    max_cached_skills: 20000      # bound on monotone growth (R4)
```

Note the pattern: `soup.surface_unverified`, `curation.mu`, and every `enabled` default to the value
that makes the corresponding mechanism inert. The config file itself is therefore the proof of C3 —
a reviewer can verify "no behavior change by default" by reading defaults, without reading code.

# Appendix C — File Manifest

New files. Nothing in this manifest modifies existing semantics; the modified-file column lists only
additive changes (new migration, new config keys, new subcommands, new tools).

```
src/mem2skills/core/memcache/
  __init__.py            public re-exports: recall, build_cache, RecallQuery, RecallResult
  features.py            Phi_ISF; Alg 15 BUILDQUERYVECTOR; sparse cosine (no numpy)
  descriptors.py         per-skill, per-epoch descriptor construction (via redactor)
  segments.py            Alg 4 segmentation schemes; Alg 12 GRSMAINTAIN (M7)
  checkpoints.py         Alg 6 SEALEPOCH; Alg 7 RESURRECT (M1)
  gates.py               Eq. (8-10) GRM gates; Alg 8 CALIBRATEGATETEMPERATURE (M2)
  retrieve.py            Alg 14 RECALL; Alg 10 SSCSELECT (M4); modes online|residual|grm|ssc
  soup.py                Alg 9 SKILLSOUP over anti_unify (M3)
  surprise.py            Alg 11 SURPRISEADMIT (M5)
  residual.py            Alg 13 RESIDUALSYNTHESIZE (M9)
  store.py               all mc_* SQL; as_of threading (6.3); mc_recall_trace writes
  render.py              Alg 16 RENDERCONTEXT
  monitor.py             Alg 17 GATEENTROPYMONITOR (N-1)

src/mem2skills/eval/
  __init__.py
  harness.py             temporal split, as_of orchestration, suite dispatch
  e1_surprisal.py        PPL, positional + bag variants
  e2_siah.py             needle synthesis/placement, tiers (a)(b)(c)
  e3_mqsr.py             multi-query planting and sweep
  e4_forgetting.py       Acc(a), AUFC   [headline]
  e5_utility.py          OSC@k offline proxy; TCR harness stub
  e6_efficiency.py       latency/token/growth envelope
  e7_ablation.py         8-rung ladder, incl. rung 6 null hypothesis
  e8_gates.py            safety + regression assertions

plugin/hooks/
  on-prompt-submit.sh    4-line fail-open recall injection (6.5)

tests/unit/
  test_memcache_features.py    test_memcache_segments.py    test_memcache_gates.py
  test_memcache_retrieve.py    test_memcache_store.py       test_memcache_soup.py
tests/integration/
  test_memcache_e2e.py         test_schema_v5.py
```

Modified files (additive only):

| File | Change |
|---|---|
| `src/mem2skills/db/schema.py` | `SCHEMA_VERSION = 5`; `_migrate_v4_to_v5`; ladder dispatch + unconditional fresh-DB call; widened `skills.state` CHECK |
| `src/mem2skills/config.py` | `memcache:` block in `DEFAULT_CONFIG` (Appendix B) |
| `src/mem2skills/cli.py` | `m2s cache` group (§6.4); optional stage hooks in `run` (§5.7) |
| `src/mem2skills/mcp/mcp_tools.py` | `m2s_recall`, `m2s_cache_status`, `m2s_cache_epochs` |
| `src/mem2skills/mcp/mcp_server.py` | registrations + `mem2skills://cache/epochs` resource |
| `src/mem2skills/core/curator.py` | optional cache-conditioned relevance, `mu` default 0.0 (N-3) |
| `src/mem2skills/adapters/obsidian.py` | epoch notes + Memory Timeline index (N-2) |
| `plugin/hooks/hooks.json` | `UserPromptSubmit` entry |

---

## Closing statement

The paper's contribution is a framework in which a fixed-size memory and an uncompressed context are
the two degenerate limits of one parameterized system, and its empirical contribution is that the
interior of that space dominates both limits.

mem2skills currently sits at both limits at once: a bounded, destructively-consolidated skill library
($N = 1$) beside verbatim FTS5 search over raw sessions ($N = L$). It has no interior. This document
specifies that interior — epochs, checkpoints, query-conditioned gates, budgeted selection — under
three hard constraints: no new dependencies, no learned parameters, and no change to default behavior.

The design is falsifiable at ten named points (§10.2), and it is shippable at Phase 2 (§8.2) with four
modules and three tables. If E4's forgetting-curve gap does not materialize, the correct action is to
delete it, not to tune it.
