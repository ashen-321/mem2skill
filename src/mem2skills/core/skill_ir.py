"""Skill Intermediate Representation (Skill IR) v1.

Canonical, typed, portable representation of an induced skill. Every v0.2
pipeline stage produces, consumes, or annotates a SkillIR record; every
compiler emits framework-native artefacts from it.

See docs/new_mem2skills/SKILL_IR_SPEC.md for the binding specification.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import yaml

SCHEMA_ID = "skill-ir/v1"
NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
PARAM_TYPES = {"string", "integer", "number", "boolean", "path", "json", "enum"}
INDUCTION_METHODS = {"anti-unification", "trace2skill", "llm-abstraction", "legacy-import"}
STATUSES = {"candidate", "rlvr_passed", "admitted", "quarantined", "retired"}


class SkillIRValidationError(ValueError):
    """Raised when a SkillIR fails validation."""


@dataclass
class ParamSpec:
    type: str
    required: bool = False
    default: Any = None
    enum: Optional[List[Any]] = None
    description: Optional[str] = None

    def validate(self, name: str) -> None:
        if self.type not in PARAM_TYPES:
            raise SkillIRValidationError(
                f"parameter {name!r}: type {self.type!r} not in {sorted(PARAM_TYPES)}"
            )
        if self.type == "enum" and not self.enum:
            raise SkillIRValidationError(
                f"parameter {name!r}: type=enum requires non-empty `enum` list"
            )
        if self.required and self.default is not None:
            raise SkillIRValidationError(
                f"parameter {name!r}: cannot set `default` on required parameter"
            )


@dataclass
class Procedure:
    """Either `steps` or `program`, never both, never neither."""

    steps: Optional[List[Dict[str, Any]]] = None
    program: Optional[str] = None

    def validate(self) -> None:
        has_steps = self.steps is not None and len(self.steps) > 0
        has_program = self.program is not None and self.program.strip() != ""
        if has_steps and has_program:
            raise SkillIRValidationError(
                "procedure must declare exactly one of `steps` or `program`, not both"
            )
        if not has_steps and not has_program:
            raise SkillIRValidationError(
                "procedure must declare exactly one of `steps` or `program`"
            )


@dataclass
class Provenance:
    source_episodes: List[str]
    induction_method: str
    confidence: float = 0.0
    induction_run: Optional[str] = None
    refined_from: Optional[str] = None

    def validate(self) -> None:
        if not self.source_episodes:
            raise SkillIRValidationError("provenance.source_episodes must be non-empty")
        if self.induction_method not in INDUCTION_METHODS:
            raise SkillIRValidationError(
                f"provenance.induction_method {self.induction_method!r} "
                f"not in {sorted(INDUCTION_METHODS)}"
            )
        if not (0.0 <= self.confidence <= 1.0):
            raise SkillIRValidationError(
                f"provenance.confidence must be in [0,1], got {self.confidence}"
            )


@dataclass
class JudgeRecord:
    provider: str
    model: str
    votes: int = 0
    conf_mean: float = 0.0


@dataclass
class Verification:
    rlvr_pass_rate: Optional[float] = None
    generalization_gap: Optional[float] = None
    prover_verifier_score: Optional[float] = None
    drift_alarms: int = 0
    judges: List[JudgeRecord] = field(default_factory=list)

    def validate(self) -> None:
        for k in ("rlvr_pass_rate", "prover_verifier_score"):
            v = getattr(self, k)
            if v is not None and not (0.0 <= v <= 1.0):
                raise SkillIRValidationError(f"verification.{k} must be in [0,1], got {v}")
        if self.generalization_gap is not None and not (-1.0 <= self.generalization_gap <= 1.0):
            raise SkillIRValidationError(
                f"verification.generalization_gap must be in [-1,1], got {self.generalization_gap}"
            )
        if self.drift_alarms < 0:
            raise SkillIRValidationError(
                f"verification.drift_alarms must be >= 0, got {self.drift_alarms}"
            )


@dataclass
class SkillIR:
    name: str
    description: str
    procedure: Procedure
    provenance: Provenance
    schema: str = SCHEMA_ID
    preconditions: List[str] = field(default_factory=list)
    postconditions: List[str] = field(default_factory=list)
    parameters: Dict[str, ParamSpec] = field(default_factory=dict)
    requires_network: bool = False
    verification: Verification = field(default_factory=Verification)
    metadata: Dict[str, Any] = field(default_factory=dict)
    # First-class concrete content harvested from source episodes — these
    # used to live in `metadata` but readers ignored them. Promoting to
    # first-class fields lets ``m2s skill show`` and downstream consumers
    # see real commands / file paths / tool sequences, not just the
    # abstract prompt with ``${pN_*}`` placeholders.
    examples: Dict[str, List[Any]] = field(default_factory=dict)
    resources: List[str] = field(default_factory=list)
    observed_traces: List[List[str]] = field(default_factory=list)

    # ---- validation ----------------------------------------------------

    def validate(self) -> None:
        if self.schema != SCHEMA_ID:
            raise SkillIRValidationError(
                f"schema must be {SCHEMA_ID!r}, got {self.schema!r}"
            )
        if not NAME_RE.match(self.name):
            raise SkillIRValidationError(
                f"name {self.name!r} does not match {NAME_RE.pattern!r}"
            )
        if not self.description or len(self.description) > 1024:
            raise SkillIRValidationError(
                f"description must be 1..1024 chars, got {len(self.description)}"
            )
        self.procedure.validate()
        self.provenance.validate()
        self.verification.validate()
        for pname, pspec in self.parameters.items():
            if not isinstance(pspec, ParamSpec):
                raise SkillIRValidationError(
                    f"parameter {pname!r} must be a ParamSpec instance"
                )
            pspec.validate(pname)
        # Detect step→skill cycles inside this IR (sub-skills)
        if self.procedure.steps:
            for step in self.procedure.steps:
                if isinstance(step, dict) and step.get("skill") == self.name:
                    raise SkillIRValidationError(
                        f"procedure.steps contains a self-referential sub-skill {self.name!r}"
                    )

    # ---- serialization -------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "schema": self.schema,
            "name": self.name,
            "description": self.description,
        }
        if self.preconditions:
            out["preconditions"] = list(self.preconditions)
        if self.postconditions:
            out["postconditions"] = list(self.postconditions)
        if self.parameters:
            out["parameters"] = {
                k: {kk: vv for kk, vv in asdict(v).items() if vv is not None or kk == "required"}
                for k, v in self.parameters.items()
            }
        out["requires_network"] = self.requires_network
        proc: Dict[str, Any] = {}
        if self.procedure.steps is not None:
            proc["steps"] = self.procedure.steps
        if self.procedure.program is not None:
            proc["program"] = self.procedure.program
        out["procedure"] = proc
        out["provenance"] = {
            k: v for k, v in asdict(self.provenance).items() if v is not None
        }
        verif = {
            k: v for k, v in asdict(self.verification).items()
            if v is not None and not (k == "judges" and not v)
        }
        if verif:
            out["verification"] = verif
        if self.examples:
            out["examples"] = {k: list(v) for k, v in self.examples.items()}
        if self.resources:
            out["resources"] = list(self.resources)
        if self.observed_traces:
            out["observed_traces"] = [list(t) for t in self.observed_traces]
        if self.metadata:
            out["metadata"] = dict(self.metadata)
        return out

    def to_yaml(self) -> str:
        """Canonical YAML serialization (sorted keys, deterministic)."""
        return yaml.safe_dump(
            self.to_dict(),
            sort_keys=True,
            default_flow_style=False,
            allow_unicode=True,
        )

    def hash(self) -> str:
        """sha256 of canonical YAML serialization."""
        return "sha256:" + hashlib.sha256(self.to_yaml().encode("utf-8")).hexdigest()

    # ---- deserialization ----------------------------------------------

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SkillIR":
        if not isinstance(data, dict):
            raise SkillIRValidationError("Skill IR root must be a mapping")
        params: Dict[str, ParamSpec] = {}
        for k, v in (data.get("parameters") or {}).items():
            if not isinstance(v, dict):
                raise SkillIRValidationError(f"parameter {k!r}: must be a mapping")
            params[k] = ParamSpec(
                type=v.get("type", "string"),
                required=bool(v.get("required", False)),
                default=v.get("default"),
                enum=v.get("enum"),
                description=v.get("description"),
            )
        proc_data = data.get("procedure") or {}
        if not isinstance(proc_data, dict):
            raise SkillIRValidationError("procedure must be a mapping")
        proc = Procedure(steps=proc_data.get("steps"), program=proc_data.get("program"))
        prov_data = data.get("provenance") or {}
        if not isinstance(prov_data, dict):
            raise SkillIRValidationError("provenance must be a mapping")
        prov = Provenance(
            source_episodes=list(prov_data.get("source_episodes") or []),
            induction_method=prov_data.get("induction_method", "anti-unification"),
            confidence=float(prov_data.get("confidence", 0.0)),
            induction_run=prov_data.get("induction_run"),
            refined_from=prov_data.get("refined_from"),
        )
        verif_data = data.get("verification") or {}
        if not isinstance(verif_data, dict):
            raise SkillIRValidationError("verification must be a mapping")
        verif = Verification(
            rlvr_pass_rate=verif_data.get("rlvr_pass_rate"),
            generalization_gap=verif_data.get("generalization_gap"),
            prover_verifier_score=verif_data.get("prover_verifier_score"),
            drift_alarms=int(verif_data.get("drift_alarms", 0)),
            judges=[
                JudgeRecord(**j) if isinstance(j, dict) else j
                for j in (verif_data.get("judges") or [])
            ],
        )
        ir = cls(
            schema=data.get("schema", SCHEMA_ID),
            name=data.get("name", ""),
            description=data.get("description", ""),
            preconditions=list(data.get("preconditions") or []),
            postconditions=list(data.get("postconditions") or []),
            parameters=params,
            requires_network=bool(data.get("requires_network", False)),
            procedure=proc,
            provenance=prov,
            verification=verif,
            metadata=dict(data.get("metadata") or {}),
            examples={
                k: list(v) for k, v in (data.get("examples") or {}).items()
                if isinstance(v, list)
            },
            resources=list(data.get("resources") or []),
            observed_traces=[
                list(t) for t in (data.get("observed_traces") or [])
                if isinstance(t, list)
            ],
        )
        # Backward-compat: legacy IRs stashed these fields under metadata.
        # Read them through if the first-class slots are empty.
        legacy_meta = ir.metadata
        if not ir.examples and isinstance(legacy_meta.get("examples"), dict):
            ir.examples = {
                k: list(v) for k, v in legacy_meta["examples"].items()
                if isinstance(v, list)
            }
        if not ir.resources and isinstance(legacy_meta.get("resources"), list):
            ir.resources = list(legacy_meta["resources"])
        if not ir.observed_traces and isinstance(legacy_meta.get("tool_inventory"), list):
            ir.observed_traces = [
                list(t) for t in legacy_meta["tool_inventory"] if isinstance(t, list)
            ]
        ir.validate()
        return ir

    @classmethod
    def from_yaml(cls, text: str) -> "SkillIR":
        data = yaml.safe_load(text)
        return cls.from_dict(data)


def stable_seed(*parts: Any) -> int:
    """Deterministic 32-bit seed from arbitrary parts.

    Unlike the builtin ``hash()``, this is stable across processes (Python salts
    str/bytes hashing per-process via PYTHONHASHSEED), so verifier reruns are
    reproducible as the architecture (§7.2) promises.
    """
    key = "\x1f".join(str(p) for p in parts).encode("utf-8")
    return int.from_bytes(hashlib.sha256(key).digest()[:4], "big")


def validate_status(status: str) -> str:
    if status not in STATUSES:
        raise SkillIRValidationError(
            f"status {status!r} not in {sorted(STATUSES)}"
        )
    return status


def canonical_name(raw: str) -> str:
    """Normalise a free-form name into a kebab-case identifier."""
    s = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")
    return s[:64] if s else "unnamed"


def signature(ir: SkillIR) -> Tuple[str, ...]:
    """Lightweight signature for redundancy checks: (intent_cluster, sorted(param_names))."""
    cluster = ir.metadata.get("intent_cluster", "")
    params = tuple(sorted(ir.parameters.keys()))
    return (cluster, *params)
