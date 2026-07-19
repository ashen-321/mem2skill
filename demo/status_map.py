"""Static explanatory content: value prop, the 5 stages, and the honest
real-vs-placeholder capability map.

The status map is transcribed from ``docs/new_mem2skills/ARCHITECTURE.md`` §"
Implementation status (be honest about what runs)". Keeping it here lets the UI
render the same honesty the project documents internally — the demo never claims
a placeholder is real.
"""

VALUE_PROP = {
    "tagline": "The missing compiler from agent memory to verified, reusable skills.",
    "problem": (
        "Every agent session leaves behind hard-won experience — which tool sequence "
        "worked, how a flaky test got stabilised, which command actually fixed the build. "
        "Today that experience is lost between sessions. Memory systems remember "
        "conversations; they don't promote them into reusable, verified skills."
    ),
    "solution": (
        "mem2skills mines your local Claude Code session logs, abstracts recurring "
        "behaviour into a typed Skill IR, verifies each candidate with a real sandbox "
        "rollout, curates a non-redundant active set, and compiles skills into the "
        "format of five agent frameworks — all offline, on your machine."
    ),
    "principles": [
        "Local-first: session data never leaves your machine; PII is redacted before storage.",
        "Verified, not vibes: skills carry measured pass-rates from real sandboxed execution.",
        "High-value only: a shared triviality gate rejects routine shell activity (ls, cd, git status…) at every minting path — only transferable know-how becomes a skill.",
        "Honest by construction: every capability is labelled real or placeholder — no overselling.",
        "Portable: one Skill IR compiles to Claude Code, MCP, LangGraph, CrewAI, and Letta.",
        "Inspectable: the whole memory → pattern → skill derivation graph exports to an Obsidian vault — provenance you can browse, not just query.",
    ],
}

STAGES = [
    {
        "n": 1,
        "key": "mine",
        "name": "Mine",
        "cmd": "m2s extract",
        "input": "~/.claude/projects/*.jsonl  +  MEMORY.md",
        "output": "EpisodeBundle[]",
        "blurb": "Two-pass JSONL parse → goal-bounded episodes. Intent recovered, "
                 "success signal classified, PII redacted before anything is stored.",
        "produces": "episodes",
    },
    {
        "n": 2,
        "key": "abstract",
        "name": "Abstract",
        "cmd": "m2s abstract",
        "input": "EpisodeBundle[] (clustered by intent)",
        "output": "SkillIR (status=candidate)",
        "blurb": "A skill-value gate drops low-value clusters (trivial shell activity, "
                 "navigation noise) first; survivors are anti-unified (LCS over tool "
                 "traces) into one parameterised Skill IR, with an executable program "
                 "induced when the trace allows.",
        "produces": "skill_ir(candidate)",
    },
    {
        "n": 3,
        "key": "rlvr",
        "name": "Verify · RLVR",
        "cmd": "m2s verify",
        "input": "SkillIR (candidate)",
        "output": "SkillIR (status=rlvr_passed)",
        "blurb": "Run the skill's commands in a sandbox (temp dir, hard timeout, no network). "
                 "Reward = real exit codes. Pass-rate ≥ 0.70 and gap ≤ 0.15 ⇒ advance.",
        "produces": "verification",
    },
    {
        "n": 4,
        "key": "game",
        "name": "Verify · Game",
        "cmd": "m2s verify --enable-game",
        "input": "SkillIR (rlvr_passed)",
        "output": "SkillIR (prover_verifier_score)",
        "blurb": "Adversarial prover/verifier game with a diverse judge panel. "
                 "Opt-in. Filters skills that pass execution but fail under an adversary.",
        "produces": "verification(game)",
    },
    {
        "n": 5,
        "key": "curate",
        "name": "Curate",
        "cmd": "m2s curate → m2s compile",
        "input": "SkillIR (rlvr_passed / admitted)",
        "output": "Active library  +  compiled artefacts",
        "blurb": "MMR selection + one-skill-per-cluster dedupe pick the active set. "
                 "A drift monitor quarantines skills whose in-the-wild pass-rate drops, "
                 "and the lifecycle retires already-installed skills that fail the "
                 "triviality gate.",
        "produces": "admitted + compiled/",
    },
]

# (capability, status, stage_key, detail) — verbatim intent from ARCHITECTURE.md.
STATUS_MAP = [
    {"capability": "Two-pass parse, segmentation, PII redaction of episodes",
     "status": "real", "stage": "mine"},
    {"capability": "Anti-unification (LCS-based) into a typed Skill IR",
     "status": "real", "stage": "abstract"},
    {"capability": "Program induction → executable program/steps + 5 compilers emitting runnable, guarded code",
     "status": "real", "stage": "abstract"},
    {"capability": "RLVR sandbox rollout (temp dir + timeout + no-network; reward from real exit codes)",
     "status": "real", "stage": "rlvr"},
    {"capability": "Shared triviality gate (skill_value.py): command-signal filtering, "
                    "low-value pattern rejection at synthesis, lifecycle retirement of trivial skills",
     "status": "real", "stage": "abstract"},
    {"capability": "MMR selection + drift monitor",
     "status": "real", "stage": "curate"},
    {"capability": "DB-backed pipeline (m2s run --v2), deterministic verifier seeding",
     "status": "real", "stage": "curate"},
    {"capability": "Obsidian knowledge-graph export (m2s obsidian sync): wikilinked, "
                    "redacted vault notes for memories/patterns/skills, idempotent, "
                    "files or Local-REST-API transport",
     "status": "real", "stage": "curate"},
    {"capability": "GRPO/DCPO advantage updates; noisy-verifier correction",
     "status": "placeholder", "stage": "rlvr",
     "detail": "config keys exist; no learning loop yet"},
    {"capability": "Stage 4 game: real judge-model calls, SGS proposer, debate",
     "status": "placeholder", "stage": "game",
     "detail": "offline mock panel: coverage + family-bias + seeded noise"},
    {"capability": "HDBSCAN intent clustering",
     "status": "placeholder", "stage": "abstract",
     "detail": "first-3-tokens string key in cli.py"},
    {"capability": "Correlated-equilibrium LP dispatch",
     "status": "placeholder", "stage": "curate",
     "detail": "per-cluster dedup, no solver"},
]
