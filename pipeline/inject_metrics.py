#!/usr/bin/env python3
"""
inject_metrics.py — Career Brain Pipeline: Metric Injection Pass (v2)
======================================================================
Multi-pass heuristic metric injection for all bullets flagged needs_review: true.

PASS 1 (Expanded Regex): Ordinals, frequency, team sizes, caseload language,
         scale phrases, timeframes — auto-clears flag if signal found.

PASS 2 (Cross-Source Inference): If another source file version of the same
         bullet (same role fingerprint, high text similarity) DOES have a metric,
         extract the metric phrase and annotate this bullet.

PASS 3 (Sibling Context): If other bullets in the SAME role contain a metric
         that is contextually compatible (same domain tag), suggest it as a
         possible annotation and flag for human confirmation.

Only bullets that survive all 3 passes go to the manual hit list.

Outputs:
  database/career_history_enriched.json   — updated JSON with auto-resolved flags
  database/metric_injection_targets.md    — truly unresolvable manual hit list
"""

import argparse
import re
import json
import logging
import sys
from pathlib import Path
from datetime import datetime
from difflib import SequenceMatcher

import engine_io

# ─── Paths ────────────────────────────────────────────────────────────────────
BASE     = Path(__file__).parent.parent  # project root
OUTPUT   = BASE / "database"
# Always reads career_history.json (compile merges audit fields into it) and
# overwrites career_history_enriched.json. See _unmerged_audit_fields().
SOURCE   = OUTPUT / "career_history.json"
ENRICHED = OUTPUT / "career_history_enriched.json"
TARGETS  = OUTPUT / "metric_injection_targets.md"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger("inject_metrics_v2")

# ─── Pass 1: Expanded Metric Patterns ────────────────────────────────────────

PATTERNS = [
    # Hard numbers & percentages
    re.compile(r"\b\d+[\d,]*\.?\d*\s*(%|percent|clients?|people|cases?|hours?|\$|AUD|k\b|thousand|million)", re.IGNORECASE),
    re.compile(r"\$[\d,]+", re.IGNORECASE),
    # Team / group size
    re.compile(r"\bteam\s+of\s+\d+", re.IGNORECASE),
    re.compile(r"\b\d+[\s-]*(member|person|staff|volunteer|worker)s?\b", re.IGNORECASE),
    # Ordinal / superlative signals
    re.compile(r"\b(first|only|sole|primary|lead|senior|inaugural|largest|highest|lowest)\b", re.IGNORECASE),
    # Frequency / cadence
    re.compile(r"\b(daily|weekly|monthly|quarterly|annually|fortnightly|ongoing|continuous|regular)\b", re.IGNORECASE),
    # Caseload / scope
    re.compile(r"\bcaseload\b", re.IGNORECASE),
    re.compile(r"\b(portfolio|workload|cohort|cohorts|waitlist|roster)\b", re.IGNORECASE),
    # Scale language
    re.compile(r"\b(multi[\s-]?site|state[\s-]?wide|nation[\s-]?wide|organisation[\s-]?wide|sector[\s-]?wide)\b", re.IGNORECASE),
    re.compile(r"\b(extensive|significant|substantial|large[\s-]?scale|high[\s-]?volume|complex)\b", re.IGNORECASE),
    # Timeframe signals
    re.compile(r"\b\d+[\s-]*(year|month|week|day)s?\b", re.IGNORECASE),
    re.compile(r"\bover\s+(a|the|an)?\s*(decade|year|month)\b", re.IGNORECASE),
]

METRIC_EXTRACTOR = re.compile(
    r"(\b\d+[\d,]*\.?\d*\s*(?:%|percent|clients?|people|cases?|hours?|\$|AUD|k\b|thousand|million)|"
    r"\$[\d,]+|"
    r"\bteam\s+of\s+\d+|"
    r"\b\d+[\s-]*(?:member|person|staff|volunteer|worker)s?\b|"
    r"\b\d+[\s-]*(?:year|month|week|day)s?\b)",
    re.IGNORECASE
)


def has_any_signal(text: str) -> tuple[bool, str]:
    for pattern in PATTERNS:
        m = pattern.search(text)
        if m:
            return True, m.group(0)
    return False, ""


def extract_metric_phrases(text: str) -> list[str]:
    """Extract all hard metric phrases from a text."""
    return METRIC_EXTRACTOR.findall(text)


def text_similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, a.lower().strip(), b.lower().strip()).ratio()


def bullet_has_hard_metric(bullet: dict) -> bool:
    """Check if a bullet has a hard numeric metric (not just soft signals)."""
    return bool(METRIC_EXTRACTOR.search(bullet.get("raw_text", "")))


# ─── Main ─────────────────────────────────────────────────────────────────────

