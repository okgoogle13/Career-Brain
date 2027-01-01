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

TEXT_FIELDS = ("raw_text", "suggested_rewrite", "full_text", "text", "achievement")
SELECTABLE_STATUSES = ("allow", "missing_lineage")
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
    """Return ``source_lineage`` as a list, whether stored as str or list[str]."""
    lineage = item.get("source_lineage") or []
    return [s for s in ([lineage] if isinstance(lineage, str) else lineage) if s]


@lru_cache(maxsize=None)
def classify_source(source: str) -> str:
    """Classify one lineage string as block, quarantine or allow."""
    policy = load_policy()
    name = re.sub(r"[_-]", " ", source.lower())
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
    return any(d is not None and d > limit for d in dates)


def classify_leaf(item: dict[str, Any], parent_role: dict[str, Any] | None = None) -> LeafStatus:
    """Classify one achievement, narrative or skill by its sources and text."""
    text = "\n".join(str(item.get(f) or "") for f in TEXT_FIELDS)
    statuses = {classify_source(s) for s in lineage_sources(item)}
    if _blocked_text_re().search(text):
        status = "block"
    elif not statuses:
        status = "missing_lineage"
    else:
        # Worst source wins, except that an aggregated skill needs only one allowed source.
        order = ("block", "quarantine", "allow")
        status = next(s for s in (reversed(order) if "skill_name" in item else order) if s in statuses)

    qc1 = load_policy()["qc1"]
    flags = []
    if (qc1["text_year"] in text and re.search(qc1["employer_regex"], text, re.IGNORECASE)) or (
        parent_role is not None and _role_conflicts(parent_role)
    ):
        flags.append("qc1")
    if _qc2_re().search(text):
        flags.append("qc2")
    return LeafStatus(status, tuple(flags))


def is_selectable_leaf(item: dict[str, Any], parent_role: dict[str, Any] | None = None) -> bool:
    """True if a leaf may be used in drafts. This does not make it citable evidence."""
    leaf = classify_leaf(item, parent_role)
    return leaf.status in SELECTABLE_STATUSES and not leaf.qc_flags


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
    """
    counts: Counter[str] = Counter()

    roles = []
    for role in history.get("roles", []):
        kept = []
        for achievement in role.get("achievements", []):
            counts.update(_reasons(achievement, role))
            if achievement.get("needs_review"):
                counts["needs_review"] += 1
            elif is_selectable_leaf(achievement, role):
                kept.append(achievement)
        if kept:
            roles.append({**role, "achievements": kept})
        else:
            counts["roles_dropped"] += 1

    kept_narratives = []
    for narrative in narratives.get("narratives", []):
        counts.update(_reasons(narrative))
        if is_selectable_leaf(narrative):
            kept_narratives.append(narrative)

    skills = []
    for skill in taxonomy.get("skills_inventory", []):
        if not is_selectable_leaf(skill):
            counts["skills_dropped"] += 1
            continue
        allowed = [s for s in lineage_sources(skill) if classify_source(s) == "allow"]
        skills.append({**skill, "source_lineage": allowed})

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

    def tally(reason_lists: list[list[str]]) -> dict[str, int]:
        counts = Counter(r for reasons in reason_lists for r in reasons)
        return {
            "total": len(reason_lists),
            "any_exclusion": sum(any(r != "missing_lineage" for r in rs) for rs in reason_lists),
            **dict(sorted(counts.items())),
        }

    skills = taxonomy.get("skills_inventory", [])
    kept_history, kept_narratives, kept_taxonomy, _ = filter_engines(history, narratives, taxonomy)
    return {
        "achievements": tally(
            [_reasons(a, r) for r in history.get("roles", []) for a in r.get("achievements", [])]
        ),
        "narratives": tally([_reasons(n) for n in narratives.get("narratives", [])]),
        "skills": {
            "total": len(skills),
            "with_block_source": sum(
                any(classify_source(s) == "block" for s in lineage_sources(sk)) for sk in skills
            ),
        },
        "after_filter": {
            "roles": len(kept_history["roles"]),
            "achievements": sum(len(r["achievements"]) for r in kept_history["roles"]),
            "narratives": len(kept_narratives["narratives"]),
            "skills": len(kept_taxonomy["skills_inventory"]),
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
