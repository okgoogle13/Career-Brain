"""Unit tests for tools/lineage_guard.py. Synthetic fixtures only."""

import copy

import pytest

from lineage_guard import (
    audit,
    classify_leaf,
    contradicts_confirmed,
    count_qc_occurrences,
    eligible_skill_sources,
    filter_engines,
    is_selectable_leaf,
)


def leaf(text="Plain text", lineage="own_resume.txt", **extra):
    return {"raw_text": text, "source_lineage": lineage, **extra}


@pytest.mark.parametrize("lineage, status", [
    ("EUC_LFT_UDS_2020.pdf", "block"),
    ("my_references_2020.docx", "block"),
    ("client_preferences.docx", "allow"),
    ("CV_Template_2014.doc", "quarantine"),
    ("final_combined_resumes.txt", "allow"),
    ("final_combined_resumes_free-copy.txt", "block"),
    ("unmatched.txt", "allow"),
    (["own.txt", "free_copy.docx"], "block"),
    (None, "missing_lineage"),
    ([], "missing_lineage"),
])
def test_lineage_status(lineage, status):
    assert classify_leaf(leaf(lineage=lineage)).status == status


def test_missing_lineage_is_non_citable_and_counted():
    item = {"raw_text": "No lineage"}
    assert classify_leaf(item).status == "missing_lineage"
    assert not is_selectable_leaf(item)
    *_, counts = filter_engines({"roles": [{"achievements": [item]}]}, {}, {})
    assert counts == {"missing_lineage": 1, "roles_dropped": 1}


@pytest.mark.parametrize("text, blocked", [
    ("Helped clients with Medicare and TFN applications", False),
    ("Medicare No: 1234 56789 0", True),
    ("TFN 123 456 789", True),
    ("Creatinine within range", True),
])
@pytest.mark.parametrize("field", ["raw_text", "suggested_rewrite", "full_text", "text", "achievement"])
def test_clinical_and_identifier_text(field, text, blocked):
    item = {field: text, "source_lineage": "own.txt"}
    assert (classify_leaf(item).status == "block") is blocked


@pytest.mark.parametrize("text, flagged", [
    ("Conducted over 400 interviews", True),
    ("Conducted over four hundred interviews", True),
    ("Completed four hundred interviews", True),
    ("Assessed 400+ clients", True),
    ("Processed over 4000 records", False),
    ("Processed 1400+ records", False),
    ("Conducted over 250 interviews", False),
])
def test_qc2(text, flagged):
    assert ("qc2" in classify_leaf(leaf(text)).qc_flags) is flagged


def test_qc1_leaf_and_parent_context():
    assert classify_leaf(leaf("Worked at Coutts in 2018")).qc_flags == ("qc1",)
    assert classify_leaf(leaf("Worked at Coutts in 2016")).qc_flags == ()
    assert classify_leaf(leaf("Volunteered in 2018")).qc_flags == ()
    # Leaf carries year 2018 while parent role or organisation_context carries EmployerA/B
    parent = {"company": "Royal Bank of Scotland", "role": "Project Manager", "start_date": "Apr 2015", "end_date": "Feb 2016"}
    assert classify_leaf(leaf("Completed project handover in 2018"), parent).qc_flags == ("qc1",)
    assert classify_leaf(leaf("Completed handover in 2018", organisation_context="Coutts")).qc_flags == ("qc1",)
    # Rewrite carries QC1/QC2 even when raw_text is clean
    assert classify_leaf(leaf("Clean raw text", suggested_rewrite="At RBS in 2018")).qc_flags == ("qc1",)
    assert classify_leaf(leaf("Clean raw text", suggested_rewrite="Conducted 400+ sessions")).qc_flags == ("qc2",)


