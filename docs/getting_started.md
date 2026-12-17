# Getting Started with mem2skills

## Prerequisites

- Python 3.10+
- Claude Code (for session data and plugin integration)
- pip or uv

## Installation

```bash
git clone <repository-url> mem2skills
cd mem2skills

# Core install
pip install -e .

# With development tools
pip install -e ".[dev]"

# With MCP server support (for Claude Code plugin)
pip install -e ".[mcp]"
```

## First Run

### 1. Initialize

Create the database and directory structure:

```bash
m2s init
```

This creates:

```
~/.claude/mem2skills/
├── mem2skills.db      # SQLite database (WAL mode)
├── config.yaml        # Configuration file
├── staging/           # Generated skills before promotion
└── archive/           # Retired skills
```

### 2. Extract Sessions

Parse your Claude Code session logs into the database:

```bash
m2s extract
```

The extractor reads JSONL files from `~/.claude/projects/`, including subagent sessions. Processing is incremental — only new or changed files are parsed on subsequent runs.

All data passes through the privacy module before storage: secrets are redacted (34 regex patterns), paths are anonymized, and high-entropy strings (Shannon entropy ≥ 3.5) are filtered.

### 3. Check Status

```bash
m2s status
```

Shows session counts, tool use counts, discovered patterns, skill states, and last pipeline run.

For a deeper, read-only health report — schema version, row counts per table, skills by state, recall readiness (`skills_fts` presence plus the `recall.*` config), and learning readiness (spool size, unattributed impressions, trials in flight) — run:

```bash
m2s doctor
```

### 4. Run the Full Pipeline

```bash
m2s run
```

Runs extract, analyze, synthesize, and update in sequence — plus `learn` when `learning.enabled` is `true` (it no-ops otherwise).

## Claude Code Plugin

For seamless integration with Claude Code, install the plugin:

```bash
# Install MCP dependencies
pip install -e ".[mcp]"

# Register the local marketplace and install the plugin (needs the `claude` CLI)
m2s install-plugin
```

Restart Claude Code after installation. The plugin provides:

- **MCP Server** — Claude can call `m2s_status`, `m2s_search_sessions`, `m2s_recall`, `m2s_run_pipeline`, `m2s_obsidian_sync`, `m2s_obsidian_open`, and `m2s_graph_audit` directly
- **Stop Hook** — auto-extracts sessions after each Claude response (60s throttle), then runs `m2s learn` in the same background subshell (a no-op unless `learning.enabled` is `true`)
- **UserPromptSubmit Hook** — pipes each prompt through `m2s recall` to inject relevant skill descriptions; fail-open (exits 0 and stays silent unless `recall.enabled` is `true`)
- **Slash Commands** — `/m2s-status`, `/m2s-review`, `/m2s-run`, `/m2s-obsidian`
- **Skill** — Claude auto-invokes when you ask about session history or patterns
- **Analyst Agent** — subagent for deep database analysis

## Configuration

Configuration lives at `~/.claude/mem2skills/config.yaml`. Edit it directly or use defaults.

### Paths

| Key | Default | Description |
|-----|---------|-------------|
| `paths.claude_projects` | `~/.claude/projects` | Where Claude Code stores session logs |
| `paths.claude_skills` | `~/.claude/skills` | Where promoted skills are installed |
| `paths.database` | `~/.claude/mem2skills/mem2skills.db` | SQLite database |
| `paths.staging` | `~/.claude/mem2skills/staging` | Pre-promotion skill staging area |
| `paths.archive` | `~/.claude/mem2skills/archive` | Retired skill archive |

### Extraction

| Key | Default | Description |
|-----|---------|-------------|
| `extraction.incremental` | `true` | Only process new/changed files |
| `extraction.batch_size` | `100` | Sessions per processing batch |
| `extraction.max_sessions` | `null` | Cap on total sessions (null = unlimited) |

### Privacy

