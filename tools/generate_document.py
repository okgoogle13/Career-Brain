#!/usr/bin/env python3
"""
Phase 5 document generator for Career Brain (v2).

Clones a Golden Master Google Doc, selects and injects tailored content
from the Career Brain JSON engines, validates ATS compliance, and writes
a redacted run report.

Supports three document types:
  - resume: ATS-compliant resume with role/bullet selection
  - cover_letter: Structured cover letter with Rosetta Stone bridge
  - ksc: Key Selection Criteria responses using CAR methodology

Usage:
  python3 generate_document.py --type resume --target "Project Worker at Launch Housing"
  python3 generate_document.py --type cover_letter --target "Case Manager at cohealth" --employer-type nfp
  python3 generate_document.py --type ksc --target "Intake Worker" --criteria criteria.txt
  python3 generate_document.py --type resume --target "Project Worker" --dry-run
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Load .env from project root so GEMINI_API_KEY is available without manual export
_env_path = Path(__file__).parent.parent / ".env"
if _env_path.exists():
    for _line in _env_path.read_text().splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _, _v = _line.partition("=")
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

from lineage_guard import (
    audit as audit_engines,
    count_qc_occurrences,
    filter_engines,
    is_citable_leaf,
    lineage_sources,
    load_policy,
)
from content_engine import (
    DocumentType,
    EmployerType,
    GenerationConfig,
    SelectionTrace,
    apply_rosetta_stone,
    assign_bank_stories,
    build_ksc_response,
    extract_job_ad_keywords,
    generate_bridge_paragraph,
    generate_closing_paragraph,
    generate_professional_summary,
    has_history_disclosure,
    load_user_config,
    parse_criteria,
    score_ksc,
    select_all_bullets,
    select_bullets,
    select_narratives,
    select_roles,
    select_skills,
    validate_ksc_word_counts,
    MAX_RESUME_ROLES,
    MAX_BULLETS_PER_ROLE,
    MAX_RESUME_SKILLS,
    MAX_COVER_LETTER_EVIDENCE,
    MAX_KSC_CRITERIA,
    MAX_KSC_SUPPORT_BULLETS,
    SALUTATION_MAP,
)

BASE = Path(__file__).parent.parent  # project root
OUTPUT = BASE / "database"
DEFAULT_CONFIG = BASE / "config" / "doc_templates.json"
DEFAULT_USER_CONFIG = BASE / "config" / "user_config.json"
DEFAULT_REPORT = OUTPUT / "doc_generation_report.json"

HISTORY_FILE = "career_history_enriched.json"
NARRATIVES_FILE = "ksc_curated.json"
TAXONOMY_FILE = "skills_and_taxonomy.json"
# Hand-confirmed KSC stories (gitignored: personal disclosure). Optional.
ANSWER_BANK_PATH = BASE / "docs" / "voice" / "answer_bank.local.json"

DOC_LINK_TEMPLATE = "https://docs.google.com/document/d/{doc_id}/edit"
PLACEHOLDER_RE = re.compile(r"\{\{[A-Z0-9_]+\}\}")

# ──────────────────────────────────────────────────────────────────────
# v2 Placeholder Schemas
# ──────────────────────────────────────────────────────────────────────

PLACEHOLDER_SCHEMA_V2: dict[str, tuple[str, ...]] = {
    "resume": (
        # Contact (static)
        "{{CONTACT_NAME}}", "{{CONTACT_PHONE}}", "{{CONTACT_EMAIL}}", "{{CONTACT_LOCATION}}",
        # Summary
        "{{PROFESSIONAL_SUMMARY}}",
        # Skills
        *(f"{{{{SKILL_{i}}}}}" for i in range(1, MAX_RESUME_SKILLS + 1)),
        # Roles (up to 6 roles × 4 bullets + title/org/dates each)
        *(
            tag
            for r in range(1, MAX_RESUME_ROLES + 1)
            for tag in (
                f"{{{{ROLE_{r}_TITLE}}}}",
                f"{{{{ROLE_{r}_ORG}}}}",
                f"{{{{ROLE_{r}_DATES}}}}",
                *(f"{{{{ROLE_{r}_BULLET_{b}}}}}" for b in range(1, MAX_BULLETS_PER_ROLE + 1)),
            )
        ),
        # Education & Certs
        "{{EDUCATION_1}}", "{{EDUCATION_2}}",
        "{{CERT_1}}", "{{CERT_2}}", "{{CERT_3}}",
        # Legacy compatibility
        "{{TARGET_ROLE}}", "{{SUMMARY}}",
        *(f"{{{{BULLET_{i}}}}}" for i in range(1, 7)),
    ),
    "cover_letter": (
        # Contact (static)
        "{{CONTACT_NAME}}", "{{CONTACT_PHONE}}", "{{CONTACT_EMAIL}}", "{{CONTACT_LOCATION}}",
        # Employer
        "{{EMPLOYER_CONTACT_NAME}}", "{{EMPLOYER_ORG}}", "{{EMPLOYER_ADDRESS}}",
        "{{SALUTATION}}", "{{CURRENT_DATE}}",
        # Content paragraphs
        "{{HOOK_PARAGRAPH}}",
        "{{BRIDGE_PARAGRAPH}}",
        "{{EVIDENCE_PARAGRAPH_1}}", "{{EVIDENCE_PARAGRAPH_2}}",
        "{{CLOSING_PARAGRAPH}}",
        # Legacy compatibility
        "{{TARGET_ROLE}}", "{{SUMMARY}}",
        *(f"{{{{KSC_RESPONSE_{i}}}}}" for i in range(1, 4)),
    ),
    "ksc": (
        # Contact
        "{{CONTACT_NAME}}", "{{CONTACT_PHONE}}", "{{CONTACT_EMAIL}}", "{{CONTACT_LOCATION}}",
        "{{TARGET_ROLE}}", "{{EMPLOYER_ORG}}",
        # Criteria (up to 6)
        *(
            tag
            for c in range(1, MAX_KSC_CRITERIA + 1)
            for tag in (
                f"{{{{KSC_CRITERION_{c}_TEXT}}}}",
                f"{{{{KSC_{c}_CONTEXT}}}}",
                f"{{{{KSC_{c}_ACTION}}}}",
                f"{{{{KSC_{c}_RESULT}}}}",
                *(f"{{{{KSC_{c}_SUPPORT_BULLET_{b}}}}}" for b in range(1, MAX_KSC_SUPPORT_BULLETS + 1)),
            )
        ),
    ),
}

# ──────────────────────────────────────────────────────────────────────
# v1 backward compatibility — keep the old schema for tests
# ──────────────────────────────────────────────────────────────────────

RESUME_BULLET_COUNT = 6
COVER_LETTER_RESPONSE_COUNT = 3

PLACEHOLDER_SCHEMA = {
    "resume": (
        "{{TARGET_ROLE}}",
        "{{SUMMARY}}",
        *(f"{{{{BULLET_{i}}}}}" for i in range(1, RESUME_BULLET_COUNT + 1)),
    ),
    "cover_letter": (
        "{{TARGET_ROLE}}",
        "{{SUMMARY}}",
        *(f"{{{{KSC_RESPONSE_{i}}}}}" for i in range(1, COVER_LETTER_RESPONSE_COUNT + 1)),
    ),
}

logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger("generate_document")


class DocumentGenerationError(RuntimeError):
    """Raised when Phase 5 cannot safely generate a document."""


# ──────────────────────────────────────────────────────────────────────
# JSON Loading
# ──────────────────────────────────────────────────────────────────────

def load_json(path: Path, *, required: bool = True) -> dict[str, Any]:
    if not path.exists():
        if required:
            raise DocumentGenerationError(f"Required JSON file missing: {path}")
        return {}
    try:
        with path.open(encoding="utf-8") as handle:
            data = json.load(handle)
    except json.JSONDecodeError as exc:
        raise DocumentGenerationError(f"Invalid JSON in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise DocumentGenerationError(f"Expected object at top level of {path}")
    return data


def _application_id(value: str) -> str:
    """Lowercase an application ID and reject anything unsafe as a file name."""
    value = value.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", value):
        raise argparse.ArgumentTypeError("use letters, digits, '-' and '_' only")
    return value


def _ledger_path(application_id: str, dry_run: bool) -> Path:
    root = BASE / load_policy()["story_rules"]["application_scope"]["ledger_root"]
    return root / ("dry" if dry_run else "live") / f"{application_id}.json"


def load_source_data(output_dir: Path) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    history = load_json(output_dir / HISTORY_FILE)
    narratives = load_json(output_dir / NARRATIVES_FILE)
    taxonomy = load_json(output_dir / TAXONOMY_FILE, required=False)
    return history, narratives, taxonomy


def load_template_config(path: Path) -> dict[str, Any]:
    config = load_json(path)
    if not config:
        raise DocumentGenerationError(f"Template config is empty: {path}")
    return config


def load_ats_rules() -> dict[str, Any]:
    path = BASE / "config" / "ats_rules.json"
    try:
        return load_json(path, required=False)
    except Exception as exc:
        log.warning(f"Failed to load ats_rules.json: {exc}")
        return {}



# ──────────────────────────────────────────────────────────────────────
# Template Resolution
# ──────────────────────────────────────────────────────────────────────

def resolve_template_doc_id(
    config: dict[str, Any],
    template: str,
    template_variant: str | None = None,
    *,
    allow_placeholder: bool = False,
) -> str:
    entry = config.get(template)
    if entry is None:
        raise DocumentGenerationError(f"No template config found for '{template}'")

    if isinstance(entry, str):
        doc_id = entry
    elif isinstance(entry, dict):
        if template_variant:
            variants = entry.get("variants", {})
            variant = variants.get(template_variant)
            if isinstance(variant, str):
                doc_id = variant
            elif isinstance(variant, dict):
                doc_id = variant.get("template_doc_id", "")
            else:
                raise DocumentGenerationError(
                    f"No variant '{template_variant}' found for '{template}'"
                )
        else:
            doc_id = entry.get("template_doc_id", "")
    else:
        raise DocumentGenerationError(f"Invalid template config for '{template}'")

    if not doc_id or ("REPLACE_WITH" in doc_id and not allow_placeholder):
        raise DocumentGenerationError(
            f"Google Doc ID is not configured for '{template}'"
        )
    return doc_id


# ──────────────────────────────────────────────────────────────────────
# Text Helpers
# ──────────────────────────────────────────────────────────────────────

def _clean_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    # Strip leading bullet characters
    text = re.sub(r"^[•\-\*▪◦‣➤►→]\s*", "", text)
    # Strip first-person pronouns and common weak openers
    text = re.sub(r"^(I\s+)?(am\s+|have\s+|will\s+)?(completed|working|conducted|conduct|delivered|managed)\s+", lambda m: m.group(3).capitalize() + " ", text, flags=re.IGNORECASE)
    text = re.sub(r"^I\s+([a-z])", lambda m: m.group(1).upper(), text, flags=re.IGNORECASE)
    return text.strip()


def _format_date_range(start: str | None, end: str | None) -> str:
    """Format start/end dates into a display range (MMM YYYY)."""
    def parse_date(d: str | None) -> str:
        if not d: return "Unknown"
        d = d.strip()
        if not d or d.lower() in ("unknown", "present", "current", "ongoing"):
            return "Present" if d.lower() in ("present", "current", "ongoing") else "Unknown"
        # Match Month Year
        m = re.search(r'(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*[\s-]*(\d{4})', d, re.IGNORECASE)
        if m:
            return f"{m.group(1).capitalize()} {m.group(2)}"
        # Match MM/YYYY
        m2 = re.search(r'(\d{1,2})[/\-](\d{4})', d)
        if m2:
            months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
            try:
                month_idx = int(m2.group(1)) - 1
                if 0 <= month_idx < 12:
                    return f"{months[month_idx]} {m2.group(2)}"
            except ValueError:
                pass
        return d # Fallback
        
    s = parse_date(start)
    e = parse_date(end)
    return f"{s} – {e}"


# ──────────────────────────────────────────────────────────────────────
# v1 Compatibility Functions (kept for existing tests)
# ──────────────────────────────────────────────────────────────────────

def _candidate_bullets(history: dict[str, Any]) -> list[str]:
    bullets: list[str] = []
    for role in history.get("roles", []):
        for achievement in role.get("achievements", []):
            if not is_citable_leaf(achievement, role, require_lineage="source_lineage" in achievement):
                continue
            text = _clean_text(
                achievement.get("raw_text")
                or achievement.get("text")
                or achievement.get("achievement")
            )
            if text and not has_history_disclosure(text):
                bullets.append(text)
    return bullets


def _ranked_narratives(narratives: dict[str, Any]) -> list[dict[str, Any]]:
    """Order eligible non-empty narratives by tier, quality score, then length."""
    indexed = []
    for index, narrative in enumerate(narratives.get("narratives", [])):
        if not is_citable_leaf(narrative, require_lineage="source_lineage" in narrative):
            continue
        text = _clean_text(narrative.get("full_text"))
        if not text:
            continue
        tier = narrative.get("quality_tier", 99)
        try:
            tier_value = int(tier)
        except (TypeError, ValueError):
            tier_value = 99
        quality_score = narrative.get("quality_score", 0)
        word_count = narrative.get("word_count", 0)
        indexed.append((tier_value, -int(quality_score or 0), -int(word_count or 0), index, narrative))
    indexed.sort(key=lambda item: item[:4])
    return [item[-1] for item in indexed]


def _candidate_narratives(narratives: dict[str, Any]) -> list[str]:
    return [_clean_text(n.get("full_text")) for n in _ranked_narratives(narratives)]


def _derive_summary(
    target_role: str,
    history: dict[str, Any],
    narratives: dict[str, Any],
    taxonomy: dict[str, Any] | None = None,
) -> str:
    tags: dict[str, int] = {}
    for role in history.get("roles", []):
        for achievement in role.get("achievements", []):
            if not is_citable_leaf(achievement, role, require_lineage="source_lineage" in achievement):
                continue
            for tag in achievement.get("domain_tags", []):
                if isinstance(tag, str) and tag:
                    tags[tag] = tags.get(tag, 0) + 1

    top_tags = [tag.replace("_", " ") for tag, _ in sorted(tags.items(), key=lambda item: (-item[1], item[0]))[:3]]
    if top_tags:
        return f"Targeting {target_role} roles with evidence across {', '.join(top_tags)}."

    if _candidate_bullets(history):
        return f"Targeting {target_role} roles with selected achievements from the Career Brain evidence base."

    if _candidate_narratives(narratives):
        return f"Targeting {target_role} roles with curated career evidence and selection criteria examples."

    if taxonomy and taxonomy:
        return f"Targeting {target_role} roles with a structured skills taxonomy and career evidence base."

    return ""


def _count_stats(values: dict[str, str]) -> dict[str, int]:
    filled = sum(1 for value in values.values() if value)
    blank = sum(1 for value in values.values() if not value)
    return {
        "total": len(values),
        "filled": filled,
        "blank": blank,
    }


def build_placeholder_values(
    *,
    template: str,
    target_role: str,
    history: dict[str, Any],
    narratives: dict[str, Any],
    taxonomy: dict[str, Any] | None = None,
    summary: str | None = None,
    require_summary: bool = False,
) -> tuple[dict[str, str], dict[str, int]]:
    """v1 placeholder builder — kept for backward compatibility and existing tests."""
    if template not in PLACEHOLDER_SCHEMA:
        raise DocumentGenerationError(f"Unsupported template: {template}")
    if require_summary and not _clean_text(summary):
        raise DocumentGenerationError("Required placeholder data missing: {{SUMMARY}}")

    values = {placeholder: "" for placeholder in PLACEHOLDER_SCHEMA[template]}
    values["{{TARGET_ROLE}}"] = _clean_text(target_role)
    values["{{SUMMARY}}"] = _clean_text(summary) or _derive_summary(
        target_role=values["{{TARGET_ROLE}}"],
        history=history,
        narratives=narratives,
        taxonomy=taxonomy,
    )

    if template == "resume":
        for index, bullet in enumerate(_candidate_bullets(history)[:RESUME_BULLET_COUNT], start=1):
            values[f"{{{{BULLET_{index}}}}}"] = bullet
    elif template == "cover_letter":
        for index, response in enumerate(_candidate_narratives(narratives)[:COVER_LETTER_RESPONSE_COUNT], start=1):
            values[f"{{{{KSC_RESPONSE_{index}}}}}"] = response

    missing_required = [
        placeholder
        for placeholder in ("{{TARGET_ROLE}}", "{{SUMMARY}}")
        if not values.get(placeholder)
    ]
    if template == "resume" and not values.get("{{BULLET_1}}"):
        missing_required.append("{{BULLET_1}}")
    if template == "cover_letter" and not values.get("{{KSC_RESPONSE_1}}"):
        missing_required.append("{{KSC_RESPONSE_1}}")
    if missing_required:
        missing = ", ".join(sorted(set(missing_required)))
        raise DocumentGenerationError(f"Required placeholder data missing: {missing}")

    return values, _count_stats(values)


# ──────────────────────────────────────────────────────────────────────
# v2 Placeholder Builder
# ──────────────────────────────────────────────────────────────────────

# Sentinel carries no alphabetic characters, so the \b-anchored substitution
# patterns below cannot reach inside a masked span.
_MASK_TEMPLATE = "\x00{}\x00"


def _collect_proper_nouns(
    values: dict[str, str],
    terminology: dict[str, Any],
) -> list[str]:
    """Proper-noun phrases that must survive Australian terminology substitution.

    Two sources: the static seed in ``ats_rules.json`` and the organisation
    names for this run (``*_ORG`` placeholders). The employer org arrives at
    runtime via ``--target``, so a static config list alone cannot cover it.

    Deliberately narrow. Role titles are NOT protected: a title containing a
    mapped word should still be Australianised inside prose. Anything else that
    must be preserved goes in ``terminology.proper_noun_exceptions``.
    """
    phrases: set[str] = set(terminology.get("proper_noun_exceptions", []))

    for ph, text in values.items():
        if text and ph.endswith("_ORG}}"):
            phrases.add(text.strip())

    # Longest first, so "Australian Labor Party" masks before "Labor".
    return sorted((p for p in phrases if p), key=len, reverse=True)


def _mask_proper_nouns(
    text: str, phrases: list[str],
) -> tuple[str, dict[str, str]]:
    """Replace each proper-noun phrase with a sentinel. Returns (masked, restore_map)."""
    restore: dict[str, str] = {}
    for idx, phrase in enumerate(phrases):
        # Case-insensitive: the substitution loop is IGNORECASE, so a lowercase
        # occurrence of a masked phrase would otherwise still be rewritten.
        pattern = re.compile(r'\b' + re.escape(phrase) + r'\b', re.IGNORECASE)

        def _sub(match, idx=idx):
            sentinel = _MASK_TEMPLATE.format(f"{idx}_{len(restore)}")
            restore[sentinel] = match.group(0)
            return sentinel

        text = pattern.sub(_sub, text)
    return text, restore


def build_placeholder_values_v2(
    *,
    config: GenerationConfig,
    history: dict[str, Any],
    narratives: dict[str, Any],
    taxonomy: dict[str, Any],
    user_config: dict[str, Any],
    trace: SelectionTrace | None = None,
) -> tuple[dict[str, str], dict[str, int], list[str]]:
    """Build all placeholder values for the given document type.

    Returns ``(values, stats, warnings)``. Selected sources are recorded in ``trace``.
    """
    doc_type = config.doc_type.value
    if doc_type not in PLACEHOLDER_SCHEMA_V2:
        raise DocumentGenerationError(f"Unsupported document type: {doc_type}")

    values = {ph: "" for ph in PLACEHOLDER_SCHEMA_V2[doc_type]}
    warnings: list[str] = []

    # ── Static contact info ──
    contact = user_config.get("contact", {})
    values["{{CONTACT_NAME}}"] = _clean_text(contact.get("name", ""))
    values["{{CONTACT_PHONE}}"] = _clean_text(contact.get("phone", ""))
    values["{{CONTACT_EMAIL}}"] = _clean_text(contact.get("email", ""))
    values["{{CONTACT_LOCATION}}"] = _clean_text(contact.get("location", ""))

    if not values.get("{{CONTACT_NAME}}"):
        warnings.append("contact_name_missing")

    # ── Target role ──
    target = _clean_text(config.target_role)
    if "{{TARGET_ROLE}}" in values:
        values["{{TARGET_ROLE}}"] = target

    # ── Extract keyword scores from job ad ──
    keyword_bank = taxonomy.get("keyword_bank", {})
    keyword_scores = extract_job_ad_keywords(
        config.job_ad_text or "", keyword_bank,
    )

    rosetta_stone = taxonomy.get("rosetta_stone", {})

    # ── Type-specific content ──
    if doc_type == "resume":
        _build_resume_values(
            values, warnings, config, history, narratives, taxonomy,
            keyword_scores, rosetta_stone, user_config, trace,
        )
    elif doc_type == "cover_letter":
        _build_cover_letter_values(
            values, warnings, config, history, narratives, taxonomy,
            keyword_scores, rosetta_stone, trace,
        )
    elif doc_type == "ksc":
        _build_ksc_values(
            values, warnings, config, history, narratives,
            keyword_scores, rosetta_stone, trace,
        )

    # ── Post-processing: Australian Terminology (BS-6.1) + Australian spelling ──
    # Both are explicit word maps applied case-preservingly. Spelling is the ONLY
    # voice rule that auto-rewrites; banned/review/overclaim phrases are warn-only
    # (see validate_document_structure). See docs/voice/voice-authenticity-profile.md.
    ats_rules = load_ats_rules()
    terminology = ats_rules.get("terminology", {})
    au_mappings = {
        **terminology.get("australian_mappings", {}),
        **terminology.get("australian_spelling", {}),
    }
    if au_mappings:
        # Keys whose values are proper nouns — must never be auto-rewritten
        _PROPER_NOUN_SUFFIXES = (
            "_ORG}}", "_TITLE}}", "_DATES}}", "_NAME}}",
            "_CONTACT_NAME}}", "_ADDRESS}}",
        )
        # BS-7.3/7.4: those same proper nouns also appear INLINE in generated prose
        # ({{HOOK_PARAGRAPH}}, {{EVIDENCE_PARAGRAPH_n}}, KSC _CONTEXT/_ACTION/_RESULT),
        # where the suffix skip above cannot see them. Mask them before substituting.
        protected = _collect_proper_nouns(values, terminology)
        for ph, text in values.items():
            if not text:
                continue
            # Skip proper-noun fields — employer names, titles, dates must not be rewritten
            if any(ph.endswith(sfx) for sfx in _PROPER_NOUN_SUFFIXES):
                continue
            text, restore = _mask_proper_nouns(text, protected)
            # Perform whole-word, case-insensitive substitution
            for eng_term, au_term in au_mappings.items():
                def preserve_case_replace(match, au_term=au_term):
                    original = match.group(0)
                    if original.isupper():
                        return au_term.upper()
                    if original[0].isupper():
                        return au_term[0].upper() + au_term[1:]
                    return au_term
                pattern = re.compile(r'\b' + re.escape(eng_term) + r'\b', re.IGNORECASE)
                text = pattern.sub(preserve_case_replace, text)
            for sentinel, original in restore.items():
                text = text.replace(sentinel, original)
            values[ph] = text

    # KSC responses are scanned per criterion in _build_ksc_values().
    if doc_type != "ksc":
        skip = {"{{TARGET_ROLE}}", "{{EMPLOYER_ORG}}"}
        prose = [t for ph, t in values.items() if t and ph not in skip and not ph.startswith("{{CONTACT_")]
        # Separate fields so a phrase cannot match across two placeholders.
        warnings.extend(scan_voice_phrases(" | ".join(prose), ats_rules, pd_text=config.job_ad_text))

    return values, _count_stats(values), warnings



def _build_resume_values(
    values: dict[str, str],
    warnings: list[str],
    config: GenerationConfig,
    history: dict[str, Any],
    narratives: dict[str, Any],
    taxonomy: dict[str, Any],
    keyword_scores: dict[str, float],
    rosetta_stone: dict[str, dict[str, Any]],
    user_config: dict[str, Any],
    trace: SelectionTrace | None = None,
) -> None:
    """Populate resume placeholder values."""
    # Professional summary (keep role and summary inputs unchanged on filtered history)
    selected_roles = select_roles(history, config.target_role, keyword_scores)
    summary = generate_professional_summary(
        config, selected_roles, keyword_scores, rosetta_stone,
    )
    values["{{PROFESSIONAL_SUMMARY}}"] = summary
    values["{{SUMMARY}}"] = summary  # Legacy compat

    # Eligible citable original IDs in history for mixed-source skill attribution
    citable_hist_sources = {
        s
        for role in history.get("roles", [])
        for ach in role.get("achievements", [])
        if is_citable_leaf(ach, role)
        for s in lineage_sources(ach)
    }

    # Skills
    skills = select_skills(
        taxonomy,
        keyword_scores,
        trace=trace,
        eligible_evidence_sources=citable_hist_sources,
    )
    for idx, skill in enumerate(skills[:MAX_RESUME_SKILLS], start=1):
        values[f"{{{{SKILL_{idx}}}}}"] = skill

    # Roles and bullets
    for role_idx, role in enumerate(selected_roles[:MAX_RESUME_ROLES], start=1):
        values[f"{{{{ROLE_{role_idx}_TITLE}}}}"] = _clean_text(role.get("role", ""))
        values[f"{{{{ROLE_{role_idx}_ORG}}}}"] = _clean_text(role.get("company", ""))
        values[f"{{{{ROLE_{role_idx}_DATES}}}}"] = _format_date_range(
            role.get("start_date"), role.get("end_date"),
        )
        bullets = select_bullets(role, keyword_scores, trace=trace)
        for b_idx, bullet in enumerate(bullets[:MAX_BULLETS_PER_ROLE], start=1):
            if config.rosetta:
                bullet = apply_rosetta_stone(bullet, rosetta_stone)
            values[f"{{{{ROLE_{role_idx}_BULLET_{b_idx}}}}}"] = _clean_text(bullet)

    # Legacy flat bullets (hardcoded 6 to decouple from v1 constants)
    flat_bullets = select_all_bullets(history, keyword_scores, max_total=6, trace=trace)
    for idx, bullet in enumerate(flat_bullets, start=1):
        if config.rosetta:
            bullet = apply_rosetta_stone(bullet, rosetta_stone)
        values[f"{{{{BULLET_{idx}}}}}"] = _clean_text(bullet)


    # Education & Certs
    education = user_config.get("education", [])
    for idx, edu in enumerate(education[:2], start=1):
        values[f"{{{{EDUCATION_{idx}}}}}"] = _clean_text(edu)

    certs = user_config.get("certifications", [])
    for idx, cert in enumerate(certs[:3], start=1):
        values[f"{{{{CERT_{idx}}}}}"] = _clean_text(cert)

    if not selected_roles:
        warnings.append("no_roles_selected")
    if not flat_bullets:
        warnings.append("no_bullets_available")


def _build_cover_letter_values(
    values: dict[str, str],
    warnings: list[str],
    config: GenerationConfig,
    history: dict[str, Any],
    narratives: dict[str, Any],
    taxonomy: dict[str, Any],
    keyword_scores: dict[str, float],
    rosetta_stone: dict[str, dict[str, Any]],
    trace: SelectionTrace | None = None,
) -> None:
    """Populate cover letter placeholder values."""
    all_narratives = narratives.get("narratives", [])

    # Employer info
    target = _clean_text(config.target_role)
    # Try to extract org name from "Role at Org" pattern
    org_name = ""
    if " at " in target:
        org_name = target.split(" at ", 1)[1].strip()
    values["{{EMPLOYER_ORG}}"] = org_name
    values["{{EMPLOYER_CONTACT_NAME}}"] = ""
    values["{{EMPLOYER_ADDRESS}}"] = ""
    values["{{SALUTATION}}"] = SALUTATION_MAP.get(
        config.employer_type, "Hiring Manager"
    )
    values["{{CURRENT_DATE}}"] = datetime.now(timezone.utc).strftime("%-d %B %Y")
    values["{{TARGET_ROLE}}"] = target

    # Hook paragraph: use eligible narratives if present; otherwise derive from eligible career history
    # rather than falling back to unvetted curated narratives.
    hooks = select_narratives(
        all_narratives, narrative_types=["hook"], max_count=1,
    )
    used: list[dict[str, Any]] = list(hooks)
    if hooks:
        values["{{HOOK_PARAGRAPH}}"] = _clean_text(hooks[0].get("full_text", ""))
    else:
        pivots = select_narratives(
            all_narratives, narrative_types=["pivot", "hook"], max_count=1,
        )
        used.extend(pivots)
        if pivots:
            values["{{HOOK_PARAGRAPH}}"] = _clean_text(pivots[0].get("full_text", ""))
            warnings.append("no_hook_narrative_used_pivot_fallback")
        else:
            selected_roles = select_roles(history, config.target_role, keyword_scores)
            if selected_roles:
                values["{{HOOK_PARAGRAPH}}"] = generate_professional_summary(
                    config, selected_roles, keyword_scores, rosetta_stone,
                )
            warnings.append("no_hook_or_pivot_narrative_available")

    # Bridge paragraph (Rosetta Stone)
    bridge = generate_bridge_paragraph(rosetta_stone, keyword_scores)
    values["{{BRIDGE_PARAGRAPH}}"] = bridge

    # Evidence paragraphs: eligible narratives if any, else eligible career-history achievements
    # or eligible answer-bank stories — never unvetted curated narratives or needs_review leaves.
    evidence = select_narratives(
        all_narratives,
        narrative_types=["STAR", "CAR"],
        max_count=MAX_COVER_LETTER_EVIDENCE,
    )
    used.extend(evidence)
    if evidence:
        for idx, narrative in enumerate(evidence, start=1):
            values[f"{{{{EVIDENCE_PARAGRAPH_{idx}}}}}"] = _clean_text(
                narrative.get("full_text", ""),
            )
    else:
        cl_bullets = select_all_bullets(
            history, keyword_scores, max_total=MAX_COVER_LETTER_EVIDENCE, trace=trace,
        )
        for idx, bullet in enumerate(cl_bullets, start=1):
            if config.rosetta:
                bullet = apply_rosetta_stone(bullet, rosetta_stone)
            values[f"{{{{EVIDENCE_PARAGRAPH_{idx}}}}}"] = _clean_text(bullet)

    # Closing paragraph
    closing = generate_closing_paragraph(config, keyword_scores)
    values["{{CLOSING_PARAGRAPH}}"] = closing

    # Legacy summary
    values["{{SUMMARY}}"] = values.get("{{HOOK_PARAGRAPH}}", "")

    # Legacy KSC_RESPONSE placeholders: eligible narratives only, else eligible flat bullets
    tiered = _ranked_narratives(narratives)[:COVER_LETTER_RESPONSE_COUNT]
    used.extend(tiered)
    if tiered:
        for idx, narrative in enumerate(tiered, start=1):
            values[f"{{{{KSC_RESPONSE_{idx}}}}}"] = _clean_text(narrative.get("full_text"))
    else:
        legacy_bullets = select_all_bullets(
            history, keyword_scores, max_total=COVER_LETTER_RESPONSE_COUNT, trace=trace,
        )
        for idx, bullet in enumerate(legacy_bullets, start=1):
            values[f"{{{{KSC_RESPONSE_{idx}}}}}"] = _clean_text(bullet)

    if trace is not None:
        for narrative in used:
            trace.add_narrative(narrative)

    if not values.get("{{HOOK_PARAGRAPH}}"):
        warnings.append("hook_paragraph_empty")


def _build_ksc_values(
    values: dict[str, str],
    warnings: list[str],
    config: GenerationConfig,
    history: dict[str, Any],
    narratives: dict[str, Any],
    keyword_scores: dict[str, float],
    rosetta_stone: dict[str, dict[str, Any]],
    trace: SelectionTrace | None = None,
) -> None:
    """Populate KSC placeholder values."""
    target = _clean_text(config.target_role)
    values["{{TARGET_ROLE}}"] = target

    # Extract org name
    org_name = ""
    if " at " in target:
        org_name = target.split(" at ", 1)[1].strip()
    values["{{EMPLOYER_ORG}}"] = org_name

    # Parse criteria
    criteria_list = []
    if config.criteria_text:
        criteria_list = parse_criteria("\n".join(config.criteria_text), max_criteria=None)

    if not criteria_list:
        warnings.append("no_criteria_provided_or_parsed")
        return

    max_slots = max(1, config.max_ksc_criteria)
    if len(criteria_list) > max_slots:
        warnings.append(
            f"ksc_criteria_truncated: {len(criteria_list)} criteria parsed, template has "
            f"{max_slots} slots; criteria {max_slots + 1}-{len(criteria_list)} not rendered"
        )

    all_narratives = narratives.get("narratives", [])
    answer_bank_stories = load_json(ANSWER_BANK_PATH, required=False).get("stories", [])
    conflict_ids = set(load_policy()["story_rules"]["status_conflict_ids"])
    for bank_entry in answer_bank_stories:
        sid = str(bank_entry.get("id") or "")
        if sid in conflict_ids:
            warnings.append(f"story_status_conflict:{sid}")

    bank_picks = assign_bank_stories(
        [c.get("criterion_text", "") for c in criteria_list[:max_slots]],
        answer_bank_stories,
        trace,
        target_role=target,
        job_ad_text=config.job_ad_text or "",
        application_story_ids=config.application_story_ids,
    )
    used_narratives: set[int] = set()

    for c_idx, criterion in enumerate(criteria_list[:max_slots], start=1):
        values[f"{{{{KSC_CRITERION_{c_idx}_TEXT}}}}"] = criterion.get("criterion_text", "")

        # Build CAR response
        response = build_ksc_response(
            criterion, all_narratives, history, rosetta_stone, used_narratives,
            bank_picks[c_idx - 1], use_llm=not config.dry_run, trace=trace,
        )
        # Advisory only. Reason codes, never flag text: flags can hold personal detail.
        story = bank_picks[c_idx - 1]
        if story is not None:
            if story.get("flags"):
                warnings.append(f"criterion_{c_idx}_story_guard:{story.get('id')}:has_flags")
            if story.get("id") in conflict_ids:
                warnings.append(f"criterion_{c_idx}_story_guard:{story.get('id')}:status_conflict")
        elif response.get("context"):
            warnings.append(f"criterion_{c_idx}_unvetted_narrative")
        if not response.pop("llm_used"):
            warnings.append(f"criterion_{c_idx}_llm_not_used")

        values[f"{{{{KSC_{c_idx}_CONTEXT}}}}"] = response.get("context", "")
        values[f"{{{{KSC_{c_idx}_ACTION}}}}"] = response.get("action", "")
        values[f"{{{{KSC_{c_idx}_RESULT}}}}"] = response.get("result", "")

        for b_idx in range(1, MAX_KSC_SUPPORT_BULLETS + 1):
            bullet = response.get(f"support_bullet_{b_idx}", "")
            values[f"{{{{KSC_{c_idx}_SUPPORT_BULLET_{b_idx}}}}}"] = bullet

        # Validate word counts
        wc_warnings = validate_ksc_word_counts(response)
        for w in wc_warnings:
            warnings.append(f"criterion_{c_idx}_{w}")

        # ATS coverage + panel rubric (warn-only), then voice on the response alone,
        # exempting review_phrases mirrored verbatim from the criterion/PD text.
        criterion_text = criterion.get("criterion_text", "")
        rubric = score_ksc(criterion_text, response, target_role=target)
        for w in rubric["warnings"]:
            warnings.append(f"criterion_{c_idx}_{w}")
        response_text = " ".join(str(v) for v in response.values() if v)
        for w in scan_voice_phrases(response_text, pd_text=criterion_text):
            warnings.append(f"criterion_{c_idx}_{w}")


# ──────────────────────────────────────────────────────────────────────
# Google Docs API Operations
# ──────────────────────────────────────────────────────────────────────

def make_replace_requests(values: dict[str, str]) -> list[dict[str, Any]]:
    requests = []
    for placeholder, replacement in sorted(values.items()):
        requests.append(
            {
                "replaceAllText": {
                    "containsText": {
                        "text": placeholder,
                        "matchCase": True,
                    },
                    "replaceText": replacement,
                }
            }
        )
    return requests


def prune_empty_sections_requests(
    document: dict[str, Any],
    values: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Build descending deleteContentRange requests to hide empty sections/lines at render time.

    Removes:
    - Paragraph lines left empty or carrying only a bare bullet glyph ("-") after
      placeholder replacement.
    - Section headings (HEADING_1 / HEADING_2) whose body paragraphs are all empty
      (e.g. SKILLS, EDUCATION, CERTIFICATIONS, or unused role/criterion slots).
    Never deletes the final trailing newline of the Google Doc body.
    """
    content = document.get("body", {}).get("content", [])
    if not content:
        return []

    doc_end = content[-1].get("endIndex", 1)
    paras: list[dict[str, Any]] = []
    for elem in content:
        para = elem.get("paragraph")
        if not para:
            continue
        start = elem.get("startIndex")
        end = elem.get("endIndex")
        if start is None or end is None:
            continue
        raw = "".join(
            r.get("textRun", {}).get("content", "")
            for r in para.get("elements", [])
        )
        style = para.get("paragraphStyle", {}).get("namedStyleType", "NORMAL_TEXT")
        stripped = raw.strip()
        is_empty_bullet = stripped in ("-", "•", "*")
        is_empty_comma_list = bool(stripped) and all(c in ", " for c in stripped)
        is_blank = stripped == "" or is_empty_bullet or is_empty_comma_list
        clean_raw = raw
        if not is_blank and "," in raw:
            # Collapse empty comma slots from inline skills ("Skill 1, Skill 2, , , ")
            collapsed = re.sub(r"(?:,\s*){2,}", ", ", stripped).strip(", ")
            if collapsed and collapsed != stripped:
                clean_raw = collapsed + ("\n" if raw.endswith("\n") else "")
        paras.append({
            "start": start,
            "end": end,
            "style": style,
            "raw": raw,
            "clean_raw": clean_raw,
            "stripped": stripped,
            "is_blank": is_blank,
        })

    delete_indices: set[int] = set()
    for idx, p in enumerate(paras):
        if p["is_blank"]:
            delete_indices.add(idx)

    # Check HEADING_2 subsections first (roles / criteria), then HEADING_1 sections
    for heading_level, stop_styles in (
        ("HEADING_2", {"HEADING_1", "HEADING_2"}),
        ("HEADING_1", {"HEADING_1"}),
    ):
        for idx, p in enumerate(paras):
            if p["style"] != heading_level:
                continue
            children = []
            j = idx + 1
            while j < len(paras) and paras[j]["style"] not in stop_styles:
                children.append(j)
                j += 1
            if not children or all(c in delete_indices for c in children):
                delete_indices.add(idx)

    # Merge contiguous delete ranges and clamp before doc_end - 1 (Docs forbids deleting final \n)
    ranges: list[tuple[int, int]] = []
    for idx in sorted(delete_indices):
        s, e = paras[idx]["start"], min(paras[idx]["end"], doc_end - 1)
        if s >= e:
            continue
        if ranges and ranges[-1][1] == s:
            ranges[-1] = (ranges[-1][0], e)
        else:
            ranges.append((s, e))

    # Build requests in strictly descending index order so offsets stay valid
    ops: list[tuple[int, dict[str, Any]]] = []
    for s, e in ranges:
        ops.append((s, {"deleteContentRange": {"range": {"startIndex": s, "endIndex": e}}}))
    for idx, p in enumerate(paras):
        if idx in delete_indices or p["clean_raw"] == p["raw"]:
            continue
        # Trim trailing empty comma separators at the end of a partially-filled inline skills line
        prefix_len = len(p["clean_raw"].rstrip("\n"))
        raw_no_nl = p["raw"].rstrip("\n")
        if raw_no_nl.startswith(p["clean_raw"].rstrip("\n")) and len(raw_no_nl) > prefix_len:
            del_start = p["start"] + prefix_len
            del_end = p["start"] + len(raw_no_nl)
            if del_start < del_end <= doc_end - 1:
                ops.append((
                    del_start,
                    {"deleteContentRange": {"range": {"startIndex": del_start, "endIndex": del_end}}},
                ))

    ops.sort(key=lambda item: -item[0])
    return [req for _, req in ops]


