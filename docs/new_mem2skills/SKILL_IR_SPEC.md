# Skill Intermediate Representation (Skill IR) — v1 Specification

**Version:** `skill-ir/v1`
**Status:** binding for `mem2skills` v0.2 and the five v0.2 compilers.
**Reference:** [`DESIGN.md §3.1`](./DESIGN.md), [`ARCHITECTURE.md §5`](./ARCHITECTURE.md).

---

## 1. Purpose

The Skill IR is the **single canonical representation** of an induced skill. Every stage of the pipeline produces, consumes, or annotates a Skill IR record; every compiler emits framework-native artefacts from it. It exists so that:

1. The pipeline is **agent-agnostic**: changing target frameworks adds a compiler, not a rewrite.
2. The library is **typed and verifiable**: pre/post-conditions, parameters, and provenance are first-class.
3. The verifier's signal is **portable**: a skill that passes Stages 3–4 should compile to any of the five targets without re-verification (subject to Phase γ parity testing — DESIGN.md §7).

---

## 2. Canonical YAML form

```yaml
# skill-ir/v1
schema: skill-ir/v1
name: incident-bisect
description: |
  Locate the introducing commit for a regression by bisecting between
  a known-good ref and HEAD. Returns commit SHA and the failing hunk.
preconditions:
  - "git.is_clean_worktree()"
  - "test.is_reproducible(failing_test)"
postconditions:
  - "result.commit matches /^[0-9a-f]{7,40}$/"
  - "git.bisect_log_is_monotone()"
parameters:
  failing_test:
    type: string
    required: true
    description: "Pytest node id or filesystem path to the failing test"
  last_known_good_ref:
    type: string
    required: false
    description: "Optional good ref; default = first parent of HEAD~50"
  budget_seconds:
    type: integer
    required: false
    default: 600
requires_network: false
procedure:
  program: |
    # Pseudocode — actual programs are language-typed in v1.
    good = last_known_good_ref or git.first_parent("HEAD~50")
    git.bisect_start(good=good, bad="HEAD")
    while not git.bisect_done():
        if test.run(failing_test).passed:
            git.bisect_good()
        else:
            git.bisect_bad()
    return {"commit": git.bisect_commit(), "hunk_evidence": git.show_hunk()}
provenance:
  source_episodes: ["ep-01923", "ep-02011", "ep-02143"]
  induction_method: anti-unification
  induction_run: 2026-05-19T10:34:11Z
  confidence: 0.83
verification:
  rlvr_pass_rate: 0.78
  generalization_gap: 0.09
  prover_verifier_score: 0.84
  drift_alarms: 0
  judges:
    - {provider: anthropic, model: claude-sonnet-4-6, votes: 17, conf_mean: 0.79}
    - {provider: openai, model: gpt-5, votes: 15, conf_mean: 0.71}
    - {provider: openweight, model: qwen3-32b-instruct, votes: 14, conf_mean: 0.66}
examples:                                # concrete sample values per parameter
  failing_test:
    - "tests/checkout/test_payment.py::test_refund"
    - "tests/billing/test_invoice.py::test_total"
resources:                               # file paths referenced by source episodes
  - "tests/checkout/test_payment.py"
  - "tests/billing/test_invoice.py"
observed_traces:                         # per-episode tool sequences (broader view)
  - ["Bash", "Read", "Bash", "Edit", "Bash"]
  - ["Bash", "Read", "Bash", "Bash"]
metadata:
  ir_hash: sha256:9f1c…d4e2
  cost_estimate:
    median_tokens: 4200
    median_walltime_seconds: 38
```

---

## 3. Field-by-field semantics

| Field | Type | Required | Constraint |
|---|---|---|---|
| `schema` | string | yes | literal `skill-ir/v1` |
| `name` | string | yes | kebab-case, ≤ 64 chars, unique within library |
| `description` | string | yes | ≤ 1024 chars (Anthropic Skills routing budget) |
| `preconditions` | list[string] | no | typed predicates over agent state |
| `postconditions` | list[string] | no | typed predicates evaluated post-execution |
| `parameters` | map[name → ParamSpec] | no | see §3.1 |
| `requires_network` | bool | no | default `false`; controls Stage 3 sandbox |
| `procedure` | object | yes | exactly one of `steps` or `program` |
| `provenance` | object | yes | see §3.2 |
| `verification` | object | no | populated by Stage 3 + Stage 4 |
| `examples` | map[param → list[any]] | no | concrete sample values per parameter (≤3 each) — surfaces real commands / paths that `${pN_*}` placeholders hide |
| `resources` | list[string] | no | distinct file paths read / edited / globbed by source episodes |
| `observed_traces` | list[list[string]] | no | per-episode tool sequences (≤3) — broader than the anti-unified `procedure.steps` skeleton |
| `metadata` | object | no | hash, cost estimates, free-form |