| Key | Default | Description |
|-----|---------|-------------|
| `privacy.redact_secrets` | `true` | Detect and redact API keys, tokens, etc. |
| `privacy.anonymize_paths` | `true` | Hash usernames in file paths |
| `privacy.entropy_threshold` | `3.5` | Shannon entropy threshold for high-entropy string detection |

### Analysis

| Key | Default | Description |
|-----|---------|-------------|
| `analysis.min_frequency` | `2` | Minimum occurrences to qualify as a pattern |
| `analysis.min_score` | `0.3` | Minimum composite score |
| `analysis.novelty_filter` | `true` | Filter basic-tool-only sequences (BASIC_TOOLS filter) |
| `analysis.include_memory` | `false` | Include memory-derived patterns |
| `analysis.lookback_days` | `180` | How far back to analyze sessions |

### Synthesis

| Key | Default | Description |
|-----|---------|-------------|
| `synthesis.auto_promote` | `false` | When `true`, install staged skills with score ≥ `auto_promote_threshold` automatically. Off by default — review with `m2s list` and install with `m2s promote <name>`. |
| `synthesis.auto_promote_threshold` | `0.85` | Score threshold used only when `auto_promote: true`. |
| `synthesis.max_active_skills` | `20` | Maximum simultaneously active skills |
| `synthesis.max_description_chars` | `16000` | Claude Code skill description budget |

### Lifecycle

| Key | Default | Description |
|-----|---------|-------------|
| `lifecycle.decay_enabled` | `true` | Enable skill decay |
| `lifecycle.fresh_days` | `30` | Days before a skill moves from fresh to aging |
| `lifecycle.aging_days` | `90` | Days before a skill becomes stale |
| `lifecycle.stale_days` | `180` | Days before a skill is eligible for auto-retire |
| `lifecycle.merge_similarity_threshold` | `0.8` | Jaccard threshold for merging similar skills (also gates near-duplicate candidates before minting) |

### Recall