def find_unresolved_placeholders(text: str) -> list[str]:
    return sorted(set(PLACEHOLDER_RE.findall(text or "")))


def _extract_document_text(document: dict[str, Any]) -> str:
    parts: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            text_run = node.get("textRun")
            if isinstance(text_run, dict):
                content = text_run.get("content")
                if isinstance(content, str):
                    parts.append(content)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(document.get("body", {}).get("content", []))
    for header in document.get("headers", {}).values():
        walk(header.get("content", []))
    for footer in document.get("footers", {}).values():
        walk(footer.get("content", []))
    for footnote in document.get("footnotes", {}).values():
        walk(footnote.get("content", []))

    return "".join(parts)


def validate_document_structure(document: dict[str, Any]) -> list[str]:
    """Check word counts, section presence, and ATS compliance post-generation."""
    warnings: list[str] = []
    text = _extract_document_text(document)
    total_words = len(text.split())

    if total_words < 100:
        warnings.append("document_too_short")
    if total_words > 3000:
        warnings.append("document_too_long")

    # Check for ATS-breaking patterns based on centralized rules
    ats_rules = load_ats_rules()
    struct_rules = ats_rules.get("structure", {})
    allow_inline = struct_rules.get("allow_inline_objects", False)

    if not allow_inline and document.get("inlineObjects"):
        warnings.append("inline_objects_detected_ats_risk")

    # Check for forbidden characters in generated text
    vocab_rules = ats_rules.get("vocabulary", {})
    forbidden_chars = vocab_rules.get("forbidden_characters", [])
    for char in forbidden_chars:
        if char in text:
            warnings.append(f"forbidden_character_detected_ats_risk: '{char}'")
    for lo, hi in vocab_rules.get("forbidden_char_ranges", []):
        for char in sorted({c for c in text if int(lo, 16) <= ord(c) <= int(hi, 16)}):
            warnings.append(f"forbidden_character_detected_ats_risk: 'U+{ord(char):04X}'")

    warnings.extend(scan_voice_phrases(text, ats_rules))

    return warnings


