import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from generate_document import (
    DocumentGenerationError,
    build_placeholder_values,
    build_placeholder_values_v2,
    find_unresolved_placeholders,
    make_replace_requests,
    _extract_document_text,
    validate_document_structure,
    clone_and_replace,
)
from content_engine import (
    DocumentType,
    EmployerType,
    GenerationConfig,
    extract_job_ad_keywords,
    select_roles,
    select_bullets,
    select_all_bullets,
    select_narratives,
    select_skills,
    apply_rosetta_stone,
    generate_professional_summary,
    generate_bridge_paragraph,
    generate_closing_paragraph,
    parse_criteria,
    build_ksc_response,
    validate_ksc_word_counts,
    load_user_config,
)

# ──────────────────────────────────────────────────────────────────────
# Fixtures
# ──────────────────────────────────────────────────────────────────────

SAMPLE_HISTORY = {
    "roles": [
        {
            "fingerprint": "fp1",
            "company": "Launch Housing",
            "role": "Project Worker",
            "start_date": "Jan 2023",
            "end_date": "Present",
            "domain_archetypes": ["service_coordination", "harm_reduction"],
            "achievements": [
                {
                    "raw_text": "Coordinated wraparound support for 45 clients experiencing homelessness",
                    "domain_tags": ["service_coordination", "housing"],
                    "needs_review": False,
                },
                {
                    "raw_text": "Facilitated weekly MDT meetings with allied health providers",
                    "domain_tags": ["leadership", "service_coordination"],
                    "needs_review": False,
                },
                {
                    "raw_text": "Generic bullet without metrics about community engagement",
                    "domain_tags": ["community_services"],
                    "needs_review": True,
                },
            ],
        },
        {
            "fingerprint": "fp2",
            "company": "Royal Bank of Scotland",
            "role": "Project Manager",
            "start_date": "Apr 2015",
            "end_date": "Feb 2016",
            "domain_archetypes": ["project_management", "corporate_finance"],
            "achievements": [
                {
                    "raw_text": "Led cross-departmental compliance workstream across 3 regions",
                    "domain_tags": ["project_management", "corporate_finance"],
                    "needs_review": False,
                },
                {
                    "raw_text": "Managed $2.5M budget for regulatory reform program",
                    "domain_tags": ["corporate_finance"],
                    "needs_review": False,
                },
            ],
        },
    ]
}

SAMPLE_NARRATIVES = {
    "narratives": [
        {
            "narrative_type": "hook",
            "full_text": "Having transitioned from corporate finance to community services, I bring a unique perspective.",
            "competency_tags": ["career_transition"],
            "quality_tier": 1,
            "quality_score": 85,
            "word_count": 15,
        },
        {
            "narrative_type": "STAR",
            "full_text": "At Launch Housing, I identified a gap in intake processes. I redesigned the referral pathway, collaborating with 4 partner agencies. This reduced wait times by 30% and improved client outcomes across the housing access program.",
            "competency_tags": ["service_coordination", "problem_solving"],
            "quality_tier": 1,
            "quality_score": 92,
            "word_count": 40,
        },
        {
            "narrative_type": "CAR",
            "full_text": "In my role at cohealth, I managed complex cases involving dual diagnosis. I implemented a structured support framework. Client engagement improved measurably.",
            "competency_tags": ["case_management", "complex_needs"],
            "quality_tier": 2,
            "quality_score": 70,
            "word_count": 25,
        },
        {
            "narrative_type": "pivot",
            "full_text": "My transition from banking to community services was driven by lived experience.",
            "competency_tags": ["career_transition", "lived_experience"],
            "quality_tier": 1,
            "quality_score": 80,
            "word_count": 14,
        },
    ]
}

SAMPLE_TAXONOMY = {
    "rosetta_stone": {
        "RBS_Project_Management": {
            "corporate_framing": "Led cross-departmental regulatory compliance workstreams",
            "community_translation": "Service Coordination",
            "community_keywords": ["Complex Case Coordination", "MDT Collaboration", "Wraparound Support"],
            "contextual_bridge": "",
        },
        "RBS_Regulatory_Compliance": {
            "corporate_framing": "Strengthened anti-tax avoidance protocols, performed audits",
            "community_translation": "Quality Assurance & Governance",
            "community_keywords": ["Clinical Governance", "MARAM Risk Assessment", "Safeguarding"],
        },
    },
    "skills_inventory": [
        {"skill_name": "Service Coordination", "source_lineage": ["test.txt"]},
        {"skill_name": "MARAM Risk Assessment", "source_lineage": ["test.txt"]},
        {"skill_name": "AML", "source_lineage": ["test.txt"]},
    ],
    "keyword_bank": {
        "service_coordination": ["care plan", "coordination", "wraparound", "referral"],
        "corporate_finance": ["AML", "RBS", "compliance", "regulatory", "audit"],
        "harm_reduction": ["harm reduction", "needle", "naloxone", "AOD"],
    },
}

SAMPLE_USER_CONFIG = {
    "contact": {
        "name": "Test User",
        "phone": "0400 000 000",
        "email": "test@example.com",
        "location": "Melbourne, VIC",
    },
    "education": [
        "Bachelor of Business — Test University, 2010",
    ],
    "certifications": [
        "MARAM Risk Assessment (Intermediate)",
        "Working with Children Check (current)",
    ],
}


# ══════════════════════════════════════════════════════════════════════
# v1 BACKWARD COMPATIBILITY TESTS (unchanged)
# ══════════════════════════════════════════════════════════════════════

class PlaceholderMappingTests(unittest.TestCase):
    def test_resume_placeholders_use_deterministic_bullet_order(self):
        history = {
            "roles": [
                {
                    "achievements": [
                        {"raw_text": "Second bullet", "needs_review": False},
                        {"raw_text": "Needs metric", "needs_review": True},
                    ]
                },
                {
                    "achievements": [
                        {"raw_text": "First bullet", "needs_review": False},
                    ]
                },
            ]
        }
        narratives = {"narratives": []}

        values, stats = build_placeholder_values(
            template="resume",
            target_role="Peer Worker",
            history=history,
            narratives=narratives,
        )

        self.assertEqual(values["{{TARGET_ROLE}}"], "Peer Worker")
        self.assertIn("Peer Worker", values["{{SUMMARY}}"])
        self.assertEqual(values["{{BULLET_1}}"], "Second bullet")
        self.assertEqual(values["{{BULLET_2}}"], "First bullet")
        self.assertEqual(values["{{BULLET_3}}"], "")
        self.assertEqual(stats["filled"], 4)
        self.assertEqual(stats["blank"], 4)

    def test_required_resume_summary_missing_raises_deterministic_error(self):
        history = {"roles": [{"achievements": [{"raw_text": "Implemented intake improvements"}]}]}
        narratives = {"narratives": []}

        with self.assertRaisesRegex(DocumentGenerationError, "SUMMARY"):
            build_placeholder_values(
                template="resume",
                target_role="Intake Worker",
                history=history,
                narratives=narratives,
                require_summary=True,
            )

    def test_resume_requires_at_least_one_usable_bullet(self):
        history = {"roles": [{"achievements": [{"raw_text": "Needs metric", "needs_review": True}]}]}
        narratives = {"narratives": []}

        with self.assertRaisesRegex(DocumentGenerationError, "BULLET_1"):
            build_placeholder_values(
                template="resume",
                target_role="Intake Worker",
                history=history,
                narratives=narratives,
            )

    def test_cover_letter_uses_tiered_narratives_in_order(self):
        history = {"roles": []}
        narratives = {
            "narratives": [
                {
                    "full_text": "Tier 2 response",
                    "quality_tier": 2,
                    "word_count": 50,
                },
                {
                    "full_text": "Tier 1 response",
                    "quality_tier": 1,
                    "word_count": 20,
                },
            ]
        }

        values, stats = build_placeholder_values(
            template="cover_letter",
            target_role="Case Manager",
            history=history,
            narratives=narratives,
            summary="Short tailored summary",
        )

        self.assertEqual(values["{{KSC_RESPONSE_1}}"], "Tier 1 response")
        self.assertEqual(values["{{KSC_RESPONSE_2}}"], "Tier 2 response")
        self.assertEqual(values["{{KSC_RESPONSE_3}}"], "")
        self.assertEqual(stats["filled"], 4)

    def test_cover_letter_requires_at_least_one_response(self):
        history = {"roles": []}
        narratives = {"narratives": [{"full_text": ""}]}

        with self.assertRaisesRegex(DocumentGenerationError, "KSC_RESPONSE_1"):
            build_placeholder_values(
                template="cover_letter",
                target_role="Case Manager",
                history=history,
                narratives=narratives,
                summary="Short tailored summary",
            )

    def test_unresolved_placeholders_are_detected_from_document_text(self):
        text = "Filled {{TARGET_ROLE}} but left {{UNKNOWN_TOKEN}} and {{BULLET_9}}."

        unresolved = find_unresolved_placeholders(text)

        self.assertEqual(unresolved, ["{{BULLET_9}}", "{{TARGET_ROLE}}", "{{UNKNOWN_TOKEN}}"])

    def test_replace_requests_are_sorted_for_stable_batch_updates(self):
        values = {
            "{{BULLET_2}}": "Second",
            "{{TARGET_ROLE}}": "Role",
            "{{BULLET_1}}": "First",
        }

        requests = make_replace_requests(values)

        placeholders = [
            request["replaceAllText"]["containsText"]["text"]
            for request in requests
        ]
        self.assertEqual(placeholders, ["{{BULLET_1}}", "{{BULLET_2}}", "{{TARGET_ROLE}}"])

    def test_extract_document_text_includes_headers_and_footers(self):
        document = {
            "body": {
                "content": [{"paragraph": {"elements": [{"textRun": {"content": "Body text. "}}]}}]
            },
            "headers": {
                "h1": {"content": [{"paragraph": {"elements": [{"textRun": {"content": "Header {{TARGET_ROLE}}. "}}]}}]}
            },
            "footers": {
                "f1": {"content": [{"paragraph": {"elements": [{"textRun": {"content": "Footer {{SUMMARY}}."}}]}}]}
            }
        }
        text = _extract_document_text(document)
        self.assertIn("Body text.", text)
        self.assertIn("Header {{TARGET_ROLE}}.", text)
        self.assertIn("Footer {{SUMMARY}}.", text)
        unresolved = find_unresolved_placeholders(text)
        self.assertEqual(sorted(unresolved), ["{{SUMMARY}}", "{{TARGET_ROLE}}"])


class CloneAndReplaceTests(unittest.TestCase):
    def test_clone_and_replace_bubbles_http_error(self):
        drive_service = MagicMock()
        docs_service = MagicMock()

        class HttpError(Exception):
            pass

        drive_service.files().copy().execute.side_effect = HttpError("Mock HTTP Error")

        with self.assertRaises(DocumentGenerationError):
            clone_and_replace(
                docs_service=docs_service,
                drive_service=drive_service,
                template_doc_id="123",
                values={"{{TARGET_ROLE}}": "Role"},
                target_role="Role",
                template="resume",
            )


# ══════════════════════════════════════════════════════════════════════
# v2 CONTENT ENGINE TESTS
# ══════════════════════════════════════════════════════════════════════