### 3.1 ParamSpec

```yaml
<name>:
  type: <string|integer|number|boolean|path|json|enum>
  required: <bool>                 # default false
  default: <value>                 # only if required: false
  enum: [<values>]                 # only if type: enum
  description: <string>
```

### 3.2 Provenance

```yaml
provenance:
  source_episodes: [<episode_id>...]                      # required
  induction_method: anti-unification | trace2skill | llm-abstraction
  induction_run: <ISO-8601 timestamp>
  confidence: <0..1>                                       # post-Stage-2 confidence
  refined_from: <skill_id>@<version>                       # only when this IR results from Stage 4 refine
```

### 3.3 Verification

```yaml
verification:
  rlvr_pass_rate: <0..1>                                   # Stage 3 output
  generalization_gap: <-1..1>                              # in-dist minus OOD
  prover_verifier_score: <0..1>                            # Stage 4 output
  drift_alarms: <int>                                      # rolling count
  judges:                                                  # one row per judge
    - {provider, model, votes, conf_mean}
```

### 3.4 Procedure: `steps` vs `program`

- `steps`: declarative ordered list of tool calls / sub-skill invocations. Use when the procedure has data-dependent branching that benefits from per-step inspection.
- `program`: a small program (Python-typed in v1) the executing agent can run. Preferred when substructure is deterministic; pins the procedure against prompt drift (ASI, Wang et al., 2025).

A procedure must declare exactly one. Hybrid declarations (declarative `steps` with a `program` fallback for some steps) are allowed but only via nested IR (see §3.5).

#### 3.4.1 Step shape (declarative `steps:`)

Each step is a mapping. Required: `tool` (or `skill` for sub-skill calls). Optional enrichment fields (populated by the abstractor in v0.20+):

```yaml
- tool: Bash
  args: {command: "git status"}              # constants — same across all source episodes
  params: {command: p0_command}              # arg → parameter binding for varying values
  optional: false                            # true for episode-unique tools recovered from the union
  examples:                                  # ≤3 concrete sample values per varying arg
    command:
      - "ruff check src/"
      - "mypy src/"
      - "pytest tests/"
  exit_codes: [0, 0, 0]                      # observed exit codes across source episodes (≤5)
  error_excerpts:                            # observed stderr / error text (≤3, ≤200 chars each)
    - "tests/test_x.py::test_foo FAILED"
  output_excerpt_sample: "passed"            # one representative stdout excerpt
```

`optional: true` marks a step that appeared in **some** but not all source episodes — recovered from the *union* of tool sequences so episode-unique tools (e.g. `WebFetch`, `Agent`, MCP calls) survive instead of being dropped by the LCS skeleton.

### 3.5 Sub-skills

`steps` may reference other skills by `skill_id`:

```yaml
procedure:
  steps:
    - tool: Bash
      args: {command: "git status --porcelain"}
    - skill: incident-bisect
      args: {failing_test: "{{failing_test}}"}
```

Sub-skill resolution happens at compile time; cycles are forbidden and detected at IR-validation.

---

## 4. JSON Schema (binding)