# Warn-only voice classes. Each maps a config key to a warning prefix. Nothing here
# ever rewrites text: banned phrases need an author's replacement, and overclaim terms
# legitimately appear when quoting a position description, so a human resolves every hit.
VOICE_PHRASE_CLASSES = (
    ("banned_phrases", "banned_phrase_detected"),
    ("review_phrases", "review_phrase_flagged"),
    ("overclaim_terms", "overclaim_term_flagged"),
)


# Deliberate keeps are marked [[VOICE_REVIEW: ...]], mirroring the existing
# [[NEEDS_REVIEW: ...]] convention. Marked spans are removed before matching, so an
# author-approved phrase stops warning. The honoured count is reported so an override
# stays visible in the run report rather than silently suppressing a check.
VOICE_REVIEW_MARKER = re.compile(r'\[\[VOICE_REVIEW:.*?\]\]', re.IGNORECASE | re.DOTALL)


def scan_voice_phrases(
    text: str,
    ats_rules: dict[str, Any] | None = None,
    *,
    pd_text: str | None = None,
) -> list[str]:
    """Flag corporate slop, context-dependent filler, and over-claimed credentials.

    Warn-only by design; see docs/voice/voice-authenticity-profile.md. Matching is
    whole-word and case-insensitive, so "dynamic" does not fire on "group dynamics".
    Wrapping text in [[VOICE_REVIEW: ...]] exempts it from every voice class.
    When ``pd_text`` is supplied, ``review_phrases`` that appear verbatim in the
    criterion/PD are exempted so ATS keyword mirroring does not trigger false
    positives (banned_phrases and overclaim_terms are never auto-exempted).
    """
    if ats_rules is None:
        ats_rules = load_ats_rules()
    vocab_rules = ats_rules.get("vocabulary", {})

    scanned, overrides = VOICE_REVIEW_MARKER.subn(" ", text)

    warnings: list[str] = []
    for config_key, prefix in VOICE_PHRASE_CLASSES:
        for phrase in vocab_rules.get(config_key, []):
            pattern = re.compile(r'\b' + re.escape(phrase) + r'\b', re.IGNORECASE)
            if pattern.search(scanned):
                if config_key == "review_phrases" and pd_text and pattern.search(pd_text):
                    continue
                warnings.append(f"{prefix}: '{phrase}'")
    if overrides:
        warnings.append(f"voice_review_override_honoured: {overrides}")
    return warnings




