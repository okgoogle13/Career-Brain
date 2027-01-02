#!/usr/bin/env python3
"""
Content selection engine for Career Brain Phase 5.

Provides intelligent content selection from the 3-pillar JSON engines
(Career History, Narratives, Skills & Taxonomy) based on job ad keywords,
domain relevance, quality tiers, and the Rosetta Stone translation protocol.

This module is used by generate_document.py to build placeholder values
for Google Docs template injection.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from ai_policy import policy_check
from lineage_guard import (
    classify_leaf,
    eligible_skill_sources,
    is_citable_leaf,
    is_selectable_leaf,
    lineage_sources,
    load_policy,
)

log = logging.getLogger("content_engine")


# ──────────────────────────────────────────────────────────────────────
# Enums & Config
# ──────────────────────────────────────────────────────────────────────

class DocumentType(str, Enum):
    RESUME = "resume"
    COVER_LETTER = "cover_letter"
    KSC = "ksc"


class EmployerType(str, Enum):
    GOVERNMENT = "government"
    NFP = "nfp"
    PRIVATE = "private"


@dataclass
class GenerationConfig:
    """All parameters for a single document generation run."""
    doc_type: DocumentType
    target_role: str
    variant: str | None = None
    employer_type: EmployerType = EmployerType.NFP
    job_ad_text: str | None = None
    criteria_text: list[str] | None = None
    dry_run: bool = False
    summary_override: str | None = None
    rosetta: bool = True
    max_ksc_criteria: int = 6
    # Bank stories already used in this application; updated in place. None = no application ID.
    application_story_ids: set[str] | None = None



# ──────────────────────────────────────────────────────────────────────
# Constants
# ──────────────────────────────────────────────────────────────────────

MAX_RESUME_ROLES = 6
MAX_BULLETS_PER_ROLE = 4
MAX_RESUME_SKILLS = 6
MAX_COVER_LETTER_EVIDENCE = 2
MAX_KSC_CRITERIA = 6
MAX_KSC_SUPPORT_BULLETS = 2

# Word count targets for KSC CAR sections
KSC_WORD_TARGETS = {
    "context": (40, 100),
    "action": (60, 200),
    "result": (30, 100),
    "total": (200, 500),
}

# Load centralized ATS rules if available
ATS_RULES_PATH = Path(__file__).parent.parent / "config" / "ats_rules.json"
if ATS_RULES_PATH.exists():
    try:
        with ATS_RULES_PATH.open(encoding="utf-8") as fh:
            _ats_data = json.load(fh)
            _limits = _ats_data.get("ksc", {}).get("word_limits", {})
            for _key, _val in _limits.items():
                if isinstance(_val, list) and len(_val) == 2:
                    KSC_WORD_TARGETS[_key] = (_val[0], _val[1])
    except Exception as _exc:
        log.warning("Failed to load KSC word limits from %s: %s", ATS_RULES_PATH, _exc)


# Salutation defaults by employer type
SALUTATION_MAP = {
    EmployerType.GOVERNMENT: "Selection Panel",
    EmployerType.NFP: "Hiring Manager",
    EmployerType.PRIVATE: "Hiring Manager",
}


# ──────────────────────────────────────────────────────────────────────
# User Config
# ──────────────────────────────────────────────────────────────────────

def load_user_config(path: Path) -> dict[str, Any]:
    """Load static user configuration (contact info, education, certs)."""
    if not path.exists():
        log.warning("User config not found at %s — using empty defaults", path)
        return {}
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


# ──────────────────────────────────────────────────────────────────────
# Keyword Extraction
# ──────────────────────────────────────────────────────────────────────

def extract_job_ad_keywords(
    job_ad_text: str,
    keyword_bank: dict[str, list[str]],
) -> dict[str, float]:
    """Match job ad text against keyword_bank domains.

    Returns a dict of ``{domain_tag: relevance_score}`` where the score
    is the proportion of domain keywords found in the job ad text.
    """
    if not job_ad_text or not keyword_bank:
        return {}

    ad_lower = job_ad_text.lower()
    scores: dict[str, float] = {}

    for domain, keywords in keyword_bank.items():
        if not keywords:
            continue
        hits = sum(1 for kw in keywords if kw.lower() in ad_lower)
        if hits > 0:
            scores[domain] = hits / len(keywords)

    return dict(sorted(scores.items(), key=lambda item: -item[1]))


# ──────────────────────────────────────────────────────────────────────
# Role Selection
# ──────────────────────────────────────────────────────────────────────

def _parse_date_rank(date_str: str | None) -> int:
    """Convert a date string into a numeric rank for sorting.

    More recent dates get higher values.  "Present" or "Current" are
    treated as the most recent possible date.  Returns 0 for unparseable
    dates.
    """
    if not date_str or not isinstance(date_str, str):
        return 0
    # "Present" / "Current" / "Ongoing" → always most recent
    if date_str.strip().lower() in ("present", "current", "ongoing"):
        return 9999 * 12
    # Try common patterns: "2024", "Jan 2024", "2024-01", "01/2024"
    match = re.search(r"(\d{4})", date_str)
    if match:
        year = int(match.group(1))
        # Bonus for month ordering within a year
        month_match = re.search(
            r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)", date_str, re.I
        )
        month_bonus = 0
        if month_match:
            months = [
                "jan", "feb", "mar", "apr", "may", "jun",
                "jul", "aug", "sep", "oct", "nov", "dec",
            ]
            month_bonus = months.index(month_match.group(1).lower()[:3])
        return year * 12 + month_bonus
    return 0


def _role_domain_score(
    role: dict[str, Any],
    keyword_scores: dict[str, float],
) -> float:
    """Score a role's relevance based on its domain archetypes and
    achievement domain tags against keyword scores."""
    score = 0.0
    # Score from role-level domain archetypes
    for archetype in role.get("domain_archetypes", []):
        if isinstance(archetype, str):
            score += keyword_scores.get(archetype, 0.0)

    # Score from achievement-level domain tags
    for achievement in role.get("achievements", []):
        for tag in achievement.get("domain_tags", []):
            if isinstance(tag, str):
                score += keyword_scores.get(tag, 0.0) * 0.1
    return score


def select_roles(
    history: dict[str, Any],
    target_role: str,
    keyword_scores: dict[str, float],
    max_roles: int = MAX_RESUME_ROLES,
) -> list[dict[str, Any]]:
    """Select and rank roles by recency and domain relevance.

    Returns up to ``max_roles`` roles sorted by a composite score of
    recency (60% weight) and domain relevance (40% weight).
    """
    roles = history.get("roles", [])
    if not roles:
        return []

    # Find the maximum date rank for normalisation
    date_ranks = [_parse_date_rank(r.get("end_date") or r.get("start_date")) for r in roles]
    max_date = max(date_ranks) if date_ranks else 1
    if max_date == 0:
        max_date = 1

    # Pre-compute domain scores across ALL roles for proper normalisation
    domain_scores = [_role_domain_score(r, keyword_scores) for r in roles]
    max_domain_all = max(max(domain_scores), 1.0) if domain_scores else 1.0

    scored: list[tuple[float, int, dict[str, Any]]] = []
    for idx, role in enumerate(roles):
        recency = _parse_date_rank(role.get("end_date") or role.get("start_date")) / max_date
        domain_normalised = domain_scores[idx] / max_domain_all
        composite = (recency * 0.6) + (domain_normalised * 0.4)
        scored.append((composite, idx, role))

    scored.sort(key=lambda item: (-item[0], item[1]))
    return [item[2] for item in scored[:max_roles]]


# ──────────────────────────────────────────────────────────────────────
# Selection Trace
# ──────────────────────────────────────────────────────────────────────

@dataclass
class SelectionTrace:
    """Records what was actually placed in a document, for the report."""
    source_files: set[str] = field(default_factory=set)
    unvetted_narratives: set[int] = field(default_factory=set)
    stories_skipped: list[dict[str, str]] = field(default_factory=list)

    def add(self, item: dict[str, Any]) -> None:
        self.source_files.update(lineage_sources(item))

    def add_narrative(self, narrative: dict[str, Any]) -> None:
        self.add(narrative)
        if not narrative.get("vetted"):
            self.unvetted_narratives.add(id(narrative))


# ──────────────────────────────────────────────────────────────────────
# Bullet Selection
# ──────────────────────────────────────────────────────────────────────

def _clean_text(value: Any) -> str:
    """Collapse whitespace in a string value."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())


_HISTORY_DISCLOSURE_RE = re.compile(
    r"\b(?:lived|living) experience\b|\bpersonal (?:experience|understanding)\b|\bqueer\b|\bmy own\b",
    re.I,
)


def has_history_disclosure(text: str) -> bool:
    """True when bullet text discloses personal lived experience or identity.

    No disclosure guard can be enforced on a history bullet, so it is not emitted.
    """
    return bool(_HISTORY_DISCLOSURE_RE.search(text or ""))