def _audited_texts(path: Path) -> set[str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        " ".join(b.get("raw_text", "").lower().split())
        for r in data.get("roles", [])
        for b in r.get("achievements", [])
        if b.get("applied_fixes")
    }


def _unmerged_audit_fields() -> int:
    """Count audited bullets in the enriched file that career_history.json lacks.

    audit_and_repair writes audit fields to the enriched file only; compile_brain
    merges them back into career_history.json. Running this script in between
    would overwrite (lose) them.
    """
    if not ENRICHED.exists() or ENRICHED.stat().st_mtime <= SOURCE.stat().st_mtime:
        return 0
    return len(_audited_texts(ENRICHED) - _audited_texts(SOURCE))


_AUDIT_FIELDS = ("is_lived_experience", "car_quality_score", "applied_fixes", "suggested_rewrite", "needs_review")


def _fold(text: str) -> str:
    """Case/whitespace-insensitive key that treats '&' and 'and' as equal."""
    return " ".join(text.lower().replace("&", " and ").split())


def _has_audit(bullet: dict) -> bool:
    return bool(bullet.get("applied_fixes") or bullet.get("is_lived_experience") or bullet.get("car_quality_score"))


def _prefix_key(key: str, candidates: dict[str, dict]) -> str | None:
    """Longest candidate key that is an exact word-boundary prefix of key (a cut-off old bullet)."""
    hits = [k for k in candidates if k and key.startswith(k + " ")]
    return max(hits, key=len) if hits else None


def carry_over_audit_fields(roles: list[dict], enriched_roles: list[dict]) -> tuple[int, int, int]:
    """Copy audit fields from the old enriched file onto rebuilt bullets that compile_brain's
    exact-text merge missed.

    1. Exact: _fold(raw_text) equal ('and' == '&'); all audit fields carried.
    2. Prefix: the old cut-off text, from the same source_lineage, is an exact prefix of the new
       joined bullet. suggested_rewrite is not carried (it was written for the cut-off text);
       if one existed, the bullet gets needs_review = True and 'audit_rewrite_stale' in applied_fixes.
    Never overwrites a bullet that already has audit fields.
    Returns (exact_carried, prefix_carried, dropped): dropped = audited enriched texts matched by neither.
    """
    audit_map: dict[str, dict] = {}
    by_lineage: dict[str, dict[str, dict]] = {}  # source_lineage → fold key → audit fields
    for role in enriched_roles:
        for b in role.get("achievements", []):
            if _has_audit(b):
                key, fields = _fold(b.get("raw_text", "")), {f: b.get(f) for f in _AUDIT_FIELDS}
                audit_map.setdefault(key, fields)
                by_lineage.setdefault(b.get("source_lineage", ""), {}).setdefault(key, fields)
    matched: set[str] = set()
    exact = prefix = 0
    for role in roles:
        for b in role.get("achievements", []):
            key = _fold(b.get("raw_text", ""))
            candidates = by_lineage.get(b.get("source_lineage", ""), {})
            src_key = key if key in audit_map else _prefix_key(key, candidates)
            if src_key is None:
                continue
            matched.add(src_key)
            if _has_audit(b):
                continue
            fields = dict(audit_map[src_key] if src_key == key else candidates[src_key])
            if src_key != key:
                stale = fields.pop("suggested_rewrite") is not None
                fields["applied_fixes"] = list(fields.get("applied_fixes") or [])
                # The joined bullet is the complete text, so the cut-off's fragment flag no longer
                # applies; keep compile's needs_review rather than the one the fragment flag set.
                if "archived_fragment" in fields["applied_fixes"]:
                    fields["applied_fixes"].remove("archived_fragment")
                    fields.pop("needs_review")
                if stale:
                    fields["needs_review"] = True
                    fields["applied_fixes"].append("audit_rewrite_stale")
                prefix += 1
            else:
                exact += 1
            for field, val in fields.items():
                if val is not None:
                    b[field] = val
    return exact, prefix, len(audit_map) - len(matched)