A complete JSON Schema lives in the repo at `src/mem2skills/core/skill_ir.schema.json`. Excerpt:

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://mem2skills.dev/schema/skill-ir/v1.json",
  "type": "object",
  "required": ["schema", "name", "description", "procedure", "provenance"],
  "properties": {
    "schema": {"const": "skill-ir/v1"},
    "name": {"type": "string", "pattern": "^[a-z][a-z0-9-]{0,63}$"},
    "description": {"type": "string", "maxLength": 1024},
    "preconditions": {"type": "array", "items": {"type": "string"}},
    "postconditions": {"type": "array", "items": {"type": "string"}},
    "parameters": {
      "type": "object",
      "additionalProperties": {
        "type": "object",
        "required": ["type"],
        "properties": {
          "type": {"enum": ["string","integer","number","boolean","path","json","enum"]},
          "required": {"type": "boolean", "default": false},
          "default": {},
          "enum": {"type": "array"},
          "description": {"type": "string"}
        }
      }
    },
    "requires_network": {"type": "boolean", "default": false},
    "procedure": {
      "type": "object",
      "oneOf": [
        {"required": ["steps"]},
        {"required": ["program"]}
      ],
      "properties": {
        "steps": {"type": "array"},
        "program": {"type": "string"}
      }
    },
    "provenance": {
      "type": "object",
      "required": ["source_episodes", "induction_method", "confidence"],
      "properties": {
        "source_episodes": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "induction_method": {"enum": ["anti-unification","trace2skill","llm-abstraction"]},
        "induction_run": {"type": "string", "format": "date-time"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1}
      }
    },
    "verification": {
      "type": "object",
      "properties": {
        "rlvr_pass_rate": {"type": "number", "minimum": 0, "maximum": 1},
        "generalization_gap": {"type": "number", "minimum": -1, "maximum": 1},
        "prover_verifier_score": {"type": "number", "minimum": 0, "maximum": 1},
        "drift_alarms": {"type": "integer", "minimum": 0}
      }
    },
    "examples": {
      "type": "object",
      "additionalProperties": {"type": "array"}
    },
    "resources": {"type": "array", "items": {"type": "string"}},
    "observed_traces": {
      "type": "array",
      "items": {"type": "array", "items": {"type": "string"}}
    }
  }
}
```

> **Backward compatibility.** Pre-v0.20 IRs stashed `examples` / `resources` / `tool_inventory` under `metadata`. The deserializer (`SkillIR.from_dict`) lifts these into the first-class slots when the top-level keys are absent, so legacy YAMLs continue to render rich content through the v0.20+ compilers.

---

## 5. Compiler contracts

Each compiler is a **pure deterministic function** `compile(ir: SkillIR) -> CompiledArtefact` with a paired `validate(artefact) -> Result`. Determinism implies: same IR + same compiler version = byte-identical output.

### 5.1 Claude Code → `SKILL.md`

- Frontmatter from `name` and `description`.
- Body = rationale block (rendered from `provenance.source_episodes` summary) + procedure render.
- If `procedure.program` is present, write to `<name>/scripts/run.py` and reference from the body via Anthropic's progressive-disclosure pattern.
- Pre/post-conditions render as `## Preconditions` / `## Postconditions` checklists.
- `validate()`: parses YAML frontmatter; asserts `len(description) ≤ 1024`; asserts no broken script paths.

### 5.2 LangGraph → `<name>.py` (StateGraph subgraph)

- Generates a Python module exporting `build_graph(state_schema) -> CompiledStateGraph`.
- Preconditions → entry guard node; `steps` → tool nodes; postconditions → exit validator.
- `validate()`: imports the module, calls `build_graph(...)`, asserts `.compile()` succeeds.

### 5.3 CrewAI → `<name>.py` (BaseTool)

- Emits a `BaseTool` subclass.
- `parameters` → Pydantic `args_schema`.
- Preconditions enforced at the top of `_run`.
- `validate()`: imports, instantiates with valid args, asserts no exception.

### 5.4 Letta → `<name>.json`

- `tool` (Letta tool spec) + `core_memory_block` (rationale + Memp-style trajectory exemplar).
- `validate()`: schema-checks the JSON against Letta's published tool/block schema.

### 5.5 MCP → `<name>.tool.json`

- MCP tool spec with `inputSchema` derived from `parameters`.
- The MCP server (`m2s mcp serve`) loads this and registers it dynamically.
- `validate()`: schema-checks against the MCP tool-spec JSON Schema.

---

## 6. Versioning

- `schema: skill-ir/v1` is immutable. Backwards-incompatible changes bump to `skill-ir/v2`; both schemas can coexist in the DB.
- Per-skill `version` integers monotonically increase; Stage 4 `refine` always emits a new version.
- `metadata.ir_hash` is `sha256` of canonical YAML serialization (sorted keys, normalised whitespace).

---

## 7. Authoring conventions (for hand-edits)

mem2skills induces IR automatically, but operators sometimes hand-edit a candidate to fix a wrong abstraction. Conventions:

- **Never** edit `provenance.confidence` or `verification.*` — these are recomputed.
- **Always** bump `version` and add an entry to a `metadata.history` list when you hand-edit.
- Run `m2s skill validate <id>` after any manual edit; it runs the JSON Schema, the cycle detector, and the per-target `validate()` for every enabled compiler.

---

## 8. Examples

The five worked-example skills from [`DESIGN.md §5`](./DESIGN.md) ship as IR fixtures in `tests/fixtures/skill_ir/golden/`:

- `incident-bisect.v1.yaml`
- `schema-migration-dryrun.v1.yaml`
- `flaky-test-stabilizer.v1.yaml`
- `dependency-bump-impact.v1.yaml`
- `prompt-injection-redactor.v1.yaml`

These double as both documentation and CI test inputs (`tests/integration/test_compilers.py` compiles each through all five compilers and runs `validate()`).
