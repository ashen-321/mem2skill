# Skill Registry: Definition, Protocol & Security

Standalone reference for the mem2skills skill registry subsystem. Covers what a skill is, how it moves through its lifecycle, the components that operate on it, the programmatic API, access control, and cross-platform portability.

For implementation details (SQLite schema, Python code), see `DESIGN.md §4.6`.

---

## 1. Definitions

### 1.1 What Is a Skill

A **skill** is a set of structured instructions that teaches a code assistant *how* to perform a specific workflow. Skills are procedures, not preferences.

In its canonical form (the Agent Skills standard), a skill is a `SKILL.md` file with:

- **YAML frontmatter**: Machine-readable metadata (name, description, allowed-tools, invocation rules)
- **Markdown body**: Human/agent-readable instructions loaded when the skill is invoked
- **Supporting files** (optional): `scripts/`, `references/`, `assets/` directories

### 1.2 What Is the Registry

The **skill registry** is the authoritative record of every skill mem2skills has ever created, from initial synthesis through retirement. It tracks:

| Attribute | Purpose |
|-----------|---------|
| Identity | Unique name, display name, source pattern |
| Lifecycle Status | Where the skill is in its journey (staged, installed, retired, etc.) |
| Decay Tier | How fresh the skill is (fresh, active, aging, stale) — orthogonal to status |
| Score | Quality metrics (composite score, frequency, novelty) |
| Provenance | Where the skill came from (session patterns, memory, merged, manual) |
| Version | Content hash, version number, template for regeneration |
| Location | Staging path, installed paths per platform, archive path |
| Timeline | First seen, last seen, installed, refreshed, retired |

The registry lives in `mem2skills.db` (SQLite) — never as loose JSON files.

### 1.3 What Is NOT a Skill

| Category | Goes to | Not a skill because |
|----------|---------|---------------------|
| User preferences ("use pnpm not npm") | `memory/preferences-m2s.md` | One-line behavioral rule, not a multi-step procedure |
| One-off corrections | Auto-memory | Not recurring enough to warrant a skill |
| File path references | Auto-memory | Context, not a procedure |
| Default assistant behavior (Read → Edit → Run) | Nowhere — filtered out | Assistant already does this; zero novelty |

### 1.4 Agent Skills Open Standard

