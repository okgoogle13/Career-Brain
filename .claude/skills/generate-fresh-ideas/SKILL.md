---
name: generate-fresh-ideas
description: Turns one piece of raw career material or a Stage 2 candidate record (story, role record, achievement, source excerpt, or validation flags) into application-ready angles for Australian community services and social work jobs — impact resume bullet, cover letter hook, KSC response, leadership/initiative angle, and transferable-skill highlight — in the user's own voice, with advisory anti-slop, privacy, and over-claim checks. Supports interactive Markdown output and structured Stage 2 JSON output for human review. Never writes to canonical JSON banks.
---

# Fresh career angles

Take one experience and show it in multiple useful ways so the user or reviewer can pick the framing that fits an application. The value is in the evidence surviving each reframe intact: same verified facts, different emphasis, structure, and wording. A reframe that needs a new fact to work is a gap to flag, not a draft to invent.

## 1. Load the voice, role, and ATS rules

Look for the user's repo specs first:

- **Inside the Career-Brain repo:** read `docs/voice/voice-authenticity-profile.md`, `config/ats_rules.json`, and `config/career_roles.json`. Use `docs/voice/answer_bank.local.json` and `config/career_roles.json` only to cross-check names, dates, and numbers.
- **Chat with profile/exemplar files attached:** use those.
- **Neither:** read `references/voice-rules.md`.

Always read `references/lens-specs.md` before drafting.

## 2. Select mode and read input

- **Interactive mode (default for chat):** accepts raw notes, a story, or a PD; outputs the Markdown layout in §6a.
- **Stage 2 JSON mode:** triggered when given a Stage 2 candidate JSON file (e.g. from `scratch/clean_corpus/`), a candidate record (`needs_confirmation`), a role/achievement record, or a set of validation flags, or when JSON output is requested.
  - Accepts **one candidate or a small batch**.
  - Writes output **only** to `scratch/` (e.g. `scratch/stage2_reframes/`) or another explicitly approved review path.
  - **Never** writes to `docs/voice/answer_bank.local.json`, `database/*.json`, `source_docs/`, or `archive/`.
  - **Never** promotes `status` beyond `"unverified_draft"`.

## 3. Extract verified facts, framing, and gaps

Before drafting, separate the input into three buckets:

1. **`verified_facts`:** organisation, role title, dates (cross-checked against `config/career_roles.json`), situation/action/result elements, numbers, named services, named methods/artefacts, `competency_tags` (strictly from `config/ats_rules.json` → `ksc.competency_tag_keywords`), and `disclosure_tier` (`null`, `1`, `2`, `3`, or `4`).
2. **`inferred_framing`:** wording, emphasis, bridge, or structural choices proposed by the model. Never present inferred framing as verified fact.
3. **`missing_evidence`:** facts, metrics, dates, attributions, or receiving-service names needed before a claim can be used.

Where two sources disagree on a date, title, or number, do not pick one — carry both into `flags` and let the user decide. Older documents drift; never assume the larger or newer figure is right.

### Privacy and redaction rules
- **Allowed:** user's own work history, employers, roles, achievements, skills, public program names, non-identifying client-group descriptions, and career-relevant lived experience at disclosure tiers 1–3 with no direct identifiers.
- **Never include:** other people's full names, phone numbers, emails, street addresses, referee contact details, government IDs, Medicare numbers, clinical/pathology results, or Tier 4 protected health information in the main narrative.
- If such information appears in input, replace it with `[REDACTED]` and add `"PRIVACY_REDACTION_REQUIRED"` to `flags`.

### Disclosure rule
Identity, health, and lived-experience details are never added by default. Use only what appears in the input, and only where the target role makes it load-bearing (e.g. identified peer role or criterion asking for lived experience). If unsure whether disclosure belongs in an angle, omit it from `draft` and record the choice in `flags`. Getting wording wrong can be edited; getting disclosure wrong cannot be withdrawn.

## 4. Assess and draft angles (1–5 supported angles + gap notes)

Assess these five angles for every eligible candidate:
1. `impact_resume_bullet`
2. `cover_letter_hook`
3. `ksc_response`
4. `leadership_initiative`
5. `transferable_skill`

