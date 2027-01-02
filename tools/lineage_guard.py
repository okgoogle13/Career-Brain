#!/usr/bin/env python3
"""
Leaf-level source and QC guard for Career Brain Phase 5.

Classifies achievements, narratives and skills against config/lineage_policy.json
and builds filtered copies of the engines. Never modifies database/*.json.

Run directly for a read-only audit that prints counts only.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

BASE = Path(__file__).parent.parent
POLICY_PATH = BASE / "config" / "lineage_policy.json"
REDACTION_PATH = BASE / "config" / "redaction_patterns.json"

ORIGINAL_TEXT_FIELDS = ("raw_text", "full_text", "text", "achievement", "situation", "action", "result")
REWRITE_TEXT_FIELDS = ("suggested_rewrite",)
TEXT_FIELDS = (*ORIGINAL_TEXT_FIELDS, *REWRITE_TEXT_FIELDS)
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
REASON_LABELS = {"quarantine": "provenance_unconfirmed"}


class LeafStatus(NamedTuple):
    status: str  # allow | quarantine | block | missing_lineage
    qc_flags: tuple[str, ...]


@lru_cache(maxsize=1)
def load_policy() -> dict[str, Any]:
    return json.loads(POLICY_PATH.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _blocked_text_re() -> re.Pattern[str]:
    redaction = json.loads(REDACTION_PATH.read_text(encoding="utf-8"))
    # The shared patterns carry their own leading (?i), which is only valid at the start.
    identifiers = [p.removeprefix("(?i)") for p in redaction["red_block"]["government_identifiers"]]
    return re.compile("|".join([*load_policy()["clinical_block_regex"], *identifiers]), re.IGNORECASE)


@lru_cache(maxsize=1)
def _qc2_re() -> re.Pattern[str]:
    return re.compile("|".join(load_policy()["qc2_regex"]), re.IGNORECASE)


def lineage_sources(item: dict[str, Any]) -> list[str]:
    """Return ``source_lineage`` as a list of non-empty strings."""
    lineage = item.get("source_lineage") or []
    raw = [lineage] if isinstance(lineage, str) else lineage
    return [s.strip() for s in raw if isinstance(s, str) and s.strip()]


@lru_cache(maxsize=None)
def classify_source(source: str) -> str:
    """Classify one lineage string as block, quarantine or allow."""
    policy = load_policy()
    name = re.sub(r"[_-]", " ", source.lower())
    name = " ".join(name.split())
    if any(s in name for s in policy["block_literals"]) or any(
        re.search(p, name) for p in policy["block_regex"]
    ):
        return "block"
    if any(s in name for s in policy["quarantine_literals"]):
        return "quarantine"
    return "allow"


def _month_index(value: Any) -> int | None:
    """Convert a date such as "Aug 2017" to a month count.

    A bare year maps to its January. Ongoing roles sort last; unknown is None.
    """
    text = str(value or "").strip().lower()
    if text in ("present", "current", "ongoing"):
        return 9999 * 12
    year = re.search(r"\d{4}", text)
    if not year:
        return None
    month = re.search("|".join(MONTHS), text)
    return int(year.group()) * 12 + (MONTHS.index(month.group()) if month else 0)


def _role_conflicts(role: dict[str, Any]) -> bool:
    """True if the role contradicts the confirmed QC1 finance timeline."""
    qc1 = load_policy()["qc1"]
    if any(all(role.get(k) == v for k, v in dup.items()) for dup in qc1["duplicate_roles"]):
        return True
    if not re.search(qc1["employer_regex"], role.get("company") or "", re.IGNORECASE):
        return False
    limit = _month_index(qc1["latest_role_end"])
    dates = (_month_index(role.get("start_date")), _month_index(role.get("end_date")))
    return any(d is not None and limit is not None and d > limit for d in dates)


def _qc_hits_in_text(text: str, employer_context: str = "") -> set[str]:
    """Return {'qc1', 'qc2'} hits found in a text string (plus employer context)."""
    if not text:
        return set()
    qc1 = load_policy()["qc1"]
    hits: set[str] = set()
    has_year = bool(re.search(rf"\b{re.escape(qc1['text_year'])}\b", text))
    has_employer = bool(
        re.search(qc1["employer_regex"], text, re.IGNORECASE)
        or (employer_context and re.search(qc1["employer_regex"], employer_context, re.IGNORECASE))
    )
    if has_year and has_employer:
        hits.add("qc1")
    if _qc2_re().search(text):
        hits.add("qc2")
    return hits


def classify_leaf(item: dict[str, Any], parent_role: dict[str, Any] | None = None) -> LeafStatus:
    """Classify one achievement, narrative, story or skill by its sources and text."""
    orig_text = "\n".join(str(item.get(f) or "") for f in ORIGINAL_TEXT_FIELDS if item.get(f))
    rew_text = "\n".join(str(item.get(f) or "") for f in REWRITE_TEXT_FIELDS if item.get(f))
    text = "\n".join(t for t in (orig_text, rew_text) if t)

    statuses = {classify_source(s) for s in lineage_sources(item)}
    if _blocked_text_re().search(orig_text) or _blocked_text_re().search(rew_text):
        status = "block"
    elif not statuses:
        status = "missing_lineage"
    else:
        # Worst source wins, except that an aggregated skill needs only one allowed source.
        order = ("block", "quarantine", "allow")
        status = next(s for s in (reversed(order) if "skill_name" in item else order) if s in statuses)

    employer_ctx = " ".join(
        str(x)
        for x in (
            item.get("organisation_context") or "",
            (parent_role or {}).get("company") or "",
            (parent_role or {}).get("role") or "",
        )
        if x
    )
    hit_set = _qc_hits_in_text(orig_text, employer_ctx) | _qc_hits_in_text(rew_text, employer_ctx)
    if parent_role is not None and _role_conflicts(parent_role):
        hit_set.add("qc1")
    flags = tuple(q for q in ("qc1", "qc2") if q in hit_set)
    return LeafStatus(status, flags)


def contradicts_confirmed(item: dict[str, Any], parent_role: dict[str, Any] | None = None) -> bool:
    """True if a history bullet matches a ``contradicted_claims`` rule in the policy."""
    role = parent_role or {}
    company = (role.get("company") or "").strip()
    end = _month_index(role.get("end_date"))
    texts = [str(item[f]) for f in TEXT_FIELDS if item.get(f)]
    for claim in load_policy()["contradicted_claims"]:
        if "employer_regex" in claim and not re.search(claim["employer_regex"], company, re.IGNORECASE):
            continue
        if "role_end_after" in claim and (end is None or end <= _month_index(claim["role_end_after"])):
            continue
        for text in texts:
            if re.search(claim["pattern"], text, re.IGNORECASE) and not (
                "unless" in claim and re.search(claim["unless"], text, re.IGNORECASE)
            ):
                return True
    return False


def is_citable_leaf(
    item: dict[str, Any],
    parent_role: dict[str, Any] | None = None,
    *,
    require_lineage: bool = True,
) -> bool:
    """True if a leaf is eligible citable evidence (no block/quarantine/QC/needs_review/contradicted claim, no unvetted narratives)."""
    if item.get("needs_review"):
        return False
    # Curated narratives in ksc_curated.json carry vetted=False and are never citable evidence.
    if item.get("vetted") is False:
        return False
    leaf = classify_leaf(item, parent_role)
    if leaf.qc_flags or contradicts_confirmed(item, parent_role):
        return False
    if leaf.status == "allow":
        return True
    if not require_lineage and leaf.status == "missing_lineage" and "source_lineage" not in item:
        return True
    return False


def is_selectable_leaf(item: dict[str, Any], parent_role: dict[str, Any] | None = None) -> bool:
    """Strict citable eligibility: missing lineage, curated narratives and needs_review are never used."""
    return is_citable_leaf(item, parent_role, require_lineage=True)


def eligible_skill_sources(
    skill: dict[str, Any],
    eligible_evidence_sources: set[str] | None = None,
) -> list[str]:
    """Return only eligible original IDs supporting a skill.

    Filters out block/quarantine sources, and when ``eligible_evidence_sources`` is
    provided, intersects with citable original sources so non-citable narrative/guide
    files are never reported as supporting evidence for mixed-source skills.
    """
    allowed = [s for s in lineage_sources(skill) if classify_source(s) == "allow"]
    if eligible_evidence_sources is not None:
        return [s for s in allowed if s in eligible_evidence_sources]
    return allowed


def count_qc_occurrences(
    history: dict[str, Any],
    narratives: dict[str, Any],
) -> dict[str, Any]:
    """Count QC1 and QC2 hits across both originals and rewrites before filtering."""
    totals: Counter[str] = Counter()
    by_field: dict[str, Counter[str]] = {"original": Counter(), "rewrite": Counter()}

    def scan_item(item: dict[str, Any], parent_role: dict[str, Any] | None = None) -> None:
        orig_text = "\n".join(str(item.get(f) or "") for f in ORIGINAL_TEXT_FIELDS if item.get(f))
        rew_text = "\n".join(str(item.get(f) or "") for f in REWRITE_TEXT_FIELDS if item.get(f))
        employer_ctx = " ".join(
            str(x)
            for x in (
                item.get("organisation_context") or "",
                (parent_role or {}).get("company") or "",
                (parent_role or {}).get("role") or "",
            )
            if x
        )
        role_qc1 = {"qc1"} if (parent_role is not None and _role_conflicts(parent_role)) else set()
        orig_hits = _qc_hits_in_text(orig_text, employer_ctx) | (role_qc1 if orig_text else set())
        rew_hits = _qc_hits_in_text(rew_text, employer_ctx) | (role_qc1 if rew_text else set())
        if role_qc1 and not orig_text and not rew_text:
            orig_hits |= role_qc1
        for q in orig_hits:
            by_field["original"][q] += 1
            totals[q] += 1
        for q in rew_hits:
            by_field["rewrite"][q] += 1
            totals[q] += 1

    for role in history.get("roles", []):
        for ach in role.get("achievements", []):
            scan_item(ach, role)
    for narrative in narratives.get("narratives", []):
        scan_item(narrative)

    return {
        "qc1": totals["qc1"],
        "qc2": totals["qc2"],
        "original": {"qc1": by_field["original"]["qc1"], "qc2": by_field["original"]["qc2"]},
        "rewrite": {"qc1": by_field["rewrite"]["qc1"], "qc2": by_field["rewrite"]["qc2"]},
    }


def _reasons(item: dict[str, Any], parent_role: dict[str, Any] | None = None) -> list[str]:
    leaf = classify_leaf(item, parent_role)
    reasons = [] if leaf.status == "allow" else [REASON_LABELS.get(leaf.status, leaf.status)]
    return [*reasons, *leaf.qc_flags]


def filter_engines(
    history: dict[str, Any],
    narratives: dict[str, Any],
    taxonomy: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, int]]:
    """Return filtered copies of the three engines plus counts by reason.

    One leaf can count under several reasons. The inputs are never modified.
    Curated narratives are never eligible factual evidence and are withheld.
    """
    counts: Counter[str] = Counter()

    roles = []
    for role in history.get("roles", []):
        kept = []
        for achievement in role.get("achievements", []):
            counts.update(_reasons(achievement, role))
            if contradicts_confirmed(achievement, role):
                counts["contradicts_confirmed"] += 1
            if achievement.get("needs_review"):
                counts["needs_review"] += 1
            elif is_citable_leaf(achievement, role, require_lineage=True):
                kept.append(achievement)
        if kept:
            roles.append({**role, "achievements": kept})
        else:
            counts["roles_dropped"] += 1

    kept_narratives = []
    for narrative in narratives.get("narratives", []):
        counts.update(_reasons(narrative))
        if narrative.get("needs_review"):
            counts["needs_review"] += 1
        # Curated narratives in ksc_curated.json are never eligible factual evidence.
        counts["curated_narrative_excluded"] += 1

    # Count original + rewrite QC hits before filtering so rewrite QC occurrences are included.
    qc_occurrences = count_qc_occurrences(history, narratives)
    for qc_key in ("qc1", "qc2"):
        if qc_occurrences[qc_key]:
            counts[qc_key] = qc_occurrences[qc_key]
        else:
            counts.pop(qc_key, None)

    skills = []
    for skill in taxonomy.get("skills_inventory", []):
        leaf = classify_leaf(skill)
        if leaf.status != "allow" or leaf.qc_flags:
            if leaf.status == "missing_lineage":
                counts["missing_lineage"] += 1
            counts["skills_dropped"] += 1
            continue
        supporting = eligible_skill_sources(skill)
        skills.append({**skill, "source_lineage": supporting})

    return (
        {**history, "roles": roles},
        {**narratives, "narratives": kept_narratives},
        {**taxonomy, "skills_inventory": skills},
        dict(sorted(counts.items())),
    )


def audit(
    history: dict[str, Any],
    narratives: dict[str, Any],
    taxonomy: dict[str, Any],
) -> dict[str, Any]:
    """Count guard hits per engine. Returns totals only, never text."""

    def tally(items: list[tuple[dict[str, Any], dict[str, Any] | None]], is_narrative: bool = False) -> dict[str, int]:
        reason_lists = []
        for item, parent in items:
            rs = _reasons(item, parent)
            if item.get("needs_review"):
                rs.append("needs_review")
            if not is_narrative and contradicts_confirmed(item, parent):
                rs.append("contradicts_confirmed")
            if is_narrative:
                rs.append("curated_narrative_excluded")
            reason_lists.append(rs)
        counts = Counter(r for reasons in reason_lists for r in reasons)
        return {
            "total": len(reason_lists),
            "any_exclusion": sum(bool(rs) for rs in reason_lists),
            **dict(sorted(counts.items())),
        }

    skills = taxonomy.get("skills_inventory", [])
    kept_history, kept_narratives, kept_taxonomy, _ = filter_engines(history, narratives, taxonomy)
    ach_tally = tally([(a, r) for r in history.get("roles", []) for a in r.get("achievements", [])])
    nar_tally = tally([(n, None) for n in narratives.get("narratives", [])], is_narrative=True)
    block_total = ach_tally.get("block", 0) + nar_tally.get("block", 0)
    return {
        "achievements": ach_tally,
        "narratives": nar_tally,
        "qc_occurrences": count_qc_occurrences(history, narratives),
        "skills": {
            "total": len(skills),
            "with_block_source": sum(
                any(classify_source(s) == "block" for s in lineage_sources(sk)) for sk in skills
            ),
            "missing_lineage": sum(not lineage_sources(sk) for sk in skills),
        },
        "taxonomy": {
            "rosetta_stone": len(taxonomy.get("rosetta_stone", {})),
            "keyword_bank": len(taxonomy.get("keyword_bank", {})),
        },
        "after_filter": {
            "roles": len(kept_history["roles"]),
            "achievements": sum(len(r["achievements"]) for r in kept_history["roles"]),
            "narratives": len(kept_narratives["narratives"]),
            "skills": len(kept_taxonomy["skills_inventory"]),
        },
        "non_dry_run_gate": {
            "block_leaves": block_total,
            "cleared": block_total == 0,
        },
    }


def main() -> int:
    engines = [
        json.loads((BASE / "database" / name).read_text(encoding="utf-8"))
        for name in ("career_history_enriched.json", "ksc_curated.json", "skills_and_taxonomy.json")
    ]
    print(json.dumps(audit(*engines), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