def test_count_qc_occurrences_counts_originals_and_rewrites_before_filtering():
    history = {"roles": [{
        "company": "Example Org", "role": "Worker", "start_date": "Jan 2022", "end_date": "Mar 2024",
        "achievements": [
            leaf("Conducted over 400 interviews", suggested_rewrite="Conducted 400+ interviews"),
            leaf("Clean raw", suggested_rewrite="Worked at Coutts in 2018"),
        ],
    }]}
    narratives = {"narratives": [
        {"full_text": "At RBS in 2018 I assessed over 400 cases", "source_lineage": "n.txt", "vetted": False},
    ]}
    qc = count_qc_occurrences(history, narratives)
    assert qc == {
        "qc1": 2,
        "qc2": 3,
        "original": {"qc1": 1, "qc2": 2},
        "rewrite": {"qc1": 1, "qc2": 1},
    }
    _, _, _, counts = filter_engines(history, narratives, {})
    assert counts["qc1"] == 2
    assert counts["qc2"] == 3


def test_eligible_skill_sources_intersects_citable_originals():
    skill = {
        "skill_name": "Case Management",
        "source_lineage": ["own_resume.txt", "ksc_guide.md", "free_copy.docx", "cv_template.doc"],
    }
    assert eligible_skill_sources(skill) == ["own_resume.txt", "ksc_guide.md"]
    assert eligible_skill_sources(skill, {"own_resume.txt"}) == ["own_resume.txt"]


@pytest.mark.parametrize("company, role, start, end, flagged", [
    ("Coutts", "Senior Business Analyst", "Mar 2016", "Aug 2017", False),
    ("Royal Bank of Scotland", "Project Manager", "Apr 2015", "Feb 2016", False),
    ("Royal Bank of Scotland", "Senior Business Analyst", "Mar 2016", "Aug 2017", True),
    ("Coutts", "Senior Business Analyst", "Mar 2016", "Sep 2017", True),
    ("RBS", "Analyst", "2018", None, True),
    ("RBS", "Analyst", "Mar 2016", "Present", True),
    ("Coutts", "Analyst", "Unknown", "Unknown", False),
    ("Example Housing", "Worker", "Jan 2018", "Present", False),
])
def test_qc1_role_timeline(company, role, start, end, flagged):
    parent = {"company": company, "role": role, "start_date": start, "end_date": end}
    assert ("qc1" in classify_leaf(leaf(), parent).qc_flags) is flagged


@pytest.mark.parametrize("text, company, end, withheld", [
    ("Managed portfolio of 100 small business clients", "NAB", "Dec 2010", True),
    ("Managed a portfolio of 100 clients", "NAB", "Dec 2010", True),
    ("Supported my manager in managing a portfolio of 100 clients", "NAB", "Dec 2010", False),
    ("Ran six focus groups with 36 international students", "Headspace", "Nov 2024", True),
    ("Led focus groups with thirty-six students", "Headspace", "Nov 2024", True),
    ("Ran six focus groups with 20 former international students", "Headspace", "Nov 2024", False),
    ("Managed the International Students Experience Project", "Headspace", "Nov 2024", True),
    ("Managed the project", "Example Org", "Nov 2024", False),
    ("Contributed to the International Students Experience Project", "Headspace", "Nov 2024", False),
    ("Distributed more than 2, 000 food packs", "Example Health", "Sep 2020", True),
    ("Delivered over two thousand care packages", "Example Health", "Sep 2020", True),
    ("Our team delivered over 2000 packages", "Example Health", "Sep 2020", False),
    ("Senior Business Analyst with 7 years in banking", "Unknown", "2024", True),
    ("Senior Business Analyst with 7 years in banking", None, "2024", True),
    ("Created banker training materials", "Unknown", "Feb 2014", False),
    ("Created banker training materials", "Unknown", "Unknown", False),
    ("Senior Business Analyst in private banking", "Coutts", "Aug 2017", False),
])
def test_contradicted_claims_are_withheld(text, company, end, withheld):
    role = {"company": company, "role": "Worker", "start_date": "Jan 2009", "end_date": end}
    for item in (leaf(text), leaf("Clean raw", suggested_rewrite=text)):
        assert contradicts_confirmed(item, role) is withheld
        assert is_selectable_leaf(item, role) is not withheld
    history, _, _, counts = filter_engines({"roles": [{**role, "achievements": [leaf(text), leaf("Good")]}]}, {}, {})
    assert len(history["roles"][0]["achievements"]) == (1 if withheld else 2)
    assert counts.get("contradicts_confirmed", 0) == int(withheld)