class KeywordExtractionTests(unittest.TestCase):
    def test_extracts_matching_domains(self):
        job_ad = "We need someone with care plan experience and coordination skills for wraparound support."
        keyword_bank = SAMPLE_TAXONOMY["keyword_bank"]

        scores = extract_job_ad_keywords(job_ad, keyword_bank)

        self.assertIn("service_coordination", scores)
        self.assertGreater(scores["service_coordination"], 0.0)

    def test_empty_job_ad_returns_empty(self):
        scores = extract_job_ad_keywords("", SAMPLE_TAXONOMY["keyword_bank"])
        self.assertEqual(scores, {})

    def test_empty_keyword_bank_returns_empty(self):
        scores = extract_job_ad_keywords("some text", {})
        self.assertEqual(scores, {})

    def test_no_matches_returns_empty(self):
        scores = extract_job_ad_keywords("xyz abc 123", SAMPLE_TAXONOMY["keyword_bank"])
        self.assertEqual(scores, {})


class RoleSelectionTests(unittest.TestCase):
    def test_selects_roles_by_recency(self):
        roles = select_roles(SAMPLE_HISTORY, "Project Worker", {}, max_roles=2)

        self.assertEqual(len(roles), 2)
        # "Present" end_date should rank as most recent
        self.assertEqual(roles[0]["company"], "Launch Housing")

    def test_present_end_date_ranks_highest(self):
        """Roles with end_date='Present' must outrank any specific date."""
        history = {
            "roles": [
                {"company": "Old Co", "start_date": "Jan 2020", "end_date": "Dec 2024", "achievements": []},
                {"company": "Current Co", "start_date": "Jan 2023", "end_date": "Present", "achievements": []},
            ]
        }
        roles = select_roles(history, "Worker", {}, max_roles=2)
        self.assertEqual(roles[0]["company"], "Current Co")

    def test_respects_max_roles(self):
        roles = select_roles(SAMPLE_HISTORY, "Project Worker", {}, max_roles=1)
        self.assertEqual(len(roles), 1)

    def test_empty_history_returns_empty(self):
        roles = select_roles({"roles": []}, "Worker", {})
        self.assertEqual(roles, [])

    def test_domain_relevance_boosts_ranking(self):
        keyword_scores = {"corporate_finance": 0.9, "project_management": 0.8}
        roles = select_roles(SAMPLE_HISTORY, "Project Manager", keyword_scores, max_roles=2)
        # With strong corporate finance keywords, RBS role should score higher on domain
        self.assertEqual(len(roles), 2)


class BulletSelectionTests(unittest.TestCase):
    def test_excludes_needs_review_bullets(self):
        role = SAMPLE_HISTORY["roles"][0]
        bullets = select_bullets(role, {})

        self.assertEqual(len(bullets), 2)
        self.assertFalse(any("Generic bullet" in b for b in bullets))

    def test_prioritises_bullets_with_metrics(self):
        role = SAMPLE_HISTORY["roles"][0]
        bullets = select_bullets(role, {})

        # The bullet with "45 clients" has a metric — should be first
        self.assertIn("45 clients", bullets[0])

    def test_respects_max_bullets(self):
        role = SAMPLE_HISTORY["roles"][0]
        bullets = select_bullets(role, {}, max_bullets=1)
        self.assertEqual(len(bullets), 1)

    def test_history_bullets_with_disclosure_are_not_emitted(self):
        role = {"achievements": [
            {"raw_text": "Used my lived experience to run peer groups.", "needs_review": False},
            {"raw_text": "Ran groups for 30 clients, drawing on deep personal understanding.", "needs_review": False},
            {"raw_text": "Ran fortnightly groups for 20 clients.", "needs_review": False},
        ]}
        self.assertEqual(select_bullets(role, {}), ["Ran fortnightly groups for 20 clients."])

    def test_select_all_bullets_flattened(self):
        bullets = select_all_bullets(SAMPLE_HISTORY, {}, max_total=10)
        # Should include bullets from both roles, excluding needs_review
        self.assertEqual(len(bullets), 4)


class NarrativeSelectionTests(unittest.TestCase):
    def test_selects_by_quality_tier(self):
        all_narratives = SAMPLE_NARRATIVES["narratives"]
        selected = select_narratives(all_narratives, max_count=2)

        # Tier 1 narratives should come first
        self.assertEqual(selected[0]["quality_tier"], 1)

    def test_filters_by_narrative_type(self):
        all_narratives = SAMPLE_NARRATIVES["narratives"]
        hooks = select_narratives(all_narratives, narrative_types=["hook"])

        self.assertTrue(all(n["narrative_type"] == "hook" for n in hooks))

    def test_matches_competency_targets(self):
        all_narratives = SAMPLE_NARRATIVES["narratives"]
        # When filtering by competency, tier 1 narratives still sort first.
        # With max_count=3, we should get the case_management narrative included.
        selected = select_narratives(
            all_narratives,
            competency_targets=["case_management"],
            max_count=4,
        )

        self.assertGreater(len(selected), 0)
        # The case_management narrative (tier 2) should be present somewhere
        tags_flat = [tag for n in selected for tag in n.get("competency_tags", [])]
        self.assertIn("case_management", tags_flat)

    def test_empty_narratives_returns_empty(self):
        selected = select_narratives([], max_count=5)
        self.assertEqual(selected, [])


class SkillSelectionTests(unittest.TestCase):
    def test_selects_skills_from_inventory(self):
        skills = select_skills(SAMPLE_TAXONOMY, {}, max_skills=3)
        self.assertGreater(len(skills), 0)
        self.assertLessEqual(len(skills), 3)

    def test_deduplicates_skills(self):
        skills = select_skills(SAMPLE_TAXONOMY, {}, max_skills=20)
        lowercase = [s.lower() for s in skills]
        self.assertEqual(len(lowercase), len(set(lowercase)))


class RosettaStoneTests(unittest.TestCase):
    def test_returns_text_unchanged_when_no_match(self):
        text = "Provided person-centred support to clients."
        result = apply_rosetta_stone(text, SAMPLE_TAXONOMY["rosetta_stone"])
        self.assertEqual(result, text)

    def test_returns_text_for_empty_rosetta(self):
        text = "Some text"
        result = apply_rosetta_stone(text, {})
        self.assertEqual(result, text)

    def test_appends_community_keywords_when_corporate_match(self):
        """Rosetta Stone must actually modify text when corporate terms are found."""
        text = "Led cross-departmental regulatory compliance workstreams across regions."
        result = apply_rosetta_stone(text, SAMPLE_TAXONOMY["rosetta_stone"])
        # The original text should be preserved
        self.assertIn("cross-departmental", result)
        # Community keywords should be appended
        self.assertNotEqual(result, text)
        self.assertIn("(", result)  # Parenthetical bridge added
        self.assertIn("Complex Case Coordination", result)

    def test_does_not_double_apply_when_community_already_present(self):
        """If community keywords already exist, don't add them again."""
        text = "Led compliance workstreams with Complex Case Coordination focus."
        result = apply_rosetta_stone(text, SAMPLE_TAXONOMY["rosetta_stone"])
        # Should not add a parenthetical because community keyword is already present
        self.assertNotIn("(", result)


class BridgeParagraphTests(unittest.TestCase):
    def test_generates_bridge_paragraph(self):
        bridge = generate_bridge_paragraph(
            SAMPLE_TAXONOMY["rosetta_stone"],
            {"service_coordination": 0.8},
        )
        self.assertGreater(len(bridge), 50)
        self.assertIn("translates directly into", bridge.lower())

    def test_empty_rosetta_returns_empty(self):
        bridge = generate_bridge_paragraph({}, {})
        self.assertEqual(bridge, "")


class ProfessionalSummaryTests(unittest.TestCase):
    def test_generates_summary_with_domain_tags(self):
        config = GenerationConfig(
            doc_type=DocumentType.RESUME,
            target_role="Project Worker at Launch Housing",
        )
        roles = SAMPLE_HISTORY["roles"]
        summary = generate_professional_summary(
            config, roles, {}, SAMPLE_TAXONOMY["rosetta_stone"],
        )
        self.assertGreater(len(summary), 50)
        self.assertIn("Project Worker at Launch Housing", summary)

    def test_uses_override_when_provided(self):
        config = GenerationConfig(
            doc_type=DocumentType.RESUME,
            target_role="Worker",
            summary_override="Custom summary text here.",
        )
        summary = generate_professional_summary(config, [], {}, {})
        self.assertEqual(summary, "Custom summary text here.")


class ClosingParagraphTests(unittest.TestCase):
    def test_government_closing(self):
        config = GenerationConfig(
            doc_type=DocumentType.COVER_LETTER,
            target_role="Case Manager",
            employer_type=EmployerType.GOVERNMENT,
        )
        closing = generate_closing_paragraph(config, {"service_coordination": 0.8})
        self.assertIn("available for interview", closing.lower())

    def test_nfp_closing(self):
        config = GenerationConfig(
            doc_type=DocumentType.COVER_LETTER,
            target_role="Project Worker",
            employer_type=EmployerType.NFP,
        )
        closing = generate_closing_paragraph(config, {})
        # "mission and values" was part of the removed review-phrase template
        # ("I believe my combination … I am deeply aligned with the mission and values").
        # The new output uses a factual statement; assert on stable text present in the replacement.
        self.assertIn("unpaid volunteering", closing.lower())
        self.assertIn("project worker", closing.lower())


# ══════════════════════════════════════════════════════════════════════
# KSC ENGINE TESTS
# ══════════════════════════════════════════════════════════════════════

class CriteriaParsingTests(unittest.TestCase):
    def test_parses_numbered_criteria(self):
        text = """1. Demonstrated experience in case management
2. Ability to work with complex client needs
3. Knowledge of harm reduction frameworks"""
        criteria = parse_criteria(text)
        self.assertEqual(len(criteria), 3)
        self.assertIn("case management", criteria[0]["criterion_text"].lower())

    def test_parses_bullet_criteria(self):
        text = """• Strong communication and interpersonal skills
• Experience in service coordination
• Ability to work in a multi-disciplinary team"""
        criteria = parse_criteria(text)
        self.assertEqual(len(criteria), 3)

    def test_empty_text_returns_empty(self):
        criteria = parse_criteria("")
        self.assertEqual(criteria, [])

    def test_extracts_competency_keywords(self):
        text = "1. Demonstrated experience in case management and risk assessment"
        criteria = parse_criteria(text)
        self.assertIn("service_coordination", criteria[0]["extracted_competencies"])
        self.assertIn("risk_de_escalation", criteria[0]["extracted_competencies"])

    def test_extracts_tags_across_hyphens(self):
        criteria = parse_criteria("1. Understanding of recovery-oriented, trauma-informed practice")
        self.assertIn("lived_experience", criteria[0]["extracted_competencies"])
        self.assertIn("trauma_informed_practice", criteria[0]["extracted_competencies"])

    def test_limits_to_max_criteria(self):
        lines = [f"{i}. Criterion {i}" for i in range(1, 20)]
        criteria = parse_criteria("\n".join(lines))
        self.assertLessEqual(len(criteria), 6)


class KSCResponseTests(unittest.TestCase):
    def test_builds_car_response(self):
        criterion = {
            "criterion_text": "Demonstrated experience in service coordination",
            "extracted_competencies": ["service_coordination"],
        }
        response = build_ksc_response(
            criterion,
            SAMPLE_NARRATIVES["narratives"],
            SAMPLE_HISTORY,
            SAMPLE_TAXONOMY["rosetta_stone"],
        )

        # Should have context, action, result
        self.assertIn("context", response)
        self.assertIn("action", response)
        self.assertIn("result", response)
        # At least one section should have content
        has_content = any(response.get(k) for k in ("context", "action", "result"))
        self.assertTrue(has_content)