def _bullet_text(achievement: dict[str, Any]) -> str:
    """Extract the display text from an achievement node, preferring audit-improved text.

    Rewrites that are raw JSON or carry an unresolved [[...]] marker are ignored.
    Bullets that disclose lived experience or identity return "" (not emitted).
    """
    text = _bullet_text_raw(achievement)
    return "" if has_history_disclosure(text) else text


def _bullet_text_raw(achievement: dict[str, Any]) -> str:
    rewrite = _clean_text(achievement.get("suggested_rewrite"))
    if rewrite.startswith("{") or "[[" in rewrite:
        rewrite = ""
    return rewrite or _clean_text(
        achievement.get("raw_text")
        or achievement.get("text")
        or achievement.get("achievement")
    )


def _has_metric(text: str) -> bool:
    """Return True if text contains a numeric metric."""
    return bool(re.search(r"\d+[%$]|\$\d|(?:\d+\s*(?:client|team|staff|hour|day|week|month|year|site|case))", text, re.I))


def select_bullets(
    role: dict[str, Any],
    keyword_scores: dict[str, float],
    max_bullets: int = MAX_BULLETS_PER_ROLE,
    trace: SelectionTrace | None = None,
) -> list[str]:
    """Select and rank bullets within a role.

    Prioritises bullets with metrics, then by domain tag relevance.
    Excludes ``needs_review=True`` bullets.
    """
    candidates: list[tuple[float, int, str, dict[str, Any]]] = []

    for idx, achievement in enumerate(role.get("achievements", [])):
        if not is_citable_leaf(achievement, role, require_lineage="source_lineage" in achievement):
            continue
        text = _bullet_text(achievement)
        if not text:
            continue

        # Score: metric presence (bonus 1.0) + domain relevance
        score = 1.0 if _has_metric(text) else 0.0
        for tag in achievement.get("domain_tags", []):
            if isinstance(tag, str):
                score += keyword_scores.get(tag, 0.0) * 0.5
        candidates.append((score, idx, text, achievement))

    candidates.sort(key=lambda item: (-item[0], item[1]))
    if trace is not None:
        for item in candidates[:max_bullets]:
            trace.add(item[3])
    return [item[2] for item in candidates[:max_bullets]]


def select_all_bullets(
    history: dict[str, Any],
    keyword_scores: dict[str, float],
    max_total: int = 6,
    trace: SelectionTrace | None = None,
) -> list[str]:
    """Select the best bullets across all roles, flattened.

    Used by the v1-compatible resume placeholder builder.
    """
    all_bullets: list[tuple[float, int, int, str, dict[str, Any]]] = []
    for role_idx, role in enumerate(history.get("roles", [])):
        for ach_idx, achievement in enumerate(role.get("achievements", [])):
            if not is_citable_leaf(achievement, role, require_lineage="source_lineage" in achievement):
                continue
            text = _bullet_text(achievement)
            if not text:
                continue
            score = 1.0 if _has_metric(text) else 0.0
            for tag in achievement.get("domain_tags", []):
                if isinstance(tag, str):
                    score += keyword_scores.get(tag, 0.0) * 0.5
            all_bullets.append((score, role_idx, ach_idx, text, achievement))

    all_bullets.sort(key=lambda item: (-item[0], item[1], item[2]))
    if trace is not None:
        for item in all_bullets[:max_total]:
            trace.add(item[4])
    return [item[3] for item in all_bullets[:max_total]]


# ──────────────────────────────────────────────────────────────────────
# Narrative Selection
# ──────────────────────────────────────────────────────────────────────

def select_narratives(
    narratives: list[dict[str, Any]],
    competency_targets: list[str] | None = None,
    narrative_types: list[str] | None = None,
    max_count: int = 3,
    max_word_count: int | None = None,
    exclude_cover_letters: bool = False,
    criterion_text: str | None = None,
) -> list[dict[str, Any]]:
    """Select narratives by competency match and quality tier.

    Priority order without ``criterion_text``:
    1. quality_tier ascending (tier 1 first)
    2. competency_tags match count (more matches = better)
    3. quality_score descending

    With ``criterion_text``, IDF-weighted word overlap between the criterion and
    the narrative text ranks first (below ``min_selection_stems`` it counts as 0),
    then tag matches, tier and quality score.
    """
    if not narratives:
        return []

    targets_lower = [t.lower() for t in (competency_targets or [])]
    type_filter = [t.lower() for t in (narrative_types or [])]

    scored: list[tuple[Any, ...]] = []

    for idx, narrative in enumerate(narratives):
        if not is_citable_leaf(narrative, require_lineage="source_lineage" in narrative):
            continue
        text = _clean_text(narrative.get("full_text"))
        if not text:
            continue

        # Filter by narrative type if specified
        n_type = (narrative.get("narrative_type") or "").lower()
        if type_filter and n_type not in type_filter:
            continue

        # Filter by maximum word count if specified
        if max_word_count is not None:
            wc = narrative.get("word_count") or len(text.split())
            if wc > max_word_count:
                continue

        # Filter out cover-letter-style and bullet-list documents when exclude_cover_letters=True
        if exclude_cover_letters and (_looks_like_cover_letter(text) or _looks_like_list_document(text)):
            continue

        tier = narrative.get("quality_tier", 99)
        try:
            tier_val = int(tier)
        except (TypeError, ValueError):
            tier_val = 99

        quality_score = narrative.get("quality_score", 0)
        try:
            q_score = int(quality_score or 0)
        except (TypeError, ValueError):
            q_score = 0

        # Competency match count
        comp_tags = [
            t.lower() for t in narrative.get("competency_tags", [])
            if isinstance(t, str)
        ]
        match_count = sum(1 for t in targets_lower if t in comp_tags)

        scored.append((tier_val, -match_count, -q_score, idx, narrative, text))

    if criterion_text:
        relevance = _idf_relevance(
            _content_stems(criterion_text),
            [_content_stems(item[5]) for item in scored],
            _matching_rules().get("min_selection_stems", 2),
        )
        ranked = sorted(
            zip(relevance, scored),
            key=lambda pair: (-pair[0], pair[1][1], pair[1][0], pair[1][2], pair[1][3]),
        )
        return [item[4] for _, item in ranked[:max_count]]

    scored.sort(key=lambda item: item[:4])
    return [item[4] for item in scored[:max_count]]


# ──────────────────────────────────────────────────────────────────────
# Rosetta Stone Translation
# ──────────────────────────────────────────────────────────────────────

def apply_rosetta_stone(
    text: str,
    rosetta_stone: dict[str, dict[str, Any]],
    target_domain: str | None = None,
) -> str:
    """Apply Rosetta Stone translations to reframe corporate language.

    Scans the text for corporate framing keywords and appends
    community-sector equivalents in parentheses where the community
    terminology is not already present.  Preserves the original text
    structure — only adds context, never removes content.

    Example:
        Input:  "Led cross-departmental compliance workstreams"
        Output: "Led cross-departmental compliance workstreams
                 (Complex Case Coordination, MDT Collaboration)"
    """
    if not text or not rosetta_stone:
        return text

    applied_bridges: list[str] = []

    for _key, mapping in rosetta_stone.items():
        corporate = mapping.get("corporate_framing", "")
        community = mapping.get("community_translation", "")
        community_kws = mapping.get("community_keywords", [])

        if not corporate or not community:
            continue

        # Check if corporate framing keywords appear in the text
        corporate_terms = [
            term.strip().lower()
            for term in re.split(r"[,/]", corporate)
            if len(term.strip()) > 3
        ]

        text_lower = text.lower()
        match_found = any(term in text_lower for term in corporate_terms[:5])

        if match_found:
            # Check if community keywords are already present
            has_community = any(
                kw.lower() in text_lower for kw in community_kws[:3]
            )
            if not has_community and community_kws:
                bridge_kws = ", ".join(community_kws[:3])
                applied_bridges.append(bridge_kws)
                log.debug(
                    "Rosetta Stone applied: %s → %s (%s)",
                    corporate[:40], community, bridge_kws,
                )

    if applied_bridges:
        # Append all bridge keywords as a parenthetical to the text
        all_kws = ", ".join(applied_bridges)
        # Strip trailing period to append cleanly, then re-add
        stripped = text.rstrip(". ")
        text = f"{stripped} ({all_kws})."

    return text


def generate_bridge_paragraph(
    rosetta_stone: dict[str, dict[str, Any]],
    keyword_scores: dict[str, float],
) -> str:
    """Generate a Rosetta Stone bridge paragraph for cover letters.

    Selects the most relevant corporate-to-community translation based
    on the job ad keyword scores and constructs a bridging paragraph.
    """
    if not rosetta_stone:
        return ""

    # Find the best matching Rosetta Stone entry based on keyword overlap
    best_key: str | None = None
    best_score = -1.0

    for key, mapping in rosetta_stone.items():
        community_kws = mapping.get("community_keywords", [])
        score = 0.0
        for kw in community_kws:
            kw_lower = kw.lower()
            for domain, domain_score in keyword_scores.items():
                if kw_lower in domain.lower() or domain.lower() in kw_lower:
                    score += domain_score
        if score > best_score:
            best_score = score
            best_key = key

    if not best_key or best_key not in rosetta_stone:
        # Fall back to the first entry
        best_key = next(iter(rosetta_stone))

    mapping = rosetta_stone[best_key]
    corporate = mapping.get("corporate_framing", "")
    community = mapping.get("community_translation", "")
    bridge = mapping.get("contextual_bridge", "")
    community_kws = mapping.get("community_keywords", [])

    if bridge:
        return bridge

    # Construct a bridge paragraph from the mapping
    kw_phrase = ", ".join(community_kws[:3]) if community_kws else community
    paragraph = (
        f"My experience in {corporate.rstrip('.')} "
        f"translates directly into {community.lower()} capabilities. "
        f"I apply {kw_phrase} using a structured, evidence-based approach "
        f"developed through years of cross-functional delivery in complex organisational environments."
    )
    return paragraph