| Key | Default | Description |
|-----|---------|-------------|
| `recall.enabled` | `false` | Master switch for `m2s recall` and the prompt-time injection hook. Off by default — see [Enabling skill recall](#enabling-skill-recall-experimental). |
| `recall.k` | `5` | Maximum skills returned per query |
| `recall.max_tokens` | `800` | Token budget for the rendered context block |
| `recall.lambda_recency` | `0.0` | Weight on `exp(-age / half_life_days)`, added to the reciprocal BM25 position over a 50-row candidate pool. At `0.0` the ranking is byte-identical to plain BM25; raise it only if ablation arm A2 clears the 0.02 nDCG@5 bar (gate G3) |
| `recall.half_life_days` | `14.0` | Recency half-life, read only when `lambda_recency > 0`. Age comes from `last_used`, falling back to `promoted_at`, then `created_at`, then 365 days |

`lambda_recency` is the one scoring term that is implemented: it is what the memory-caching reduction leaves once the cache is removed (see [`memcache_and_mem2skills_v2.md`](memcache_and_mem2skills_v2.md)), so it exists in `recall_skills()` and ships off rather than unwritten. The remaining `recall.*` keys (`lambda_usage`, `lambda_verified`, `mmr_lambda`, `rerank`) are recorded placeholders for scoring terms pending the same ablation study — nothing reads them yet.

### Learning

| Key | Default | Description |
|-----|---------|-------------|
| `learning.enabled` | `false` | Master switch for the whole loop: impression logging, trials, attribution, and evidence-gated promotion. Off by default — see [Enabling continual learning](#enabling-continual-learning-experimental). |
| `learning.trial_slots` | `1` | Staged candidates explored per recall; they occupy the *last* slots of `k`, never displacing an earned result |
| `learning.holdout_rate` | `0.1` | Fraction of recalls logged as impressions but **not** injected — the control arm |
| `learning.min_sessions` | `2` | Distinct sessions of successful application required to promote |
| `learning.min_success_rate` | `0.5` | Wilson lower bound required to promote (and to protect a stale skill from retirement) — 4 clean applications clear it, more once any has failed |
| `learning.attribution_window_min` | `60` | Minutes after recall in which tool use can count as an application |
| `learning.attribution_ttl_days` | `7` | Unattributable after this many days ⇒ `expired`, excluded from evidence entirely |
| `learning.spool_max_bytes` | `1048576` | Impression-spool cap; appends are refused past it |
| `learning.graph_gate.enabled` | `true` | Structural second opinion on promotion, read off the exported knowledge graph. Applies only while `learning.enabled` is `true` |
| `learning.graph_gate.require_provenance` | `true` | KG1: the skill's derivation is on record (pattern edge, reaching a memory or a project) |
| `learning.graph_gate.require_resolvable_links` | `true` | KG2: no wikilink the skill emits points at a missing note |
| `learning.graph_gate.rule_contradiction` | `true` | KG3: no `rule`-type memory within two hops prohibits a token in the skill's tool sequence |

Unlike the remaining `recall.*` placeholders, every `learning.*` key is read by code.

### Obsidian

| Key | Default | Description |
|-----|---------|-------------|
| `obsidian.vault` | `null` | Vault root directory (required for `m2s obsidian sync` in files mode) |
| `obsidian.folder` | `mem2skills` | Subfolder inside the vault owned by mem2skills |
| `obsidian.rest_api.base_url` | `http://127.0.0.1:27123` | Local REST API plugin endpoint (HTTPS: `https://127.0.0.1:27124`) |
| `obsidian.rest_api.api_key_env` | `OBSIDIAN_API_KEY` | Env var holding the API key (the key is never stored in config) |
| `obsidian.rest_api.verify_tls` | `false` | Accept the plugin's self-signed localhost certificate |

See the [Obsidian User Guide](obsidian_user_guide.md) for setup and usage.

## Common Workflows

### Search past sessions

With the MCP server running (via the plugin), Claude can search your session history directly. Or query manually:

```bash
sqlite3 ~/.claude/mem2skills/mem2skills.db \
  "SELECT tool_name, substr(input_params,1,80) FROM tool_uses_fts WHERE tool_uses_fts MATCH 'docker' LIMIT 10"
```

### Promote a staged skill

```bash
m2s promote my-skill-name
```

This moves the skill from `staging/` to `~/.claude/skills/` where Claude Code loads it.

### Enabling skill recall (experimental)

Recall retrieves active skills relevant to a prompt via FTS5 BM25 and renders them into a token-budgeted context block. It ships **disabled by default** — the latency gate passes (p95 ≈ 13–35 ms at 20,000 skills, run-to-run, under the 50 ms gate), but the pre-registered retrieval-quality ablation has not been run yet, so there is no evidence yet that injection helps. To opt in:

```bash
m2s config --set recall.enabled true

# Verify readiness and try it out
m2s doctor
m2s recall "fix a flaky pytest fixture" --k 5 --format text
```

With the plugin installed, the `UserPromptSubmit` hook then injects matching skill descriptions on every prompt. `m2s recall` is safe to leave wired into hooks: it exits 0 silently when disabled, when the database is missing, or when nothing matches. Rendered output passes through the same secret redaction as the rest of the pipeline.

### Enabling continual learning (experimental)

Learning closes the loop: each recalled skill is logged as an *impression*, and
`m2s learn` later checks whether that skill's tool sequence actually recurred in
the session and succeeded. The resulting evidence promotes staged skills and
protects proven skills from age-based retirement. It ships **disabled by default**
— with `learning.enabled: false` nothing is spooled and every lifecycle decision
is identical to v0.4. To opt in:

```bash
m2s config --set recall.enabled true      # learning needs recall to produce impressions
m2s config --set learning.enabled true

# Readiness: schema version, spool size, unattributed impressions, trials in flight
m2s doctor

# Attribute outcomes without writing anything, then for real
m2s learn --dry-run
m2s learn
```

With the plugin installed, the `Stop` hook runs `m2s extract && m2s learn` in the
background after each response, so no manual step is needed.

What to expect, and what not to:

- **Trials.** Only active skills are recalled, so staged skills would never earn
  evidence. `learning.trial_slots` staged candidates therefore ride along in the
  last slots of each recall and are labelled `_(unverified trial candidate)_` in
  the injected block. Set `learning.trial_slots: 0` to turn exploration off.
- **Holdout.** 10% of recalls (`learning.holdout_rate`) log the impression but
  inject nothing. This is the control arm — without it, "the skill was applied"
  only means "we suggested it and then saw its tools".
- **Privacy.** The spool at `~/.claude/mem2skills/impressions.jsonl` (mode 0600)
  stores a SHA-256 fingerprint of the sorted query terms and a term count. Your
  prompt text is never written to it.
- **Idempotence.** Evidence counters are recomputed as aggregates, so running
  `m2s learn` repeatedly is safe.
- **No evidence yet that it helps.** The pre-registered gate **G10** (treatment vs
  holdout application rate over ≥ 30 sessions) is unrun. Treat this as an
  instrument for collecting that evidence, not as a proven improvement.

### Compile skills for other frameworks

`m2s export` is a stub that only prints a "not yet implemented" notice. To emit
skills for other frameworks, compile Skill IRs instead:

```bash
m2s compile --ir-dir ir/active --out dist/ --framework langgraph
m2s compile --ir-dir ir/active --out dist/ --framework all   # claude_code, mcp, langgraph, crewai, letta, obsidian
```

### Browse the knowledge graph in Obsidian

Export memories, patterns, and skills into an Obsidian vault as a wikilinked
note graph:

```bash
m2s obsidian sync --vault ~/Documents/MyVault   # or set obsidian.vault in config
m2s obsidian open                               # open the Home index note
```

The same graph is also read as a validator. `m2s graph audit` runs five
structural checks (KG1–KG5) over it and reports which staged skills a blocking
check would stop from being promoted; it needs no vault, because it audits the
note graph the exporter builds in memory:

```bash
m2s graph audit            # per-check counts, blocked skills with reasons
m2s graph audit --record   # also persist the verdicts to the graph_audits table
```

See [§4.1 of the Obsidian integration notes](obsidian_integration.md#41-the-graph-as-an-assurance-factor-m2s-graph-audit)
for what each check means, and the [Obsidian User Guide](obsidian_user_guide.md)
for graph navigation, live sync into a running instance, and troubleshooting.

## Upgrading

### From 0.4.x to 0.5.0-dev

v0.5.0-dev adds the skill-recall surfaces: schema v5 (`skills_fts` FTS5 index with
sync triggers, plus bitemporal `skills.valid_from` / `valid_to` columns), the
`m2s doctor` and `m2s recall` commands, the `m2s_recall` MCP tool, and the
plugin's `UserPromptSubmit` hook.

It also adds the continual-learning loop: schema v6 (`recall_impressions` table,
four evidence columns on `skills`), the `m2s learn` command, and the `learning.*`
config block; and the graph assurance gate: schema v7 (`graph_audits` table),
the `m2s graph audit` command, the `m2s_graph_audit` MCP tool, and the
`learning.graph_gate.*` keys.

No manual migration step is needed: the v4 → v5 → v6 → v7 migrations are automatic,
additive, and idempotent — an existing database upgrades in place the first time it
is opened, and all pre-existing read paths keep working. Recall stays **off** until
you set `recall.enabled: true` (see
[Enabling skill recall](#enabling-skill-recall-experimental)), and learning stays
**off** until you set `learning.enabled: true` (see
[Enabling continual learning](#enabling-continual-learning-experimental)).

### From 0.1.1 to 0.4.0-dev

v0.4 introduces the **Skill IR pipeline** — a five-stage, agent-agnostic chain
(Mine → Abstract → Verify-RLVR → Verify-Game → Curate) that emits a typed
intermediate representation and compiles it into the format of your target
framework. Stages 3 and 4 are opt-in; the default profile is offline-deterministic.

**Upgrade steps:**

```bash
cd mem2skills
git pull
pip install -e ".[dev]"

# Migrate the database (additive: schema v3 → v4)
m2s init    # idempotent; creates the v0.4 tables alongside v0.1.1's
```

**New CLI commands:**

| Command | Stage | Purpose |
|---------|-------|---------|
| `m2s extract` | 1 | Existing extractor + new bridge that writes the `episodes` table read by Stage 2 |
| `m2s abstract --out <dir>` | 2 | Anti-unify episode clusters into candidate Skill IR YAMLs |
| `m2s verify --ir-dir <in> --out <out> [--enable-game]` | 3+4 | RLVR (deterministic) and optional game stage |
| `m2s curate --ir-dir <in> --out <out>` | 5 | MMR + cluster-dedupe selection of the active set |
| `m2s compile --ir-dir <in> --out <dist> --framework <fw\|all>` | — | Emit framework-native artefacts (claude_code, mcp, langgraph, crewai, letta, obsidian) |
| `m2s skill list [--ir-dir <dir>] [--status candidate\|rlvr_passed\|admitted]` | — | List Skill IRs with derived lifecycle status |
| `m2s skill show <path>` | — | Print one IR or every `*.yaml` in a directory |
| `m2s skill validate <file>` | — | Validate a Skill IR YAML against the schema |

The legacy `m2s analyze`, `m2s synthesize`, `m2s update` commands remain stable.

> **Staging directory.** Pick a separate path for v0.4 IRs (e.g.
> `~/.claude/mem2skills/ir/staging`) so v0.1 SKILL.md folders in
> `paths.staging` don't get mixed in with the new `<name>.yaml` files.
> `m2s list` covers v0.1 staged skills; `m2s skill list` covers v0.4 IRs.

For full details see `docs/new_mem2skills/DEPLOYMENT.md` and `OPERATIONS.md`.

### From 0.1.0 to 0.1.1

**What changed:** The analyzer now filters out low-level tool sequence skills (e.g., `read-edit-bash`, `bash-read-read`) that were just mechanical permutations of basic tools. Error recovery skills are now classified by error type for meaningful naming.

**Upgrade steps:**

```bash
# 1. Pull the latest code
cd mem2skills
git pull

# 2. Reinstall
pip install -e ".[dev]"

# 3. Remove old low-quality skills from ~/.claude/skills/
#    These are the basic-tool-only skills that should never have been created.
#    Review the list first:
ls ~/.claude/skills/ | grep -E '^(read|edit|write|bash|glob|grep|taskupdate)-'

#    Remove them (adjust the pattern to match your skills):
for d in ~/.claude/skills/{read,edit,write,bash,glob,grep,taskupdate}-*; do
  [ -d "$d" ] && echo "Removing: $d" && rm -rf "$d"
done

# 4. Clear old patterns and re-analyze
sqlite3 ~/.claude/mem2skills/mem2skills.db "DELETE FROM patterns WHERE pattern_type = 'tool_sequence';"
sqlite3 ~/.claude/mem2skills/mem2skills.db "DELETE FROM skills WHERE source_type = 'session_pattern' AND state != 'active';"

# 5. Re-run the pipeline
m2s run
```

**Key behavior changes:**
- Tool sequences composed entirely of basic tools (Read, Edit, Write, Bash, Glob, Grep, TaskUpdate, etc.) are no longer extracted as patterns
- Only sequences containing at least one distinctive tool (Agent, WebFetch, NotebookEdit, etc.) become tool sequence skills
- Error recovery patterns are classified by error type (test-failure, file-not-found, import-error, syntax-error, etc.)
- Generic error recovery patterns (unknown error type + all basic tools) are filtered out
- Error recovery skills are named by error type: `test-failure-bash-recovery` instead of `bash-error-read-edit-bash`

## Next Steps

- Read the [Architecture Overview](architecture.md) for system internals
- Read the [Platform Adapters](adapters.md) for multi-platform export details
- Read the [Obsidian User Guide](obsidian_user_guide.md) to browse your knowledge graph in Obsidian
- See [DESIGN.md](DESIGN.md) for the full design document
- See [SKILLS.md](SKILLS.md) for the skill registry specification
