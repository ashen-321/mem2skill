"""Static explanatory content: value prop, the 7 pipeline stages, and the honest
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
    {
        "n": 6,
        "key": "recall",
        "name": "Recall",
        "cmd": "m2s recall QUERY",
        "input": "user prompt + active skill library",
        "output": "token-budgeted context block",
        "blurb": "Prompt-time retrieval: a SQLite FTS5 index over the active library "
                 "is BM25-ranked against each prompt, then rendered into a redacted, "
                 "token-budgeted context block (hook / MCP tool / CLI). Ships "
                 "DISABLED by default until the pre-registered retrieval-quality "
                 "evaluation passes — only the latency gate is demonstrated so far.",
        "produces": "recall context",
    },
    {
        "n": 7,
        "key": "learn",
        "name": "Learn",
        "cmd": "m2s learn",
        "input": "recall impressions + the sessions that followed",
        "output": "per-skill evidence  →  promote / protect",
        "blurb": "Closes the loop: every recall spools an impression, then attribution "
                 "checks whether the skill's tool sequence actually recurred in the "
                 "session and whether it succeeded. Evidence (Wilson lower bound over "
                 "distinct sessions) gates promotion and protects proven skills from "
                 "age-based retirement. Ships DISABLED (learning.enabled: false) until "
                 "the pre-registered treatment-vs-holdout gate G10 passes.",
        "produces": "skill evidence",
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
    {"capability": "Prompt-time skill recall: skills_fts (FTS5/BM25) + recall_skills + "
                    "token-budgeted, redacted render_context; m2s recall CLI, "
                    "UserPromptSubmit hook, m2s_recall MCP tool",
     "status": "real", "stage": "recall",
     "detail": "shipped but OFF by default (recall.enabled: false) until the "
               "pre-registered retrieval-quality gates G1–G7 pass"},
    {"capability": "Recall latency gate G8: p95 recall_skills latency at 20k skills",
     "status": "real", "stage": "recall",
     "detail": "measured: p95 ≈ 13–35 ms @ 20k skills, under the 50 ms budget; "
               "asserted as a CI test"},
    {"capability": "Retrieval-quality gates G1–G7 (pre-registered A0–A7 ablation)",
     "status": "placeholder", "stage": "recall",
     "detail": "NOT yet demonstrated — the eval harness exists, but running it "
               "needs the human-reviewed W1 skill promotion first; recall stays "
               "default-off until then"},
    {"capability": "Recall scoring extras: recency/usage/verified weights, MMR "
                    "diversification, LLM rerank",
     "status": "placeholder", "stage": "recall",
     "detail": "config keys only (all 0/false); nothing reads them until their "
               "W3 ablation arm clears its gate"},
    {"capability": "Continual-learning loop: impression spool (no writes on the prompt "
                    "read path), outcome attribution (bounded-gap tool-sequence match + "
                    "exit codes), evidence aggregates, m2s learn CLI + Stop-hook chaining",
     "status": "real", "stage": "learn",
     "detail": "shipped but OFF by default (learning.enabled: false); with the switch "
               "off behaviour is byte-identical to v0.4 — asserted by anti-fork tests"},
    {"capability": "Evidence-gated promotion (Wilson lower bound over N distinct sessions) "
                    "and evidence-based retirement *protection*",
     "status": "real", "stage": "learn",
     "detail": "evidence never invents a new retirement reason — it can only spare a "
               "skill that age alone would have retired"},
    {"capability": "Holdout control arm: a fraction of recalls are logged but not "
                    "injected, so application rate can be compared against a baseline",
     "status": "real", "stage": "learn",
     "detail": "learning.holdout_rate; without it, attribution would only measure "
               "suggestibility (we injected the skill, then saw its tools) not usefulness"},
    {"capability": "Learning-outcome gate G10: treatment-vs-holdout application rate",
     "status": "placeholder", "stage": "learn",
     "detail": "NOT yet measured — pre-registered in docs/architecture.md (gate G10); needs "
               "≥30 sessions with the switch on before learning.enabled could default true"},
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
