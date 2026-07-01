"""Stage 4 — Proposer/Defender game verifier (DESIGN.md §4.4, opt-in).

Default-off. The game pits a Proposer (which generates adversarial variants)
against a Defender (which executes the skill) under a panel of diverse judges.
The default panel is mock-only so this stage runs offline. When configured, the
panel can call Bedrock Mantle with a cheap-first, escalate-when-uncertain
strategy to improve reliability without paying strong-model cost on every vote.
"""

from __future__ import annotations

import json
import os
import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from urllib import error, request

from mem2skills.core.skill_ir import JudgeRecord, SkillIR, Verification, stable_seed


@dataclass
class GameConfig:
    proposer_rounds_max: int = 20
    epsilon_equilibrium: float = 0.05
    admit_threshold: float = 0.80
    refine_threshold: float = 0.60
    sgs_guard: bool = True
    escalation_margin: float = 0.08
    max_prompt_chars: int = 1200
    mantle_endpoint: str | None = None
    mantle_api_key_env: str = "MANTLE_API_KEY"


@dataclass
class JudgeOutcome:
    confidence: float
    model: str | None = None


JudgeFn = Callable[[SkillIR, int], float | JudgeOutcome]


class MantleClient(Protocol):
    def judge(self, *, model: str, prompt: str, max_tokens: int) -> float:
        """Return confidence in [0,1]."""