mem2skills generates skills conforming to the **Agent Skills** open standard ([agentskills.io](https://agentskills.io)), which defines a portable skill format adopted by 25+ tools including Claude Code, Cursor, GitHub Copilot, OpenAI Codex CLI, Gemini CLI, JetBrains Junie, and Roo Code.

**Standard fields** (from the Agent Skills spec):

| Field | Required | Description |
|-------|----------|-------------|
| `name` | Yes | Max 64 chars, lowercase + hyphens, matches directory name |
| `description` | Yes | Max 1024 chars, what it does and when to use it |
| `license` | No | License name or reference to bundled file |
| `compatibility` | No | Max 500 chars, environment requirements |
| `metadata` | No | Arbitrary key-value mapping |
| `allowed-tools` | No | Pre-approved tools (experimental, platform-dependent) |

**mem2skills extensions** (stored in `metadata`):

| Extension Key | Description |
|---------------|-------------|
| `metadata.generator` | Always `"mem2skills"` |
| `metadata.pattern_id` | Source pattern ID in the registry |
| `metadata.score` | Composite quality score |
| `metadata.frequency` | Times pattern was observed |
| `metadata.decay_tier` | Current decay tier |
| `metadata.first_seen` | When the pattern was first observed |
| `metadata.last_seen` | When the pattern was last observed |

This separation ensures the SKILL.md is valid per the open standard, with mem2skills-specific tracking in the `metadata` block.

### 1.5 Cross-Platform Scope

mem2skills targets **any code assistant** that supports structured instructions. The canonical output is Agent Skills `SKILL.md`, with export adapters for platform-specific formats:

| Platform | Native Format | Activation Model |
|----------|--------------|------------------|
| **Claude Code** | `SKILL.md` (YAML frontmatter) | Progressive disclosure (description at startup, body on invoke) |
| **GitHub Copilot** | `.instructions.md` (YAML: `applyTo`) | Glob-matched, always injected |
| **Cursor** | `.mdc` (YAML: `description`, `globs`, `alwaysApply`) | Intelligent (agent decides) or glob-matched |
| **Windsurf** | `.md` (plain Markdown, no frontmatter) | Always On, Glob, Model Decision, or Manual |
| **OpenAI Codex CLI** | `AGENTS.md` sections (plain Markdown) | Directory-walk merge, always loaded |
| **Aider** | `CONVENTIONS.md` + `.aider.conf.yml` | Explicit via `read:` config |

The registry stores skills in a **platform-neutral representation** and exports to each format via adapters (see §3.4).

---

## 2. Lifecycle Protocol

### 2.1 Two Orthogonal Dimensions

A skill has two independent properties:

**Lifecycle Status** — where the skill is in its journey:
```
staged ──► installed ──► retired ──► archived
  │                        ▲
  └─► rejected             │
       (terminal)    (manual restore
                      goes back to staged)
```

**Decay Tier** — how fresh an installed skill is (only applies when `status = installed`):
```
pinned ◄──── (manual pin, suspends decay)

fresh ──► active ──► aging ──► stale
  ▲                              │
  └──────────────────────────────┘
         (refresh: new pattern match)
```

These are **orthogonal**. A skill's status is `installed` while its tier cycles between fresh/active/aging/stale independently.

### 2.2 Lifecycle States

| Status | Storage Location | Entry Condition | Exit Condition |
|--------|-----------------|-----------------|----------------|
| `staged` | `staging/<name>/` | Synthesizer generates SKILL.md from pattern | User promotes, rejects, or auto-promote fires |
| `installed` | Platform-specific skill directories | Manual promote or score >= auto_promote_threshold | Manual retire, or auto-retire (stale + score < 0.3) |
| `retired` | `archive/<name>/` | Auto-retire or manual retire | Manual restore (→ staged) or archive |
| `rejected` | DB only | User explicitly rejects from staging | **Terminal** — pattern can re-trigger as a new skill |
| `archived` | `archive/<name>/` | Explicit archive command | **Terminal** unless manually restored |

### 2.3 Decay Tiers (Installed Skills Only)

| Tier | Age Since Last Seen | Effect |
|------|--------------------|-|
| **pinned** | N/A (manual) | Never decays. User explicitly pinned. |
| **fresh** | < `fresh_days` (14) | Full description in context budget. |
| **active** | < `active_days` (60) | Full description in context budget. |
| **aging** | < `aging_days` (120) | Tracked in registry. Platform-dependent handling. |
| **stale** | < `stale_days` (180) | On platforms that support it: disable auto-invocation. |

Decay tier is tracked in the `skill_registry` table. It never requires modifying the installed skill file — platform adapters handle tier-specific behavior at export time.

### 2.4 Transition Rules

Every transition is logged in `skill_transitions` with a reason string. Invalid transitions are rejected.

```python
VALID_STATUS_TRANSITIONS = {
    "staged":    {"installed", "rejected"},
    "installed": {"retired"},
    "retired":   {"staged", "archived"},  # staged = restore for re-review
    "rejected":  set(),                   # terminal
    "archived":  set(),                   # terminal
}
```

**Invariants:**
- A skill exists in exactly ONE status at a time
- An `installed` skill MUST have at least one `installed_path` (per-platform)
- A `staged` skill MUST have a `staging_path`
- `pinned` skills never change decay tier (decay is suspended)
- Rejected skills are terminal — the same pattern can create a new skill with a different name but the rejected entry stays
- Decay tier changes are NOT status transitions — they update `decay_tier` in the registry and are logged separately

### 2.5 Decay Protocol

Decay runs during the `update` phase of every pipeline execution.

```
For each skill where status = 'installed' AND pinned = 0:

    age = now - last_seen

    if age < fresh_days (14):    tier = 'fresh'
    elif age < active_days (60): tier = 'active'
    elif age < aging_days (120): tier = 'aging'
    elif age < stale_days (180): tier = 'stale'
    else:
        if score < 0.3 AND auto_retire = true:
            transition status → 'retired'
            move skill files to archive/
            remove from platform install paths
            continue

    if tier changed:
        update decay_tier in registry
        log tier change (not a status transition)

    if tier == 'stale':
        for each platform adapter:
            adapter.on_stale(skill)  # platform-specific handling
```

Platform-specific stale behavior:
- **Claude Code**: Set `disable-model-invocation: true` (only if content_hash matches)
- **Cursor**: Set `alwaysApply: false` (agent must decide)
- **Copilot/Windsurf/Codex/Aider**: No stale mechanism — just lower priority in description

### 2.6 Refresh Protocol

When a new pipeline run finds a pattern that matches an existing skill:

```
1. Match by: pattern signature → skill's pattern_id
              OR skill_name overlap (Jaccard similarity > 0.7)

2. Update registry:
   - last_seen = now
   - last_refreshed_at = now
   - frequency += new_occurrences
   - score = 0.7 * new_score + 0.3 * existing_score  # EMA, allows decline
   - decay_tier = 'fresh'

3. If pattern has evolved (new steps, different tools):
   - Generate updated SKILL.md
   - version += 1
   - Write to staging (don't overwrite installed)
   - Log: "skill evolved, staged for review"

4. If pattern unchanged:
   - No file changes needed
   - Log: "skill refreshed (tier bumped)"
```

**Score uses exponentially weighted moving average (EMA)**, not monotonic max. This allows scores to decline when patterns become less relevant, keeping the ranking meaningful over time.

### 2.7 Bitemporal Validity (schema v5)

Schema v5 adds two nullable columns to the `skills` table that record when a skill was part of the active set:

| Column | Set when | Semantics |
|--------|----------|-----------|
| `valid_from` | Promotion (staged → installed) | Start of the skill's validity interval |
| `valid_to` | Every retirement path (manual retire, auto-retire, merge, eviction) | End of the validity interval; `NULL` while still active |

This is the standard SCD-Type-2 pattern. It makes `as_of` time travel a single `WHERE` predicate — `recall_skills(conn, query, as_of=...)` keeps only skills with `valid_from <= as_of AND (valid_to IS NULL OR valid_to > as_of)`, reconstructing the active set at any point in time. Skills that pre-date v5 have `NULL` in both columns and are treated as always-valid; the migration is additive and automatic.

These columns do **not** change recovery semantics: retirement was already archival, and `retired_at` + `skill_transitions` already reconstruct history. They make queries cleaner, not the data safer.

### 2.8 Near-Duplicate Pre-Mint Gate

Before minting a new skill, the synthesizer computes Jaccard similarity over tool sequences against every existing **non-retired** skill. If similarity exceeds `lifecycle.merge_similarity_threshold` (default `0.8`), the candidate is skipped and never created. This moves the same check the updater's merge detection performs *after* minting to *before* it, so near-duplicates never enter staging in the first place.

---

## 3. Data Flow

### 3.1 Registration Flow (New Skill)

```
 Pattern (from Analyzer)
    │
    ▼
 ┌──────────────────────┐
 │  Conflict Check       │ ── match found ──► Refresh Flow (§2.6)
 │  (skill_name lookup)  │
 └──────────┬───────────┘
            │ no match
            ▼
 ┌──────────────────────┐
 │  Overlap Detection    │ ── overlap found ──► Create merge proposal
 │  (Jaccard > 0.7)      │                      (continues registration)
 └──────────┬───────────┘
            │
            ▼
 ┌──────────────────────┐
 │  Synthesize SKILL.md  │
 │  (Agent Skills format)│
 └──────────┬───────────┘
            │
            ▼
 ┌──────────────────────┐
 │  Validate SKILL.md    │ ── invalid ──► Log error, skip
 │  (YAML + content)     │
 └──────────┬───────────┘
            │ valid
            ▼
 ┌──────────────────────┐
 │  INSERT skill_registry│
 │  status = 'staged'    │
 └──────────┬───────────┘
            │
            ▼
 ┌──────────────────────┐
 │  Write to staging/    │
 │  <name>/SKILL.md      │
 └──────────┬───────────┘
            │
            ▼
 ┌──────────────────────┐
 │  Score >= threshold?  │
 │  (auto_promote: 0.85) │
 └──────┬──────┬────────┘
   yes  │      │  no
        ▼      ▼
  Install    Await review
  Flow       (stays staged)
```

### 3.2 Installation Flow

```
 Staged Skill (manual or auto)
    │
    ▼
 ┌──────────────────────┐
 │  Check active count   │
 │  vs max_active_skills │
 └──────┬──────┬────────┘
   ok   │      │  at cap
        │      ▼
        │  ┌────────────────────┐
        │  │ Evict lowest-score  │ ── new skill scores lower ──► REJECT install
        │  │ non-pinned skill    │
        │  └────────┬───────────┘
        │           │ evicted
        ▼           ▼
 ┌──────────────────────┐
 │  Check context budget │ ── over critical% ──► REJECT install
 │  (per-platform limit) │
 └──────────┬───────────┘
            │ ok
            ▼
 ┌──────────────────────────────┐
 │  For each enabled platform:   │
 │    adapter.install(skill)     │
 │    record installed_path      │
 └──────────┬───────────────────┘
            │
            ▼
 ┌──────────────────────┐
 │  UPDATE registry      │
 │  status = 'installed' │
 │  content_hash = sha256│
 │  decay_tier = 'fresh' │
 └──────────┬───────────┘
            │
            ▼
 ┌──────────────────────┐
 │  INSERT transition    │
 │  staged → installed   │
 └──────────────────────┘
```

### 3.3 Full Pipeline Data Flow

```
 Session files (per-platform)       Memory / instruction files
 *.jsonl, logs, history             *.md, rules, conventions
        │                                 │
        ▼                                 ▼
 ┌──────────────┐                ┌──────────────────┐
 │  Extractor    │                │ Memory Discovery  │
 │  (platform    │                │ (platform         │
 │   adapter)    │                │  adapter)         │
 └──────┬───────┘                └────────┬──────────┘
        │                                 │
        ▼                                 ▼
 ┌───────────────────────────────────────────────────┐
 │                  mem2skills.db                      │
 │  sessions │ messages │ tool_uses │ memory_entries   │
 └──────────────────────┬───────────────────────────┘
                        │
                        ▼
                 ┌──────────────┐
                 │   Analyzer    │
                 │  (patterns +  │
                 │   scoring)    │
                 └──────┬───────┘
                        │
                        ▼
                 ┌──────────────┐
                 │  patterns     │
                 │  table        │
                 └──────┬───────┘
                        │ score >= threshold
                        ▼
                 ┌──────────────┐
                 │  Synthesizer  │──► staging/<name>/SKILL.md (Agent Skills format)
                 │  + Registry   │──► skill_registry row
                 └──────┬───────┘
                        │
                        ▼
                 ┌──────────────┐
                 │   Updater     │──► decay/refresh/merge/retire
                 │               │──► skill_transitions log
                 └──────┬───────┘
                        │
                        ▼
                 ┌────────────────────┐
                 │  Platform Adapters  │──► Claude Code: ~/.claude/skills/
                 │  (per-target        │──► Cursor: .cursor/rules/
                 │   export)           │──► Copilot: .github/instructions/
                 └────────────────────┘    ──► etc.
```

### 3.4 Portable Skill Format & Export Adapters

#### 3.4.1 Portable Skill Representation

The registry stores skills in a platform-neutral format. Platform adapters translate to each target.

```python
@dataclass
class PortableSkill:
    """Platform-neutral skill representation. Superset of all platform fields."""

    # Universal (Agent Skills standard)
    name: str                      # Unique slug: lowercase, hyphens, max 64 chars
    description: str               # What it does, max 1024 chars
    body: str                      # Markdown instruction content
    license: str | None            # License (optional)
    compatibility: str | None      # Environment requirements (optional)

    # Activation
    triggers: list[str]            # Glob patterns for file-scoped activation
    always_active: bool            # Force inclusion in every session
    model_invocable: bool          # Can the assistant auto-invoke? (default: True)
    user_invocable: bool           # Can the user invoke via /name? (default: True)

    # Permissions (platforms that support it)
    allowed_tools: list[str]       # Scoped tool permissions
    max_tools: int                 # Cap on tools per skill

    # Provenance (mem2skills tracking, stored in metadata)
    source_type: str               # "session_pattern" | "memory_knowledge" | "merged" | "manual"
    pattern_id: int | None
    source_projects: list[str]
    score: float
    frequency: int
    novelty_score: float
    first_seen: str
    last_seen: str
```

#### 3.4.2 Export Adapters

Each adapter translates `PortableSkill` to the target platform's native format.

**Claude Code** → `~/.claude/skills/<name>/SKILL.md`:
```yaml
---
name: {name}
description: {description}
user-invocable: {user_invocable}
disable-model-invocation: {not model_invocable}
allowed-tools: {allowed_tools}
metadata:
  generator: mem2skills
  pattern_id: {pattern_id}
  score: {score}
  decay_tier: {decay_tier}
---
{body}
```

**GitHub Copilot** → `.github/instructions/<name>.instructions.md`:
```yaml
---
applyTo: {triggers joined by comma, or "**/*" if always_active}
---
{body}
```
Note: Copilot has no `allowed-tools` or invocation control. `description` goes into the body as a header comment.

**Cursor** → `.cursor/rules/<name>.mdc`:
```yaml
---
description: {description}
globs: {triggers joined by comma}
alwaysApply: {always_active}
---
{body}
```
Note: Cursor has no `allowed-tools`. `model_invocable` maps loosely to `alwaysApply` (when true, agent always sees it).

**Windsurf** → `.windsurf/rules/<name>.md`:
```markdown
# {name}

{description}

{body}
```
Note: Windsurf uses plain Markdown with no frontmatter. Max 12,000 chars per file. Activation mode is inferred from placement, not metadata.

**OpenAI Codex CLI** → Appended section in `AGENTS.md`:
```markdown
## {display_name}

{description}

{body}
```
Note: Codex concatenates all `AGENTS.md` sections. Total budget is 32 KiB. No per-skill metadata.

**Aider** → `conventions/<name>.md` + entry in `.aider.conf.yml`:
```yaml
# .aider.conf.yml addition:
read: [conventions/{name}.md]
```
```markdown
# conventions/{name}.md
{body}
```
Note: Aider has no metadata, activation, or tool control. Skills are loaded as read-only context.

#### 3.4.3 Platform Budget Limits

| Platform | Budget | Unit | Configurable |
|----------|--------|------|-------------|
| Claude Code | 16,000 | chars (description only) | No (2% of context window) |
| Windsurf | 12,000 | chars per file | No |
| Codex CLI | 32,768 | bytes combined | Yes (`project_doc_max_bytes`) |
| Cursor | None documented | — | — |
| Copilot | None documented | — | — |
| Aider | None documented | — | — |

The registry checks the budget for each enabled platform before installation.

---

## 4. Components

### 4.1 Component Inventory

| Component | Module | Responsibility | Reads | Writes |
|-----------|--------|---------------|-------|--------|
| **Extractor** | `extractor.py` | Parse session logs into DB | Platform session files | `sessions`, `messages`, `tool_uses` tables |
| **Privacy** | `privacy.py` | Redact secrets before storage | Raw session content | Sanitized content (in-memory, never stored raw) |
| **Memory Discovery** | `memory_discovery.py` | Scan + classify memory/instruction files | Platform memory paths | `memory_entries` table |
| **Analyzer** | `analyzer.py` | Find patterns, score, filter | `sessions`, `tool_uses`, `memory_entries` | `patterns` table |
| **Synthesizer** | `synthesizer.py` | Generate SKILL.md from patterns | `patterns` table, templates | `staging/` directory |
| **Registry** | `registry.py` | Skill lifecycle CRUD | `skill_registry`, `skill_transitions` | Same tables + `staging/` + platform install paths |
| **Updater** | `updater.py` | Decay, refresh, merge, retire | `skill_registry`, `patterns` | `skill_registry`, `skill_transitions`, filesystem |
| **Staging** | `staging.py` | Manage staging directory | `staging/` directory | `staging/` directory |
| **Storage** | `storage.py` | DB schema, migrations, queries | `mem2skills.db` | `mem2skills.db` |
| **Config** | `config.py` | YAML config read/write | `config.yaml` | `config.yaml` |
| **Adapters** | `adapters/*.py` | Platform-specific export/import | Registry + staging | Platform skill directories |

### 4.2 Component Dependencies

```
config.py ◄──── all components (read config)
storage.py ◄──── all components that touch DB

extractor.py ──► storage.py
               ──► privacy.py

memory_discovery.py ──► storage.py

analyzer.py ──► storage.py

synthesizer.py ──► storage.py
               ──► registry.py
               ──► staging.py
               ──► templates/

registry.py ──► storage.py
            ──► staging.py

updater.py ──► registry.py
           ──► storage.py

adapters/*.py ──► registry.py
              ──► config.py
```

No circular dependencies. Data flows strictly downward through the pipeline.

### 4.3 Storage Component (DB Layer)

The storage module owns the database connection and exposes a transaction-safe API.

```python
class Database:
    """Single entry point for all DB operations."""

    def __init__(self, db_path: Path):
        self.conn = sqlite3.connect(str(db_path))
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self._check_schema_version()

    def transaction(self) -> ContextManager:
        """Context manager for atomic multi-statement transactions."""
        ...

    def migrate(self, target_version: int | None = None):
        """Apply pending schema migrations up to target_version."""
        ...
```

All components receive a `Database` instance via dependency injection — they never create their own connections.

### 4.4 Platform Abstraction Interfaces

Each platform that mem2skills supports implements three interfaces:

#### 4.4.1 Session Extractor Interface

```python
class SessionExtractor(Protocol):
    """Extract session data from a code assistant's log format."""

    def discover_session_files(self, config: Config) -> list[Path]:
        """Find session log files for this platform."""
        ...

    def parse_session(self, path: Path, privacy: PrivacyModule) -> Session:
        """Parse a session file into a structured Session object."""
        ...

    @property
    def platform_name(self) -> str: ...
```

**Implementations:**

| Platform | Session Source | Format |
|----------|--------------|--------|
| Claude Code | `~/.claude/projects/*/*.jsonl` | JSONL (two-pass parse) |
| Cursor | Workspace logs (if accessible) | Platform-dependent |
| Copilot | Not available (no local session logs) | — |
| Codex CLI | Session history (if accessible) | Platform-dependent |

Not all platforms expose session data. The extractor interface allows graceful degradation — platforms without session access simply return no sessions, and mem2skills falls back to memory-only analysis.

#### 4.4.2 Memory Discovery Interface

```python
class MemoryDiscoverer(Protocol):
    """Discover and parse memory/instruction files for a platform."""

    def discover_memory_files(self, config: Config) -> list[MemoryFile]:
        """Find memory and instruction files for this platform."""
        ...

    def parse_memory_file(self, path: Path) -> list[KnowledgeEntry]:
        """Parse a memory file into structured knowledge entries."""
        ...

    @property
    def platform_name(self) -> str: ...
```

**Implementations:**

| Platform | Memory Source | Format |
|----------|-------------|--------|
| Claude Code | `~/.claude/projects/*/memory/*.md` | Markdown (MEMORY.md + topic files) |
| Cursor | `.cursor/rules/*.mdc`, user rules | MDC files with YAML frontmatter |
| Copilot | `.github/copilot-instructions.md` | Markdown |
| Windsurf | `.windsurf/rules/*.md` | Plain Markdown |
| Codex CLI | `AGENTS.md` files in repo hierarchy | Markdown sections |
| Aider | `CONVENTIONS.md`, `.aider.conf.yml` | Markdown + YAML |

#### 4.4.3 Skill Installer Interface

```python
class SkillInstaller(Protocol):
    """Install/uninstall skills for a specific platform."""

    def install(self, skill: PortableSkill, config: Config) -> str:
        """Install a skill. Returns the installed path."""
        ...

    def uninstall(self, installed_path: str) -> None:
        """Remove an installed skill."""
        ...

    def on_stale(self, skill: PortableSkill, installed_path: str) -> None:
        """Handle a skill entering the stale decay tier."""
        ...

    def check_budget(self, skills: list[PortableSkill]) -> BudgetReport:
        """Check context budget usage for this platform."""
        ...

    @property
    def platform_name(self) -> str: ...

    @property
    def budget_limit(self) -> int | None:
        """Platform's context budget in chars, or None if unlimited."""
        ...
```

---

## 5. API

### 5.1 Registry API (Python)

The registry module exposes these operations. All mutating operations are transactional and log transitions.

#### Read Operations

```python
class SkillRegistry:
    def get(self, skill_name: str) -> SkillEntry | None
        """Retrieve a single skill by name."""

    def list(self,
             status: str | None = None,
             decay_tier: str | None = None,
             source_type: str | None = None,
             min_score: float | None = None,
    ) -> list[SkillEntry]
        """List skills matching filters. All filters are AND-combined."""

    def get_transitions(self, skill_name: str) -> list[Transition]
        """Full audit trail for a skill."""

    def get_merge_proposals(self, status: str = "pending") -> list[MergeProposal]
        """List pending merge proposals."""

    def check_budget(self, platform: str | None = None) -> BudgetReport
        """Check context budget usage. If platform is None, check all."""

    def stats(self) -> RegistryStats
        """Aggregate stats: total, active, staged, retired, budget usage."""
```

#### Write Operations

```python
class SkillRegistry:
    def register(self, pattern: Pattern) -> SkillEntry
        """Register a new skill from a pattern. Handles conflict check,
        overlap detection, synthesis, validation, staging, and auto-promote."""

    def install(self, skill_name: str, platforms: list[str] | None = None) -> SkillEntry
        """Move from staging to platform skill directories. Enforces cap and budget.
        If platforms is None, install to all enabled platforms.
        Raises: SkillCapReached, BudgetExceeded, InvalidTransition."""

    def reject(self, skill_name: str, reason: str = "") -> SkillEntry
        """Reject a staged skill. Terminal state."""

    def retire(self, skill_name: str, reason: str = "") -> SkillEntry
        """Move to archive. Removes from all platform install paths."""

    def pin(self, skill_name: str) -> SkillEntry
        """Pin skill — suspends decay."""

    def unpin(self, skill_name: str) -> SkillEntry
        """Unpin skill — resumes decay from current tier."""

    def refresh(self, skill_name: str, pattern: Pattern) -> SkillEntry
        """Refresh an existing skill with a new pattern match.
        Bumps last_seen, resets decay tier, recalculates score (EMA)."""

    def accept_merge(self, proposal_id: int) -> SkillEntry
        """Accept a merge proposal. Retires source skills, creates merged skill."""

    def reject_merge(self, proposal_id: int) -> None
        """Reject a merge proposal."""

    def decay_all(self) -> list[Transition]
        """Run decay cycle on all non-pinned installed skills.
        Returns list of tier changes and retirements that occurred."""
```

#### Data Types

```python
@dataclass
class SkillEntry:
    id: int
    skill_name: str
    display_name: str
    status: str               # "staged" | "installed" | "retired" | "rejected" | "archived"
    decay_tier: str            # "pinned" | "fresh" | "active" | "aging" | "stale"
    pinned: bool
    score: float
    frequency: int
    novelty_score: float
    source_type: str           # "session_pattern" | "memory_knowledge" | "merged" | "manual"
    pattern_id: int | None
    source_projects: list[str]
    version: int
    content_hash: str | None
    installed_paths: dict[str, str]  # platform_name → installed_path
    staging_path: str | None
    first_seen: str
    last_seen: str
    installed_at: str | None
    description: str | None
    allowed_tools: list[str]

@dataclass
class Transition:
    skill_id: int
    from_status: str | None
    to_status: str | None      # None if only tier changed
    from_tier: str | None
    to_tier: str | None        # None if only status changed
    reason: str
    created_at: str

@dataclass
class MergeProposal:
    id: int
    skill_a: SkillEntry
    skill_b: SkillEntry
    similarity: float
    status: str                # "pending" | "accepted" | "rejected"

@dataclass
class BudgetReport:
    platform: str              # Platform name, or "all"
    total_chars: int
    max_chars: int | None      # None if platform has no limit
    usage_pct: float | None    # None if no limit
    skill_count: int
    warning: bool              # > 70% (if limit exists)
    critical: bool             # > 90% (if limit exists)

@dataclass
class RegistryStats:
    total_skills: int
    installed_skills: int
    staged_skills: int
    retired_skills: int
    rejected_skills: int
    pending_merges: int
    budgets: dict[str, BudgetReport]  # per-platform
    last_run: str | None
```

### 5.2 CLI API

The registry is exposed through the `m2s` CLI. Every command maps to one or more registry API calls.

> **Status**: This table is the target interface. Implemented today: `m2s status`, `m2s retire`, `m2s pin`, `m2s unpin`, `m2s diff` and `m2s review` (which lists staged skills and pending merge proposals; it is not interactive). Staged skills are installed with `m2s promote <name>` and listed with `m2s list [--all]`. `m2s status --skills`, `install`, `reject`, `history`, `merges`, `merge`, `purge` and per-skill `export` are not implemented.

| Command | Registry API Call(s) | Description |
|---------|---------------------|-------------|
| `m2s status` | `stats()` | Summary: installed/staged/retired counts, budgets |
| `m2s status --skills` | `list()` | All skills with status and tier |
| `m2s status --skills --staged` | `list(status="staged")` | Staged skills only |
| `m2s install <name>` | `install(name)` | Stage → installed (all platforms) |
| `m2s install <name> --platform claude` | `install(name, ["claude"])` | Stage → installed (one platform) |
| `m2s reject <name>` | `reject(name)` | Stage → rejected |
| `m2s retire <name>` | `retire(name)` | Installed → archive |
| `m2s pin <name>` | `pin(name)` | Suspend decay |
| `m2s unpin <name>` | `unpin(name)` | Resume decay |
| `m2s diff <name>` | `get(name)` + file read | Show diff between staged and installed |
| `m2s review` | `list(status="staged")` | List staged skills and pending merge proposals |
| `m2s history <name>` | `get_transitions(name)` | Full audit trail |
| `m2s merges` | `get_merge_proposals()` | List pending merge proposals |
| `m2s merge accept <id>` | `accept_merge(id)` | Accept merge |
| `m2s merge reject <id>` | `reject_merge(id)` | Reject merge |
| `m2s export <name> --format cursor` | Adapter export | Export single skill to platform format |
| `m2s purge --all` | Purge all data | Delete all personal data from mem2skills.db |

### 5.3 Return Codes

| Code | Meaning |
|------|---------|
| 0 | Success |
| 1 | General error |
| 2 | Skill not found |
| 3 | Invalid transition (e.g., install a rejected skill) |
| 4 | Skill cap reached (max_active_skills) |
| 5 | Context budget exceeded (platform-specific limit) |
| 6 | Database locked (concurrent access timeout) |
| 7 | Validation error (invalid SKILL.md content) |

---

## 6. Access Control & Security

### 6.1 Threat Model

mem2skills operates in a **single-user, local-only** environment. The threat model is:

| Threat | Risk | Mitigation |
|--------|------|------------|
| Secret leakage into DB | High | Privacy module redacts before storage (§6.2) |
| Malicious SKILL.md injection | Medium | Staging review + content validation (§6.3, §6.10) |
| Unauthorized skill installation | Low | All installs require explicit user action or auditable auto-promote (§6.4) |
| DB corruption from concurrent access | Medium | WAL mode + file locking (§6.5) |
| Privilege escalation via allowed-tools | Medium | Tool permission scoping (§6.6) |
| Installed skill tampering | Low | Content hash verification (§6.7) |
| Cross-platform permission drift | Medium | Platform adapters validate per-platform constraints (§6.6) |

### 6.2 Privacy & Secret Redaction

All data passes through the privacy module BEFORE storage. Nothing enters `mem2skills.db` unredacted.

**Redaction layers (applied in order):**

1. **Path anonymization**: Strip home directory prefixes (`/home/<user>/`, `/Users/<user>/`, `C:\Users\<user>\`). Replace usernames with `user_<hash8>`.

2. **Secret pattern matching**: 20+ regex patterns covering:
   - API keys (AWS, GCP, Azure, OpenAI, Anthropic, Stripe, etc.)
   - JWT tokens
   - PEM-encoded private keys
   - Database connection URLs
   - Bearer/Basic auth tokens
   - SSH private keys
   - `.env` file contents

3. **Entropy filter**: Strings 40+ characters with Shannon entropy >= 3.5 and mixed character types → `[REDACTED]`.

4. **Custom redaction**: User-configured strings in `config.yaml` → `privacy.custom_redact_strings`.

**Validation**: A test suite runs the secret scanner against a corpus of known secrets to verify 100% detection rate.

```python
# Redaction is applied at the extraction boundary
def extract_session(path: Path, privacy: PrivacyModule, adapter: SessionExtractor) -> Session:
    raw_entries = adapter.parse_session(path, privacy=None)
    redacted = privacy.redact_session(raw_entries)
    return redacted  # Only redacted data enters the DB
```

### 6.3 Staging as a Security Gate

Generated skills NEVER go directly to installed status unless:
- The skill's score >= `auto_promote_threshold` (default: 0.85), AND
- Auto-promote is enabled in config, AND
- No `require_review_for` patterns match the skill's allowed-tools

This means:
- Low-confidence patterns always require human review
- A malformed or dangerous SKILL.md (e.g., with overly broad `allowed-tools`) is caught in staging
- The `m2s review` command shows the full SKILL.md content for inspection
- Skills matching `require_review_for` patterns always require manual review, regardless of score

**What to review:**
- `allowed-tools` — Are the permissions appropriate? (e.g., `Bash(rm *)` would be dangerous)
- `description` — Is it accurate? Will it mislead the assistant?
- Steps — Do they match what you actually want the assistant to do?

### 6.4 Installation Audit Trail

Every state transition is logged with:
- Who triggered it (auto-promote vs manual)
- Timestamp
- Reason string
- Previous and new state

```sql
-- Example: verify no unauthorized installations
SELECT sr.skill_name, st.from_status, st.to_status, st.reason, st.created_at
FROM skill_transitions st
JOIN skill_registry sr ON sr.id = st.skill_id
WHERE st.to_status = 'installed'
ORDER BY st.created_at DESC;
```

Auto-promoted skills are always logged with reason `"auto-promote: score >= threshold"` for easy filtering.

### 6.5 Concurrency Safety

**Problem**: Hooks and manual `m2s run` can execute simultaneously.

**Solution (three layers):**

1. **SQLite WAL mode**: Allows concurrent reads. Writes are serialized by SQLite with a 5-second busy timeout.

2. **Application-level file lock**: The pipeline acquires an exclusive lock before starting. Uses a cross-platform approach:

   ```python
   import sys
   from pathlib import Path

   LOCK_PATH = Path("~/.claude/mem2skills/pipeline.lock").expanduser()

   class PipelineLock:
       """Cross-platform exclusive file lock."""

       def __enter__(self):
           self.fd = open(LOCK_PATH, "w")
           try:
               if sys.platform == "win32":
                   import msvcrt
                   msvcrt.locking(self.fd.fileno(), msvcrt.LK_NBLCK, 1)
               else:
                   import fcntl
                   fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
           except (BlockingIOError, OSError):
               self.fd.close()
               raise PipelineBusy("Another m2s process is running")
           return self

       def __exit__(self, *args):
           if sys.platform == "win32":
               import msvcrt
               msvcrt.locking(self.fd.fileno(), msvcrt.LK_UNLCK, 1)
           else:
               import fcntl
               fcntl.flock(self.fd, fcntl.LOCK_UN)
           self.fd.close()
   ```

3. **SQLite busy timeout**: Connections set `PRAGMA busy_timeout=5000` to handle brief contention without failing immediately.

### 6.6 Tool Permission Scoping

Generated `allowed-tools` control what tools the assistant can use when a skill is active. Only applies to platforms that support tool restrictions (currently Claude Code via the Agent Skills spec `allowed-tools` field).

**Rules:**
- Never generate `Bash(*)` (unrestricted shell access)
- Never generate broad interpreter permissions: `Bash(python *)`, `Bash(node *)`, `Bash(sh *)`
- Scope Bash commands to specific programs: `Bash(pytest *)`, `Bash(npm run *)`
- For compound commands (`python -m pytest`), scope to the full prefix: `Bash(python -m pytest *)`
- Non-Bash tools (Read, Edit, Write, Grep, Glob) are granted as-is (sandboxed by the assistant)
- Reject any command containing a pipe to an interpreter

**Validation during synthesis:**

```python
BLOCKED_TOOL_PREFIXES = {
    "Bash(*)",
    "Bash(python *)", "Bash(python3 *)",
    "Bash(node *)", "Bash(ruby *)", "Bash(perl *)",
    "Bash(sh *)", "Bash(bash *)",
    "Bash(rm *)", "Bash(rm -rf *)",
    "Bash(sudo *)", "Bash(chmod *)",
}

# Patterns that indicate pipe-to-interpreter (command injection risk)
PIPE_TO_INTERPRETER = re.compile(
    r'\|\s*(sh|bash|python[23]?|node|ruby|perl|zsh)\b'
)

def validate_allowed_tools(tools: list[str], config: Config) -> list[str]:
    """Remove dangerous tool permissions. Log warnings for blocked tools."""
    safe = []
    for tool in tools:
        # Check blocklist
        if tool in BLOCKED_TOOL_PREFIXES:
            log.warning(f"Blocked dangerous tool permission: {tool}")
            continue

        # Check for pipe-to-interpreter in Bash commands
        if tool.startswith("Bash("):
            cmd_content = tool[5:-1]  # Extract command from Bash(...)
            if PIPE_TO_INTERPRETER.search(cmd_content):
                log.warning(f"Blocked pipe-to-interpreter: {tool}")
                continue

        # Check custom blocked patterns from config
        if any(fnmatch(tool, p) for p in config.security.blocked_tool_patterns):
            log.warning(f"Blocked by config pattern: {tool}")
            continue

        safe.append(tool)

    # Enforce per-skill tool count cap
    if len(safe) > config.security.max_allowed_tools_per_skill:
        log.warning(f"Trimmed tools from {len(safe)} to {config.security.max_allowed_tools_per_skill}")
        safe = safe[:config.security.max_allowed_tools_per_skill]

    return safe
```

**Cross-platform note**: Platforms without tool restriction support (Cursor, Copilot, Windsurf, Codex, Aider) ignore `allowed-tools` during export. The field is preserved in the canonical SKILL.md for platforms that do support it.

### 6.7 Content Integrity

The registry stores a SHA-256 hash of every installed SKILL.md. This enables:

1. **Tamper detection**: If an installed skill's content doesn't match the hash, it was modified outside mem2skills (by the user or another tool).

2. **Safe decay updates**: The updater only modifies installed files when the hash matches. User-modified files are never overwritten.

3. **Version tracking**: Each regeneration gets a new hash and incremented version number.

```python
class IntegrityStatus(Enum):
    OK = "ok"                    # Hash matches
    MODIFIED = "modified"        # User edited the file
    MISSING = "missing"          # File was deleted
    NOT_INSTALLED = "not_installed"

def verify_installed_skill(entry: SkillEntry, platform: str) -> IntegrityStatus:
    """Check if installed SKILL.md matches the registry's content_hash."""
    installed_path = entry.installed_paths.get(platform)
    if not installed_path:
        return IntegrityStatus.NOT_INSTALLED

    path = Path(installed_path)
    if not path.exists():
        return IntegrityStatus.MISSING

    actual_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual_hash == entry.content_hash:
        return IntegrityStatus.OK
    else:
        return IntegrityStatus.MODIFIED
```

### 6.8 Filesystem Permissions

mem2skills respects the principle of least privilege for file operations:

| Path | Permission | Operations |
|------|-----------|------------|
| Session source files (per-platform) | **Read-only** | Parse session data. Never write to source files. |
| Memory/instruction files (per-platform) | **Read** (scan), **Append** (preferences only) | Read for knowledge extraction. Append only to mem2skills-owned topic files. |
| `~/.claude/mem2skills/` | **Read-write** | DB, config, staging, archive, logs. Owned by mem2skills. |
| Platform skill directories | **Read-write** (scoped) | Create/delete only skills that have a registry entry. Never touch skills not created by mem2skills. |
| Pipeline lock file | **Read-write** | Exclusive lock for concurrency. |

**Critical rule**: mem2skills NEVER modifies or deletes a skill in any platform directory that it didn't create. It identifies its own skills by checking `skill_registry.installed_paths`.

### 6.9 Data Retention & Purge

| Data | Retention | Controlled by |
|------|-----------|---------------|
| Session records in DB | Until `m2s purge --older-than <days>` | Manual command |
| Pattern records | Indefinite (small footprint) | — |
| Registry entries | Indefinite (audit trail) | — |
| Archived skills | Indefinite in `archive/` | `m2s archive --purge` |
| Pipeline run logs | Last 100 runs | Auto-trimmed on each run |
| Staging directory | Cleaned on install/reject | Automatic |

`m2s purge` and `m2s archive` are planned and not implemented yet.

**Full data purge**: `m2s purge --all` deletes:
- All tables in `mem2skills.db`
- All files in `staging/` and `archive/`
- All mem2skills-created skills from platform directories (identified by registry entries)
- The `config.yaml` is preserved (user preferences)

No data is ever transmitted outside the local machine. No telemetry. No network calls.

### 6.10 SKILL.md Content Validation

Every generated SKILL.md is validated before staging. Invalid skills are logged and skipped.

```python
class ValidationError(Exception):
    pass

def validate_skill_md(content: str, config: Config) -> None:
    """Validate a generated SKILL.md. Raises ValidationError on failure."""

    # 1. Parse YAML frontmatter
    if not content.startswith("---\n"):
        raise ValidationError("Missing YAML frontmatter delimiter")

    end = content.index("\n---\n", 4)
    frontmatter_str = content[4:end]

    try:
        frontmatter = yaml.safe_load(frontmatter_str)
    except yaml.YAMLError as e:
        raise ValidationError(f"Invalid YAML frontmatter: {e}")

    # 2. Required fields (Agent Skills spec)
    if not frontmatter.get("name"):
        raise ValidationError("Missing required field: name")

    name = frontmatter["name"]
    if len(name) > 64 or not re.match(r'^[a-z0-9-]+$', name):
        raise ValidationError(f"Invalid name: must be lowercase, hyphens, max 64 chars")

    if not frontmatter.get("description"):
        raise ValidationError("Missing required field: description")

    if len(frontmatter["description"]) > 1024:
        raise ValidationError("Description exceeds 1024 char limit (Agent Skills spec)")

    # 3. Body exists and is non-empty
    body = content[end + 5:]  # After closing ---\n
    if len(body.strip()) < 10:
        raise ValidationError("Skill body is empty or too short")

    # 4. allowed-tools validation (if present)
    tools = frontmatter.get("allowed-tools", [])
    if isinstance(tools, str):
        tools = [t.strip() for t in tools.split(",")]
    validated = validate_allowed_tools(tools, config)
    if len(validated) != len(tools):
        raise ValidationError(
            f"Blocked {len(tools) - len(validated)} dangerous tool permissions"
        )
```

---

## 7. Error Handling

### 7.1 Error Categories

| Category | Example | Behavior |
|----------|---------|----------|
| **Corrupted session file** | Malformed JSON line | Skip line, log warning, continue parsing |
| **Missing file** | Deleted session file between runs | Remove stale `tracked_files` entry, continue |
| **DB locked** | Concurrent pipeline run | Wait up to `busy_timeout` (5s), then exit code 6 |
| **Pipeline busy** | File lock held by another process | Exit immediately with code 6, message to stderr |
| **Invalid transition** | Install a rejected skill | Raise `InvalidTransition`, exit code 3 |
| **Skill cap reached** | `max_active_skills` limit hit during install | Attempt eviction, raise `SkillCapReached` if impossible |
| **Budget exceeded** | Description chars over platform limit | Warn at 70%, reject install at 90% |
| **Template error** | Jinja2 rendering failure | Skip skill, log error, continue pipeline |
| **Validation error** | Invalid YAML frontmatter | Skip skill, log error with details, exit code 7 |
| **Schema mismatch** | DB version != expected version | Run migrations, or abort if migration fails |
| **Platform unavailable** | Cursor not installed, no `.cursor/` dir | Skip platform, log info, continue with others |

### 7.2 Pipeline Resilience

The pipeline is designed to be **resumable and idempotent**:

- Each stage can run independently (`m2s extract`, `m2s analyze`, etc.)
- A failed run leaves the DB in a consistent state (transactions)
- Re-running `m2s run` picks up where it left off (incremental processing)
- Partially staged skills are cleaned up on next run
- Platform adapter failures don't block other platforms

---

## 8. Configuration Reference

Registry-relevant settings in `~/.claude/mem2skills/config.yaml`:

```yaml
# Enabled platforms for skill export
platforms:
  claude_code:
    enabled: true
    skills_dir: "~/.claude/skills"          # Where to install skills
    budget_chars: 16000                     # Context budget (chars)
  cursor:
    enabled: false
    rules_dir: ".cursor/rules"              # Relative to project root
    budget_chars: null                      # No documented limit
  copilot:
    enabled: false
    instructions_dir: ".github/instructions"
    budget_chars: null
  windsurf:
    enabled: false
    rules_dir: ".windsurf/rules"
    budget_chars: 12000
  codex:
    enabled: false
    agents_file: "AGENTS.md"                # Append sections to this file
    budget_bytes: 32768
  aider:
    enabled: false
    conventions_dir: "conventions"
    aider_config: ".aider.conf.yml"
    budget_chars: null

synthesis:
  auto_promote_threshold: 0.85   # Auto-install skills scoring above this
  max_active_skills: 30          # Cap on installed skills (across all platforms)
  staging_dir: "~/.claude/mem2skills/staging"

lifecycle:
  fresh_days: 14                 # Tier: fresh
  active_days: 60                # Tier: active
  aging_days: 120                # Tier: aging
  stale_days: 180                # Tier: stale
  auto_retire: true              # Auto-retire stale + low-score skills
  score_ema_alpha: 0.7           # EMA weight for new scores (0.7 new + 0.3 old)

security:
  blocked_tool_patterns:         # Additional patterns to block in allowed-tools
    - "Bash(docker run *)"
  require_review_for:            # Force staging review even above threshold
    - "Bash(*)"                  # Any skill requesting Bash access
  max_allowed_tools_per_skill: 8 # Cap tools per skill to limit blast radius

privacy:
  redact_secrets: true
  redact_paths: true
  custom_redact_strings: []
  entropy_threshold: 3.5
```