def build_google_services() -> tuple[Any, Any]:
    try:
        from google.oauth2 import service_account
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from google.auth.transport.requests import Request
        from google.auth.exceptions import RefreshError, TransportError
        from googleapiclient.discovery import build
    except ImportError as exc:
        raise DocumentGenerationError(
            "Google API dependencies are missing. Run: "
            "pip install google-api-python-client google-auth-oauthlib google-auth-httplib2"
        ) from exc

    scopes = [
        "https://www.googleapis.com/auth/documents",
        "https://www.googleapis.com/auth/drive",
    ]
    service_account_path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
    if service_account_path:
        credentials = service_account.Credentials.from_service_account_file(
            service_account_path,
            scopes=scopes,
        )
    else:
        client_secrets_path = Path(os.getenv("GOOGLE_OAUTH_CLIENT_SECRETS", "credentials.json"))
        token_path = Path(os.getenv("GOOGLE_OAUTH_TOKEN", "token.json"))
        credentials = None
        if token_path.exists():
            credentials = Credentials.from_authorized_user_file(str(token_path), scopes)
        if credentials and credentials.expired and credentials.refresh_token:
            try:
                credentials.refresh(Request())
            except (RefreshError, TransportError) as exc:
                # Stale/revoked refresh token (invalid_grant) or network error
                # during refresh. Don't crash — discard dead credentials and fall
                # through to interactive auth, which re-mints token.json below.
                print(
                    f"  OAuth token refresh failed ({type(exc).__name__}: {exc}); re-authenticating via browser ...",
                    file=sys.stderr,
                )
                credentials = None
        if not credentials or not credentials.valid:
            if not client_secrets_path.exists():
                raise DocumentGenerationError(
                    "OAuth client secrets not found. Set GOOGLE_OAUTH_CLIENT_SECRETS "
                    "or GOOGLE_APPLICATION_CREDENTIALS."
                )
            flow = InstalledAppFlow.from_client_secrets_file(str(client_secrets_path), scopes)
            if not sys.stdin.isatty():
                raise DocumentGenerationError(
                    "OAuth re-authentication required but running in a non-interactive "
                    "environment (CI/SSH/headless). Mint a fresh token.json locally first "
                    "by running this script in an interactive terminal."
                )
            credentials = flow.run_local_server(port=0)
            token_path.write_text(credentials.to_json(), encoding="utf-8")
            token_path.chmod(0o600)

    docs_service = build("docs", "v1", credentials=credentials)
    drive_service = build("drive", "v3", credentials=credentials)
    return docs_service, drive_service