# ──────────────────────────────────────────────────────────────────────
# Skill Selection
# ──────────────────────────────────────────────────────────────────────

def select_skills(
    taxonomy: dict[str, Any],
    keyword_scores: dict[str, float],
    max_skills: int = MAX_RESUME_SKILLS,
    trace: SelectionTrace | None = None,
    eligible_evidence_sources: set[str] | None = None,
) -> list[str]:
    """Select and format skills for the resume skills section.

    Draws from the skills_inventory and Rosetta Stone community keywords.
    Prioritises skills that match job ad domain keywords. When
    ``eligible_evidence_sources`` is given, inventory skills with no citable
    source are dropped.
    """
    skills_inventory = [
        sk for sk in taxonomy.get("skills_inventory", [])
        if classify_leaf(sk).status == "allow" and not classify_leaf(sk).qc_flags
        and (eligible_evidence_sources is None or eligible_skill_sources(sk, eligible_evidence_sources))
    ]
    rosetta_stone = taxonomy.get("rosetta_stone", {})
    keyword_bank = taxonomy.get("keyword_bank", {})

    # Collect candidate skill phrases
    candidates: list[tuple[float, str]] = []

    # From skills inventory
    for skill in skills_inventory:
        name = skill.get("skill_name", "")
        if not name:
            continue
        # Score by keyword overlap
        score = 0.0
        name_lower = name.lower()
        for domain, domain_score in keyword_scores.items():
            domain_kws = keyword_bank.get(domain, [])
            if any(kw.lower() in name_lower or name_lower in kw.lower() for kw in domain_kws):
                score += domain_score
        candidates.append((score, name))

    # From Rosetta Stone community keywords
    for _key, mapping in rosetta_stone.items():
        for kw in mapping.get("community_keywords", []):
            if not kw:
                continue
            score = 0.0
            kw_lower = kw.lower()
            for domain, domain_score in keyword_scores.items():
                if kw_lower in domain or domain in kw_lower:
                    score += domain_score * 1.5  # Boost community keywords
            candidates.append((score, kw))

    # Deduplicate by lowercase normalisation
    seen: set[str] = set()
    unique: list[tuple[float, str]] = []
    for score, name in candidates:
        key = name.lower().strip()
        if key not in seen:
            seen.add(key)
            unique.append((score, name))

    unique.sort(key=lambda item: -item[0])
    selected = [item[1] for item in unique[:max_skills]]
    if trace is not None:
        selected_lower = {s.lower().strip() for s in selected}
        for skill in skills_inventory:
            if (skill.get("skill_name") or "").lower().strip() in selected_lower:
                trace.source_files.update(
                    eligible_skill_sources(skill, eligible_evidence_sources)
                )
    return selected


# ──────────────────────────────────────────────────────────────────────
# Summary Generation
# ──────────────────────────────────────────────────────────────────────

def generate_professional_summary(
    config: GenerationConfig,
    selected_roles: list[dict[str, Any]],
    keyword_scores: dict[str, float],
    rosetta_stone: dict[str, dict[str, Any]],
) -> str:
    """Generate a 3–4 sentence professional summary.

    Deterministic fallback (no Gemini API). Composes a summary from
    domain tags, role history, and Rosetta Stone translations.
    """
    if config.summary_override is not None:
        cleaned = _clean_text(config.summary_override)
        if not cleaned:
            log.warning("Empty --summary override provided. Falling back to generated summary.")
        else:
            return cleaned

    # Collect top domain tags across selected roles
    tags: dict[str, int] = {}
    for role in selected_roles:
        for achievement in role.get("achievements", []):
            for tag in achievement.get("domain_tags", []):
                if isinstance(tag, str) and tag:
                    tags[tag] = tags.get(tag, 0) + 1

    top_tags = [
        tag.replace("_", " ").title()
        for tag, _ in sorted(tags.items(), key=lambda item: (-item[1], item[0]))[:3]
    ]

    # Get years of experience from role dates
    years = set()
    for role in selected_roles:
        start = role.get("start_date", "")
        end = role.get("end_date", "")
        for d in (start, end):
            match = re.search(r"(\d{4})", str(d))
            if match:
                years.add(int(match.group(1)))

    experience_span = ""
    if years:
        # Year numbers can overstate real tenure by up to a year, so claim one less.
        span = max(years) - min(years) - 1
        if span > 0:
            # Bare figure so callers can compose sentences without the
            # "Over with over N years" grammar collision.
            experience_span = f"{span} years"

    # Get the most relevant Rosetta Stone community translation
    community_capability = ""
    if rosetta_stone:
        best_score = -1.0
        best_translation = ""
        for _key, mapping in rosetta_stone.items():
            comm_kws = mapping.get("community_keywords", [])
            score = sum(
                keyword_scores.get(tag, 0.0)
                for kw in comm_kws
                for tag in keyword_scores
                if kw.lower() in tag or tag in kw.lower()
            )
            if score > best_score:
                best_score = score
                best_translation = mapping.get("community_translation", "")
        if best_translation:
            community_capability = f", with particular strength in {best_translation.lower()}"

    # Compose summary — Pattern 4 (concrete mechanics over abstract virtues).
    # No banned phrases: "dedicated professional", "track record of delivering",
    # "unique combination of" are all removed.
    # No hardcoded biographical facts; all values derived from the database.
    # See docs/voice/voice-authenticity-profile.md §Pattern 4 + §Known gaps 1.
    domain_phrase = ", ".join(top_tags) if top_tags else "community services"
    target = _clean_text(config.target_role)

    span_clause = f"Over {experience_span}, across" if experience_span else "Across"
    summary = (
        f"{span_clause} {domain_phrase.lower()}{community_capability}. "
        f"Background spans corporate project delivery and direct community services work. "
        f"Applying structured delivery and stakeholder coordination methods to {target}."
    )
    return summary


# ──────────────────────────────────────────────────────────────────────
# CAR Recruiter Rewrite
# ──────────────────────────────────────────────────────────────────────

JOB_SPEC_PATH = Path(__file__).parent.parent / "config" / "llm-specs" / "agent-operating-spec.md"


def _load_job_voice() -> str:
    """Return the +JOB block text (the '>' lines under '## +JOB') from the synced spec."""
    lines = JOB_SPEC_PATH.read_text(encoding="utf-8").splitlines()
    if "## +JOB" not in lines:
        raise ValueError(f"'## +JOB' heading not found in {JOB_SPEC_PATH}")
    block = []
    for line in lines[lines.index("## +JOB") + 1:]:
        if line.startswith("## "):
            break
        if line.startswith(">"):
            block.append(line[1:].strip())
    text = " ".join(block).strip()
    if not text:
        raise ValueError(f"No '>' block under '## +JOB' in {JOB_SPEC_PATH}")
    return text