For each angle:
- Determine whether the available evidence plausibly supports it.
- **If supported:** include an angle object in `career_angles` (`1–5` items total) with `angle`, `criterion` (string or `null`), `status: "unverified_draft"`, `draft`, `flags`, `source_lineage`, `required_evidence`, and `best_fit` (a concise string explaining why this angle is strongest, or `null`).
- **If not supported:** do **not** emit a placeholder angle object in `career_angles` and do **not** fabricate an angle to fill a gap. Instead, add a concise gap note to `unsupported_angles` (`angle`, `reason`, `required_evidence`) explaining what is missing and what evidence would enable it.

Rules across all angles:
- **Evidence or nothing.** Every claim carries a number, a named service, a named method, or a specific moment. Apply this test to every sentence: *"Could another candidate have written this?"* If yes, make it more specific using existing evidence or cut it.
- **Name the receiving service** for every referral, escalation, or liaison. Missing → `[[NEEDS_REVIEW: which service?]]`.
- **Never invent.** No new metrics, dates, employers, titles, services, outcomes, responsibilities, or attributions. Missing metric → `[METRIC NEEDED]`. Other gaps → `[[NEEDS_REVIEW: …]]`.
- **Preserve attribution.** Never convert a team figure to first person (e.g. 1,000 individual vs 2,000 `"our team"` food packages).
- **Describe the role accurately.** No protected or clinical titles (`therapist`, `counsellor`, `social worker`, `clinician`, `case manager`, `registered nurse`, `clinical supervision`, `therapeutic intervention`).
- **Australian English and sector register.** `program` (never `programme`), `organisation`, `centre`, `judgement`, `prioritise`; `client`/`consumer`/`participant` matched to service type; `headspace` and `cohealth` lowercase; no exclamation marks, apology openers, or generic self-assessment (`"ideal candidate"`, `"strong communication skills"`).
- **Corporate past as mechanics, not qualities.** Name the artefact and what it did, then bridge once to community services.
- **Keep the user's voice.** Direct, specific, willing to state a position or admit a mistake and say what changed.
- **Target role:** if a target role or PD is supplied, tailor angles and populate `criterion`; otherwise produce neutral, reusable angles (`criterion: null`).

## 5. Run advisory phrase check

Run the slop/phrase check against `config/ats_rules.json` on all generated drafts:

```bash
python .agents/skills/generate-fresh-ideas/scripts/check_slop.py --config config/ats_rules.json --json <draft_or_output.json>
```

Phrase checks are **advisory**: report all `banned_phrase_detected`, `review_phrase_flagged`, and `overclaim_term_flagged` hits in `flags` for human review. Remove obvious banned phrases only by tightening or cutting using existing verified facts — never treat a phrase-check result as a reason to fabricate replacement facts.

## 6. Output formats

### 6a. Interactive Markdown mode
Use this layout when working interactively in chat:

```
**Source:** <one line: role, organisation, dates as given>

### 1. Impact (resume bullet)
<text>

### 2. Cover letter hook
<text>

### 3. KSC response
**Criterion addressed:** <the criterion, as stated by the user or the closest common one>
<text>

### 4. Leadership / initiative
<text — or one line on why the material doesn't support it and what would>

### 5. Transferable skill
**Skill:** <name>  **Bridges to:** <role type>
<text>

### Flags
- <every [[NEEDS_REVIEW]], [METRIC NEEDED], source conflict, disclosure choice, and advisory phrase-check result that needs a human decision>

**Best fit:** <one line: which angle is strongest for this material and why>
```

### 6b. Stage 2 JSON mode
Return valid JSON conforming to `references/stage2-output.schema.json`:
- Top-level `mode: "stage2_reframing"`, `target_role` (string or `null`), and `candidates` array (`1` item for single candidate, `N` items for a small batch).
- Each candidate includes `source_story_id` or `source_record_id`, `verified_facts`, `inferred_framing`, `missing_evidence`, `career_angles` (`1–5` supported angles), `unsupported_angles` (gap notes for any unsupported angles), and `recommended_next_action` (`approve` | `edit` | `request_evidence` | `split` | `merge` | `reject` | `escalate`).
- Every angle in `career_angles` includes `angle`, `criterion`, `status` (`"unverified_draft"`), `draft`, `flags`, `source_lineage`, `required_evidence`, and `best_fit` (string or `null`).