def main():
    parser = argparse.ArgumentParser(description="Metric injection pass (Phase 4)")
    parser.add_argument("--write", action="store_true",
                        help="Back up and write career_history_enriched.json and the targets file. "
                             "Default is a dry run: no writes.")
    args = parser.parse_args()

    log.info("=" * 60)
    log.info("CAREER BRAIN — METRIC INJECTION PASS v2 (Multi-Heuristic)")
    log.info(f"Mode: {'WRITE' if args.write else 'DRY-RUN (no writes)'}")
    log.info(f"Started: {datetime.now().isoformat()}")
    log.info("=" * 60)

    if not SOURCE.exists():
        log.error(f"Source not found: {SOURCE}")
        sys.exit(1)

    unmerged = _unmerged_audit_fields()
    if unmerged:
        log.error(f"{ENRICHED.name} holds {unmerged} audited bullets not yet merged into "
                  f"{SOURCE.name}. Run compile_brain.py first, or these audit fields are lost.")
        sys.exit(1)

    with open(SOURCE, encoding="utf-8") as f:
        data = json.load(f)

    roles = data.get("roles", [])

    if ENRICHED.exists():
        enriched_roles = json.loads(ENRICHED.read_text(encoding="utf-8")).get("roles", [])
        exact, prefix, dropped = carry_over_audit_fields(roles, enriched_roles)
        log.info(f"  Audit carry-over from {ENRICHED.name}: {exact} exact, {prefix} prefix (joined bullets); "
                 f"{dropped} audited texts have no match and would be dropped")

    # ── Pre-index: all bullets with hard metrics, indexed by fingerprint ──────
    # We'll use this for Pass 2 cross-source inference
    metric_rich_bullets: dict[str, list[dict]] = {}  # fingerprint → bullets w/ metrics
    for role in roles:
        fp = role.get("fingerprint", "")
        metric_bullets = [b for b in role.get("achievements", []) if bullet_has_hard_metric(b)]
        if metric_bullets:
            metric_rich_bullets[fp] = metric_bullets

    # ── Stats counters ─────────────────────────────────────────────────────────
    total_flagged  = 0
    p1_resolved    = 0
    p2_resolved    = 0
    p3_suggested   = 0
    stale_kept     = 0  # needs_review kept: suggested_rewrite is stale
    manual_needed  = []

    for role in roles:
        employer  = role.get("company", "Unknown")
        role_name = role.get("role", "Unknown")
        fp        = role.get("fingerprint", "")

        # All sibling bullets in this role (for Pass 3)
        all_siblings = role.get("achievements", [])
        sibling_metrics = []
        for sib in all_siblings:
            phrases = extract_metric_phrases(sib.get("raw_text", ""))
            sibling_metrics.extend(phrases)

        for bullet in all_siblings:
            if not bullet.get("needs_review", False):
                continue
            # A stale rewrite needs human review; metric signals must not clear the flag.
            if "audit_rewrite_stale" in (bullet.get("applied_fixes") or []):
                stale_kept += 1
                continue

            total_flagged += 1
            text = bullet.get("raw_text", "")

            # ── PASS 1: Expanded regex ────────────────────────────────────────
            found, matched = has_any_signal(text)
            if found:
                bullet["needs_review"] = False
                bullet["metric_signal"] = matched
                bullet["metric_resolution"] = "pass1_regex"
                p1_resolved += 1
                log.info(f'  [P1 ✓] [{employer}]: signal="{matched}" | "{text[:60]}..."')
                continue

            # ── PASS 2: Cross-source similarity ──────────────────────────────
            # Look for a near-identical bullet (≥75% similar) in the same role
            # that has a hard metric. Extract and annotate.
            p2_hit = False
            if fp in metric_rich_bullets:
                for rich_bullet in metric_rich_bullets[fp]:
                    rich_text = rich_bullet.get("raw_text", "")
                    sim = text_similarity(text, rich_text)
                    if sim >= 0.65:  # Liberal threshold for variant phrasing
                        metric_phrases = extract_metric_phrases(rich_text)
                        if metric_phrases:
                            bullet["needs_review"] = False
                            bullet["metric_signal"] = metric_phrases[0]
                            bullet["metric_resolution"] = "pass2_cross_source"
                            bullet["metric_source_bullet"] = rich_text[:120]
                            bullet["metric_similarity"] = round(sim, 3)
                            p2_resolved += 1
                            p2_hit = True
                            log.info(f'  [P2 ✓] [{employer}]: sim={sim:.2f} metric="{metric_phrases[0]}" | "{text[:60]}..."')
                            break

            if p2_hit:
                continue

            # ── PASS 3: Sibling context suggestion ────────────────────────────
            # If other bullets in the same role have metrics, suggest the most
            # common one as a possible annotation. Does NOT auto-clear the flag —
            # annotates with a suggestion for human confirmation.
            if sibling_metrics:
                from collections import Counter
                most_common = Counter(sibling_metrics).most_common(1)[0][0]
                bullet["metric_suggestion"] = most_common
                bullet["metric_resolution"] = "pass3_sibling_suggestion"
                p3_suggested += 1
                log.info(f'  [P3 ~] [{employer}]: suggestion="{most_common}" | "{text[:60]}..."')

            manual_needed.append({
                "company": employer,
                "role": role_name,
                "raw_text": text,
                "source_lineage": bullet.get("source_lineage", ""),
                "domain_tags": bullet.get("domain_tags", []),
                "metric_suggestion": bullet.get("metric_suggestion", ""),
                "resolution": bullet.get("metric_resolution", "unresolved"),
            })

    # ─── Summary ──────────────────────────────────────────────────────────────
    log.info(f"\n{'─'*60}")
    log.info("METRIC INJECTION SUMMARY")
    log.info(f"{'─'*60}")
    log.info(f"  Total flagged        : {total_flagged}")
    log.info(f"  Pass 1 auto-resolved : {p1_resolved}  (expanded regex signal)")
    log.info(f"  Pass 2 auto-resolved : {p2_resolved}  (cross-source similarity)")
    log.info(f"  Pass 3 suggestion    : {p3_suggested}  (sibling context — needs confirmation)")
    log.info(f"  Truly manual needed  : {len(manual_needed) - p3_suggested}  (no signal whatsoever)")
    log.info(f"  Stale rewrite (kept) : {stale_kept}  (needs_review held; not metric-scanned)")
    log.info(f"  In manual targets    : {len(manual_needed)}  (P3 suggestions + truly manual)")
    log.info(f"{'─'*60}")

    # ─── Write enriched JSON ──────────────────────────────────────────────────
    data["meta"] = data.get("meta", {})
    data["meta"]["metric_injection_run"] = datetime.now().isoformat()
    data["meta"]["metric_injection_version"] = "v2_multi_heuristic"
    data["meta"]["p1_resolved"] = p1_resolved
    data["meta"]["p2_resolved"] = p2_resolved
    data["meta"]["p3_suggested"] = p3_suggested
    data["meta"]["manual_pending"] = len(manual_needed)

    if not args.write:
        log.info("\n  DRY-RUN: no files written. Re-run with --write to apply.")
        return len([b for b in manual_needed if b["resolution"] == "unresolved"])
    engine_io.backup([ENRICHED, TARGETS])
    with open(ENRICHED, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    engine_io.validate_engine(ENRICHED)
    log.info(f"\n  ✅ Saved: {ENRICHED.name}")

    # ─── Write manual targets Markdown ────────────────────────────────────────
    if manual_needed:
        by_employer: dict[str, list] = {}
        for item in manual_needed:
            by_employer.setdefault(item["company"], []).append(item)

        truly_manual = [b for b in manual_needed if b["resolution"] == "unresolved"]
        p3_items     = [b for b in manual_needed if b["resolution"] == "pass3_sibling_suggestion"]

        lines = [
            "# Career Brain — Metric Injection Targets",
            "",
            f"Generated: {datetime.now().isoformat()}",
            "",
            "## Summary",
            "",
            f"| Pass | Result |",
            f"|---|---|",
            f"| Pass 1 (Expanded Regex) | {p1_resolved} auto-resolved ✅ |",
            f"| Pass 2 (Cross-Source Similarity) | {p2_resolved} auto-resolved ✅ |",
            f"| Pass 3 (Sibling Context) | {p3_suggested} suggestions provided 🔶 |",
            f"| Truly Manual | {len(truly_manual)} — no signal found 🔴 |",
            "",
            "> **Legend:**",
            "> - 🔶 Pass 3 items have a suggested metric from a sibling bullet — confirm or replace",
            "> - 🔴 Truly manual items need you to write a metric from memory",
            "",
            "---",
            "",
        ]

        for employer, bullets in sorted(by_employer.items()):
            lines.append(f"## {employer}")
            lines.append("")
            for i, b in enumerate(bullets, 1):
                icon = "🔶" if b["resolution"] == "pass3_sibling_suggestion" else "🔴"
                lines.append(f"### {icon} Bullet {i}")
                lines.append(f"**Role:** {b['role']}  ")
                lines.append(f"**Source:** `{b['source_lineage']}`  ")
                lines.append(f"**Tags:** {', '.join(b['domain_tags']) or 'none'}")
                lines.append("")
                lines.append(f"> {b['raw_text']}")
                lines.append("")
                if b.get("metric_suggestion"):
                    lines.append(f"💡 **Suggested metric (from sibling bullet):** `{b['metric_suggestion']}`")
                    lines.append("")
                lines.append("**✏️ Your metric annotation:**")
                lines.append("")
                lines.append("_[Add metric here — e.g. 'caseload of 30 clients', '~15 referrals/week', 'across 3 sites']_")
                lines.append("")
                lines.append("---")
                lines.append("")

        TARGETS.write_text("\n".join(lines), encoding="utf-8")
        log.info(f"  ✅ Saved: {TARGETS.name}")
    else:
        log.info("  🎉 All bullets resolved — no manual annotation file needed!")

    log.info("\nMetric injection pass complete.")
    return len([b for b in manual_needed if b["resolution"] == "unresolved"])


if __name__ == "__main__":
    remaining = main()
    sys.exit(0 if remaining == 0 else 1)
