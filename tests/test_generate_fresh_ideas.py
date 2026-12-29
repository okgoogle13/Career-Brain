"""Tests for the generate-fresh-ideas Stage 2 reframing skill."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = REPO_ROOT / ".agents" / "skills" / "generate-fresh-ideas"
SCHEMA_PATH = SKILL_DIR / "references" / "stage2-output.schema.json"
CHECK_SLOP_PATH = SKILL_DIR / "scripts" / "check_slop.py"
ATS_RULES_PATH = REPO_ROOT / "config" / "ats_rules.json"


def _load_check_slop():
    spec = importlib.util.spec_from_file_location("check_slop", CHECK_SLOP_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_stage2_schema_and_ats_tags_aligned() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    ats_rules = json.loads(ATS_RULES_PATH.read_text(encoding="utf-8"))

    cand_props = schema["properties"]["candidates"]["items"]["properties"]
    assert cand_props["career_angles"]["minItems"] == 1
    assert cand_props["career_angles"]["maxItems"] == 5
    assert "unsupported_angles" in cand_props

    angle_props = cand_props["career_angles"]["items"]["properties"]
    assert angle_props["status"]["const"] == "unverified_draft"
    assert angle_props["best_fit"]["type"] == ["string", "null"]

    schema_tags = set(cand_props["verified_facts"]["properties"]["competency_tags"]["items"]["enum"])
    ats_tags = set(ats_rules["ksc"]["competency_tag_keywords"].keys())
    assert schema_tags == ats_tags


def test_check_slop_uses_ats_rules_and_is_advisory(tmp_path: Path, capsys) -> None:
    mod = _load_check_slop()
    banned, review, overclaim = mod.load_phrase_rules(ATS_RULES_PATH)

    # Phrases present in config/ats_rules.json that were missing from legacy hardcoded lists
    assert "best-in-class" in banned
    assert "apologise for" in review
    assert "diagnosed the" in overclaim

    sample = {
        "mode": "stage2_reframing",
        "target_role": None,
        "candidates": [
            {
                "source_story_id": "S17",
                "source_record_id": None,
                "verified_facts": {
                    "organisation": "Melbourne Polytechnic",
                    "role": "Diploma of Community Services student",
                    "dates": None,
                    "facts": ["Simulated assessment."],
                    "metrics": [],
                    "named_services": [],
                    "competency_tags": ["service_coordination"],
                    "disclosure_tier": None,
                    "source_lineage": ["Client Care KSC"],
                },
                "inferred_framing": ["Triage framing."],
                "missing_evidence": ["Assessment year."],
                "career_angles": [
                    {
                        "angle": "ksc_response",
                        "criterion": None,
                        "status": "unverified_draft",
                        "draft": "I delivered a best-in-class program as a social worker.",
                        "flags": [],
                        "source_lineage": ["Client Care KSC"],
                        "required_evidence": ["Assessment year."],
                        "best_fit": "Secondary KSC example.",
                    }
                ],
                "unsupported_angles": [
                    {
                        "angle": "leadership_initiative",
                        "reason": "Individual student assessment only.",
                        "required_evidence": ["Evidence of leading peers."],
                    }
                ],
                "recommended_next_action": "request_evidence",
            }
        ],
    }

    json_file = tmp_path / "stage2_sample.json"
    json_file.write_text(json.dumps(sample), encoding="utf-8")

    exit_code = mod.main(["--config", str(ATS_RULES_PATH), "--json", str(json_file)])
    assert exit_code == 0  # advisory, non-blocking

    out = json.loads(capsys.readouterr().out)
    assert out["advisory"] is True
    assert len(out["findings"]) == 1
    flags = out["findings"][0]["flags"]
    assert "banned_phrase_detected: best-in-class" in flags
    assert "overclaim_term_flagged: social worker" in flags