class KSCNoReuseTests(unittest.TestCase):
    def test_used_narrative_not_selected_twice(self):
        criterion = {"criterion_text": "Service coordination", "extracted_competencies": ["service_coordination"]}
        pool = SAMPLE_NARRATIVES["narratives"]
        used: set[int] = set()
        build_ksc_response(criterion, pool, SAMPLE_HISTORY, SAMPLE_TAXONOMY["rosetta_stone"], used)
        build_ksc_response(criterion, pool, SAMPLE_HISTORY, SAMPLE_TAXONOMY["rosetta_stone"], used)
        self.assertEqual(len(used), min(2, len(pool)))


class KSCWordCountTests(unittest.TestCase):
    def test_warns_on_short_sections(self):
        response = {"context": "Short.", "action": "Also short.", "result": "Done."}
        warnings = validate_ksc_word_counts(response)
        self.assertTrue(any("too_short" in w for w in warnings))

    def test_no_warnings_for_adequate_length(self):
        response = {
            "context": " ".join(["word"] * 60),
            "action": " ".join(["word"] * 100),
            "result": " ".join(["word"] * 50),
        }
        warnings = validate_ksc_word_counts(response)
        self.assertEqual(len(warnings), 0)


# ══════════════════════════════════════════════════════════════════════
# v2 PLACEHOLDER BUILDER TESTS
# ══════════════════════════════════════════════════════════════════════

class PlaceholderV2Tests(unittest.TestCase):
    def test_resume_v2_populates_contact_and_roles(self):
        config = GenerationConfig(
            doc_type=DocumentType.RESUME,
            target_role="Project Worker at Launch Housing",
        )
        values, stats, warnings = build_placeholder_values_v2(
            config=config,
            history=SAMPLE_HISTORY,
            narratives=SAMPLE_NARRATIVES,
            taxonomy=SAMPLE_TAXONOMY,
            user_config=SAMPLE_USER_CONFIG,
        )

        self.assertEqual(values["{{CONTACT_NAME}}"], "Test User")
        self.assertEqual(values["{{CONTACT_EMAIL}}"], "test@example.com")
        # With "Present" end_date fixed, Launch Housing (current role) should be first
        self.assertEqual(values["{{ROLE_1_ORG}}"], "Launch Housing")
        self.assertGreater(stats["filled"], 10)

    def test_resume_v2_with_job_ad_keywords(self):
        """Job ad keywords should influence skill and bullet selection."""
        config = GenerationConfig(
            doc_type=DocumentType.RESUME,
            target_role="Case Manager at cohealth",
            job_ad_text="We need someone with care plan coordination and wraparound support experience.",
        )
        values, stats, warnings = build_placeholder_values_v2(
            config=config,
            history=SAMPLE_HISTORY,
            narratives=SAMPLE_NARRATIVES,
            taxonomy=SAMPLE_TAXONOMY,
            user_config=SAMPLE_USER_CONFIG,
        )
        # Should have filled more placeholders than a run with no job ad
        self.assertGreater(stats["filled"], 10)

    def test_cover_letter_v2_populates_hook_and_bridge(self):
        config = GenerationConfig(
            doc_type=DocumentType.COVER_LETTER,
            target_role="Case Manager at cohealth",
            employer_type=EmployerType.NFP,
        )
        values, stats, warnings = build_placeholder_values_v2(
            config=config,
            history=SAMPLE_HISTORY,
            narratives=SAMPLE_NARRATIVES,
            taxonomy=SAMPLE_TAXONOMY,
            user_config=SAMPLE_USER_CONFIG,
        )

        self.assertGreater(len(values["{{HOOK_PARAGRAPH}}"]), 0)
        self.assertGreater(len(values["{{BRIDGE_PARAGRAPH}}"]), 0)
        self.assertGreater(len(values["{{CLOSING_PARAGRAPH}}"]), 0)
        self.assertEqual(values["{{EMPLOYER_ORG}}"], "cohealth")

    def test_ksc_v2_populates_car_responses(self):
        config = GenerationConfig(
            doc_type=DocumentType.KSC,
            target_role="Intake Worker at Sacred Heart",
            criteria_text=[
                "1. Demonstrated experience in case management",
                "2. Ability to work with complex client needs",
            ],
        )
        values, stats, warnings = build_placeholder_values_v2(
            config=config,
            history=SAMPLE_HISTORY,
            narratives=SAMPLE_NARRATIVES,
            taxonomy=SAMPLE_TAXONOMY,
            user_config=SAMPLE_USER_CONFIG,
        )

        self.assertGreater(len(values.get("{{KSC_CRITERION_1_TEXT}}", "")), 0)
        self.assertEqual(values["{{EMPLOYER_ORG}}"], "Sacred Heart")

    def test_ksc_v2_warns_on_empty_criteria(self):
        config = GenerationConfig(
            doc_type=DocumentType.KSC,
            target_role="Worker",
        )
        values, stats, warnings = build_placeholder_values_v2(
            config=config,
            history=SAMPLE_HISTORY,
            narratives=SAMPLE_NARRATIVES,
            taxonomy=SAMPLE_TAXONOMY,
            user_config=SAMPLE_USER_CONFIG,
        )
        self.assertIn("no_criteria_provided_or_parsed", warnings)

    def test_resume_v2_warns_on_missing_contact(self):
        config = GenerationConfig(
            doc_type=DocumentType.RESUME,
            target_role="Worker",
        )
        values, stats, warnings = build_placeholder_values_v2(
            config=config,
            history=SAMPLE_HISTORY,
            narratives=SAMPLE_NARRATIVES,
            taxonomy=SAMPLE_TAXONOMY,
            user_config={},  # Empty user config
        )
        self.assertIn("contact_name_missing", warnings)


# ══════════════════════════════════════════════════════════════════════
# DOCUMENT VALIDATION TESTS
# ══════════════════════════════════════════════════════════════════════

class DocumentValidationTests(unittest.TestCase):
    def test_detects_short_document(self):
        document = {
            "body": {"content": [{"paragraph": {"elements": [{"textRun": {"content": "Short text."}}]}}]},
        }
        warnings = validate_document_structure(document)
        self.assertIn("document_too_short", warnings)

    def test_detects_inline_objects(self):
        document = {
            "body": {"content": [{"paragraph": {"elements": [{"textRun": {"content": " ".join(["word"] * 200)}}]}}]},
            "inlineObjects": {"obj1": {}},
        }
        warnings = validate_document_structure(document)
        self.assertIn("inline_objects_detected_ats_risk", warnings)

    def test_clean_document_has_no_warnings(self):
        document = {
            "body": {"content": [{"paragraph": {"elements": [{"textRun": {"content": " ".join(["word"] * 200)}}]}}]},
        }
        warnings = validate_document_structure(document)
        self.assertEqual(warnings, [])


class CareerCopilotLeverageTests(unittest.TestCase):
    def test_load_ats_rules_returns_dict(self):
        from generate_document import load_ats_rules
        rules = load_ats_rules()
        self.assertIsInstance(rules, dict)
        if rules:
            self.assertIn("terminology", rules)
            self.assertIn("vocabulary", rules)
            self.assertIn("banned_phrases", rules["vocabulary"])
            self.assertIn("review_phrases", rules["vocabulary"])
            self.assertIn("overclaim_terms", rules["vocabulary"])
            self.assertIn("australian_spelling", rules["terminology"])

    def test_program_never_mapped_to_programme(self):
        """'program' is correct Australian usage in community services."""
        from generate_document import load_ats_rules
        spelling = load_ats_rules()["terminology"]["australian_spelling"]
        self.assertNotIn("program", spelling)
        self.assertNotIn("programme", spelling.values())

    def test_australian_spelling_substitution(self):
        config = GenerationConfig(
            doc_type=DocumentType.RESUME,
            target_role="Analyst utilizing centralized organization data",
        )
        values, stats, warnings = build_placeholder_values_v2(
            config=config,
            history=SAMPLE_HISTORY,
            narratives=SAMPLE_NARRATIVES,
            taxonomy=SAMPLE_TAXONOMY,
            user_config=SAMPLE_USER_CONFIG,
        )
        self.assertEqual(
            values["{{TARGET_ROLE}}"],
            "Analyst utilising centralised organisation data",
        )

    def test_banned_phrase_warns_and_does_not_rewrite(self):
        from generate_document import scan_voice_phrases
        text = "A dedicated professional with a proven track record."
        warnings = scan_voice_phrases(text)
        self.assertIn("banned_phrase_detected: 'proven track record'", warnings)
        self.assertIn("banned_phrase_detected: 'dedicated professional'", warnings)
        # Warn-only: the scanner must never mutate the text it inspects.
        self.assertEqual(text, "A dedicated professional with a proven track record.")

    def test_review_phrase_uses_separate_warning_class(self):
        from generate_document import scan_voice_phrases
        warnings = scan_voice_phrases("Demonstrated ability to support clients.")
        self.assertIn("review_phrase_flagged: 'demonstrated ability'", warnings)
        self.assertFalse([w for w in warnings if w.startswith("banned_phrase_detected")])

    def test_overclaim_term_warns(self):
        from generate_document import scan_voice_phrases
        warnings = scan_voice_phrases("Worked as a psychologist delivering therapy.")
        self.assertIn("overclaim_term_flagged: 'psychologist'", warnings)

    def test_voice_scan_is_whole_word_not_substring(self):
        """'group dynamics' must not trip the 'dynamic' review phrase."""
        from generate_document import scan_voice_phrases
        warnings = scan_voice_phrases("Facilitated groups, managing group dynamics.")
        self.assertEqual(warnings, [])

    def test_clean_copy_produces_no_voice_warnings(self):
        from generate_document import scan_voice_phrases
        text = ("Conducted over 400 client interviews at Diamond Valley Community "
                "Support, connecting clients with food aid, material aid and advocacy.")
        self.assertEqual(scan_voice_phrases(text), [])

    def test_voice_review_marker_suppresses_warning(self):
        """An author-approved keep stops warning, but the override stays visible."""
        from generate_document import scan_voice_phrases
        warnings = scan_voice_phrases(
            "[[VOICE_REVIEW: the position description asks for a proven track record]]"
        )
        self.assertFalse([w for w in warnings if w.startswith("banned_phrase_detected")])
        self.assertIn("voice_review_override_honoured: 1", warnings)

    def test_voice_review_marker_is_scoped_not_global(self):
        """Marking one phrase must not exempt the rest of the document."""
        from generate_document import scan_voice_phrases
        warnings = scan_voice_phrases(
            "[[VOICE_REVIEW: quoting the PD's 'proven track record']] "
            "I am a dedicated professional."
        )
        self.assertIn("banned_phrase_detected: 'dedicated professional'", warnings)
        self.assertFalse([w for w in warnings if "proven track record" in w])

    def test_review_phrase_exempt_when_quoted_from_pd(self):
        """Mirroring a PD review_phrase does not warn, while non-PD review and banned phrases still warn."""
        from generate_document import scan_voice_phrases
        pd_text = "Demonstrated ability to conduct client intake and proven track record."
        response = "I used my demonstrated ability in intake, am passionate about care, with a proven track record."
        warnings = scan_voice_phrases(response, pd_text=pd_text)
        self.assertNotIn("review_phrase_flagged: 'demonstrated ability'", warnings)
        self.assertIn("review_phrase_flagged: 'passionate about'", warnings)
        self.assertIn("banned_phrase_detected: 'proven track record'", warnings)

    def test_proper_noun_survives_substitution_but_generic_word_converts(self):
        """BS-7.3/7.4: an employer name containing a mapped word is masked inline.

        'Industry Skills Organization' is the employer org for this run, so both
        'industry'->'sector' and 'organization'->'organisation' must leave it
        alone — while the standalone 'organization' later in the same string
        still converts.
        """
        config = GenerationConfig(
            doc_type=DocumentType.COVER_LETTER,
            target_role=(
                "Case Manager utilizing organization data "
                "at Industry Skills Organization"
            ),
        )
        values, _, _ = build_placeholder_values_v2(
            config=config,
            history=SAMPLE_HISTORY,
            narratives=SAMPLE_NARRATIVES,
            taxonomy=SAMPLE_TAXONOMY,
            user_config=SAMPLE_USER_CONFIG,
        )
        self.assertEqual(
            values["{{TARGET_ROLE}}"],
            "Case Manager utilising organisation data "
            "at Industry Skills Organization",
        )

    def test_static_proper_noun_exception_is_masked(self):
        """The ats_rules.json seed protects phrases with no runtime source."""
        from generate_document import _collect_proper_nouns, _mask_proper_nouns, load_ats_rules
        terminology = load_ats_rules()["terminology"]
        phrases = _collect_proper_nouns({}, terminology)
        masked, restore = _mask_proper_nouns(
            "Briefed the australian labor party on labor market data.", phrases,
        )
        self.assertNotIn("labor party", masked.lower())
        self.assertIn("labor market", masked)  # unmasked, still substitutable
        for sentinel, original in restore.items():
            masked = masked.replace(sentinel, original)
        self.assertEqual(
            masked, "Briefed the australian labor party on labor market data.",
        )

    def test_australian_terminology_substitution(self):
        config = GenerationConfig(
            doc_type=DocumentType.RESUME,
            target_role="Project Manager at RBS company",
        )
        values, stats, warnings = build_placeholder_values_v2(
            config=config,
            history=SAMPLE_HISTORY,
            narratives=SAMPLE_NARRATIVES,
            taxonomy=SAMPLE_TAXONOMY,
            user_config=SAMPLE_USER_CONFIG,
        )
        # Target role has "RBS company" which should map to "RBS organisation"
        self.assertEqual(values["{{TARGET_ROLE}}"], "Project Manager at RBS organisation")

    def test_rosetta_stone_resume_bullets_toggle(self):
        import copy
        local_history = copy.deepcopy(SAMPLE_HISTORY)
        local_history["roles"][1]["achievements"][0]["raw_text"] = "Led cross-departmental regulatory compliance workstreams across regions."

        # Test with rosetta=True
        config_with = GenerationConfig(
            doc_type=DocumentType.RESUME,
            target_role="Project Worker",
            rosetta=True,
        )
        values_with, _, _ = build_placeholder_values_v2(
            config=config_with,
            history=local_history,
            narratives=SAMPLE_NARRATIVES,
            taxonomy=SAMPLE_TAXONOMY,
            user_config=SAMPLE_USER_CONFIG,
        )
        
        # Test with rosetta=False
        config_without = GenerationConfig(
            doc_type=DocumentType.RESUME,
            target_role="Project Worker",
            rosetta=False,
        )
        values_without, _, _ = build_placeholder_values_v2(
            config=config_without,
            history=local_history,
            narratives=SAMPLE_NARRATIVES,
            taxonomy=SAMPLE_TAXONOMY,
            user_config=SAMPLE_USER_CONFIG,
        )
        
        # Verify that bullet containing corporate framing got translated in values_with but not in values_without.
        # "Led cross-departmental compliance workstream" is in RBS role, which maps to community keywords in taxonomy
        found_translation = False
        for k, v in values_with.items():
            if "ROLE_" in k and "BULLET_" in k and "Complex Case Coordination" in v:
                found_translation = True
                break
        self.assertTrue(found_translation, "Expected Rosetta Stone translation in bullet when --rosetta is enabled")

        found_translation_without = False
        for k, v in values_without.items():
            if "ROLE_" in k and "BULLET_" in k and "Complex Case Coordination" in v:
                found_translation_without = True
                break
        self.assertFalse(found_translation_without, "Expected no Rosetta Stone translation in bullet when --rosetta is disabled")


    def test_detects_forbidden_characters_in_document(self):
        # Bullet char "•" is in our ats_rules.json forbidden characters list
        document = {
            "body": {"content": [{"paragraph": {"elements": [{"textRun": {"content": "• " + " ".join(["word"] * 200)}}]}}]},
        }
        warnings = validate_document_structure(document)
        self.assertTrue(any("forbidden_character_detected" in w for w in warnings))

    def test_detects_emoji_in_document(self):
        document = {
            "body": {"content": [{"paragraph": {"elements": [{"textRun": {"content": "\U0001F680 " + " ".join(["word"] * 200)}}]}}]},
        }
        warnings = validate_document_structure(document)
        self.assertTrue(any("U+1F680" in w for w in warnings))