def test_filter_engines_copies_and_drops_empty_roles_and_curated_narratives():
    engines = (
        {"roles": [
            {"role": "Kept", "achievements": [leaf("Good"), leaf("Bad", "free_copy.docx")]},
            {"role": "Dropped", "achievements": [leaf("Review", needs_review=True)]},
        ]},
        {"narratives": [{"full_text": "Good", "source_lineage": "a.txt", "vetted": False},
                        {"full_text": "over 400", "source_lineage": "a.txt", "vetted": False}]},
        {"rosetta_stone": {"k": {}}, "skills_inventory": [
            {"skill_name": "Mixed", "source_lineage": ["own.txt", "free_copy.docx", "cv_template.doc"]},
            {"skill_name": "Tainted", "source_lineage": ["free_copy.docx", "cv_template.doc"]},
        ]},
    )
    before = copy.deepcopy(engines)
    history, narratives, taxonomy, counts = filter_engines(*engines)

    assert engines == before
    assert [r["role"] for r in history["roles"]] == ["Kept"]
    assert [a["raw_text"] for a in history["roles"][0]["achievements"]] == ["Good"]
    assert len(narratives["narratives"]) == 0
    assert taxonomy["skills_inventory"] == [{"skill_name": "Mixed", "source_lineage": ["own.txt"]}]
    assert taxonomy["rosetta_stone"] == {"k": {}}
    assert counts == {
        "block": 1,
        "curated_narrative_excluded": 2,
        "needs_review": 1,
        "qc2": 1,
        "roles_dropped": 1,
        "skills_dropped": 1,
    }


def test_audit_reports_counts_and_gate_without_text():
    result = audit(
        {"roles": [{"achievements": [leaf("SECRET", "free_copy.docx"), leaf("SECRET")]}]},
        {"narratives": []}, {"skills_inventory": [], "rosetta_stone": {"r": {}}, "keyword_bank": {"k": []}},
    )
    assert result["achievements"] == {"total": 2, "any_exclusion": 1, "block": 1}
    assert result["taxonomy"] == {"rosetta_stone": 1, "keyword_bank": 1}
    assert result["non_dry_run_gate"] == {"block_leaves": 1, "cleared": False}
    assert "SECRET" not in str(result)

    clean = audit(
        {"roles": [{"achievements": [leaf("Clean")]}]},
        {"narratives": []}, {"skills_inventory": []},
    )
    assert clean["non_dry_run_gate"] == {"block_leaves": 0, "cleared": True}


def test_pipeline_ingestion_skips_blocked_lineage(tmp_path):
    import sys
    from pathlib import Path
    pipeline_dir = str(Path(__file__).resolve().parent.parent / "pipeline")
    if pipeline_dir not in sys.path:
        sys.path.insert(0, pipeline_dir)
    import compile_brain
    import normalize_vault

    blocked = tmp_path / "Kassies_Resume.txt"
    clean = tmp_path / "Own_Resume.txt"
    blocked.write_text("Third-party content " * 10, encoding="utf-8")
    clean.write_text("Own career content demonstrating community support experience. " * 5, encoding="utf-8")

    filtered = compile_brain._filter_vault_files([blocked, clean])
    assert filtered == [clean]

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    orig_vault = normalize_vault.VAULT
    try:
        normalize_vault.VAULT = out_dir
        stats = normalize_vault.process_directory(tmp_path, "resumes", {})
    finally:
        normalize_vault.VAULT = orig_vault

    assert stats["skipped_blocked"] == 1
    assert stats["processed"] == 1
    assert [p.name for p in out_dir.iterdir()] == ["resumes__Own_Resume.txt"]