class HttpMantleClient:
    """Thin JSON client for a Mantle-compatible inference endpoint."""

    def __init__(self, endpoint: str, api_key_env: str = "MANTLE_API_KEY"):
        self.endpoint = endpoint
        self.api_key_env = api_key_env

    def judge(self, *, model: str, prompt: str, max_tokens: int) -> float:
        api_key = os.getenv(self.api_key_env)
        if not api_key:
            raise RuntimeError(f"missing {self.api_key_env}")

        payload = {
            "model": model,
            "input": prompt,
            "max_tokens": max_tokens,
            "temperature": 0,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "judge_result",
                    "schema": {
                        "type": "object",
                        "properties": {
                            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                        },
                        "required": ["confidence"],
                        "additionalProperties": False,
                    },
                },
            },
        }
        body = json.dumps(payload).encode("utf-8")
        req = request.Request(
            self.endpoint,
            data=body,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8")
        except (error.URLError, TimeoutError) as exc:
            raise RuntimeError(f"mantle request failed: {exc}") from exc

        data = json.loads(raw)
        if isinstance(data.get("output"), dict):
            data = data["output"]
        confidence = data.get("confidence")
        if not isinstance(confidence, (int, float)):
            raise RuntimeError("mantle response missing numeric confidence")
        return max(0.0, min(1.0, float(confidence)))


def _mock_judge(family: str) -> JudgeFn:
    """Deterministic per-family judge with bounded disagreement."""

    def _fn(ir: SkillIR, round_idx: int) -> float:
        rng = random.Random(stable_seed(family, ir.name, round_idx))
        coverage = float(ir.metadata.get("coverage", 0.5))
        bias = {"anthropic": 0.0, "openai": -0.05, "openweight": 0.05, "mock": 0.0}.get(
            family, 0.0
        )
        return max(0.0, min(1.0, coverage + bias + rng.uniform(-0.1, 0.1)))

    return _fn


def _fallback_family(provider: str, model: str) -> str:
    key = f"{provider}:{model}".lower()
    if "anthropic" in key or "claude" in key:
        return "anthropic"
    if "openai" in key or "gpt" in key:
        return "openai"
    if "qwen" in key or "llama" in key or "openweight" in key:
        return "openweight"
    return "mock"


def _compact_ir(ir: SkillIR, cfg: GameConfig) -> str:
    """Keep judge prompts short and stable."""
    steps = ir.procedure.steps or []
    proc_summary: dict[str, Any] = {
        "steps": [
            {
                "tool": step.get("tool", ""),
                "args": dict(list((step.get("args") or {}).items())[:2]),
                "params": sorted((step.get("params") or {}).keys()),
                "optional": bool(step.get("optional")),
            }
            for step in steps[:6]
            if isinstance(step, dict)
        ]
    }
    if ir.procedure.program:
        proc_summary["program"] = "\n".join(
            line for line in ir.procedure.program.splitlines()[:6] if line.strip()
        )
    summary = {
        "name": ir.name,
        "description": ir.description,
        "parameters": sorted(ir.parameters.keys()),
        "pre": ir.preconditions[:4],
        "post": ir.postconditions[:4],
        "verification": {
            "rlvr_pass_rate": ir.verification.rlvr_pass_rate,
            "generalization_gap": ir.verification.generalization_gap,
        },
        "procedure": proc_summary,
    }
    text = json.dumps(summary, sort_keys=True, separators=(",", ":"))
    return text[: cfg.max_prompt_chars]


def _judge_prompt(ir: SkillIR, round_idx: int, cfg: GameConfig) -> str:
    summary = _compact_ir(ir, cfg)
    return (
        "Score whether this skill is reliable, transferable, and not just trivial shell activity. "
        "Return only JSON with confidence in [0,1]. "
        f"Round={round_idx}. Skill={summary}"
    )


def _needs_escalation(confidence: float, cfg: GameConfig) -> bool:
    return (
        abs(confidence - cfg.admit_threshold) <= cfg.escalation_margin
        or abs(confidence - cfg.refine_threshold) <= cfg.escalation_margin
    )


def _mantle_judge(
    *,
    model: str,
    cfg: GameConfig,
    client: MantleClient,
    fallback_model: str | None = None,
    max_tokens: int = 96,
) -> JudgeFn:
    fallback = _mock_judge(_fallback_family("mantle", fallback_model or model))

    def _fn(ir: SkillIR, round_idx: int) -> JudgeOutcome:
        prompt = _judge_prompt(ir, round_idx, cfg)
        try:
            conf = client.judge(model=model, prompt=prompt, max_tokens=max_tokens)
            used_model = model
            if fallback_model and _needs_escalation(conf, cfg):
                conf = client.judge(model=fallback_model, prompt=prompt, max_tokens=max_tokens)
                used_model = fallback_model
            return JudgeOutcome(confidence=conf, model=used_model)
        except RuntimeError:
            outcome = _normalize_outcome(fallback(ir, round_idx), model)
            return JudgeOutcome(confidence=outcome.confidence, model=f"fallback:{model}")

    return _fn


def _default_panel() -> list[tuple[str, str, JudgeFn]]:
    return [
        ("mock", "mock-claude", _mock_judge("anthropic")),
        ("mock", "mock-gpt", _mock_judge("openai")),
        ("mock", "mock-openweight", _mock_judge("openweight")),
    ]


def build_panel_from_config(
    judges: Sequence[dict] | None,
    *,
    config: GameConfig | None = None,
    mantle_client: MantleClient | None = None,
) -> list[tuple[str, str, JudgeFn]]:
    """Build judge callables from config dictionaries.

    Supported provider values:
    - `mock`
    - `mantle` / `bedrock-mantle`
    """
    cfg = config or GameConfig()
    if not judges:
        return _default_panel()

    resolved: list[tuple[str, str, JudgeFn]] = []
    for spec in judges:
        provider = str(spec.get("provider", "mock"))
        model = str(spec.get("model", "mock"))
        if provider == "mock":
            family = str(spec.get("family") or _fallback_family(provider, model))
            resolved.append((provider, model, _mock_judge(family)))
            continue

        if provider in {"mantle", "bedrock-mantle"}:
            endpoint = spec.get("endpoint") or cfg.mantle_endpoint
            if not endpoint:
                resolved.append((provider, model, _mock_judge(_fallback_family(provider, model))))
                continue
            client = mantle_client or HttpMantleClient(
                endpoint=str(endpoint),
                api_key_env=str(spec.get("api_key_env", cfg.mantle_api_key_env)),
            )
            resolved.append(
                (
                    provider,
                    model,
                    _mantle_judge(
                        model=model,
                        fallback_model=spec.get("fallback_model"),
                        cfg=cfg,
                        client=client,
                        max_tokens=int(spec.get("max_tokens", 96)),
                    ),
                )
            )
            continue

        resolved.append((provider, model, _mock_judge(_fallback_family(provider, model))))

    return resolved or _default_panel()


def _normalize_outcome(result: float | JudgeOutcome, default_model: str) -> JudgeOutcome:
    if isinstance(result, JudgeOutcome):
        return JudgeOutcome(
            confidence=max(0.0, min(1.0, float(result.confidence))),
            model=result.model or default_model,
        )
    return JudgeOutcome(confidence=max(0.0, min(1.0, float(result))), model=default_model)


def verify_game(
    ir: SkillIR,
    *,
    config: GameConfig | None = None,
    panel: Sequence[tuple[str, str, JudgeFn]] | None = None,
) -> SkillIR:
    """Run the panel; populate verification.prover_verifier_score + judges."""
    cfg = config or GameConfig()
    judges = list(panel or _default_panel())

    judge_records: list[JudgeRecord] = []
    panel_means: list[float] = []
    for provider, model, fn in judges:
        votes: list[float] = []
        used_model = model
        for r in range(cfg.proposer_rounds_max):
            outcome = _normalize_outcome(fn(ir, r), model)
            used_model = outcome.model or model
            votes.append(outcome.confidence)
            if cfg.sgs_guard and len(votes) >= 4:
                window = votes[-4:]
                if max(window) - min(window) < cfg.epsilon_equilibrium:
                    break
        mean = sum(votes) / max(1, len(votes))
        panel_means.append(mean)
        judge_records.append(
            JudgeRecord(provider=provider, model=used_model, votes=len(votes), conf_mean=round(mean, 4))
        )

    panel_means.sort()
    if not panel_means:
        score = 0.0
    elif len(panel_means) % 2 == 1:
        score = panel_means[len(panel_means) // 2]
    else:
        m = len(panel_means) // 2
        score = 0.5 * (panel_means[m - 1] + panel_means[m])

    ir.verification = Verification(
        rlvr_pass_rate=ir.verification.rlvr_pass_rate,
        generalization_gap=ir.verification.generalization_gap,
        prover_verifier_score=round(score, 4),
        drift_alarms=ir.verification.drift_alarms,
        judges=judge_records,
    )
    ir.validate()
    return ir


def disposition(ir: SkillIR, config: GameConfig | None = None) -> str:
    """Return one of: admit, refine, reject."""
    cfg = config or GameConfig()
    s = ir.verification.prover_verifier_score
    if s is None:
        return "reject"
    if s >= cfg.admit_threshold:
        return "admit"
    if s >= cfg.refine_threshold:
        return "refine"
    return "reject"
