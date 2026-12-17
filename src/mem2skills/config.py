"""Configuration management for mem2skills.

Loads configuration from YAML files with sensible defaults.
"""

import copy
import logging
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

logger = logging.getLogger(__name__)

# Default configuration
DEFAULT_CONFIG = {
    "paths": {
        "claude_projects": "~/.claude/projects",
        "claude_skills": "~/.claude/skills",
        "mem2skills_root": "~/.claude/mem2skills",
        "database": "~/.claude/mem2skills/mem2skills.db",
        "staging": "~/.claude/mem2skills/staging",
        "archive": "~/.claude/mem2skills/archive",
    },
    "sources": {
        "include_subagents": True,
        "include_thinking": False,
    },
    "extraction": {
        "incremental": True,
        "batch_size": 100,
        "max_sessions": None,
        "max_output_chars": 2000,
        "skip_projects": [],
        "since": None,
    },
    "privacy": {
        "redact_secrets": True,
        "anonymize_paths": True,
        "entropy_threshold": 3.5,
        "custom_redact_strings": [],
        "patterns_file": None,
        "project_roots": [],  # Extra non-home path roots to anonymize, e.g. ["/codes"]
        "redact_episode_output": True,  # Redact EpisodeBundles before persistence
    },
    "analysis": {
        "min_frequency": 2,
        "min_score": 0.3,
        "sequence_length": 3,
        "recency_days": 30,
        "novelty_filter": True,
        "include_memory": False,
        "min_cluster_size": 3,
        "lookback_days": 180,
        # file_association is the lowest-value pattern type and the dominant
        # noise source; off by default. When on, only cross-project,
        # non-scratch co-edits survive.
        "emit_file_associations": False,
    },
    "synthesis": {
        "auto_promote": False,
        "auto_promote_threshold": 0.85,
        "max_active_skills": 20,
        "max_description_chars": 16000,
        "template_dir": None,
        "prefer_project_skills": False,
    },
    "lifecycle": {
        "decay_enabled": True,
        "fresh_days": 30,
        "aging_days": 90,
        "stale_days": 180,
        "merge_similarity_threshold": 0.8,
        "auto_retire": True,
        "auto_retire_score": 0.3,
        "auto_merge": True,
    },
    "logging": {
        "level": "INFO",
        "format": "json",
        "file": "~/.claude/mem2skills/mem2skills.log",
    },
    "output": {
        "verbose": False,
        "log_dir": "~/.claude/mem2skills/logs",
    },
    # ----- v0.2 keys (Skill IR pipeline) ------------------------------
    "pipeline": {
        # Active stages, in order. Stages 3 & 4 are opt-in.
        "stages": ["mine", "abstract", "curate"],
        "default_off": ["rlvr", "game"],
        "workers": 1,
    },
    "mine": {
        "privacy_mode": "strict",          # strict | permissive
        "amemguard_consensus": True,
        "min_tool_calls_per_episode": 3,
    },
    "abstract": {
        "intent_clusters_min_episodes": 5,  # cold-start floor (DESIGN.md §9.7)
        "prefer_program_form": True,
        "intent_similarity_tau": 0.55,
        "min_cluster_value": 0.55,
    },
    "verifier": {
        "enabled": False,                   # global gate for stages 3 & 4
        "rlvr": {
            "group_size": 8,
            "pass_threshold": 0.70,
            "gap_threshold": 0.15,
            "dcpo_clip_lo": 0.10,
            "dcpo_clip_hi": 0.30,
            "rollout_budget_seconds": 60,
            "use_llm_judge": False,
        },
        "game": {
            "proposer_rounds_max": 20,
            "sgs_guard": True,
            "epsilon_equilibrium": 0.05,
            "admit_threshold": 0.80,
            "refine_threshold": 0.60,
            "escalation_margin": 0.08,
            "max_prompt_chars": 1200,
            "mantle_endpoint": None,
            "mantle_api_key_env": "MANTLE_API_KEY",
            "judges": [
                {"provider": "mock", "model": "mock-claude"},
                {"provider": "mock", "model": "mock-gpt"},
                {"provider": "mock", "model": "mock-openweight"},
            ],
        },
    },
    "curator": {
        "mmr_lambda": 0.65,
        "min_diversity_tau": 0.30,
        "drift_window_invocations": 50,
        "drift_alarm_threshold": 0.50,
        "max_active_skills_per_cluster": 1,
    },
    "compilers": {
        "enabled": ["claude_code"],
        "output_root": "~/.claude/mem2skills/compiled",
    },
    # ----- v0.4 keys (query-time skill recall) ------------------------
    "recall": {
        "enabled": False,              # W4 default; flip only after falsifier G9 passes
        "k": 5,                        # top-k skills injected
        "max_tokens": 800,             # render_context budget
        # lambda_recency is the one scoring term implemented: it is the
        # recency prior that epoch caching reduces to (see
        # docs/memcache_and_mem2skills_v2.md §5.1), and it is read by
        # recall_skills. Shipped at 0.0, which is byte-identical to arm A1; raise
        # it only if ablation arm A2 clears the 0.02 nDCG@5 floor (gate G3).
        "lambda_recency": 0.0,
        "half_life_days": 14.0,        # read only when lambda_recency > 0
        # The remaining terms have no implementation; their arms have not run.
        "lambda_usage": 0.0,
        "lambda_verified": 0.0,
        "mmr_lambda": 0.0,             # 0 disables diversification
        "rerank": False,
    },
    # ----- v0.5 keys (continual learning: the recall feedback loop) ----
    # One switch. Off, nothing observes, nothing is written, and every decision
    # path behaves exactly as it did before this block existed. On, recall logs
    # impressions, `m2s learn` attributes outcomes to them, and promotion and
    # retirement start reading that evidence. Default stays off until gate G10
    # (treatment vs holdout, >= 30 sessions) has actually been measured.
    "learning": {
        "enabled": False,              # master switch for the whole loop
        "trial_slots": 1,              # staged candidates explored per recall
        "holdout_rate": 0.1,           # impressions logged but NOT rendered (control arm)
        "min_sessions": 2,             # distinct sessions of successful use before promotion
        "min_success_rate": 0.5,       # Wilson lower bound to promote: 4 clean uses, or more
                                       # once any application has failed (4s/1f scores 0.376)
        "attribution_window_min": 60,  # minutes after recall in which tool use counts as applied
        "attribution_ttl_days": 7,     # unattributed after this becomes 'expired', not evidence
        "spool_max_bytes": 1048576,    # impression spool cap; appends past it are dropped
        # Structural second opinion on promotion, read off the exported knowledge
        # graph. KG1-KG3 can veto; KG4/KG5 are advisory and need no switch.
        "graph_gate": {
            "enabled": True,                   # applies only while learning.enabled
            "require_provenance": True,        # KG1: the derivation is on record
            "require_resolvable_links": True,  # KG2: no severed provenance chain
            "rule_contradiction": True,        # KG3: a written rule beats a statistic
        },
    },
    "obsidian": {
        "vault": None,                 # vault root dir; required for files-mode sync
        "folder": "mem2skills",        # subfolder inside the vault owned by mem2skills
        "rest_api": {
            "base_url": "http://127.0.0.1:27123",  # Local REST API plugin (HTTPS: :27124)
            "api_key_env": "OBSIDIAN_API_KEY",     # key read from env, never stored
            "verify_tls": False,                   # plugin ships a self-signed localhost cert
        },
    },
}