def get_recruiter_system_prompt() -> str:
    """Build the recruiter system prompt dynamically using ATS rules."""
    banned_phrases = []
    review_phrases = []
    if _ats_data and "vocabulary" in _ats_data:
        banned_phrases = _ats_data["vocabulary"].get("banned_phrases", [])
        review_phrases = _ats_data["vocabulary"].get("review_phrases", [])
    
    banned_str = ", ".join(f'"{p}"' for p in banned_phrases) if banned_phrases else "generic filler phrases"
    review_str = ", ".join(f'"{p}"' for p in review_phrases) if review_phrases else ""
    
    job_voice = _load_job_voice()
    ctx_min, ctx_max = KSC_WORD_TARGETS["context"]
    act_min, act_max = KSC_WORD_TARGETS["action"]
    res_min, res_max = KSC_WORD_TARGETS["result"]

    review_clause = f" Avoid context-dependent review phrases where possible: {review_str}." if review_str else ""

    return f"""\
<role>
You are a senior recruitment consultant with 15+ years specialising in Australian public \
sector, NFP, and community services applications. You write with precision, authenticity, \
and a deep understanding of merit-based selection frameworks.
</role>

<task>
Rewrite the provided candidate narrative into a structured \
Context-Action-Result (CAR) response for a Key Selection Criteria (KSC) application. \
The output must be grounded exclusively in the supplied source material. \
You will produce a single JSON object and nothing else.
</task>

<job_voice>
{job_voice}

Where <job_voice> conflicts with <output_schema>, the schema governs structure; \
<job_voice> governs voice.
</job_voice>

<community_services_values>
The Community Services sector in Australia is guided by these core values. \
Your rewrites must authentically reflect them — not as generic filler, but as \
demonstrated behaviours woven into the CAR narrative:

- PERSON-CENTRED: The client's dignity, voice, and self-determination are paramount. \
  Use language that centres the person, not the service system.
- TRAUMA-INFORMED: Acknowledge that clients carry complex histories. \
  Actions should reflect safety, trust, choice, collaboration, and empowerment.
- STRENGTHS-BASED: Frame challenges as opportunities to build capacity. \
  Highlight client resilience and the candidate's role in amplifying it.
- SOCIAL JUSTICE: Recognise structural disadvantage. Actions that address \
  systemic barriers (access, equity, inclusion) are valued over transactional service delivery.
- COLLABORATIVE: Emphasise partnerships — with clients, families, carers, \
  multidisciplinary teams, and community organisations.
- ACCOUNTABILITY: Evidence-based practice, clear documentation, \
  and outcome measurement matter in this sector.
</community_services_values>

<output_schema>
Return ONLY valid JSON with exactly these three keys:
{{
  "context": "<{ctx_min}-{ctx_max} words. The organisational setting, role mandate, and challenge or \
problem being addressed. Third-person framing of the situation.>",
  "action":  "<{act_min}-{act_max} words. What the candidate personally did — concrete steps, methods, \
tools, and competencies deployed. First person, active voice, strong action verbs. \
Never begin with 'I am' or 'I have'.>",
  "result":  "<{res_min}-{res_max} words. Measurable or observable outcomes. Quantify with real figures \
where the source provides them. Name stakeholder impact where relevant.>"
}}
No text, explanation, or markdown outside the JSON object.
</output_schema>

<constraints>
GROUNDING: Use only information explicitly present in the source narrative and supporting \
career evidence provided. Do not invent, bridge, or extrapolate.

HALLUCINATION GUARD: Never fabricate organisation names, dates, job titles, team sizes, \
dollar values, or percentages not stated in the source material.

INFERENCE MARKING: Any word, phrase, or sentence you add that is not directly evidenced \
in the source MUST be wrapped in [[NEEDS_REVIEW: <your addition>]]. This includes \
connective tissue, implied scope, and estimated metrics.

AUSTRALIAN ENGLISH: Use Australian spelling and terminology throughout \
(e.g. "organisation" not "organization", "behaviour" not "behavior"). \
"Program" is correct Australian usage; never write "programme".

QUALITY BAR: A strong CAR response reads as a confident first-person account. \
Avoid passive voice and hedging language. DO NOT use any of these banned phrases: \
{banned_str}.{review_clause}
</constraints>

<few_shot_examples>
Study these gold-standard examples carefully. Match their tone, specificity, \
sector language, and structural balance exactly.

EXAMPLE 1 — KSC: Experience in providing direct support to vulnerable individuals
{{
  "context": "Working in a homelessness outreach service, I was assigned a client who had \
been rough sleeping for over two years and had a deep distrust of support services due to \
past negative experiences. Rebuilding that trust was the prerequisite for any practical \
intervention.",
  "action": "I employed a trauma-informed approach, meeting the client on their terms in \
familiar public spaces rather than an office. Using active listening, I consistently \
followed through on small promises — bringing a coffee, a warm blanket — to demonstrate \
reliability over three weeks. I mapped local services and, with the client's gradual \
consent, facilitated a warm handover to a community mental health practitioner, ensuring \
continuity of care rather than a cold referral.",
  "result": "This patient, client-centred approach successfully broke the cycle of \
disengagement. The client entered supportive accommodation and began actively \
participating in their mental health recovery plan — an outcome that had not been \
achievable through previous service contacts."
}}

EXAMPLE 2 — KSC: Ability to use lived experience of recovery
{{
  "context": "A new client in our AOD recovery program was expressing significant \
hopelessness, stating they did not believe long-term recovery was possible. The clinical \
team identified an opportunity for peer-led engagement to complement the therapeutic model.",
  "action": "Using intentional self-disclosure, I briefly shared that I had faced similar \
feelings early in my own journey, then immediately refocused the conversation on the \
client — applying motivational interviewing techniques to explore their values and what \
a life in recovery could mean for them. I shared practical, non-clinical strategies for \
managing early cravings, drawn from personal experience, without oversharing or \
making the session about myself.",
  "result": "The client reported a significant shift in perspective, describing the \
conversation as a turning point. They remained engaged in the program and later \
volunteered as a peer mentor for newer members — demonstrating the multiplier effect \
of peer-led support."
}}

EXAMPLE 3 — KSC: Demonstrated organisational skills
{{
  "context": "Our annual community wellness event — serving over 300 residents — was at \
risk after a key service provider withdrew with 48 hours' notice. The Program \
Coordinator needed immediate support to manage replacement sourcing, stakeholder \
communications, and materials updates simultaneously.",
  "action": "I created a shared tracking spreadsheet to manage potential replacement \
providers, their contact details, and communication status in real time. I drafted a \
clear, concise stakeholder update template so communications could go out the moment \
a replacement was confirmed. While the Coordinator handled provider negotiations by phone, \
I updated the event run sheet and promotional materials in parallel, eliminating \
sequential bottlenecks.",
  "result": "A replacement provider was secured within 24 hours. All stakeholder \
communications were distributed with a full day to spare. The event proceeded without \
disruption to the 300+ attendees, and the Coordinator noted the parallel-workstream \
approach as a model for future contingency planning."
}}
</few_shot_examples>
"""


def _extract_grounding_evidence(
    history: dict[str, Any],
    competencies: list[str],
    max_bullets: int = 8,
    criterion_text: str = "",
) -> str:
    """Pull the top matching achievement bullets from career history as grounding evidence.

    Falls back to criterion word overlap when no bullet matches by tag."""
    candidates: list[tuple[int, int, str]] = []
    fallback: list[tuple[int, int, str]] = []
    criterion_stems = _content_stems(criterion_text)
    min_stems = _matching_rules().get("min_bullet_stems", 2)
    for role_idx, role in enumerate(history.get("roles", [])):
        company = role.get("company", "")
        role_title = role.get("role", "")
        for ach_idx, ach in enumerate(role.get("achievements", [])):
            # Checked here as well as in filter_engines(): this text goes to Gemini.
            if not is_citable_leaf(ach, role, require_lineage=True):
                continue
            text = _clean_text(ach.get("raw_text", ""))
            if not text or has_history_disclosure(text):
                continue
            tags = [t.lower().replace("_", " ") for t in ach.get("domain_tags", []) if isinstance(t, str)]
            match_count = sum(1 for c in competencies if c in " ".join(tags))
            prefix = f"[{company} / {role_title}] " if (company and company != "Unknown") else ""
            if match_count > 0:
                candidates.append((match_count, role_idx * 1000 + ach_idx, f"{prefix}{text}"))
            elif criterion_stems:
                overlap = len(criterion_stems & _content_stems(text))
                if overlap >= min_stems:
                    fallback.append((overlap, role_idx * 1000 + ach_idx, f"{prefix}{text}"))
    candidates = candidates or fallback
    candidates.sort(key=lambda x: (-x[0], x[1]))
    bullets = [c[2] for c in candidates[:max_bullets]]
    return "\n".join(f"- {b}" for b in bullets)


def _rewrite_car_with_llm(
    full_text: str,
    criterion_text: str,
    competencies: list[str],
    history: dict[str, Any],
) -> dict[str, str] | None:
    """Call the Gemini API to rewrite narrative into structured CAR sections.

    Returns {"context": ..., "action": ..., "result": ...} or None on failure.
    """
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        log.debug("GEMINI_API_KEY not set — skipping LLM CAR rewrite")
        return None

    try:
        from google import genai  # noqa: PLC0415
        from google.genai import types  # noqa: PLC0415
    except ImportError:
        log.warning("google-genai package not installed — skipping LLM CAR rewrite")
        return None

    grounding = _extract_grounding_evidence(history, competencies, criterion_text=criterion_text)
    key_phrases = extract_key_phrases(criterion_text)

    user_content = (
        f"SELECTION CRITERION:\n{criterion_text}\n\n"
        f"COMPETENCIES TO ADDRESS: {', '.join(competencies) or 'general'}\n\n"
        f"KEY PHRASES FROM THE CRITERION (the panel and any ATS look for these): "
        f"{'; '.join(key_phrases) or '(none)'}\n\n"
        f"SOURCE NARRATIVE (raw career material):\n{full_text[:2000]}\n\n"
        f"SUPPORTING CAREER EVIDENCE (verified achievements from career history):\n"
        f"{grounding or '(none matched)'}\n\n"
        "Use each key phrase in its exact wording where the source narrative or career "
        "evidence supports it, inside a sentence that states a specific action or result. "
        "Leave out any key phrase the sources cannot support. Do not open by restating "
        "the criterion; open with the situation.\n\n"
        "Rewrite the source narrative into CAR sections addressing the criterion. "
        "Return JSON only: {{\"context\": \"...\", \"action\": \"...\", \"result\": \"...\"}}."
    )
    user_content = policy_check(user_content, "ksc_tailoring")
    if user_content is None:
        return None

    try:
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=user_content,
            config=types.GenerateContentConfig(
                system_instruction=get_recruiter_system_prompt(),
                max_output_tokens=2048,
                temperature=0.3,
                responseMimeType="application/json",
                thinkingConfig=types.ThinkingConfig(thinkingBudget=0),
            ),
        )
        raw = response.text.strip()
        parsed = json.loads(raw)
        result = {
            "context": str(parsed.get("context", "")),
            "action": str(parsed.get("action", "")),
            "result": str(parsed.get("result", "")),
        }
        if not any(result.values()):
            return None
        return result
    except Exception as exc:  # noqa: BLE001
        log.warning("LLM CAR rewrite failed: %s", exc)
        return None


