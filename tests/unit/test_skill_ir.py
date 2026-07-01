"""Unit tests for the Skill IR data model."""

import pytest

from mem2skills.core.skill_ir import (
    SCHEMA_ID,
    JudgeRecord,
    ParamSpec,
    Procedure,
    Provenance,
    SkillIR,
    SkillIRValidationError,
    Verification,
    canonical_name,
    signature,
)


def _minimal_ir(**overrides):
    base = {
        "name": "incident-bisect",
        "description": "Bisect to a regressing commit.",
        "procedure": Procedure(steps=[{"tool": "Bash", "args": {"command": "git status"}}]),
        "provenance": Provenance(
            source_episodes=["ep-1"],
            induction_method="anti-unification",
            confidence=0.5,
        ),
    }
    base.update(overrides)
    return SkillIR(**base)


class TestSkillIRValidation:
    def test_minimal_valid(self):
        ir = _minimal_ir()
        ir.validate()
        assert ir.schema == SCHEMA_ID
        assert ir.name == "incident-bisect"

    def test_invalid_name(self):
        with pytest.raises(SkillIRValidationError):
            _minimal_ir(name="Bad Name!").validate()

    def test_long_description(self):
        with pytest.raises(SkillIRValidationError):
            _minimal_ir(description="x" * 2000).validate()

    def test_empty_description(self):
        with pytest.raises(SkillIRValidationError):
            _minimal_ir(description="").validate()

    def test_procedure_must_have_one_form(self):
        ir = _minimal_ir(procedure=Procedure())
        with pytest.raises(SkillIRValidationError):
            ir.validate()

    def test_procedure_cannot_have_both_forms(self):
        ir = _minimal_ir(procedure=Procedure(steps=[{"tool": "x"}], program="print(1)"))
        with pytest.raises(SkillIRValidationError):
            ir.validate()

    def test_provenance_requires_episodes(self):
        with pytest.raises(SkillIRValidationError):
            _minimal_ir(provenance=Provenance(source_episodes=[], induction_method="anti-unification")).validate()

    def test_provenance_method_constrained(self):
        with pytest.raises(SkillIRValidationError):
            _minimal_ir(provenance=Provenance(source_episodes=["e1"], induction_method="bogus")).validate()

    def test_confidence_range(self):
        with pytest.raises(SkillIRValidationError):
            _minimal_ir(provenance=Provenance(source_episodes=["e1"], induction_method="anti-unification", confidence=1.5)).validate()

    def test_param_validation(self):
        ir = _minimal_ir()
        ir.parameters = {"x": ParamSpec(type="weird")}
        with pytest.raises(SkillIRValidationError):
            ir.validate()

    def test_enum_param_requires_values(self):
        ir = _minimal_ir()
        ir.parameters = {"x": ParamSpec(type="enum")}
        with pytest.raises(SkillIRValidationError):
            ir.validate()

    def test_required_param_no_default(self):
        ir = _minimal_ir()
        ir.parameters = {"x": ParamSpec(type="string", required=True, default="x")}
        with pytest.raises(SkillIRValidationError):
            ir.validate()

    def test_self_referential_subskill_rejected(self):
        ir = _minimal_ir(procedure=Procedure(steps=[{"skill": "incident-bisect"}]))
        with pytest.raises(SkillIRValidationError):
            ir.validate()

    def test_verification_ranges(self):
        ir = _minimal_ir()
        ir.verification = Verification(rlvr_pass_rate=1.5)
        with pytest.raises(SkillIRValidationError):
            ir.validate()


class TestSerialization:
    def test_yaml_round_trip(self):
        ir = _minimal_ir()
        ir.parameters = {"failing_test": ParamSpec(type="string", required=True)}
        ir.preconditions = ["git.is_clean_worktree()"]
        ir.postconditions = ["result.commit matches /^[0-9a-f]+$/"]
        ir.verification = Verification(
            rlvr_pass_rate=0.78,
            generalization_gap=0.09,
            prover_verifier_score=0.84,
            judges=[JudgeRecord(provider="anthropic", model="claude", votes=10, conf_mean=0.8)],
        )
        text = ir.to_yaml()
        restored = SkillIR.from_yaml(text)
        # Must be self-equivalent on YAML
        assert restored.to_yaml() == text

    def test_hash_deterministic(self):
        ir1 = _minimal_ir()
        ir2 = _minimal_ir()
        assert ir1.hash() == ir2.hash()
        ir2.description = "different"
        assert ir1.hash() != ir2.hash()

    def test_invalid_yaml_rejected(self):
        with pytest.raises(SkillIRValidationError):
            SkillIR.from_yaml("- not a mapping")

    def test_first_class_concrete_fields_round_trip(self):
        """examples / resources / observed_traces are first-class and must
        survive a YAML round-trip."""
        ir = _minimal_ir()
        ir.examples = {"p0_command": ["pytest a", "pytest b"]}
        ir.resources = ["/repo/a.py", "/repo/b.py"]
        ir.observed_traces = [["Bash", "Read", "Bash"]]
        text = ir.to_yaml()
        assert "examples:" in text
        assert "resources:" in text
        assert "observed_traces:" in text
        restored = SkillIR.from_yaml(text)
        assert restored.examples == ir.examples
        assert restored.resources == ir.resources
        assert restored.observed_traces == ir.observed_traces

    def test_legacy_metadata_fields_lifted_into_first_class(self):
        """A legacy IR that stashes these under metadata must round-trip
        with the values populated in the first-class slots."""
        legacy = """\
schema: skill-ir/v1
name: legacy
description: legacy IR with metadata stash
procedure:
  steps:
    - tool: Bash
      args: {command: 'ls'}
provenance:
  source_episodes: [ep-1]
  induction_method: anti-unification
metadata:
  examples: {p0_command: ['ls', 'pwd']}
  resources: ['/a']
  tool_inventory: [['Bash']]
"""
        ir = SkillIR.from_yaml(legacy)
        assert ir.examples == {"p0_command": ["ls", "pwd"]}
        assert ir.resources == ["/a"]
        assert ir.observed_traces == [["Bash"]]

    def test_program_form(self):
        ir = _minimal_ir(procedure=Procedure(program="print('hi')"))
        ir.validate()
        d = ir.to_dict()
        assert "program" in d["procedure"]
        assert "steps" not in d["procedure"]


class TestHelpers:
    def test_canonical_name(self):
        assert canonical_name("Hello World!") == "hello-world"
        assert canonical_name("___foo bar___") == "foo-bar"
        assert canonical_name("") == "unnamed"
        assert len(canonical_name("x" * 200)) <= 64

    def test_signature(self):
        ir = _minimal_ir()
        ir.parameters = {"a": ParamSpec(type="string"), "b": ParamSpec(type="integer")}
        ir.metadata = {"intent_cluster": "cluster-1"}
        sig = signature(ir)
        assert sig == ("cluster-1", "a", "b")
