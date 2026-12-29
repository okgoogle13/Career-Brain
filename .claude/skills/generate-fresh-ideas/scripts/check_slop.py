"""Advisory phrase and overclaim checker for Career-Brain drafts and Stage 2 JSON."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

DEFAULT_BANNED_PHRASES = [
    "excel in roles",
    "excel in this role",
    "proven track record",
    "strong communication skills",
    "excellent communication skills",
    "ideal candidate",
    "unique blend of",
    "unique skillset",
    "unique combination of",
    "self-starter",
    "synergy",
    "team player",
    "results-driven",
    "dedicated professional",
    "track record of delivering",
    "wealth of experience",
    "hit the ground running",
    "passion for excellence",
    "innovative disruptor",
    "perfect fit",
]

DEFAULT_REVIEW_PHRASES = [
    "responsible for",
    "passionate about",
    "passion for",
    "confident that",
    "strong candidate",
    "I believe I",
    "demonstrated ability",
    "demonstrated understanding",
    "all walks of life",
    "extensive experience",
    "dynamic",
    "spearheaded",
]

DEFAULT_OVERCLAIM_TERMS = [
    "therapist",
    "psychotherapist",
    "counsellor",
    "psychologist",
    "psychiatrist",
    "social worker",
    "clinician",
    "case manager",
    "registered nurse",
    "clinical supervision",
    "therapeutic intervention",
    "provided therapy",
    "delivered therapy",
    "client social worker",
    "therapeutic",
]


def load_phrase_rules(config_path: Path | None) -> tuple[list[str], list[str], list[str]]:
    """Load banned, review, and overclaim phrase lists from ats_rules.json or defaults."""
    if config_path is None:
        return DEFAULT_BANNED_PHRASES, DEFAULT_REVIEW_PHRASES, DEFAULT_OVERCLAIM_TERMS

    data = json.loads(config_path.read_text(encoding="utf-8"))
    vocab = data.get("vocabulary", {})
    return (
        vocab.get("banned_phrases", DEFAULT_BANNED_PHRASES),
        vocab.get("review_phrases", DEFAULT_REVIEW_PHRASES),
        vocab.get("overclaim_terms", DEFAULT_OVERCLAIM_TERMS),
    )


def check_text(
    text: str,
    banned_phrases: list[str] | None = None,
    review_phrases: list[str] | None = None,
    overclaim_terms: list[str] | None = None,
) -> list[str]:
    """Return advisory phrase-check flags for a single text string."""
    banned = banned_phrases if banned_phrases is not None else DEFAULT_BANNED_PHRASES
    review = review_phrases if review_phrases is not None else DEFAULT_REVIEW_PHRASES
    overclaim = overclaim_terms if overclaim_terms is not None else DEFAULT_OVERCLAIM_TERMS

    flags: list[str] = []
    for phrase in banned:
        if re.search(r"\b" + re.escape(phrase) + r"\b", text, re.IGNORECASE):
            flags.append(f"banned_phrase_detected: {phrase}")
    for phrase in review:
        if re.search(r"\b" + re.escape(phrase) + r"\b", text, re.IGNORECASE):
            flags.append(f"review_phrase_flagged: {phrase}")
    for term in overclaim:
        if re.search(r"\b" + re.escape(term) + r"\b", text, re.IGNORECASE):
            flags.append(f"overclaim_term_flagged: {term}")
    return flags


def check_stage2_payload(
    payload: dict[str, Any],
    banned_phrases: list[str],
    review_phrases: list[str],
    overclaim_terms: list[str],
) -> list[dict[str, Any]]:
    """Run advisory phrase checks on every draft in a Stage 2 JSON payload."""
    results: list[dict[str, Any]] = []
    for idx, candidate in enumerate(payload.get("candidates", [])):
        cand_id = candidate.get("source_story_id") or candidate.get("source_record_id") or f"candidate_{idx}"
        for angle_obj in candidate.get("career_angles", []):
            draft = angle_obj.get("draft")
            if not isinstance(draft, str):
                continue
            hits = check_text(draft, banned_phrases, review_phrases, overclaim_terms)
            if hits:
                results.append(
                    {
                        "candidate_id": cand_id,
                        "angle": angle_obj.get("angle"),
                        "flags": hits,
                    }
                )
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Advisory slop and overclaim checker.")
    parser.add_argument("input_file", type=Path, help="Markdown/text draft or Stage 2 JSON file.")
    parser.add_argument("--config", type=Path, default=None, help="Path to config/ats_rules.json.")
    parser.add_argument("--json", action="store_true", help="Emit advisory findings as JSON.")
    args = parser.parse_args(argv)

    try:
        banned, review, overclaim = load_phrase_rules(args.config)
        raw = args.input_file.read_text(encoding="utf-8")
    except Exception as exc:
        print(f"Error reading input or config: {exc}", file=sys.stderr)
        return 1

    if args.input_file.suffix.lower() == ".json":
        payload = json.loads(raw)
        advisory = check_stage2_payload(payload, banned, review, overclaim)
        if args.json:
            print(json.dumps({"advisory": True, "findings": advisory}, indent=2))
        elif advisory:
            print("Advisory Slop Check Flags:")
            for item in advisory:
                for flag in item["flags"]:
                    print(f"  - [{item['candidate_id']} / {item['angle']}] {flag}")
        else:
            print("Slop check passed cleanly.")
        return 0

    flags = check_text(raw, banned, review, overclaim)
    if args.json:
        print(json.dumps({"advisory": True, "flags": flags}, indent=2))
    elif flags:
        print("Advisory Slop Check Flags:")
        for flag in flags:
            print(f"  - {flag}")
    else:
        print("Slop check passed cleanly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