# ──────────────────────────────────────────────────────────────────────
# Cover Letter Detection Guard
# ──────────────────────────────────────────────────────────────────────

# Patterns that indicate a narrative is actually a cover letter or address block,
# not a genuine STAR/CAR achievement narrative. Used to filter ksc_curated.json
# entries that were mis-tagged as STAR during ETL.
_COVER_LETTER_RE = re.compile(
    r"(dear\s|to\s+whom\s+it\s+may\s|attn:|i\s+am\s+writing\s+to"
    r"|sincerely,|kind\s+regards,|yours\s+faithfully"
    r"|\d+/\d+\s+[a-z]+\s+street|\d+\s+[a-z]+\s+street\s+[a-z]+\s+vic)",
    re.IGNORECASE,
)


def _looks_like_cover_letter(text: str) -> bool:
    """Return True if the text appears to be a cover letter or address block."""
    return bool(_COVER_LETTER_RE.search(text[:500]))


_BULLET_MARKER_RE = re.compile(r"(?:^|\s)[*•▪]\s")


def _looks_like_list_document(text: str) -> bool:
    """Return True for bullet-list documents (resume sections, guides) mis-typed as STAR."""
    limit = _ats_data.get("ksc", {}).get("criterion_matching", {}).get("max_bullet_markers")
    return limit is not None and len(_BULLET_MARKER_RE.findall(text)) >= limit


# ──────────────────────────────────────────────────────────────────────
# KSC Engine
# ──────────────────────────────────────────────────────────────────────

# ──────────────────────────────────────────────────────────────────────
# Criterion Matching (generic, PD-independent; config: ats_rules.json → ksc)
# ──────────────────────────────────────────────────────────────────────

_WORD_RE = re.compile(r"[a-z0-9][a-z0-9+&']*")
_STEM_SUFFIXES = ("ational", "ations", "ation", "ments", "ment", "ings", "ing", "ised",
                  "ises", "ise", "ized", "izes", "ize", "ies", "es", "ed", "s")


def _matching_rules() -> dict[str, Any]:
    return _ats_data.get("ksc", {}).get("criterion_matching", {})


def _scoring_rules() -> dict[str, Any]:
    return _ats_data.get("ksc", {}).get("response_scoring", {})


def _normalise(text: str) -> str:
    return re.sub(r"[-/]", " ", (text or "").lower())


def _stem(word: str) -> str:
    """Crude suffix strip + 7-char prefix, so plan/plans/planning and
    organised/organisational collapse together."""
    for suffix in _STEM_SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3 and not word.endswith("ss"):
            word = word[: -len(suffix)] + ("y" if suffix == "ies" else "")
            break
    if len(word) > 3 and word[-1] == word[-2] and word[-1] not in "aeiou":
        word = word[:-1]
    return word[:7]


def _content_stems(text: str) -> set[str]:
    stop = set(_matching_rules().get("stopwords", []))
    return {_stem(w) for w in _WORD_RE.findall(_normalise(text)) if w not in stop and len(w) > 2}


def extract_key_phrases(criterion_text: str) -> list[str]:
    """Split a criterion into the short phrases a panel or ATS would look for.

    Removes PD lead-ins ("demonstrated ability to"), splits on punctuation and
    list words, trims stopwords from each fragment's edges, and drops fragments
    with no content word. Lowercased, order-preserving, deduplicated.
    """
    rules = _matching_rules()
    stop = set(rules.get("stopwords", []))
    text = _normalise(criterion_text)
    for lead_in in sorted(rules.get("lead_in_prefixes", []), key=len, reverse=True):
        text = re.sub(r"\b" + re.escape(lead_in) + r"\b", ",", text)
    split_words = "|".join(re.escape(w) for w in rules.get("phrase_split_words", []))
    pattern = r"[,;.:()]" + (r"|\b(?:" + split_words + r")\b" if split_words else "")

    phrases: list[str] = []
    for fragment in re.split(pattern, text):
        words = _WORD_RE.findall(fragment)
        while words and words[0] in stop:
            words.pop(0)
        while words and words[-1] in stop:
            words.pop()
        phrase = " ".join(words)
        if phrase and _content_stems(phrase) and phrase not in phrases:
            phrases.append(phrase)
    return phrases


def _idf_relevance(
    criterion_stems: set[str],
    doc_stems: list[set[str]],
    min_stems: int,
) -> list[float]:
    """IDF-weighted overlap of criterion stems with each document; 0.0 below min_stems.

    BM25-style length normalisation (``length_norm_b``) stops long multi-topic
    documents, e.g. whole resumes mis-typed as STAR, winning on breadth alone.
    """
    n_docs = len(doc_stems)
    if not n_docs:
        return []
    b = _matching_rules().get("length_norm_b", 0.75)
    avg_len = sum(len(d) for d in doc_stems) / n_docs or 1.0
    df = {s: sum(1 for d in doc_stems if s in d) for s in criterion_stems}
    scores = []
    for stems in doc_stems:
        hits = criterion_stems & stems
        if len(hits) < min_stems:
            scores.append(0.0)
            continue
        idf = sum(math.log((n_docs + 1) / (df[s] + 1)) for s in hits)
        scores.append(idf / (1 - b + b * len(stems) / avg_len))
    return scores


def score_ksc(
    criterion_text: str,
    response: dict[str, str],
    target_role: str = "",
) -> dict[str, Any]:
    """Score one KSC response for ATS keyword coverage and panel-rubric basics.

    Local and deterministic. Returns the measurements plus a ``warnings`` list.
    ``keyword_coverage`` is None when the criterion yields no key phrases.
    """
    rules = _scoring_rules()
    sections = [response.get(k, "") for k in ("context", "action", "result")]
    bullets = [v for k, v in response.items() if k.startswith("support_bullet_")]
    full_text = " ".join(s for s in sections + bullets if s)
    response_stems = _content_stems(full_text)
    criterion_stems = _content_stems(criterion_text)

    phrases = extract_key_phrases(criterion_text)
    matched = [p for p in phrases if _content_stems(p) <= response_stems]
    missing = [p for p in phrases if p not in matched]
    coverage = round(len(matched) / len(phrases), 2) if phrases else None

    opener_text = next((s for s in sections if s.strip()), "")
    opener = re.split(r"(?<=[.!?])\s+", opener_text.strip())[0] if opener_text else ""
    opener_stems = _content_stems(opener)
    overlap = (len(opener_stems & criterion_stems) / len(opener_stems)) if opener_stems else 0.0
    restatement = (
        len(opener_stems) >= rules.get("restatement_min_stems", 4)
        and overlap >= rules.get("restatement_overlap", 0.6)
    )

    known = _normalise(f"{criterion_text} {target_role}")
    proper_nouns = {
        m.group(0) for m in re.finditer(r"(?<![.!?]\s)(?<!^)\b[A-Z][A-Za-z&]+\b", full_text)
        if m.group(0) != "I" and m.group(0).lower() not in known
    }
    numbers = re.findall(r"\b\d[\d,.%]*\b(?!\s*(?:years?|yrs?)\b)", full_text)
    has_example = bool(proper_nouns or numbers)

    i_count = len(re.findall(r"\bI\b|\b[Mm]y\b|\b[Mm]e\b", full_text))
    we_count = len(re.findall(r"\b(?:[Ww]e|[Oo]ur|[Uu]s)\b", full_text))

    outcome_text = (response.get("result") or full_text).lower()
    has_outcome = bool(re.search(r"\d", outcome_text)) or any(
        re.search(r"\b" + re.escape(m) + r"\b", outcome_text)
        for m in rules.get("outcome_markers", [])
    )
    placeholders = [
        p for p in re.findall(r"\[\[?[^\]]*\]\]?", full_text)
        if not p.upper().startswith("[[VOICE_REVIEW")
    ]

    warnings: list[str] = []
    if coverage is not None and coverage < rules.get("min_keyword_coverage", 0.6):
        warnings.append(f"ats_coverage_low: {coverage:.0%} — missing {missing}")
    if restatement:
        warnings.append(f"restatement_opener: {overlap:.0%} of opening words come from the criterion")
    if not has_example:
        warnings.append("no_specific_example: no named service, organisation or figure beyond the criterion")
    if i_count == 0 or we_count > i_count:
        warnings.append(f"low_personal_agency: I/my={i_count} we/our={we_count}")
    if not has_outcome:
        warnings.append("no_outcome: result has no figure or outcome marker")
    if placeholders:
        warnings.append(f"unfilled_placeholder: {len(placeholders)}")

    return {
        "key_phrases": phrases,
        "matched_phrases": matched,
        "missing_phrases": missing,
        "keyword_coverage": coverage,
        "restatement_overlap": round(overlap, 2),
        "has_specific_example": has_example,
        "i_count": i_count,
        "we_count": we_count,
        "has_outcome": has_outcome,
        "placeholder_count": len(placeholders),
        "warnings": warnings,
    }