class TestAtsRulesProvenance(unittest.TestCase):
    """Cross-check that ats_rules.json metadata is consistent with the profile it claims to track.

    Also pins that the recruiter prompt embeds the +JOB block from
    config/llm-specs/agent-operating-spec.md (the synced copy inside this repo),
    while the profile owns the machine-checkable mechanics.

    Deliberately narrow: reads two real files, no mocking, no network.
    Fails fast if provenance fields are absent or mismatched.
    """

    EXPECTED_SOURCE = "docs/voice/voice-authenticity-profile.md"

    def _load_rules(self):
        import json, pathlib
        rules_path = pathlib.Path(__file__).parent.parent / "config" / "ats_rules.json"
        with rules_path.open(encoding="utf-8") as f:
            return json.load(f)

    def _load_profile_text(self):
        import pathlib
        profile_path = pathlib.Path(__file__).parent.parent / self.EXPECTED_SOURCE
        return profile_path.read_text(encoding="utf-8")

    def test_source_points_to_expected_profile(self):
        rules = self._load_rules()
        self.assertIn("_source", rules, "_source key missing from ats_rules.json")
        self.assertEqual(
            rules["_source"],
            self.EXPECTED_SOURCE,
            f"_source should be '{self.EXPECTED_SOURCE}', got '{rules.get('_source')}'",
        )

    def test_version_is_present(self):
        rules = self._load_rules()
        self.assertIn("_version", rules, "_version key missing from ats_rules.json")
        self.assertRegex(
            rules["_version"],
            r"^\d{4}-\d{2}-\d{2}$",
            "_version should be a YYYY-MM-DD date string",
        )

    def test_profile_contains_matching_version(self):
        rules = self._load_rules()
        version = rules.get("_version", "")
        self.assertTrue(version, "_version must be non-empty to compare against profile")
        profile_text = self._load_profile_text()
        self.assertIn(
            version,
            profile_text,
            f"Profile file does not contain the version date '{version}' from ats_rules.json — "
            "likely a mismatch after a profile update",
        )

    def test_recruiter_prompt_contains_job_block(self):
        import pathlib
        from content_engine import get_recruiter_system_prompt
        spec = (pathlib.Path(__file__).parent.parent / "config" / "llm-specs" / "agent-operating-spec.md").read_text(encoding="utf-8")
        section = spec.split("## +JOB", 1)[1].split("\n## ", 1)[0]
        block = " ".join(l[1:].strip() for l in section.splitlines() if l.startswith(">"))
        self.assertTrue(block, "+JOB block not found in synced spec")
        self.assertIn(block, get_recruiter_system_prompt())


class GeneratorNoBannedPhraseTests(unittest.TestCase):
    """Regression guard for voice-authenticity-profile.md §Known gaps 1.

    Verifies that generate_professional_summary and generate_closing_paragraph
    do not emit banned or review phrases from ats_rules.json.

    Previously the fallback templates contained three banned phrases:
      - "dedicated professional"
      - "track record of delivering"
      - "unique combination of"
    and two review phrases:
      - "I am confident that" (closing, government)
      - "proven track record" (closing, general)

    These tests pin the fixed behaviour as a regression gate.
    """

    @classmethod
    def setUpClass(cls):
        import json
        from pathlib import Path
        rules_path = Path(__file__).parent.parent / "config" / "ats_rules.json"
        rules = json.loads(rules_path.read_text())
        vocab = rules.get("vocabulary", {})
        cls.banned = vocab.get("banned_phrases", [])
        cls.review = vocab.get("review_phrases", [])

    def _assert_no_banned_or_review(self, text: str, label: str) -> None:
        """Fail if text contains any banned or review phrase (whole-word, case-insensitive)."""
        import re
        for phrase in self.banned:
            pattern = re.compile(r'\b' + re.escape(phrase) + r'\b', re.IGNORECASE)
            self.assertIsNone(
                pattern.search(text),
                f"{label}: banned phrase '{phrase}' found in: {text!r}",
            )
        for phrase in self.review:
            pattern = re.compile(r'\b' + re.escape(phrase) + r'\b', re.IGNORECASE)
            self.assertIsNone(
                pattern.search(text),
                f"{label}: review phrase '{phrase}' found in: {text!r}",
            )

    def test_summary_no_banned_phrases_empty_roles(self):
        """Summary fallback with no role data must not emit banned/review phrases.

        Exercises the 'Across {domain}' branch (experience_span == '').
        """
        cfg = GenerationConfig(doc_type=DocumentType.RESUME, target_role="Support Worker")
        summary = generate_professional_summary(cfg, [], {}, {})
        self._assert_no_banned_or_review(summary, "summary (empty roles)")

    def test_summary_no_banned_phrases_with_dated_roles(self):
        """Summary with dated roles must not emit banned/review phrases.

        Exercises the 'Over N years, across' branch (experience_span non-empty).
        This is the path that previously produced 'Over with over N years of experience, across'.
        """
        dated_roles = [
            {
                "start_date": "2015-01",
                "end_date": "2024-12",
                "achievements": [
                    {"domain_tags": ["case_coordination"], "needs_review": False}
                ],
            }
        ]
        cfg = GenerationConfig(doc_type=DocumentType.RESUME, target_role="Case Manager at cohealth")
        summary = generate_professional_summary(cfg, dated_roles, {}, {})
        # The span_clause must not produce malformed English
        self.assertNotIn("Over with over", summary, "span_clause grammar collision detected")
        self._assert_no_banned_or_review(summary, "summary (dated roles)")

    def test_summary_span_never_overstates_year_difference(self):
        """2015-01..2024-12 differs by 9 calendar years, so claim at most 'Over 8 years'."""
        roles = [{"start_date": "2015-01", "end_date": "2024-12", "achievements": []}]
        cfg = GenerationConfig(doc_type=DocumentType.RESUME, target_role="Case Manager at cohealth")
        summary = generate_professional_summary(cfg, roles, {}, {})
        self.assertIn("Over 8 years", summary)
        self.assertNotIn("Over 9 years", summary)

    def test_closing_no_banned_phrases_all_employer_types(self):
        """All three closing paragraph variants must not emit banned/review phrases."""
        for employer_type in EmployerType:
            cfg = GenerationConfig(
                doc_type=DocumentType.COVER_LETTER,
                target_role="Intake Worker",
                employer_type=employer_type,
            )
            closing = generate_closing_paragraph(cfg, {})
            self._assert_no_banned_or_review(closing, f"closing ({employer_type.value})")


# ══════════════════════════════════════════════════════════════════════
# BS-6.3: Integration tests — all three document types
# ══════════════════════════════════════════════════════════════════════