def resolve_target_folder(
    drive_service: Any,
    doc_type: str,
    folder_config: dict[str, str],
) -> str | None:
    """Resolve the target Drive folder ID for the given document type."""
    folder_map = {
        "resume": "resumes",
        "cover_letter": "cover_letters",
        "ksc": "ksc_responses",
    }
    folder_key = folder_map.get(doc_type, "")
    folder_id = folder_config.get(folder_key, "")

    if folder_id and "REPLACE_WITH" not in folder_id:
        return folder_id
    return None


def clone_and_replace(
    *,
    docs_service: Any,
    drive_service: Any,
    template_doc_id: str,
    values: dict[str, str],
    target_role: str,
    template: str,
    target_folder_id: str | None = None,
) -> tuple[str, str, list[str]]:
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    copy_body: dict[str, Any] = {
        "name": f"Career Brain {template} - {target_role} - {timestamp}",
    }

    try:
        copied = (
            drive_service.files()
            .copy(
                fileId=template_doc_id,
                body=copy_body,
                fields="id, webViewLink",
            )
            .execute()
        )
        doc_id = copied["id"]
        
        if target_folder_id:
            file_info = drive_service.files().get(fileId=doc_id, fields="parents").execute()
            previous_parents = ",".join(file_info.get("parents", []))
            if target_folder_id not in file_info.get("parents", []):
                drive_service.files().update(
                    fileId=doc_id,
                    addParents=target_folder_id,
                    removeParents=previous_parents,
                ).execute()

        docs_service.documents().batchUpdate(
            documentId=doc_id,
            body={"requests": make_replace_requests(values)},
        ).execute()

        document = docs_service.documents().get(documentId=doc_id).execute()
        prune_reqs = prune_empty_sections_requests(document, values)
        if prune_reqs:
            docs_service.documents().batchUpdate(
                documentId=doc_id,
                body={"requests": prune_reqs},
            ).execute()
            document = docs_service.documents().get(documentId=doc_id).execute()
    except Exception as exc:
        if type(exc).__name__ == "HttpError":
            raise DocumentGenerationError(f"Google API Error: {exc}") from exc
        raise

    unresolved = find_unresolved_placeholders(_extract_document_text(document))
    doc_link = copied.get("webViewLink") or DOC_LINK_TEMPLATE.format(doc_id=doc_id)
    return doc_id, doc_link, unresolved