def parse_criteria(
    criteria_text: str,
    max_criteria: int | None = MAX_KSC_CRITERIA,
) -> list[dict[str, Any]]:
    """Parse selection criteria from position description text.

    Supports numbered lists, lettered lists, and bullet-point lists.
    Returns ``[{criterion_text, extracted_competencies}]``, capped at
    ``max_criteria`` (None = no cap).
    """
    if not criteria_text:
        return []

    # Split on common criterion patterns
    # e.g., "1.", "1)", "a.", "a)", "•", "-", or blank-line-separated paragraphs
    lines = criteria_text.strip().split("\n")
    criteria: list[dict[str, Any]] = []
    current: list[str] = []

    for line in lines:
        stripped = line.strip()
        if not stripped:
            if current:
                criteria.append(_build_criterion(" ".join(current)))
                current = []
            continue

        # Check for new criterion marker
        is_new = bool(re.match(
            r"^(?:\d+[.)]\s|[a-z][.)]\s|[•\-\*]\s|(?:criterion|criteria)\s*\d*\s*[:\-])",
            stripped, re.I,
        ))

        if is_new and current:
            criteria.append(_build_criterion(" ".join(current)))
            current = []

        # Strip the marker
        cleaned = re.sub(
            r"^(?:\d+[.)]\s*|[a-z][.)]\s*|[•\-\*]\s*|(?:criterion|criteria)\s*\d*\s*[:\-]\s*)",
            "", stripped, flags=re.I,
        )
        if cleaned:
            current.append(cleaned)

    if current:
        criteria.append(_build_criterion(" ".join(current)))

    return criteria if max_criteria is None else criteria[:max_criteria]


def _build_criterion(text: str) -> dict[str, Any]:
    """Build a criterion dict with the narrative competency_tags its text signals."""
    tag_keywords = _ats_data.get("ksc", {}).get("competency_tag_keywords", {})
    text_lower = text.lower().replace("-", " ")
    extracted = [
        tag for tag, phrases in tag_keywords.items()
        if any(phrase in text_lower for phrase in phrases)
    ]

    return {
        "criterion_text": _clean_text(text),
        "extracted_competencies": extracted,
    }