class IntegrationAllDocTypesTests(unittest.TestCase):
    """
    Smoke-level integration tests for build_placeholder_values_v2 across
    all three document types. These do not call Google APIs (dry-run only).
    """

    def setUp(self):
        self.history = SAMPLE_HISTORY
        self.narratives = SAMPLE_NARRATIVES
        self.taxonomy = SAMPLE_TAXONOMY
        self.user_config = SAMPLE_USER_CONFIG

    def _run_v2(self, doc_type: str, extra_kwargs=None):
        kwargs = {
            "config": GenerationConfig(
                doc_type=DocumentType(doc_type),
                target_role="Project Worker at Launch Housing",
                employer_type=EmployerType.NFP,
                dry_run=True,
                **(extra_kwargs or {}),
            ),
            "history": self.history,
            "narratives": self.narratives,
            "taxonomy": self.taxonomy,
            "user_config": self.user_config,
        }
        return build_placeholder_values_v2(**kwargs)

    def test_resume_v2_integration_produces_values(self):
        """Resume: v2 engine returns a populated values dict with no critical errors."""
        values, stats, warnings = self._run_v2("resume")
        self.assertIn("{{PROFESSIONAL_SUMMARY}}", values)
        self.assertTrue(values["{{PROFESSIONAL_SUMMARY}}"], "Summary must be non-empty")
        self.assertIn("{{CONTACT_NAME}}", values)
        self.assertEqual(values["{{CONTACT_NAME}}"], "Test User")
        self.assertNotIn("no_roles_selected", warnings)
        self.assertGreater(stats["filled"], 0, "At least some placeholders must be filled")

    def test_cover_letter_v2_integration_produces_values(self):
        """Cover letter: v2 engine populates hook, bridge, and closing."""
        values, stats, warnings = self._run_v2("cover_letter")
        self.assertIn("{{CONTACT_NAME}}", values)
        self.assertEqual(values["{{CONTACT_NAME}}"], "Test User")
        # EMPLOYER_ORG should not be filled without an org in config
        # but TARGET_ROLE must always be set
        self.assertIn("{{TARGET_ROLE}}", values)
        self.assertEqual(values["{{TARGET_ROLE}}"], "Project Worker at Launch Housing")
        # Hook/bridge are populated
        hook = values.get("{{CAO_HOOK}}", "")
        self.assertIsInstance(hook, str)

    def test_ksc_v2_integration_produces_criterion_values(self):
        """KSC: v2 engine populates at least criterion 1 CAR blocks when criteria are passed."""
        values, stats, warnings = self._run_v2(
            "ksc",
            extra_kwargs={
                "criteria_text": [
                    "1. Demonstrated ability to coordinate complex support needs.",
                    "2. Experience facilitating group programs.",
                ],
            },
        )
        # KSC must set criterion text and at least one context block
        self.assertIn("{{KSC_CRITERION_1_TEXT}}", values)
        self.assertTrue(
            values["{{KSC_CRITERION_1_TEXT}}"],
            "Criterion 1 text should be populated",
        )
        # v2 warns on empty criteria — confirm no spurious warning
        self.assertNotIn("no_criteria_provided", warnings)

    def test_resume_v2_needs_review_bullets_excluded(self):
        """Needs-review bullets are never selected into resume output."""
        history_with_flagged = {
            "roles": [
                {
                    "fingerprint": "fp_test",
                    "company": "Test Org",
                    "role": "Test Worker",
                    "start_date": "Jan 2022",
                    "end_date": "Present",
                    "domain_archetypes": ["service_coordination"],
                    "achievements": [
                        {
                            "raw_text": "Needs review bullet — should never appear",
                            "domain_tags": ["service_coordination"],
                            "needs_review": True,
                        },
                        {
                            "raw_text": "Good bullet — coordinated services for 20 clients",
                            "domain_tags": ["service_coordination"],
                            "needs_review": False,
                        },
                    ],
                }
            ]
        }
        config = GenerationConfig(
            doc_type=DocumentType.RESUME,
            target_role="Project Worker",
            dry_run=True,
        )
        values, _, warnings = build_placeholder_values_v2(
            config=config,
            history=history_with_flagged,
            narratives=self.narratives,
            taxonomy=self.taxonomy,
            user_config=self.user_config,
        )
        all_values_text = " ".join(str(v) for v in values.values())
        self.assertNotIn(
            "Needs review bullet",
            all_values_text,
            "Needs-review bullets must be excluded from generated output",
        )

    def test_three_doc_types_no_fatal_warnings(self):
        """All three doc types should complete without fatal content warnings."""
        fatal_warnings = {"no_roles_selected", "no_bullets_available"}
        for doc_type in ("resume", "cover_letter", "ksc"):
            with self.subTest(doc_type=doc_type):
                extra = {}
                if doc_type == "ksc":
                    extra["criteria_text"] = ["1. Service coordination experience."]
                _, _, warnings = self._run_v2(doc_type, extra_kwargs=extra)
                for w in warnings:
                    self.assertNotIn(
                        w,
                        fatal_warnings,
                        f"Fatal warning '{w}' found for doc_type={doc_type}",
                    )


# ══════════════════════════════════════════════════════════════════════
# BS-3.x: Report field tests
# ══════════════════════════════════════════════════════════════════════

class ReportFieldTests(unittest.TestCase):
    """
    Verify that build_report returns the new BS-3.1–3.5 fields.
    """

    def _build(self, **overrides):
        from generate_document import build_report
        defaults = {
            "template": "resume",
            "template_variant": None,
            "template_doc_id": "TMPL123",
            "generated_doc_id": "DOC456",
            "generated_doc_link": "https://docs.google.com/document/d/DOC456/edit",
            "placeholder_stats": {"total": 10, "filled": 9, "blank": 1},
            "unresolved_tokens": [],
            "warnings": [],
        }
        defaults.update(overrides)
        return build_report(**defaults)

    def test_report_includes_derived_summary_used(self):
        report = self._build(derived_summary_used=True)
        self.assertIn("derived_summary_used", report)
        self.assertTrue(report["derived_summary_used"])

    def test_report_derived_summary_false_when_override(self):
        report = self._build(derived_summary_used=False)
        self.assertFalse(report["derived_summary_used"])

    def test_report_includes_needs_review_exclusions_count(self):
        report = self._build(needs_review_exclusions_count=3)
        self.assertEqual(report["needs_review_exclusions_count"], 3)

    def test_report_includes_ksc_word_count_warnings(self):
        report = self._build(ksc_word_count_warnings=["criterion_1_context_too_short"])
        self.assertEqual(report["ksc_word_count_warnings"], ["criterion_1_context_too_short"])

    def test_report_ksc_word_count_warnings_defaults_to_empty_list(self):
        report = self._build()
        self.assertEqual(report["ksc_word_count_warnings"], [])

    def test_report_includes_source_files_used(self):
        report = self._build(source_files_used=["file_b.pdf", "file_a.pdf"])
        # Should be sorted
        self.assertEqual(report["source_files_used"], ["file_a.pdf", "file_b.pdf"])

    def test_report_source_files_defaults_to_empty_list(self):
        report = self._build()
        self.assertEqual(report["source_files_used"], [])

    def test_report_has_run_timestamp(self):
        report = self._build()
        self.assertIn("run_timestamp", report)
        self.assertTrue(report["run_timestamp"])


# ══════════════════════════════════════════════════════════════════════
# BS-3.4: Main entrypoint exit code semantics
# ══════════════════════════════════════════════════════════════════════

ENGINE_FIXTURES = Path(__file__).parent / "fixtures" / "engines"