class Config:
    """Configuration manager with defaults and file loading."""

    def __init__(self, config_path: Path | None = None):
        """Initialize configuration.

        Args:
            config_path: Path to YAML config file. If None, uses defaults.
        """
        self._config: dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)
        self._config_path = config_path

        if config_path and config_path.exists():
            self._load_from_file(config_path)

        # Expand paths
        self._expand_paths()

    def _load_from_file(self, path: Path) -> None:
        """Load configuration from YAML file."""
        try:
            with open(path) as f:
                user_config = yaml.safe_load(f)

            if user_config:
                self._merge_config(self._config, user_config)
                logger.info(f"Loaded configuration from {path}")
        except Exception as e:
            logger.warning(f"Failed to load config from {path}: {e}. Using defaults.")

    def _merge_config(self, base: dict, override: dict) -> None:
        """Recursively merge override config into base config."""
        for key, value in override.items():
            if key in base and isinstance(base[key], dict) and isinstance(value, dict):
                self._merge_config(base[key], value)
            else:
                base[key] = value

    def _expand_paths(self) -> None:
        """Expand ~ and environment variables in path configurations.

        Also rebases paths stored under a different user's home directory
        (e.g., config saved on one machine, loaded on another).
        """
        home = Path.home()
        for key, value in self._config["paths"].items():
            if isinstance(value, str):
                expanded = Path(value).expanduser().resolve()
                # If path doesn't exist and looks like a home-relative path
                # stored with a different user's home, rebase to current home.
                # Match /home/<user>/... or /Users/<user>/... prefixes.
                if not expanded.exists() and not value.startswith("~"):
                    import re as _re
                    m = _re.match(r"^(/(?:home|Users)/[^/]+)(/.+)$", value)
                    if m and m.group(1) != str(home):
                        expanded = (home / m.group(2).lstrip("/")).resolve()
                self._config["paths"][key] = expanded

    def get(self, key: str, default: Any = None) -> Any:
        """Get configuration value by dot-separated key.

        Args:
            key: Configuration key (e.g., "paths.database")
            default: Default value if key not found

        Returns:
            Configuration value
        """
        parts = key.split(".")
        value = self._config
        for part in parts:
            if isinstance(value, dict) and part in value:
                value = value[part]
            else:
                return default
        return value

    def set(self, key: str, value: Any) -> None:
        """Set configuration value by dot-separated key.

        Args:
            key: Configuration key (e.g., "paths.database")
            value: Value to set
        """
        parts = key.split(".")
        config = self._config
        for part in parts[:-1]:
            if part not in config:
                config[part] = {}
            config = config[part]
        config[parts[-1]] = value

    def save(self, path: Path | None = None) -> None:
        """Save configuration to YAML file.

        Args:
            path: Output path. Uses config_path if None.
        """
        output_path = path or self._config_path
        if not output_path:
            raise ValueError("No path specified for saving config")

        output_path.parent.mkdir(parents=True, exist_ok=True)

        # Convert Path objects to ~-relative strings for portability across machines
        home = Path.home()
        config_copy = copy.deepcopy(self._config)
        for key, value in config_copy["paths"].items():
            if isinstance(value, Path):
                try:
                    config_copy["paths"][key] = "~/" + str(value.relative_to(home))
                except ValueError:
                    config_copy["paths"][key] = str(value)

        with open(output_path, "w") as f:
            yaml.dump(config_copy, f, default_flow_style=False)

        logger.info(f"Saved configuration to {output_path}")

    @property
    def config(self) -> dict[str, Any]:
        """Get the full configuration dictionary."""
        return self._config


def load_config(config_path: Path | None = None) -> Config:
    """Load configuration from file or use defaults.

    Args:
        config_path: Optional path to config file

    Returns:
        Config instance
    """
    if config_path is None:
        default_path = Path("~/.claude/mem2skills/config.yaml").expanduser()
        if default_path.exists():
            config_path = default_path

    return Config(config_path)