# ──────────────────────────────────────────────────────────────────────
# Reporting
# ──────────────────────────────────────────────────────────────────────

def write_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def build_report(
    *,
    template: str,
    template_variant: str | None,
    template_doc_id: str,
    generated_doc_id: str | None,
    generated_doc_link: str | None,
    placeholder_stats: dict[str, int],
    unresolved_tokens: list[str],
    warnings: list[str],
    # BS-3.1: was --summary override used, or was the summary generated?
    derived_summary_used: bool = True,
    # BS-3.2: how many needs_review bullets were skipped
    needs_review_exclusions_count: int = 0,
    # BS-3.3: KSC word count warnings (list of strings, e.g. "criterion_1_context_too_short")
    ksc_word_count_warnings: list[str] | None = None,
    # BS-3.5: unique source files used in content selection
    source_files_used: list[str] | None = None,
    # Leaves removed by tools/lineage_guard.py, counted by reason
    lineage_exclusions: dict[str, int] | None = None,
    qc_occurrences: dict[str, Any] | None = None,
    unvetted_narratives_used: int = 0,
    stories_skipped: list[dict[str, str]] | None = None,
    status_conflicts: list[str] | None = None,
    non_dry_run_gate_cleared: bool | None = None,
) -> dict[str, Any]:
    """
    Build the document generation report JSON.

    Exit code semantics (BS-3.4):
      0 — success, no warnings
      1 — DocumentGenerationError (content/config failure)
      2 — Prerequisite failure (credentials, missing source data)
    """
    return {
        "run_timestamp": datetime.now(timezone.utc).isoformat(),
        "template": template,
        "template_variant": template_variant,
        "template_doc_id": template_doc_id,
        "generated_doc_id": generated_doc_id,
        "generated_doc_link": generated_doc_link,
        "placeholder_stats": placeholder_stats,
        "unresolved_tokens": unresolved_tokens,
        "warnings": warnings,
        "derived_summary_used": derived_summary_used,
        "needs_review_exclusions_count": needs_review_exclusions_count,
        "ksc_word_count_warnings": ksc_word_count_warnings or [],
        "source_files_used": sorted(source_files_used or []),
        "lineage_exclusions": lineage_exclusions or {},
        # Kept out of "warnings", where an unknown entry would fail the run.
        "qc_conflict": {
            "label": "conflicting",
            "qc1": (qc_occurrences or lineage_exclusions or {}).get("qc1", 0),
            "qc2": (qc_occurrences or lineage_exclusions or {}).get("qc2", 0),
            **(
                {
                    "original": qc_occurrences["original"],
                    "rewrite": qc_occurrences["rewrite"],
                }
                if qc_occurrences and "original" in qc_occurrences
                else {}
            ),
        },
        "unvetted_narratives_used": unvetted_narratives_used,
        "stories_skipped": stories_skipped or [],
        "status_conflicts": sorted(status_conflicts or []),
        **(
            {"non_dry_run_gate_cleared": non_dry_run_gate_cleared}
            if non_dry_run_gate_cleared is not None
            else {}
        ),
    }