def build_ksc_response(
    criterion: dict[str, Any],
    narratives: list[dict[str, Any]],
    history: dict[str, Any],
    rosetta_stone: dict[str, dict[str, Any]],
    used_narratives: set[int] | None = None,
    bank_story: dict[str, Any] | None = None,
    use_llm: bool = True,
    trace: SelectionTrace | None = None,
) -> dict[str, Any]:
    """Build a CAR response for a single criterion.

    Narratives whose id() is in ``used_narratives`` are skipped, and the chosen
    one is added, so a multi-criterion run does not reuse one story.

    A ``bank_story`` (from ``assign_bank_stories``) is used verbatim, with no
    LLM rewrite; without one, the curated narratives are used.

    ``use_llm=False`` (dry runs) skips the external rewrite entirely.

    Returns ``{context, action, result, support_bullet_1, support_bullet_2, llm_used}``.
    """
    competencies = criterion.get("extracted_competencies", [])
    criterion_text = criterion.get("criterion_text", "")
    if used_narratives is not None:
        narratives = [n for n in narratives if id(n) not in used_narratives]

    if bank_story is not None:
        # Never emit optional_line automatically.
        response = {
            "context": bank_story.get("situation", ""),
            "action": bank_story.get("action", ""),
            "result": bank_story.get("result", ""),
        }
        matched: list[dict[str, Any]] = []
        if trace is not None:
            trace.add(bank_story)
    else:
        # KSC narrative guard: exclude cover letters and address blocks mis-tagged
        # as STAR in ksc_curated.json during ETL. Uses content-based detection.

        # Select the best narrative for this criterion
        matched = select_narratives(
            narratives=narratives,
            competency_targets=competencies,
            narrative_types=["STAR", "CAR"],
            max_count=1,
            exclude_cover_letters=True,
            criterion_text=criterion_text,
        )

        if not matched:
            matched = select_narratives(
                narratives=narratives,
                competency_targets=competencies,
                narrative_types=["STAR", "CAR", "achievement", "evidence"],
                max_count=1,
                exclude_cover_letters=True,
                criterion_text=criterion_text,
            )

        response = {"context": "", "action": "", "result": ""}

    llm_used = False
    if matched:
        narrative = matched[0]
        if used_narratives is not None:
            used_narratives.add(id(narrative))
        if trace is not None:
            trace.add_narrative(narrative)
        full_text = _clean_text(narrative.get("full_text", ""))

        # Attempt LLM-driven recruiter rewrite first; fall back to heuristic split
        llm_car = _rewrite_car_with_llm(full_text, criterion_text, competencies, history) if use_llm else None
        llm_used = llm_car is not None
        if llm_car:
            response.update(llm_car)
        else:
            # Heuristic fallback: split on sentence boundaries into rough CAR thirds
            sentences = re.split(r"(?<=[.!?])\s+", full_text)
            total = len(sentences)
            if total >= 3:
                ctx_end = max(1, total // 4)
                act_end = max(ctx_end + 1, total * 3 // 4)
                response["context"] = " ".join(sentences[:ctx_end])
                response["action"] = " ".join(sentences[ctx_end:act_end])
                response["result"] = " ".join(sentences[act_end:])
            elif total == 2:
                response["context"] = sentences[0]
                response["action"] = sentences[1]
                response["result"] = "[[NEEDS_REVIEW: result section could not be extracted from available narrative]]"
            elif total == 1:
                response["context"] = sentences[0]
                response["action"] = "[[NEEDS_REVIEW: action section could not be extracted from available narrative]]"
                response["result"] = "[[NEEDS_REVIEW: result section could not be extracted from available narrative]]"

    # Select supporting bullets from career history
    support_bullets = _select_support_bullets(
        history, competencies, max_bullets=MAX_KSC_SUPPORT_BULLETS,
        criterion_text=criterion_text, trace=trace,
    )
    for idx, bullet in enumerate(support_bullets, start=1):
        response[f"support_bullet_{idx}"] = bullet

    response["llm_used"] = llm_used
    return response


_STORY_TIER_ORDER = {"confirmed": 0, "ready_for_targeted_review": 1}
_PLACEHOLDER_RE = re.compile(r"\[\[|\{\{|[<\[](?:TODO|TBD|FILL|INSERT|PLACEHOLDER)\b", re.IGNORECASE)


def _story_emitted_text(story: dict[str, Any]) -> str:
    return " ".join(str(story.get(k) or "") for k in ("situation", "action", "result")).strip()


def _tier2_disclosure_allowed(
    criterion_text: str,
    target_role: str = "",
    job_ad_text: str = "",
) -> bool:
    """True when enforceable Tier 2 disclosure guards are satisfied.

    Tier 2 requires either that the criterion asks for lived experience / peer work /
    cultural competence, or that the role signals an identified or peer role. Job ad
    text must name one explicitly: "identified risks" or "peer supervision" do not count.
    """
    rules = load_policy()["story_rules"]
    crit_norm = re.sub(r"[-/]", " ", (criterion_text or "").lower())
    if any(
        re.search(rf"\b{re.escape(kw.lower())}\b", crit_norm)
        for kw in rules.get("tier2_criterion_keywords", [])
    ):
        return True
    return any(
        re.search(rf"\b{re.escape(kw.lower())}\b", re.sub(r"[-/]", " ", (text or "").lower()))
        for text, key in ((target_role, "tier2_role_keywords"), (job_ad_text, "tier2_job_ad_phrases"))
        for kw in rules.get(key, [])
    )


def _enforce_story_flags(
    story: dict[str, Any],
    emitted_text: str,
    honest_limitation_count: int = 0,
) -> str | None:
    """Enforce applicable story flags on emitted text.

    Returns None when every applicable flag can be machine-verified against
    ``emitted_text`` (and application state), or a skip reason code if a guard
    is violated or cannot be enforced automatically.
    """
    flags = [str(f).strip() for f in (story.get("flags") or []) if str(f).strip()]
    if not flags:
        return None

    low_text = emitted_text.lower()
    opt_line = str(story.get("optional_line") or "").strip()

    for flag in flags:
        low_flag = flag.lower()

        # 1. Unresolved validation guard (also checked earlier, kept defensively)
        if "needs validation" in low_flag:
            return "needs_validation"

        # 2. General-use prohibition (e.g. S24 TARGETED REVIEW ONLY: Not for general unreviewed use)
        if "not for general" in low_flag:
            return "flag_guard_unenforceable"

        # 3. Pairing guard (enforced across application in assign_bank_stories)
        if low_flag.startswith("pairing guard:"):
            continue

        # 4. Disclosure guard on optional_line / tier
        if low_flag.startswith("disclosure guard:") or low_flag.startswith("tier 3:"):
            if opt_line and opt_line.lower() in low_text:
                return "flag_guard_violated"
            if (story.get("disclosure_tier") or 0) >= 3:
                return "disclosure_tier"
            continue

        # 5. Honest-limitation cap ("Use at most one honest-limitation story per application.")
        if "at most one honest-limitation story per application" in low_flag:
            if honest_limitation_count >= 1:
                return "flag_guard_violated"
            continue

        # 6. Attribution guard ("Keep the 15% growth only with the exact attribution '...'")
        if "keep the 15% growth only with the exact attribution" in low_flag:
            m = re.search(r"exact attribution ['\"]([^'\"]+)['\"]", flag, re.IGNORECASE)
            required_phrase = m.group(1).lower() if m else "my manager's portfolio grew by 15%"
            if "15%" in low_text and required_phrase not in low_text:
                return "flag_guard_violated"
            if re.search(r"\b(?:my|own|personal)\s+portfolio\b", low_text):
                return "flag_guard_violated"
            if re.search(r"graduate business banker.*\b(?:caused|led to)\b.*project analyst", low_text):
                return "flag_guard_violated"
            continue

        # 7. Role-anchor guard ("without using the unconfirmed 'Unknown' Subject Matter Expert...")
        if low_flag.startswith("role note:"):
            if "subject matter expert" in low_text:
                return "flag_guard_violated"
            continue

        # 8. Exclusions guard ("Excel financial modelling and the source '£' typo are omitted.")
        if low_flag.startswith("exclusions:"):
            if "£" in emitted_text or "financial modelling" in low_text or "financial modeling" in low_text:
                return "flag_guard_violated"
            continue

        # 9. Evidence boundary guard (S23: Re-Wired v2.0 / cadence / measured outcome)
        if low_flag.startswith("evidence boundary:"):
            if "re-wired" in low_text or "rewired" in low_text:
                return "flag_guard_violated"
            if "banyule" in low_flag:
                # S24 style unnamed-service / no-voucher boundary
                if "banyule" in low_text or "voucher" in low_text or "material aid" in low_text:
                    return "flag_guard_violated"
            continue

        # 10. Specific factual/phrasing guards on confirmed stories:
        if "if you can" in low_flag:
            # Optional editorial polish note (e.g. "'Asked the right questions' is vague: name one question if you can.")
            continue

        if "racism was resolved" in low_flag or "future abuse was prevented" in low_flag:
            if re.search(r"racism\s+was\s+resolved|prevented\s+future\s+abuse|future\s+abuse\s+was\s+prevented", low_text):
                return "flag_guard_violated"
            continue

        if "suggested group launching" in low_flag or "never claim it was set up" in low_flag:
            if re.search(r"\b(?:group|it)\s+was\s+(?:set\s+up|launched|established)\b|\blaunched\s+the\s+group\b", low_text):
                return "flag_guard_violated"
            continue

        if "end date: nov 2019" in low_flag and "dec 2019" in low_flag:
            if re.search(r"\bdec(?:ember)?\s+2019\b", low_text):
                return "flag_guard_violated"
            continue

        if "never write 2,000 in the first person" in low_flag:
            for sent in re.split(r"(?<=[.!?])\s+", emitted_text):
                s_low = sent.lower()
                if ("2,000" in s_low or "2000" in s_low) and re.search(r"\b(?:i|my)\b", s_low) and not re.search(r"\b(?:our\s+team|team|we)\b", s_low):
                    return "flag_guard_violated"
            continue

        if "never 36 students" in low_flag or "never say 'managed the project'" in low_flag:
            if re.search(r"\b36\b", low_text) or "managed the project" in low_text:
                return "flag_guard_violated"
            continue

        if "use the thesis once, in the opening" in low_flag:
            if "despite being good at my job" in low_text or "spearheaded" in low_text:
                return "flag_guard_violated"
            continue

        if "simulated assessment, not a real client" in low_flag:
            if not re.search(r"\b(?:simulated|simulation|actors?\s+playing|role[- ]?play|assessed\s+us\s+with\s+actors)\b", low_text):
                return "flag_guard_violated"
            continue

        # Generic quoted "never say/claim/write '...'" pattern
        quoted_bans = re.findall(r"\bnever\s+(?:say|write|claim|use)\s+['\"]([^'\"]+)['\"]", flag, re.IGNORECASE)
        if quoted_bans:
            if any(b.lower() in low_text for b in quoted_bans):
                return "flag_guard_violated"
            continue

        # Unknown / unstructured flag that cannot be verified automatically
        return "flag_guard_unenforceable"

    return None


def _is_honest_limitation_story(story: dict[str, Any]) -> bool:
    return any(
        "at most one honest-limitation story per application" in str(f).lower()
        for f in (story.get("flags") or [])
    )


def _story_skip_reason(story: dict[str, Any]) -> str | None:
    """Return why a story cannot enter the candidate pool, or None if eligible."""
    rules = load_policy()["story_rules"]
    sid = str(story.get("id") or "")
    if sid in set(rules.get("excluded_ids", [])):
        return "excluded_story"
    if story.get("status") not in _STORY_TIER_ORDER:
        return "not_eligible_status"
    emitted = _story_emitted_text(story)
    if not emitted or _PLACEHOLDER_RE.search(emitted):
        return "unresolved_text"
    if any("NEEDS VALIDATION" in str(f).upper() for f in (story.get("flags") or [])):
        return "needs_validation"
    tier = story.get("disclosure_tier")
    if tier is not None:
        if tier >= 3 or tier > rules.get("max_auto_disclosure_tier", 2):
            return "disclosure_tier"
        if tier == 1:
            # Tier 1 (pronouns / First Nations place names) requires org convention guard we cannot verify offline
            return "disclosure_guard_unenforceable"
    leaf = classify_leaf(story)
    if leaf.status != "allow":
        return leaf.status
    if leaf.qc_flags:
        return leaf.qc_flags[0]
    return None


def _story_metadata_tiebreak(
    story: dict[str, Any],
    criterion_text: str,
    competencies: list[str] | None = None,
) -> tuple[int, int]:
    """Metadata tie-breaker used ONLY within the same status tier and equal content relevance."""
    crit_stems = _content_stems(criterion_text)
    comp_set = {c.lower() for c in (competencies or [])}
    story_tags = {str(t).lower() for t in (story.get("competency_tags") or []) if t}
    tag_hits = len(comp_set & story_tags) if comp_set else 0
    meta_stems = _content_stems(
        " ".join(
            str(x)
            for x in (
                story.get("title") or "",
                story.get("role") or "",
                story.get("organisation_context") or "",
                *(story.get("competency_tags") or []),
            )
            if x
        )
    )
    meta_overlap = len(crit_stems & meta_stems)
    return (tag_hits, meta_overlap)


def _application_conflict(sid: str, held: set[str]) -> tuple[str, str] | None:
    """Return (reason code, reason text) if adding ``sid`` to ``held`` breaks a cross-document rule."""
    rules = load_policy()["story_rules"]["cross_document_rules"]
    after = held | {sid}
    for rule in rules["forbidden_pairs"]:
        if sid in rule["ids"] and after.issuperset(rule["ids"]):
            return "pairing_conflict", rule["reason"]
    for rule in rules["max_per_application"]:
        if sid in rule["ids"] and len(after & set(rule["ids"])) > rule["max"]:
            return "max_per_application", rule["reason"]
    return None


def assign_bank_stories(
    criteria_texts: list[str],
    answer_bank: list[dict[str, Any]],
    trace: SelectionTrace | None = None,
    *,
    target_role: str = "",
    job_ad_text: str = "",
    application_story_ids: set[str] | None = None,
) -> list[dict[str, Any] | None]:
    """Assign at most one eligible answer-bank story to each criterion.

    Rules enforced:
    - Content relevance threshold (``min_selection_stems`` / IDF score > 0) preserved.
    - Eligible ``confirmed`` stories outrank ``ready_for_targeted_review`` stories.
    - Metadata (competency_tags, title, role, organisation_context) breaks ties ONLY
      within a status tier at equal content relevance.
    - Excludes ``S24`` and ``disclosure_tier >= 3`` by default; allows Tier 2 only
      when enforceable disclosure guards hold for the criterion/role.
    - Enforces applicable flags on emitted text; skips stories whose guard fails or
      cannot be enforced.
    - Applies ``cross_document_rules`` against ``application_story_ids`` (stories held
      by earlier documents) plus this call's picks, and adds the picks to that set.
    - Without an application ID (None), withholds ``require_application_id_for`` stories.
    """
    picks: list[dict[str, Any] | None] = [None] * len(criteria_texts)
    rules = load_policy()["story_rules"]
    scope = rules["application_scope"]
    needs_application_id = set(
        scope["require_application_id_for"]
        if scope["enabled"] and scope["fail_closed_without_application_id"] and application_story_ids is None
        else []
    )
    any_tier2_allowed = any(
        _tier2_disclosure_allowed(text, target_role=target_role, job_ad_text=job_ad_text)
        for text in criteria_texts
    )
    pool: list[dict[str, Any]] = []
    skipped_seen: set[tuple[str, str]] = set()

    def record_skip(sid: str, reason: str, detail: str | None = None) -> None:
        if trace is not None and (sid, reason) not in skipped_seen:
            skipped_seen.add((sid, reason))
            trace.stories_skipped.append({"id": sid, "reason": reason, **({"detail": detail} if detail else {})})

    for story in answer_bank:
        sid = str(story.get("id") or "")
        reason = _story_skip_reason(story)
        if reason is not None:
            record_skip(sid, reason)
            continue
        if (story.get("disclosure_tier") or 0) == 2 and not any_tier2_allowed:
            record_skip(sid, "disclosure_tier")
            continue
        # Pre-check static flag enforceability on emitted text before pool IDF calculation
        static_flag_reason = _enforce_story_flags(
            story,
            _story_emitted_text(story),
            honest_limitation_count=0,
        )
        if static_flag_reason is not None:
            record_skip(sid, static_flag_reason)
            continue
        if sid in needs_application_id:
            record_skip(sid, "application_id_required")
            continue
        pool.append(story)

    if not pool:
        return picks

    story_stems = [
        _content_stems(" ".join([
            *s.get("answers", []), s.get("situation", ""), s.get("action", ""), s.get("result", ""),
        ]))
        for s in pool
    ]
    min_stems = _matching_rules().get("min_selection_stems", 2)
    parsed_comps = [_build_criterion(text).get("extracted_competencies", []) for text in criteria_texts]

    # Candidate pairs meeting the content relevance threshold (score > 0).
    # Sort order:
    # 1. status tier ascending (confirmed=0 outranks ready_for_targeted_review=1)
    # 2. content relevance descending (-round(score, 6))
    # 3. metadata tie-breaker descending (only breaks ties within tier + equal score)
    # 4. criterion index, pool index for determinism
    pairs: list[tuple[int, float, int, int, int, int]] = []
    tier2_blocked_candidates: dict[str, bool] = {}

    for c_idx, text in enumerate(criteria_texts):
        scores = _idf_relevance(_content_stems(text), story_stems, min_stems)
        tier2_ok = _tier2_disclosure_allowed(text, target_role=target_role, job_ad_text=job_ad_text)
        for s_idx, score in enumerate(scores):
            if score <= 0:
                continue
            story = pool[s_idx]
            sid = str(story.get("id") or "")
            if (story.get("disclosure_tier") or 0) == 2 and not tier2_ok:
                tier2_blocked_candidates.setdefault(sid, False)
                continue
            if (story.get("disclosure_tier") or 0) == 2 and tier2_ok:
                tier2_blocked_candidates[sid] = True
            status_rank = _STORY_TIER_ORDER[story["status"]]
            tag_hits, meta_overlap = _story_metadata_tiebreak(story, text, parsed_comps[c_idx])
            pairs.append((status_rank, -round(score, 6), -tag_hits, -meta_overlap, c_idx, s_idx))

    for sid, any_ok in tier2_blocked_candidates.items():
        if not any_ok:
            record_skip(sid, "disclosure_tier")

    taken: set[int] = set()
    chosen_ids: set[str] = set(application_story_ids or set())
    honest_limitation_used = 0

    for _, _, _, _, c_idx, s_idx in sorted(pairs):
        if picks[c_idx] is not None or s_idx in taken:
            continue
        story = pool[s_idx]
        sid = str(story.get("id") or "")
        conflict = _application_conflict(sid, chosen_ids)
        if conflict is not None:
            record_skip(sid, *conflict)
            continue
        flag_reason = _enforce_story_flags(
            story,
            _story_emitted_text(story),
            honest_limitation_count=honest_limitation_used,
        )
        if flag_reason is not None:
            record_skip(sid, flag_reason)
            continue
        picks[c_idx] = story
        taken.add(s_idx)
        chosen_ids.add(sid)
        if application_story_ids is not None:
            application_story_ids.add(sid)
        if _is_honest_limitation_story(story):
            honest_limitation_used += 1

    return picks


def _select_support_bullets(
    history: dict[str, Any],
    competencies: list[str],
    max_bullets: int = 2,
    criterion_text: str = "",
    trace: SelectionTrace | None = None,
) -> list[str]:
    """Select supporting bullets from career history that match
    the criterion's competencies, falling back to criterion word overlap
    when no bullet matches by tag."""
    candidates: list[tuple[int, int, str, dict[str, Any]]] = []
    fallback: list[tuple[int, int, str, dict[str, Any]]] = []
    criterion_stems = _content_stems(criterion_text)
    min_stems = _matching_rules().get("min_bullet_stems", 2)

    for role_idx, role in enumerate(history.get("roles", [])):
        for ach_idx, achievement in enumerate(role.get("achievements", [])):
            if not is_citable_leaf(achievement, role, require_lineage="source_lineage" in achievement):
                continue
            text = _bullet_text(achievement)
            if not text:
                continue

            tags = [
                t.lower().replace("_", " ")
                for t in achievement.get("domain_tags", [])
                if isinstance(t, str)
            ]
            match_count = sum(1 for c in competencies if c in " ".join(tags))

            if match_count > 0:
                candidates.append((match_count, role_idx * 100 + ach_idx, text, achievement))
            elif criterion_stems:
                overlap = len(criterion_stems & _content_stems(text))
                if overlap >= min_stems:
                    fallback.append((overlap, role_idx * 100 + ach_idx, text, achievement))

    candidates = candidates or fallback
    candidates.sort(key=lambda item: (-item[0], item[1]))
    if trace is not None:
        for item in candidates[:max_bullets]:
            trace.add(item[3])
    return [item[2] for item in candidates[:max_bullets]]


# ──────────────────────────────────────────────────────────────────────
# KSC Word Count Validation
# ──────────────────────────────────────────────────────────────────────

def validate_ksc_word_counts(
    response: dict[str, str],
) -> list[str]:
    """Validate word counts for each CAR section.

    Returns a list of warning strings for out-of-range sections.
    """
    warnings: list[str] = []

    for section in ("context", "action", "result"):
        text = response.get(section, "")
        word_count = len(text.split()) if text else 0
        min_words, max_words = KSC_WORD_TARGETS.get(section, (0, 9999))

        if word_count < min_words:
            warnings.append(
                f"ksc_{section}_too_short: {word_count} words (min {min_words})"
            )
        elif word_count > max_words:
            warnings.append(
                f"ksc_{section}_too_long: {word_count} words (max {max_words})"
            )

    # Total word count
    total = sum(
        len(response.get(s, "").split())
        for s in ("context", "action", "result")
    )
    min_total, max_total = KSC_WORD_TARGETS["total"]
    if total < min_total:
        warnings.append(f"ksc_total_too_short: {total} words (min {min_total})")
    elif total > max_total:
        warnings.append(f"ksc_total_too_long: {total} words (max {max_total})")

    return warnings


# ──────────────────────────────────────────────────────────────────────
# Cover Letter Closing
# ──────────────────────────────────────────────────────────────────────

def generate_closing_paragraph(
    config: GenerationConfig,
    keyword_scores: dict[str, float],
) -> str:
    """Generate an employer-specific closing paragraph.

    Deterministic fallback (no Gemini API).
    """
    target = _clean_text(config.target_role)
    top_domains = list(keyword_scores.keys())[:2]
    domain_phrase = " and ".join(
        d.replace("_", " ") for d in top_domains
    ) if top_domains else "community services"

    # Formal register: outcome first, the ask third. No self-assessment directed at
    # the panel. No hardcoded tenure/volunteer facts — only domain_phrase and target
    # are in scope here (no selected_roles in this function's signature).
    # Removed: "I am confident that" (review phrase), "I believe my combination"
    # (review phrase), "proven track record of delivering results" (banned phrase).
    # See docs/voice/voice-authenticity-profile.md §Banned phrases +
    # config/llm-specs/agent-operating-spec.md (+JOB): direct opening, no apology openers.
    if config.employer_type == EmployerType.GOVERNMENT:
        return (
            f"The selection criteria are directly addressed by the {domain_phrase} "
            f"work documented in this application. "
            f"I am available for interview at the panel's convenience."
        )
    elif config.employer_type == EmployerType.NFP:
        return (
            f"Work in {domain_phrase} has included both paid roles and sustained "
            f"unpaid volunteering in the sector. "
            f"I would welcome the chance to discuss the {target} position."
        )
    else:
        return (
            f"The {target} position sits within {domain_phrase} — "
            f"the sector I have been working in. "
            f"I would appreciate the opportunity to discuss it directly."
        )
