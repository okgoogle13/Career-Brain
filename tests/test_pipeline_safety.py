"""Stage A1 safety tests: error log, dry-run isolation, policy gate, null on failure."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
ENGINE_FIXTURES = Path(__file__).parent / "fixtures" / "engines"

import ai_policy  # noqa: E402
import engine_io  # noqa: E402


class ErrorLogTests(unittest.TestCase):
    def test_append_writes_header_and_entries_and_keeps_prior_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "parsing_errors.log"
            log_path.write_text("earlier\n", encoding="utf-8")
            with patch.object(engine_io, "ERROR_LOG", log_path):
                engine_io.append_errors("run-1", ["e1", "e2"])
            self.assertEqual(log_path.read_text(encoding="utf-8"), "earlier\n### run_id=run-1\ne1\ne2\n")

    def test_no_entries_leaves_log_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "parsing_errors.log"
            log_path.write_text("", encoding="utf-8")
            with patch.object(engine_io, "ERROR_LOG", log_path):
                engine_io.append_errors("run-1", [])
            self.assertEqual(log_path.read_text(encoding="utf-8"), "")


class EngineValidationTests(unittest.TestCase):
    @staticmethod
    def _history(bullet_lineage):
        return {"generated_at": "x", "roles": [{
            "fingerprint": "f", "company": "C", "role": "R", "start_date": "2020", "end_date": "2021",
            "achievements": [{"raw_text": "Did a meaningful thing at work", "source_lineage": bullet_lineage}],
            "source_lineage": ["a.txt"],
        }]}

    def _validate(self, data):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "career_history.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            engine_io.validate_engine(path)

    def test_valid_lineage_passes(self):
        self._validate(self._history("a.txt"))

    def test_empty_source_lineage_fails_validation(self):
        with self.assertRaisesRegex(ValueError, "source_lineage"):
            self._validate(self._history(""))


class PolicyGateTests(unittest.TestCase):
    def test_red_tier_text_is_blocked(self):
        with patch.dict(os.environ, {"CB_ALLOW_RED_TIER": ""}):
            self.assertIsNone(ai_policy.policy_check("my TFN: 123 456 789", "ksc_tailoring"))
            self.assertIsNone(ai_policy.policy_check("key AIza" + "A" * 35, "ksc_tailoring"))

    def test_red_tier_allowed_only_with_explicit_flag(self):
        with patch.dict(os.environ, {"CB_ALLOW_RED_TIER": "1"}):
            out = ai_policy.policy_check("my TFN: 123 456 789", "ksc_tailoring")
        self.assertIsNotNone(out)
        self.assertNotIn("123 456 789", out)

    def test_contact_details_are_redacted_and_narrative_kept(self):
        text = "Call 0412 345 678 or jo@example.com. I supported peers with lived experience of mental illness."
        out = ai_policy.policy_check(text, "ksc_tailoring")
        self.assertNotIn("0412 345 678", out)
        self.assertNotIn("jo@example.com", out)
        self.assertIn("lived experience of mental illness", out)

    def test_unknown_purpose_is_blocked(self):
        self.assertIsNone(ai_policy.policy_check("plain text", "not_a_profile"))


class NoExternalCallTests(unittest.TestCase):
    def test_ksc_dry_run_never_calls_llm_and_reports_llm_used_false(self):
        from generate_document import main

        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}), \
                patch("content_engine._rewrite_car_with_llm", side_effect=AssertionError("LLM called")), \
                patch("generate_document.build_google_services", side_effect=AssertionError("Google called")):
            report_path = Path(tmp) / "report.json"
            code = main([
                "--type", "ksc", "--target", "Test Role at Test Org", "--dry-run",
                "--output-dir", str(ENGINE_FIXTURES),
                "--user-config", str(ENGINE_FIXTURES / "user_config.fixture.json"),
                "--out-report", str(report_path),
                "--criteria", "1. Demonstrated experience in case management.",
            ])
            report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertFalse(report["llm_used"])

    def test_blocked_policy_means_no_client_is_built(self):
        import content_engine

        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}), \
                patch("content_engine.policy_check", return_value=None), \
                patch("google.genai.Client", side_effect=AssertionError("client built")):
            out = content_engine._rewrite_car_with_llm("text", "criterion", [], {"roles": []})
        self.assertIsNone(out)


class NullOnFailureTests(unittest.TestCase):
    def test_failed_voice_call_scores_null_not_zero(self):
        import curate_narratives

        with patch.object(curate_narratives, "_call_gemini_voice", return_value=None):
            score, patterns, reason = curate_narratives.score_voice_authenticity({"full_text": "Some narrative."})
        self.assertIsNone(score)
        self.assertEqual(patterns, [])
        self.assertIsNone(reason)

    def test_voice_score_is_clamped(self):
        import curate_narratives

        with patch.object(curate_narratives, "_call_gemini_voice", return_value={"score": 9}):
            score, _, _ = curate_narratives.score_voice_authenticity({"full_text": "Some narrative."})
        self.assertEqual(score, 5)


class NarrativeExclusionTests(unittest.TestCase):
    def test_excluded_narrative_needs_lineage_and_prefix(self):
        import curate_narratives

        entries = [{"source_lineage": "a.doc", "text_prefix": "03/06/2024"}]
        self.assertTrue(curate_narratives.is_excluded_narrative(
            {"source_lineage": "a.doc", "full_text": "03/06/2024\nDear X"}, entries))
        self.assertFalse(curate_narratives.is_excluded_narrative(
            {"source_lineage": "b.doc", "full_text": "03/06/2024\nDear X"}, entries))
        self.assertFalse(curate_narratives.is_excluded_narrative(
            {"source_lineage": "a.doc", "full_text": "Led a team of 5"}, entries))


class AuditCarryOverTests(unittest.TestCase):
    def _run(self, new_texts, old_bullets):
        import inject_metrics

        roles = [{"achievements": [{"raw_text": t} for t in new_texts]}]
        result = inject_metrics.carry_over_audit_fields(roles, [{"achievements": old_bullets}])
        return roles[0]["achievements"], result

    def test_and_ampersand_fold_match_carries(self):
        old = [{"raw_text": "Drafting and  finalisation of comms", "applied_fixes": ["llm_rewrite"],
                "suggested_rewrite": "Drafted comms", "car_quality_score": 2}]
        bullets, result = self._run(["Drafting & finalisation of comms"], old)
        self.assertEqual(result, (1, 0, 0))
        self.assertEqual(bullets[0]["suggested_rewrite"], "Drafted comms")
        self.assertEqual(bullets[0]["applied_fixes"], ["llm_rewrite"])

    def test_new_text_shorter_than_old_is_dropped(self):
        old = [{"raw_text": "Assist manager with a portfolio of 100 small businesses in Carlton",
                "car_quality_score": 2}]
        bullets, result = self._run(["Assist manager with a portfolio of 100 small businesses in"], old)
        self.assertEqual(result, (0, 0, 1))
        self.assertNotIn("car_quality_score", bullets[0])

    def test_prefix_carry_skips_rewrite_and_marks_stale(self):
        old = [{"raw_text": "Lead BA for compliance project. Legislation facilitates",
                "applied_fixes": ["llm_rewrite"], "suggested_rewrite": "Led BA work", "car_quality_score": 2,
                "needs_review": False, "is_lived_experience": False}]
        bullets, result = self._run(["Lead BA for compliance project. Legislation facilitates greater access"], old)
        self.assertEqual(result, (0, 1, 0))
        self.assertNotIn("suggested_rewrite", bullets[0])
        self.assertEqual(bullets[0]["applied_fixes"], ["llm_rewrite", "audit_rewrite_stale"])
        self.assertIs(bullets[0]["needs_review"], True)
        self.assertEqual(bullets[0]["car_quality_score"], 2)
        self.assertEqual(old[0]["applied_fixes"], ["llm_rewrite"])  # source list not mutated

    def test_prefix_carry_without_rewrite_keeps_needs_review(self):
        old = [{"raw_text": "Managed deployment schedule for", "car_quality_score": 3, "needs_review": False}]
        bullets, result = self._run(["Managed deployment schedule for each business unit"], old)
        self.assertEqual(result, (0, 1, 0))
        self.assertIs(bullets[0]["needs_review"], False)
        self.assertNotIn("audit_rewrite_stale", bullets[0]["applied_fixes"])

    def test_prefix_carry_drops_archived_fragment_and_its_needs_review(self):
        old = [{"raw_text": "I established collaborations with", "car_quality_score": 1,
                "applied_fixes": ["flagged_bad_action_verb", "archived_fragment"], "needs_review": True}]
        new = [{"raw_text": "I established collaborations with stakeholders and external organisations.",
                "needs_review": False}]
        import inject_metrics

        roles = [{"achievements": new}]
        result = inject_metrics.carry_over_audit_fields(roles, [{"achievements": old}])
        self.assertEqual(result, (0, 1, 0))
        self.assertEqual(new[0]["applied_fixes"], ["flagged_bad_action_verb"])
        self.assertIs(new[0]["needs_review"], False)
        self.assertEqual(old[0]["applied_fixes"], ["flagged_bad_action_verb", "archived_fragment"])

    def test_exact_carry_keeps_archived_fragment(self):
        old = [{"raw_text": "Drafting and finalisation of comms", "car_quality_score": 2,
                "applied_fixes": ["archived_fragment"], "needs_review": True}]
        bullets, result = self._run(["Drafting & finalisation of comms"], old)
        self.assertEqual(result, (1, 0, 0))
        self.assertEqual(bullets[0]["applied_fixes"], ["archived_fragment"])
        self.assertIs(bullets[0]["needs_review"], True)

    def test_prefix_carry_requires_same_source_lineage(self):
        import inject_metrics

        roles = [{"achievements": [{"raw_text": "Drafting of comms to bankers", "source_lineage": "b.pdf"}]}]
        old = [{"raw_text": "Drafting of comms", "car_quality_score": 2, "source_lineage": "a.doc"}]
        result = inject_metrics.carry_over_audit_fields(roles, [{"achievements": old}])
        self.assertEqual(result, (0, 0, 1))
        self.assertNotIn("car_quality_score", roles[0]["achievements"][0])

    def test_prefix_needs_word_boundary(self):
        old = [{"raw_text": "Managed deploy", "car_quality_score": 3}]
        _, result = self._run(["Managed deployment schedule"], old)
        self.assertEqual(result, (0, 0, 1))

    def test_existing_audit_is_not_overwritten(self):
        import inject_metrics

        roles = [{"achievements": [{"raw_text": "Led workshops", "car_quality_score": 4}]}]
        old = [{"raw_text": "Led workshops", "car_quality_score": 1, "suggested_rewrite": "x"}]
        result = inject_metrics.carry_over_audit_fields(roles, [{"achievements": old}])
        self.assertEqual(result, (0, 0, 0))
        self.assertEqual(roles[0]["achievements"][0], {"raw_text": "Led workshops", "car_quality_score": 4})


class BulletExtractionTests(unittest.TestCase):
    def test_wrapped_bullet_is_joined(self):
        import compile_brain

        text = "• Lead BA for compliance project. Legislation facilitates\ngreater access to accounts\nfor EU residents\n• Next bullet here ok"
        self.assertEqual(compile_brain.extract_bullet_blocks(text), [
            "Lead BA for compliance project. Legislation facilitates greater access to accounts for EU residents",
            "Next bullet here ok",
        ])

    def test_no_join_after_terminal_punctuation_or_blank_line(self):
        import compile_brain

        self.assertEqual(compile_brain.extract_bullet_blocks("• Completed the full report.\nlowercase line"),
                         ["Completed the full report."])
        self.assertEqual(compile_brain.extract_bullet_blocks("• Supported manager with a portfolio\n\nlowercase line"),
                         ["Supported manager with a portfolio"])

    def test_norm_folds_ampersand_and_matches_inject_metrics(self):
        import compile_brain
        import inject_metrics

        for a, b in [("Drafting and  finalisation", "drafting & finalisation"), ("R&D", "r and d")]:
            self.assertEqual(compile_brain._norm(a), compile_brain._norm(b))
            self.assertEqual(compile_brain._norm(a), inject_metrics._fold(a))


if __name__ == "__main__":
    unittest.main()