# ──────────────────────────────────────────────────────────────────────
# CLI Argument Parsing
# ──────────────────────────────────────────────────────────────────────

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Career Brain Phase 5 — Generate ATS-compliant Google Docs "
        "from the Career Brain knowledge base.",
    )

    # v2 arguments
    parser.add_argument(
        "--type",
        dest="doc_type",
        choices=["resume", "cover_letter", "ksc"],
        default=None,
        help="Document type to generate.",
    )
    parser.add_argument(
        "--target", required=True,
        help='Target role (e.g., "Project Worker at Launch Housing").',
    )
    parser.add_argument(
        "--variant", default=None,
        help="Template variant (e.g., chronological, hybrid, government).",
    )
    parser.add_argument(
        "--job-ad", type=Path, default=None,
        help="Path to job ad text file for keyword extraction.",
    )
    parser.add_argument(
        "--employer-type",
        choices=["government", "nfp", "private"],
        default="nfp",
        help="Employer type for cover letter tone.",
    )
    parser.add_argument(
        "--criteria", default=None,
        help="KSC criteria text: path to a file OR inline text string (required for --type ksc).",
    )
    parser.add_argument(
        "--max-ksc-criteria", type=int, default=MAX_KSC_CRITERIA,
        help=f"Maximum KSC criteria slots to render (default: {MAX_KSC_CRITERIA}).",
    )
    parser.add_argument(
        "--user-config", type=Path, default=DEFAULT_USER_CONFIG,
        help="Path to user config JSON (contact info, education, certs).",
    )

    # v1 backward-compat argument
    parser.add_argument(
        "--template",
        choices=["resume", "cover_letter"],
        default=None,
        help="(v1 compat) Logical template type. Use --type instead.",
    )
    parser.add_argument(
        "--template-variant", default=None,
        help="(v1 compat) Template variant. Use --variant instead.",
    )
    parser.add_argument(
        "--config", type=Path, default=DEFAULT_CONFIG,
        help="Path to doc template config JSON.",
    )
    parser.add_argument(
        "--output-dir", type=Path, default=OUTPUT,
        help="Directory containing Career Brain JSON outputs.",
    )
    parser.add_argument(
        "--out-report", type=Path, default=DEFAULT_REPORT,
        help="Path for redacted document generation report.",
    )
    parser.add_argument(
        "--summary", default=None,
        help="Optional summary override.",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Build placeholder values and report without calling Google APIs.",
    )
    parser.add_argument(
        "--application-id", type=_application_id, default=None,
        help="Shared ID for all documents in one application. Without it, stories that need "
             "cross-document checks are withheld.",
    )
    parser.add_argument(
        "--rosetta", action="store_true", default=True,
        help="Apply Rosetta Stone community translation to corporate-dense resume bullets.",
    )
    parser.add_argument(
        "--no-rosetta", action="store_false", dest="rosetta",
        help="Disable Rosetta Stone community translation for resume bullets.",
    )


    args = parser.parse_args(argv)

    # Resolve doc_type from v1 --template if --type not given
    if args.doc_type is None:
        if args.template:
            args.doc_type = args.template
        else:
            parser.error("--type is required (or use legacy --template)")

    # Resolve variant from v1 --template-variant if --variant not given
    if args.variant is None and args.template_variant:
        args.variant = args.template_variant

    return args