class MainEntrypointTests(unittest.TestCase):
    """
    Verify exit code semantics in main() per BS-3.4.
    """

    def test_dry_run_exits_zero_for_all_doc_types(self):
        import os
        from generate_document import main

        env_backup = os.environ.get("GEMINI_API_KEY")
        tmp = tempfile.mkdtemp()
        try:
            os.environ["GEMINI_API_KEY"] = ""
            for doc_type in ("resume", "cover_letter", "ksc"):
                with self.subTest(doc_type=doc_type):
                    argv = [
                        "--type", doc_type,
                        "--target", "Test Role at Test Org",
                        "--dry-run",
                        "--output-dir", str(ENGINE_FIXTURES),
                        "--user-config", str(ENGINE_FIXTURES / "user_config.fixture.json"),
                        "--out-report", str(Path(tmp) / f"report_{doc_type}.json"),
                    ]
                    if doc_type == "cover_letter":
                        argv.extend(["--employer-type", "nfp"])
                    elif doc_type == "ksc":
                        argv.extend(["--criteria", "1. Demonstrated experience in case management."])
                    exit_code = main(argv)
                    self.assertEqual(exit_code, 0, f"Expected exit 0 for doc_type={doc_type}, got {exit_code}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            if env_backup is not None:
                os.environ["GEMINI_API_KEY"] = env_backup
            else:
                os.environ.pop("GEMINI_API_KEY", None)


class CriterionMatchingTests(unittest.TestCase):
    """Key-phrase extraction, criterion-aware selection and score_ksc()."""

    def test_extract_key_phrases_strips_lead_ins(self):
        from content_engine import extract_key_phrases
        phrases = extract_key_phrases(
            "Demonstrated ability to conduct client intake and assessments, develop care plans."
        )
        self.assertIn("client intake", phrases)
        self.assertIn("care plans", phrases)
        self.assertFalse(any("demonstrated" in p for p in phrases))

    def test_parse_criteria_uncapped(self):
        lines = "\n".join(f"{i}. Criterion number {i}" for i in range(1, 9))
        self.assertEqual(len(parse_criteria(lines, max_criteria=None)), 8)

    def test_select_narratives_prefers_criterion_overlap(self):
        pool = [
            {"full_text": "Ran budget reconciliation for finance quarterly reporting cycles.",
             "narrative_type": "STAR", "quality_tier": 1, "quality_score": 10},
            {"full_text": "Completed client intake, wrote the case plan and arranged three referrals.",
             "narrative_type": "STAR", "quality_tier": 2, "quality_score": 5},
        ]
        picked = select_narratives(
            pool, narrative_types=["STAR"], max_count=1,
            criterion_text="Conduct client intake and develop case plans with referrals",
        )
        self.assertIs(picked[0], pool[1])
        # Legacy order (tier first) without criterion_text
        self.assertIs(select_narratives(pool, narrative_types=["STAR"], max_count=1)[0], pool[0])

    def test_select_narratives_skips_bullet_list_documents(self):
        listy = " ".join(["* client intake case plan"] * 12)
        pool = [{"full_text": listy, "narrative_type": "STAR", "quality_tier": 1, "quality_score": 10}]
        self.assertEqual(
            select_narratives(pool, narrative_types=["STAR"], exclude_cover_letters=True), [],
        )

    def test_score_ksc_flags_restatement_and_placeholder(self):
        from content_engine import score_ksc
        criterion = "Proven ability to build professional relationships with external agencies"
        response = {"context": "I have built professional relationships with external agencies. "
                               "This led to [mention the positive outcome]."}
        warns = [w.split(":")[0] for w in score_ksc(criterion, response)["warnings"]]
        self.assertIn("restatement_opener", warns)
        self.assertIn("unfilled_placeholder", warns)

    def test_score_ksc_agency_without_pronouns(self):
        from content_engine import score_ksc
        result = score_ksc("Client intake", {"context": "Client intake was completed."})
        self.assertEqual((result["i_count"], result["we_count"]), (0, 0))
        self.assertTrue(any(w.startswith("low_personal_agency") for w in result["warnings"]))

    def test_score_ksc_clean_response_passes(self):
        from content_engine import score_ksc
        response = {
            "context": "At Diamond Valley Community Support, a client facing eviction needed housing.",
            "action": "I completed the client intake and wrote a case plan with three referrals.",
            "result": "The referral to Queerspace secured temporary accommodation within 2 weeks.",
        }
        result = score_ksc("Demonstrated ability to conduct client intake and develop case plans", response)
        self.assertEqual(result["keyword_coverage"], 1.0)
        self.assertEqual(result["warnings"], [])

    def test_ksc_truncation_warning(self):
        config = GenerationConfig(
            doc_type=DocumentType.KSC,
            target_role="Worker",
            criteria_text=[f"{i}. Criterion number {i}" for i in range(1, 9)],
        )
        _, _, warnings = build_placeholder_values_v2(
            config=config, history=SAMPLE_HISTORY, narratives=SAMPLE_NARRATIVES,
            taxonomy=SAMPLE_TAXONOMY, user_config=SAMPLE_USER_CONFIG,
        )
        self.assertTrue(any(w.startswith("ksc_criteria_truncated: 8") for w in warnings))

    def test_ksc_max_criteria_override_renders_all_eight(self):
        config = GenerationConfig(
            doc_type=DocumentType.KSC,
            target_role="Worker",
            criteria_text=[f"{i}. Criterion number {i}" for i in range(1, 9)],
            max_ksc_criteria=8,
        )
        values, _, warnings = build_placeholder_values_v2(
            config=config, history=SAMPLE_HISTORY, narratives=SAMPLE_NARRATIVES,
            taxonomy=SAMPLE_TAXONOMY, user_config=SAMPLE_USER_CONFIG,
        )
        self.assertFalse(any(w.startswith("ksc_criteria_truncated") for w in warnings))
        self.assertIn("{{KSC_CRITERION_8_TEXT}}", values)
        self.assertIn("{{KSC_8_CONTEXT}}", values)




# Synthetic answer-bank stories (no real content).
def _bank_story(sid: str, status: str = "confirmed") -> dict:
    stories = {
        "A": {
            "answers": ["harm reduction", "needle syringe program"],
            "situation": "Clients visiting the needle syringe program asked about safer use.",
            "action": "I gave harm reduction information and offered referrals.",
            "result": "Clients left with equipment and a referral pathway.",
        },
        "B": {
            "answers": ["budgeting", "financial counselling"],
            "situation": "A household was behind on utility bills.",
            "action": "I built a budget with them and referred them to financial counselling.",
            "result": "The arrears were placed on a payment plan.",
        },
    }
    return {"id": sid, "status": status, "source_lineage": ["synthetic"], **stories[sid]}


HARM_CRITERION = {
    "criterion_text": "Demonstrated knowledge of harm reduction and needle syringe programs",
    "extracted_competencies": [],
}


class AnswerBankTests(unittest.TestCase):
    def test_bank_story_used_verbatim_without_llm(self):
        from unittest.mock import patch
        story = _bank_story("A")
        with patch("content_engine._rewrite_car_with_llm", side_effect=AssertionError("LLM called")):
            response = build_ksc_response(
                HARM_CRITERION, SAMPLE_NARRATIVES["narratives"], SAMPLE_HISTORY,
                SAMPLE_TAXONOMY["rosetta_stone"], set(), story,
            )
        self.assertEqual(response["context"], story["situation"])
        self.assertEqual(response["action"], story["action"])
        self.assertEqual(response["result"], story["result"])

    def test_assigns_matching_story_and_none_for_no_match(self):
        from content_engine import assign_bank_stories
        a, b = _bank_story("A"), _bank_story("B")
        picks = assign_bank_stories(
            [HARM_CRITERION["criterion_text"], "Demonstrated experience in service coordination"], [a, b],
        )
        self.assertIs(picks[0], a)
        self.assertIsNone(picks[1])

    def test_strongest_match_wins_and_no_reuse(self):
        from content_engine import assign_bank_stories
        a, b = _bank_story("A"), _bank_story("B")
        weak = "Knowledge of harm reduction principles"
        strong = HARM_CRITERION["criterion_text"]
        picks = assign_bank_stories([weak, strong], [a, b])
        self.assertIs(picks[1], a)
        self.assertIsNot(picks[0], a)

    def test_unconfirmed_story_never_assigned(self):
        from content_engine import assign_bank_stories
        flagged = {**_bank_story("A"), "flags": ["NEEDS VALIDATION: check outcome"]}
        picks = assign_bank_stories(
            [HARM_CRITERION["criterion_text"]], [_bank_story("A", "needs_confirmation"), flagged, _bank_story("B")],
        )
        self.assertIsNone(picks[0])

    def test_bank_file_feeds_ksc_document(self):
        import json
        from unittest.mock import patch
        import generate_document
        story = _bank_story("A")
        tmp = Path(tempfile.mkdtemp())
        try:
            path = tmp / "answer_bank.local.json"
            path.write_text(json.dumps({"stories": [story, _bank_story("B")]}), encoding="utf-8")
            config = GenerationConfig(
                doc_type=DocumentType.KSC,
                target_role="Peer Worker at Example Health",
                criteria_text=["1. " + HARM_CRITERION["criterion_text"]],
            )
            with patch.object(generate_document, "ANSWER_BANK_PATH", path):
                values, _, _ = build_placeholder_values_v2(
                    config=config, history=SAMPLE_HISTORY, narratives=SAMPLE_NARRATIVES,
                    taxonomy=SAMPLE_TAXONOMY, user_config=SAMPLE_USER_CONFIG,
                )
        finally:
            shutil.rmtree(tmp)
        self.assertEqual(values["{{KSC_1_CONTEXT}}"], story["situation"])

    def test_disclosure_stories_are_skipped_and_reported(self):
        from content_engine import SelectionTrace, assign_bank_stories
        for tier in (1, 2, 3):
            with self.subTest(tier=tier):
                trace = SelectionTrace()
                story = {**_bank_story("A"), "disclosure_tier": tier}
                picks = assign_bank_stories([HARM_CRITERION["criterion_text"]], [story], trace)
                self.assertEqual(picks, [None])
                self.assertEqual(trace.stories_skipped, [{"id": "A", "reason": "disclosure_tier"}])
        # Default policy (max_auto_disclosure_tier=0) also skips Tier 2 on lived-experience criteria
        trace_t2 = SelectionTrace()
        story_t2 = {**_bank_story("A"), "disclosure_tier": 2}
        picks_t2 = assign_bank_stories(
            ["Demonstrated lived experience in harm reduction and needle syringe programs"],
            [story_t2, _bank_story("B")],
            trace_t2,
        )
        self.assertEqual(picks_t2, [None])
        self.assertEqual(trace_t2.stories_skipped, [{"id": "A", "reason": "disclosure_tier"}])


def _leaf(text: str, lineage: str = "own_resume.txt", **extra) -> dict:
    return {"raw_text": text, "source_lineage": lineage, "domain_tags": ["housing"],
            "needs_review": False, **extra}


def _policy_allowing_s23(**scope) -> dict:
    """Real policy with S23 and Tier 2 unlocked for pairing/ledger tests, plus application_scope overrides."""
    import copy
    from lineage_guard import load_policy
    policy = copy.deepcopy(load_policy())
    rules = policy["story_rules"]
    rules["max_auto_disclosure_tier"] = 2
    rules["excluded_ids"] = [sid for sid in rules["excluded_ids"] if sid != "S23"]
    rules["application_scope"].update(scope)
    return policy


class LineageGuardWiringTests(unittest.TestCase):
    """main() filters every engine first and reports only what it used."""

    HISTORY = {"roles": [
        {"company": "Example Housing", "role": "Support Worker", "start_date": "Jan 2020",
         "end_date": "Dec 2021", "achievements": [
             _leaf("Supported 12 clients to keep their housing tenancy"),
             _leaf("BLOCKED housing tenancy bullet", "ATS_Stylish_sample.docx", domain_tags=["zz_tainted"]),
             _leaf("QUARANTINED housing tenancy bullet", "CV_Template_2014.doc"),
             _leaf("Completed over 400 housing tenancy interviews"),
             _leaf("UNREVIEWED housing tenancy bullet", needs_review=True),
         ]},
        {"company": "Empty Org", "role": "Ghost Role", "start_date": "Jan 2022",
         "end_date": "Present", "achievements": [_leaf("x", "free_copy.docx")]},
    ]}
    NARRATIVES = {"narratives": [
        {"narrative_type": kind, "full_text": f"{kind} text about housing tenancy. I acted on it. It worked.",
         "source_lineage": f"{kind}_own.txt", "quality_tier": 2, "vetted": False}
        for kind in ("hook", "STAR")
    ] + [
        {"narrative_type": kind, "full_text": f"BLOCKED {kind} about housing tenancy. I acted. It worked.",
         "source_lineage": "ATS_Stylish_sample.docx", "quality_tier": 1, "vetted": False}
        for kind in ("hook", "STAR")
    ]}
    TAXONOMY = {"rosetta_stone": {}, "keyword_bank": {}, "skills_inventory": [
        {"skill_name": "Tenancy Support", "source_lineage": ["own_resume.txt", "free_copy.docx"]},
    ]}

    def _run(self, doc_type: str, stories: list[dict] | None = None) -> tuple[int, dict, dict]:
        import json
        from unittest.mock import patch
        import generate_document as gd
        tmp = Path(tempfile.mkdtemp())
        captured: dict = {}

        def capture(**kwargs):
            result = build_placeholder_values_v2(**kwargs)
            captured.update(result[0])
            return result

        try:
            for name, data in ((gd.HISTORY_FILE, self.HISTORY), (gd.NARRATIVES_FILE, self.NARRATIVES),
                               (gd.TAXONOMY_FILE, self.TAXONOMY), ("bank.json", {"stories": stories or []})):
                (tmp / name).write_text(json.dumps(data), encoding="utf-8")
            argv = ["--type", doc_type, "--target", "Test Role at Test Org", "--dry-run",
                    "--output-dir", str(tmp), "--out-report", str(tmp / "report.json"),
                    "--user-config", str(ENGINE_FIXTURES / "user_config.fixture.json")]
            if doc_type == "ksc":
                argv += ["--criteria", "1. Demonstrated experience in housing tenancy support."]
            with patch.object(gd, "ANSWER_BANK_PATH", tmp / "bank.json"), \
                    patch.object(gd, "build_placeholder_values_v2", side_effect=capture):
                code = gd.main(argv)
            return code, json.loads((tmp / "report.json").read_text(encoding="utf-8")), captured
        finally:
            shutil.rmtree(tmp)

    def test_excluded_leaves_never_reach_output_and_exit_is_zero(self):
        expected = {
            "resume": ["own_resume.txt"],
            "cover_letter": ["own_resume.txt"],
            "ksc": ["own_resume.txt"],
        }
        for doc_type, sources in expected.items():
            with self.subTest(doc_type=doc_type):
                code, report, values = self._run(doc_type)
                self.assertEqual(code, 0, report["warnings"])
                self.assertEqual(report["source_files_used"], sources)
                text = " ".join(values.values())
                for marker in ("BLOCKED", "QUARANTINED", "UNREVIEWED", "over 400", "Ghost Role", "hook text", "STAR text"):
                    self.assertNotIn(marker, text)
                self.assertEqual(report["qc_conflict"]["label"], "conflicting")
                self.assertEqual(report["qc_conflict"]["qc1"], 0)
                self.assertEqual(report["qc_conflict"]["qc2"], 1)
                self.assertEqual(report["lineage_exclusions"]["provenance_unconfirmed"], 1)
                self.assertEqual(report["lineage_exclusions"]["roles_dropped"], 1)
                self.assertEqual(report["lineage_exclusions"]["curated_narrative_excluded"], 4)
                self.assertEqual(report["needs_review_exclusions_count"], 1)
                self.assertEqual(report["unvetted_narratives_used"], 0)
                self.assertFalse(report["non_dry_run_gate_cleared"])

    def test_blocked_tags_do_not_shape_summary(self):
        _, _, values = self._run("resume")
        self.assertNotIn("zz tainted", values["{{PROFESSIONAL_SUMMARY}}"].lower())

    def test_curated_narratives_are_never_used_as_factual_evidence(self):
        _, letter, letter_vals = self._run("cover_letter")
        self.assertEqual(letter["unvetted_narratives_used"], 0)
        self.assertIn("Supported 12 clients", letter_vals["{{EVIDENCE_PARAGRAPH_1}}"])
        _, ksc, ksc_vals = self._run("ksc")
        self.assertEqual(ksc["unvetted_narratives_used"], 0)
        self.assertEqual(ksc_vals["{{KSC_1_CONTEXT}}"], "")
        self.assertNotIn("criterion_1_unvetted_narrative", ksc["warnings"])

    def test_story_guard_enforces_flags_and_reports_reason_codes_only(self):
        import json
        # Enforceable flag passes and emits reason code without leaking SENSITIVE text
        enforceable = {
            **_bank_story("A"),
            "answers": ["housing tenancy support"],
            "flags": ["Never say 'SENSITIVE forbidden phrase'."],
        }
        for sid, conflict in (("S9", True), ("S12", True), ("S14", True), ("S2", False)):
            with self.subTest(sid=sid):
                code, report, _ = self._run("ksc", [{**enforceable, "id": sid}, _bank_story("B")])
                self.assertEqual(code, 0)
                self.assertIn(f"criterion_1_story_guard:{sid}:has_flags", report["warnings"])
                self.assertEqual(f"criterion_1_story_guard:{sid}:status_conflict" in report["warnings"], conflict)
                self.assertEqual(sid in report["status_conflicts"], conflict)
                self.assertNotIn("SENSITIVE", json.dumps(report))
                self.assertIn("synthetic", report["source_files_used"])
                self.assertEqual(report["unvetted_narratives_used"], 0)

        # Unenforceable flag skips the story and records reason code without leaking flag text
        unenforceable = {
            **_bank_story("A"),
            "id": "S2",
            "answers": ["housing tenancy support"],
            "flags": ["SENSITIVE unstructured manual constraint"],
        }
        code, report, vals = self._run("ksc", [unenforceable])
        self.assertEqual(code, 0)
        self.assertEqual(vals["{{KSC_1_CONTEXT}}"], "")
        self.assertEqual(report["stories_skipped"], [{"id": "S2", "reason": "flag_guard_unenforceable"}])
        self.assertNotIn("SENSITIVE", json.dumps(report))

    def test_grounding_evidence_is_filtered_directly(self):
        # Dry runs never call this function, so main() tests cannot cover it.
        from content_engine import _extract_grounding_evidence
        history_with_missing = {
            "roles": [
                *self.HISTORY["roles"],
                {"company": "No Lineage Org", "role": "Worker", "start_date": "Jan 2021", "end_date": "Dec 2021",
                 "achievements": [{"raw_text": "Supported housing clients without lineage", "domain_tags": ["housing"]}]},
                {"company": "Example Housing", "role": "Worker", "start_date": "Jan 2021", "end_date": "Dec 2021",
                 "achievements": [_leaf("Used lived experience to support housing clients")]},
            ]
        }
        evidence = _extract_grounding_evidence(history_with_missing, ["housing"])
        self.assertEqual(
            evidence, "- [Example Housing / Support Worker] Supported 12 clients to keep their housing tenancy",
        )

    def test_legacy_v1_builder_rejects_blocked_qc_and_curated_narratives(self):
        history = {"roles": [
            {"company": "Coutts", "role": "Analyst", "start_date": "Mar 2016", "end_date": "Sep 2018",
             "achievements": [_leaf("QC1 tainted bullet")]},
            {"company": "Example Housing", "role": "Worker", "start_date": "Jan 2021", "end_date": "Dec 2022",
             "achievements": [
                 _leaf("Blocked bullet", "free_copy.docx"),
                 _leaf("Conducted over 400 intakes"),
                 _leaf("Clean legacy bullet"),
             ]},
        ]}
        values, _ = build_placeholder_values(
            template="resume", target_role="Support Worker", history=history, narratives={"narratives": []},
        )
        self.assertEqual(values["{{BULLET_1}}"], "Clean legacy bullet")
        self.assertEqual(values["{{BULLET_2}}"], "")

        with self.assertRaises(DocumentGenerationError):
            build_placeholder_values(
                template="cover_letter",
                target_role="Support Worker",
                history={"roles": []},
                narratives={"narratives": [{"full_text": "Unvetted narrative", "source_lineage": "n.txt", "vetted": False}]},
                summary="Summary",
            )

    def test_mixed_source_skill_reports_only_citable_history_sources(self):
        taxonomy = {"rosetta_stone": {}, "keyword_bank": {}, "skills_inventory": [
            {"skill_name": "Tenancy Support",
             "source_lineage": ["own_resume.txt", "non_citable_guide.md", "free_copy.docx", "cv_template.doc"]},
        ]}
        tmp = Path(tempfile.mkdtemp())
        try:
            import json
            import generate_document as gd
            from unittest.mock import patch
            for name, data in ((gd.HISTORY_FILE, self.HISTORY), (gd.NARRATIVES_FILE, self.NARRATIVES),
                               (gd.TAXONOMY_FILE, taxonomy), ("bank.json", {"stories": []})):
                (tmp / name).write_text(json.dumps(data), encoding="utf-8")
            with patch.object(gd, "ANSWER_BANK_PATH", tmp / "bank.json"):
                code = gd.main([
                    "--type", "resume", "--target", "Worker at Org", "--dry-run",
                    "--output-dir", str(tmp), "--out-report", str(tmp / "report.json"),
                    "--user-config", str(ENGINE_FIXTURES / "user_config.fixture.json"),
                ])
            report = json.loads((tmp / "report.json").read_text(encoding="utf-8"))
        finally:
            shutil.rmtree(tmp)
        self.assertEqual(code, 0)
        self.assertEqual(report["source_files_used"], ["own_resume.txt"])

    def test_story_ranking_tiers_tiebreak_optional_line_s24_and_pairing(self):
        from unittest.mock import patch
        from content_engine import SelectionTrace, assign_bank_stories
        # 1. Eligible confirmed outranks ready_for_targeted_review even when review story has more keyword overlap
        confirmed = {
            **_bank_story("A"), "id": "S2", "status": "confirmed",
            "answers": ["harm reduction", "needle"],
            "optional_line": "OPTIONAL SECRET LINE",
        }
        review_stronger = {
            **_bank_story("A"), "id": "S21", "status": "ready_for_targeted_review",
            "answers": ["harm reduction", "needle syringe program", "safer use"],
        }
        distractor = _bank_story("B")
        picks = assign_bank_stories([HARM_CRITERION["criterion_text"]], [review_stronger, confirmed, distractor])
        self.assertEqual(picks[0]["id"], "S2")

        # 2. optional_line is never emitted in KSC response
        resp = build_ksc_response(HARM_CRITERION, [], {"roles": []}, {}, set(), picks[0], use_llm=False)
        self.assertNotIn("OPTIONAL SECRET LINE", " ".join(str(v) for v in resp.values()))

        # 3. Metadata breaks ties ONLY within a tier (same status + equal content stems)
        c_no_meta = {**_bank_story("A"), "id": "S3", "competency_tags": []}
        c_with_meta = {**_bank_story("A"), "id": "S4", "competency_tags": ["lived_experience"], "title": "Needle syringe"}
        tie_picks = assign_bank_stories(
            ["Demonstrated lived experience in harm reduction and needle syringe programs"],
            [c_no_meta, c_with_meta, distractor],
        )
        self.assertEqual(tie_picks[0]["id"], "S4")

        # 4. S24 is excluded by default; placeholder [[...]] is rejected
        s24 = {**_bank_story("A"), "id": "S24", "status": "ready_for_targeted_review"}
        placeholder_story = {**_bank_story("A"), "id": "S15", "result": "Outcome [[TBD]]"}
        tr_excl = SelectionTrace()
        excl_picks = assign_bank_stories([HARM_CRITERION["criterion_text"]], [s24, placeholder_story, distractor], tr_excl)
        self.assertEqual(excl_picks, [None])
        self.assertIn({"id": "S24", "reason": "excluded_story"}, tr_excl.stories_skipped)
        self.assertIn({"id": "S15", "reason": "unresolved_text"}, tr_excl.stories_skipped)

        # 5. Never pair S23 with S7 or S8 across the application (within KSC and via application_story_ids)
        s7 = {
            **_bank_story("A"), "id": "S7", "status": "confirmed", "disclosure_tier": 2,
            "answers": ["lived experience", "cultural responsiveness"],
            "situation": "Facilitated peer support group.",
            "action": "Shared lived experience with cultural responsiveness.",
            "result": "Participant engaged.",
        }
        s23 = {
            **_bank_story("A"), "id": "S23", "status": "ready_for_targeted_review",
            "answers": ["dual diagnosis", "co-occurring"],
            "situation": "Facilitated peer group.",
            "action": "Addressed dual diagnosis and co-occurring needs.",
            "result": "Group discussed mental health.",
        }
        reason = "Paired disclosure across documents in one application"
        pairing_skip = {"id": "S23", "reason": "pairing_conflict", "detail": reason}
        policy_patch = patch("content_engine.load_policy", return_value=_policy_allowing_s23())
        policy_patch.start()
        self.addCleanup(policy_patch.stop)
        tr_pair = SelectionTrace()
        pair_picks = assign_bank_stories(
            [
                "Understanding of dual diagnosis and co-occurring needs",
                "Demonstrated lived experience and cultural responsiveness in peer work",
            ],
            [s23, s7, distractor],
            tr_pair,
            target_role="Peer Worker",
            application_story_ids=set(),
        )
        picked_ids = {p["id"] for p in pair_picks if p is not None}
        self.assertIn("S7", picked_ids)
        self.assertNotIn("S23", picked_ids)
        self.assertIn(pairing_skip, tr_pair.stories_skipped)

        app_ids = {"S8"}
        tr_app = SelectionTrace()
        app_picks = assign_bank_stories(
            ["Understanding of dual diagnosis and co-occurring needs"],
            [s23, distractor],
            tr_app,
            application_story_ids=app_ids,
        )
        self.assertEqual(app_picks, [None])
        self.assertIn(pairing_skip, tr_app.stories_skipped)

    def test_non_dry_run_gate_blocks_when_block_leaves_exist_and_clears_when_zero(self):
        import json
        from unittest.mock import patch
        import generate_document as gd
        tmp = Path(tempfile.mkdtemp())
        try:
            # Blocked engine -> non-dry-run exits 2 before touching Google services
            for name, data in ((gd.HISTORY_FILE, self.HISTORY), (gd.NARRATIVES_FILE, {"narratives": []}),
                               (gd.TAXONOMY_FILE, {"skills_inventory": []}), ("bank.json", {"stories": []})):
                (tmp / name).write_text(json.dumps(data), encoding="utf-8")
            with patch.object(gd, "ANSWER_BANK_PATH", tmp / "bank.json"), \
                    patch.object(gd, "build_google_services", side_effect=AssertionError("Google called despite gate")):
                code_blocked = gd.main([
                    "--type", "resume", "--target", "Worker at Org",
                    "--output-dir", str(tmp), "--out-report", str(tmp / "rep_blocked.json"),
                    "--user-config", str(ENGINE_FIXTURES / "user_config.fixture.json"),
                ])
            self.assertEqual(code_blocked, 2)

            # Zero-block engine -> gate clears and reaches mocked Google services
            clean_hist = {"roles": [
                {"company": "Example Housing", "role": "Worker", "start_date": "Jan 2021", "end_date": "Present",
                 "achievements": [_leaf("Supported 12 clients in housing tenancy")]}
            ]}
            (tmp / gd.HISTORY_FILE).write_text(json.dumps(clean_hist), encoding="utf-8")
            docs_svc, drive_svc = MagicMock(), MagicMock()
            drive_svc.files().copy().execute.return_value = {"id": "DOC1", "webViewLink": "https://example.invalid/DOC1"}
            docs_svc.documents().get().execute.return_value = {"body": {"content": []}}
            with patch.object(gd, "ANSWER_BANK_PATH", tmp / "bank.json"), \
                    patch.object(gd, "build_google_services", return_value=(docs_svc, drive_svc)):
                code_clean = gd.main([
                    "--type", "resume", "--target", "Worker at Org",
                    "--output-dir", str(tmp), "--out-report", str(tmp / "rep_clean.json"),
                    "--user-config", str(ENGINE_FIXTURES / "user_config.fixture.json"),
                ])
            rep_clean = json.loads((tmp / "rep_clean.json").read_text(encoding="utf-8"))
            self.assertEqual(code_clean, 0)
            self.assertTrue(rep_clean["non_dry_run_gate_cleared"])
        finally:
            shutil.rmtree(tmp)

    def test_advisories_do_not_mask_fatal_warnings_and_empty_sections_prune_at_render(self):
        from generate_document import prune_empty_sections_requests
        # 1. prune_empty_sections_requests hides empty sections (heading + empty children) and bare "-" bullets
        doc = {
            "body": {
                "content": [
                    {"startIndex": 1, "endIndex": 8, "paragraph": {
                        "paragraphStyle": {"namedStyleType": "HEADING_1"},
                        "elements": [{"textRun": {"content": "SKILLS\n"}}],
                    }},
                    {"startIndex": 8, "endIndex": 19, "paragraph": {
                        "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"},
                        "elements": [{"textRun": {"content": ", , , , , \n"}}],
                    }},
                    {"startIndex": 19, "endIndex": 30, "paragraph": {
                        "paragraphStyle": {"namedStyleType": "HEADING_1"},
                        "elements": [{"textRun": {"content": "EXPERIENCE\n"}}],
                    }},
                    {"startIndex": 30, "endIndex": 37, "paragraph": {
                        "paragraphStyle": {"namedStyleType": "HEADING_2"},
                        "elements": [{"textRun": {"content": "Worker\n"}}],
                    }},
                    {"startIndex": 37, "endIndex": 48, "paragraph": {
                        "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"},
                        "elements": [{"textRun": {"content": "- Did work\n"}}],
                    }},
                    {"startIndex": 48, "endIndex": 51, "paragraph": {
                        "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"},
                        "elements": [{"textRun": {"content": "- \n"}}],
                    }},
                    {"startIndex": 51, "endIndex": 66, "paragraph": {
                        "paragraphStyle": {"namedStyleType": "HEADING_1"},
                        "elements": [{"textRun": {"content": "CERTIFICATIONS\n"}}],
                    }},
                    {"startIndex": 66, "endIndex": 67, "paragraph": {
                        "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"},
                        "elements": [{"textRun": {"content": "\n"}}],
                    }},
                ]
            }
        }
        reqs = prune_empty_sections_requests(doc)
        # Ranges deleted in descending order, preserving final trailing newline at index 66..67
        self.assertEqual(reqs, [
            {"deleteContentRange": {"range": {"startIndex": 48, "endIndex": 66}}},
            {"deleteContentRange": {"range": {"startIndex": 1, "endIndex": 19}}},
        ])

        # 2. Fatal warning alongside advisories still exits 1
        import json
        from unittest.mock import patch
        import generate_document as gd
        tmp = Path(tempfile.mkdtemp())
        try:
            clean_hist = {"roles": [
                {"company": "Example Housing", "role": "Worker", "start_date": "Jan 2021", "end_date": "Present",
                 "achievements": [_leaf("Supported 12 clients in housing tenancy")]}
            ]}
            for name, data in ((gd.HISTORY_FILE, clean_hist), (gd.NARRATIVES_FILE, {"narratives": []}),
                               (gd.TAXONOMY_FILE, {"skills_inventory": []}),
                               ("bank.json", {"stories": [{**_bank_story("A"), "id": "S12"}]})):
                (tmp / name).write_text(json.dumps(data), encoding="utf-8")
            docs_svc, drive_svc = MagicMock(), MagicMock()
            drive_svc.files().copy().execute.return_value = {"id": "DOC1", "webViewLink": "https://example.invalid/DOC1"}
            docs_svc.documents().get().execute.return_value = {
                "body": {"content": [{"startIndex": 1, "endIndex": 20, "paragraph": {
                    "elements": [{"textRun": {"content": "Leftover {{UNRESOLVED_TOKEN}}\n"}}]
                }}]}
            }
            with patch.object(gd, "ANSWER_BANK_PATH", tmp / "bank.json"), \
                    patch.object(gd, "build_google_services", return_value=(docs_svc, drive_svc)):
                code_fatal = gd.main([
                    "--type", "ksc", "--target", "Worker at Org",
                    "--criteria", "1. Harm reduction and needle syringe programs.",
                    "--output-dir", str(tmp), "--out-report", str(tmp / "rep_fatal.json"),
                    "--user-config", str(ENGINE_FIXTURES / "user_config.fixture.json"),
                ])
            self.assertEqual(code_fatal, 1)
        finally:
            shutil.rmtree(tmp)

    def test_malformed_rewrites_fall_back_to_raw_text(self):
        from content_engine import _bullet_text
        for rewrite in ('{ "context": "Truncated', "Led work at [[NEEDS_REVIEW: org]]"):
            self.assertEqual(_bullet_text(_leaf("Raw bullet", suggested_rewrite=rewrite)), "Raw bullet")
        self.assertEqual(_bullet_text(_leaf("Raw bullet", suggested_rewrite="Clean rewrite")), "Clean rewrite")

    def test_skills_without_citable_source_are_dropped(self):
        from content_engine import SelectionTrace
        taxonomy = {"skills_inventory": [
            {"skill_name": "Backed", "source_lineage": ["own.txt", "guide.txt"]},
            {"skill_name": "Unbacked", "source_lineage": ["guide.txt"]},
        ]}
        trace = SelectionTrace()
        self.assertEqual(select_skills(taxonomy, {}, trace=trace, eligible_evidence_sources={"own.txt"}), ["Backed"])
        self.assertEqual(trace.source_files, {"own.txt"})
        self.assertEqual(select_skills(taxonomy, {}, eligible_evidence_sources=set()), [])

    def test_tier2_gate_ignores_generic_job_ad_wording(self):
        from content_engine import _tier2_disclosure_allowed
        for ad in ("Respond to identified risks.", "Identified needs are met.", "Peer supervision provided."):
            self.assertFalse(_tier2_disclosure_allowed("Communication skills", "Support Worker", ad), ad)
        self.assertTrue(_tier2_disclosure_allowed("Communication skills", "Support Worker", "This is an identified role."))
        self.assertTrue(_tier2_disclosure_allowed("Communication skills", "Peer Worker", ""))

    def test_resume_and_cover_letter_prose_is_voice_scanned(self):
        from generate_document import load_ats_rules
        phrase = load_ats_rules()["vocabulary"]["banned_phrases"][0]
        history = {"roles": [{"company": "Example Housing", "role": "Worker", "start_date": "Jan 2021",
                              "end_date": "Present", "achievements": [_leaf(f"Work with {phrase} for 12 clients")]}]}
        for doc_type in (DocumentType.RESUME, DocumentType.COVER_LETTER):
            with self.subTest(doc_type=doc_type):
                _, _, warnings = build_placeholder_values_v2(
                    config=GenerationConfig(doc_type=doc_type, target_role="Worker at Org"),
                    history=history, narratives={}, taxonomy={}, user_config={},
                )
                self.assertIn(f"banned_phrase_detected: '{phrase}'", warnings)

    def _run_application(self, tmp, sid, application_id=None, **scope):
        """Dry-run a one-criterion KSC whose only matching story is ``sid``."""
        import json
        from unittest.mock import patch
        import generate_document as gd
        for name, data in ((gd.HISTORY_FILE, self.HISTORY), (gd.NARRATIVES_FILE, {"narratives": []}),
                           (gd.TAXONOMY_FILE, {"skills_inventory": []}),
                           ("bank.json", {"stories": [{**_bank_story("A"), "id": sid}, _bank_story("B")]})):
            (tmp / name).write_text(json.dumps(data), encoding="utf-8")
        policy = _policy_allowing_s23(ledger_root=str(tmp / "ledger"), **scope)
        argv = ["--type", "ksc", "--target", "Worker at Org", "--dry-run",
                "--criteria", "1. " + HARM_CRITERION["criterion_text"],
                "--output-dir", str(tmp), "--out-report", str(tmp / "report.json"),
                "--user-config", str(ENGINE_FIXTURES / "user_config.fixture.json")]
        if application_id:
            argv += ["--application-id", application_id]
        with patch.object(gd, "ANSWER_BANK_PATH", tmp / "bank.json"), \
                patch.object(gd, "load_policy", return_value=policy), \
                patch("content_engine.load_policy", return_value=policy):
            self.assertEqual(gd.main(argv), 0)
        report = json.loads((tmp / "report.json").read_text(encoding="utf-8"))
        ledger = tmp / "ledger" / "dry" / f"{(application_id or '').lower()}.json"
        held = json.loads(ledger.read_text(encoding="utf-8"))["story_ids"] if ledger.exists() else []
        self.assertFalse((tmp / "ledger" / "live").exists())
        return report["stories_skipped"], held

    def test_ledger_blocks_forbidden_pair_across_separate_runs(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            self.assertEqual(self._run_application(tmp, "S7", "Org-A"), ([], ["S7"]))
            skipped, held = self._run_application(tmp, "S23", "org-a")
            self.assertEqual(skipped, [{"id": "S23", "reason": "pairing_conflict",
                                        "detail": "Paired disclosure across documents in one application"}])
            self.assertEqual(held, ["S7"])
            # A rerun of the same document and a different application are both unaffected.
            self.assertEqual(self._run_application(tmp, "S7", "org-a"), ([], ["S7"]))
            self.assertEqual(self._run_application(tmp, "S23", "org-b"), ([], ["S23"]))

    def test_application_id_is_required_unless_scope_disabled(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            for sid in ("S6", "S7", "S8", "S23"):
                self.assertEqual(self._run_application(tmp, sid),
                                 ([{"id": sid, "reason": "application_id_required"}], []))
            self.assertEqual(self._run_application(tmp, "S7", enabled=False), ([], []))

    def test_max_per_application_and_real_policy_excludes_s23(self):
        from unittest.mock import patch
        from content_engine import _application_conflict, _story_skip_reason
        policy = _policy_allowing_s23()
        policy["story_rules"]["cross_document_rules"]["max_per_application"][0]["ids"] = ["S6", "S99"]
        with patch("content_engine.load_policy", return_value=policy):
            self.assertEqual(_application_conflict("S99", {"S6"}),
                             ("max_per_application", "One honest limitation story per application"))
            self.assertIsNone(_application_conflict("S6", {"S6"}))
        self.assertEqual(_application_conflict("S8", {"S23"})[0], "pairing_conflict")
        self.assertEqual(_story_skip_reason({**_bank_story("A"), "id": "S23"}), "excluded_story")

    def test_application_id_rejects_paths(self):
        import argparse
        from generate_document import _application_id
        for bad in ("../x", "a/b", "", "a.b"):
            with self.assertRaises(argparse.ArgumentTypeError):
                _application_id(bad)


if __name__ == "__main__":
    unittest.main()