# ──────────────────────────────────────────────────────────────────────
# Main Entrypoint
# ──────────────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> int:
    assert set(EmployerType) == set(SALUTATION_MAP.keys()), "EmployerType choices must match SALUTATION_MAP"
    args = parse_args(argv)
    all_warnings: list[str] = []

    try:
        # Load source data
        source_history, source_narratives, source_taxonomy = load_source_data(args.output_dir)
        db_audit = audit_engines(source_history, source_narratives, source_taxonomy)
        gate_cleared = bool(db_audit["non_dry_run_gate"]["cleared"])
        if not args.dry_run and not gate_cleared:
            raise DocumentGenerationError(
                f"Non-dry-run gate blocked: {db_audit['non_dry_run_gate']['block_leaves']} "
                "block-class leaves remain in database engines."
            )
        qc_occurrences = db_audit["qc_occurrences"]
        history, narratives, taxonomy, lineage_exclusions = filter_engines(
            source_history, source_narratives, source_taxonomy,
        )
        trace = SelectionTrace()
        config_data = load_template_config(args.config)

        # Resolve template doc ID
        template_key = args.doc_type
        template_doc_id = resolve_template_doc_id(
            config_data,
            template_key,
            args.variant,
            allow_placeholder=args.dry_run,
        )

        # Load job ad text if provided
        job_ad_text = None
        if args.job_ad and args.job_ad.exists():
            job_ad_text = args.job_ad.read_text(encoding="utf-8")

        # Load criteria text if provided (file path or inline string — BS-4.2)
        criteria_text = None
        if args.criteria:
            criteria_path = Path(args.criteria)
            if criteria_path.exists():
                criteria_text = criteria_path.read_text(encoding="utf-8").split("\n")
            else:
                # Treat as inline text — use splitlines so parse_criteria
                # can correctly split numbered/bulleted inline strings
                criteria_text = args.criteria.splitlines() or [args.criteria]

        # Stories already used by other documents in this application
        ledger_path = None
        held_stories: set[str] | None = None
        if args.application_id and load_policy()["story_rules"]["application_scope"]["enabled"]:
            ledger_path = _ledger_path(args.application_id, args.dry_run)
            held_stories = set(load_json(ledger_path, required=False).get("story_ids", []))
        held_before = set(held_stories or ())

        # Build generation config
        gen_config = GenerationConfig(
            doc_type=DocumentType(args.doc_type),
            target_role=args.target,
            variant=args.variant,
            employer_type=EmployerType(args.employer_type),
            job_ad_text=job_ad_text,
            criteria_text=criteria_text,
            dry_run=args.dry_run,
            summary_override=args.summary,
            rosetta=args.rosetta,
            max_ksc_criteria=args.max_ksc_criteria,
            application_story_ids=held_stories,
        )


        # Load user config
        user_config = load_user_config(args.user_config)

        # Build placeholder values using v2 engine
        values, placeholder_stats, content_warnings = build_placeholder_values_v2(
            config=gen_config,
            history=history,
            narratives=narratives,
            taxonomy=taxonomy,
            user_config=user_config,
            trace=trace,
        )
        all_warnings.extend(content_warnings)

        if args.doc_type == "resume" and ("no_roles_selected" in all_warnings or "no_bullets_available" in all_warnings):
            raise DocumentGenerationError("No usable roles or bullets found for this target role.")

        # Record stories before any document is created, so a failed write cannot leave one untracked.
        if ledger_path is not None and held_stories != held_before:
            write_report(ledger_path, {"application_id": args.application_id, "story_ids": sorted(held_stories)})

        # Execute or dry-run
        generated_doc_id = None
        generated_doc_link = None
        unresolved_tokens: list[str] = []

        if args.dry_run:
            all_warnings.append("dry_run_no_google_document_created")
            log.info("DRY RUN — placeholder values built, no Google API calls made.")
        else:
            docs_service, drive_service = build_google_services()

            # Resolve target folder
            folder_config = config_data.get("drive_folders", {})
            target_folder_id = resolve_target_folder(
                drive_service, args.doc_type, folder_config,
            )

            generated_doc_id, generated_doc_link, unresolved_tokens = clone_and_replace(
                docs_service=docs_service,
                drive_service=drive_service,
                template_doc_id=template_doc_id,
                values=values,
                target_role=args.target,
                template=args.doc_type,
                target_folder_id=target_folder_id,
            )
            if unresolved_tokens:
                all_warnings.append("unresolved_placeholders_after_replacement")

        # Collect BS-3.2: needs_review exclusion count
        needs_review_excl = sum(
            1
            for role in source_history.get("roles", [])
            for ach in role.get("achievements", [])
            if ach.get("needs_review")
        )

        # Collect BS-3.3: KSC word count warnings (already in all_warnings via criterion_N_*)
        ksc_wc_warnings = [
            w for w in all_warnings
            if "_too_short" in w or "_too_long" in w
        ]

        status_conflicts = sorted({
            w.split(":", 1)[1]
            for w in all_warnings
            if w.startswith("story_status_conflict:")
        } | {
            str(s.get("id"))
            for s in load_json(ANSWER_BANK_PATH, required=False).get("stories", [])
            if str(s.get("id")) in set(load_policy()["story_rules"]["status_conflict_ids"])
        })

        # Write report
        report = build_report(
            template=args.doc_type,
            template_variant=args.variant,
            template_doc_id=template_doc_id,
            generated_doc_id=generated_doc_id,
            generated_doc_link=generated_doc_link,
            placeholder_stats=placeholder_stats,
            unresolved_tokens=unresolved_tokens,
            warnings=all_warnings,
            derived_summary_used=args.summary is None,
            needs_review_exclusions_count=needs_review_excl,
            ksc_word_count_warnings=ksc_wc_warnings,
            source_files_used=list(trace.source_files),
            lineage_exclusions=lineage_exclusions,
            qc_occurrences=qc_occurrences,
            unvetted_narratives_used=len(trace.unvetted_narratives),
            stories_skipped=trace.stories_skipped,
            status_conflicts=status_conflicts,
            non_dry_run_gate_cleared=gate_cleared,
        )
        report["application_id"] = args.application_id
        report["llm_used"] = args.doc_type == "ksc" and not any(
            w.endswith("_llm_not_used") for w in all_warnings
        )
        out_report = args.out_report
        if args.dry_run and out_report == DEFAULT_REPORT:
            # Keep database/*.json byte-identical across dry runs.
            out_report = OUTPUT / "dry_runs" / DEFAULT_REPORT.name
        write_report(out_report, report)

        # Summary log
        log.info(
            "Document generation complete: type=%s filled=%s blank=%s warnings=%s unresolved=%s doc_id=%s",
            args.doc_type,
            placeholder_stats["filled"],
            placeholder_stats["blank"],
            len(all_warnings),
            len(unresolved_tokens),
            generated_doc_id or "dry-run",
        )
        if generated_doc_link:
            log.info("Generated document link: %s", generated_doc_link)

        # Determine exit code per BS-3.4: 0 on success.
        # Advisory warnings record content/fallback/story metrics without changing
        # exit status or masking fatal warnings.
        advisory_exact = {
            "dry_run_no_google_document_created",
            "no_hook_narrative_used_pivot_fallback",
            "no_hook_or_pivot_narrative_available",
            "hook_paragraph_empty",
            "contact_name_missing",
        }
        advisory_prefixes = (
            "criterion_",
            "story_status_conflict:",
            "ksc_criteria_truncated:",
            "banned_phrase_detected:",
            "review_phrase_flagged:",
            "overclaim_term_flagged:",
            "voice_review_override_honoured:",
        )
        fatal_or_blocking_warnings = [
            w for w in all_warnings
            if w not in advisory_exact
            and not ("_too_short" in w or "_too_long" in w)
            and not w.startswith(advisory_prefixes)
        ]
        return 1 if (fatal_or_blocking_warnings or unresolved_tokens) else 0

    except DocumentGenerationError as exc:
        log.error(str(exc))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
