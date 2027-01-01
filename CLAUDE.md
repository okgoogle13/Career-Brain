# CLAUDE.md — Career Brain (AGENTS.md is a symlink)

## Role and operating rules

- Career Brain is a local Python ETL pipeline that transforms sensitive career documents into JSON knowledge engines and tailored Google Docs.
- Work from an explicit task, target path, diff, failing command, or named invariant.
- Verify against repository files and command output; never infer status from filenames, prior chat, or memory.
- Make the smallest change that solves the verified problem. Do not add abstractions, config, wrappers, dependencies, or broad refactors without a concrete need and approval.
- Mark unverified conclusions as `[inferred]`.

## Approval gates

- Do not write, execute, modify, generate, commit, push, deploy, or call external services without explicit approval for the relevant step.
- Approval of a written plan covers, within that plan's scope: local edits, tests, `--dry-run` runs, one focused commit per stage, and `git rm` of files the plan names.
- Before script changes outside an approved plan: audit affected paths and proposed changes, then stop for approval.
- An approved plan may run these local steps, but every action remains subordinate to the Hard Gates below; `organise_raw_docs.py --write`, LLM-backed `--write` runs, and non-`--dry-run` `generate_document.py` still require separate Hard-Gate approval.
  1. Phase 0–1: `organise_raw_docs.py`, `normalize_vault.py`
  2. Phase 2–4: `compile_brain.py`, `curate_narratives.py`, `inject_metrics.py`
  3. Phase 5: `tools/generate_document.py --dry-run`
- Hard gates (approval every time, once per batch, plan approval never covers them): writes to `source_docs/` or `archive/`; live Gemini calls or Google Docs/Drive access (read or write); tier changes in `config/ai_sharing_policy.json`; OAuth scopes or credentials; `git push`.
- “Run the pipeline” without an approved plan means audit first, never all phases autonomously.
- Before generating or submitting application copy, review every banned-phrase, review-phrase, and overclaim warning; only spelling may be auto-corrected.

## Context and output

- Use the smallest sufficient context: named files, bounded ranges, `git diff`, or narrow `rg -n`.
- Do not perform broad discovery, recursively ingest source documents, or print whole files, large unchanged excerpts, raw logs, raw JSON engines, or `Career_Brain_Knowledge.md`.
- Prefer diffs, redacted samples, structural summaries, and script-level findings.
- Report: findings, changed paths, commands actually run, results, and blockers—no unsupported claims.

## Data and secrets

- `source_docs/` contains sensitive personal information; never edit raw inputs manually or expose their content beyond what is necessary for approved debugging.
- `processed/` and `database/` are generated outputs; do not edit them manually unless explicitly instructed.
- `archive/` is legacy material; never re-ingest it without explicit instruction.
- Never publish raw source documents, complete database engines, or full knowledge exports.
- Approved AI targets (Gemini, Claude, OpenAI) operate under `config/ai_sharing_policy.json` (low-friction: user career material, application drafts, application contact details, and professional lived-experience narratives are shared by default without repeated gates; referee contacts and unvetted raw files are task-scoped; credentials, government IDs, financial details, home address, and clinical/legal records are strictly excluded); the canonical Career Brain database remains strictly local.
- Secrets are managed with 1Password CLI (`op`). Never write raw secret values to `.env`, logs, source, commits, or output.
- Use `op run --env-file=".env" -- <command>` when approved runtime secrets are needed; `.env` must contain only `op://` references.

## Architecture and invariants

- Pipeline code: `pipeline/`; Phase 5 document tooling: `tools/`; runtime configuration: `config/`; Google Docs themes: `templates/`; agent skills: `.claude/skills/`.
- Full architecture, schemas, and phase design: `docs/manifesto.md`.
- Three generated engines: `database/career_history_enriched.json`, `database/ksc_curated.json`, `database/skills_and_taxonomy.json`.
- `compile_brain.py` writes only the base files (`career_history.json`, `ksc_and_narratives.json`, `skills_and_taxonomy.json`); Phases 3–4 derive `ksc_curated.json` and `career_history_enriched.json` from them. After `audit_and_repair_database.py --write`, run `compile_brain.py` before Phase 3 or 4: `inject_metrics.py` enforces this, but `curate_narratives.py --write` does not and overwrites unmerged audit fields.
- `source_lineage` is mandatory on every database node.
- `needs_review` is pipeline-managed; never remove it manually.
- `database/parsing_errors.log` is truncated by `pipeline/normalize_vault.py` and appended by later phases as `### run_id=` blocks via `pipeline/engine_io.py` when errors occur; an approved run must add no new `### run_id=` error block (and leaves the log empty after a clean Phase 1 rebuild).
- The corporate-to-community translation map is defined in `pipeline/compile_brain.py`.
- CLI write and live-call contracts (Hard Gates apply whenever `source_docs/`, `archive/`, live Gemini, or Google Docs/Drive are touched):
  - Always-write / no flag: `pipeline/normalize_vault.py` (writes `processed/`, truncates `database/parsing_errors.log`), `pipeline/compile_brain.py` (backs up and writes base `database/*.json`), `tools/compile_theme.py` (writes `templates/resume_*_v1.json`).
  - Dry-run default (`--write` required): `pipeline/organise_raw_docs.py` and `pipeline/clean_knowledge_vault.py` (`--write` mutates `source_docs/` and `archive/`); `pipeline/curate_narratives.py` (dry-run skips writes and LLM; `--write` writes `ksc_curated*.json`/report and runs Gemini voice scoring if `GEMINI_API_KEY` is set); `pipeline/inject_metrics.py` (`--write` writes `career_history_enriched.json` and `metric_injection_targets.md`).
  - `--dry-run` or `--write` required: `pipeline/audit_and_repair_database.py` (mutually exclusive; `--dry-run` skips LLM and engine/error-log writes, writing only `database/quality_audit_report_draft.md`; `--write` backs up and updates engines/report with Gemini enabled if `GEMINI_API_KEY` is set).
  - Writes or calls live APIs unless `--dry-run`: `tools/generate_document.py` (live Google Docs/Drive + KSC Gemini unless `--dry-run`, which skips external calls and writes `database/dry_runs/doc_generation_report.json`), `tools/build_golden_master.py` (live Google Docs/Drive create/update unless `--dry-run`), `tools/export_clean_corpus.py` (writes scrubbed local bundles to `scratch/clean_corpus/` unless `--dry-run`).
  - Live-only / no `--dry-run`: `tools/verify_golden_master.py` (Google Docs/Drive + PDF export), `tools/audit_doc_style.py` (Google Docs read), `tools/check_voice_slop.py` (live Gemini judge).

## Validation

- Default offline validation after an approved code change:
  ```bash
  .venv/bin/pytest tests/ -q
  .venv/bin/python pipeline/query_brain.py --help
  ```
- For approved Phase 1–2 rebuild validation (always-write; mutates `processed/`, `database/parsing_errors.log`, and base `database/*.json`), also run:
  ```bash
  .venv/bin/python pipeline/normalize_vault.py
  .venv/bin/python pipeline/compile_brain.py
  ```
- `.venv/bin/pytest tests/` (offline; network sockets blocked and API env vars blanked in `tests/conftest.py`) — covers `tools/generate_document.py`, `tools/content_engine.py`, `tools/build_golden_master.py` and `tools/verify_golden_master.py` (including theme-style checks), `tools/export_clean_corpus.py`, `tools/ai_policy.py`, `pipeline/engine_io.py`, and Phase 2–4 unit helpers in `pipeline/compile_brain.py`, `pipeline/curate_narratives.py`, and `pipeline/inject_metrics.py`, plus the `generate-fresh-ideas` skill checks in `tests/test_generate_fresh_ideas.py` (no Phase 0–1 or full end-to-end pipeline tests).
- For theme work, separate offline checks (`tools/validate_templates_v2.py`, `tools/validate_template_spec.py`, `tools/theme_fingerprint.py`, `tools/build_golden_master.py --dry-run`) from Hard-Gated live Google Docs checks (`tools/build_golden_master.py`, `tools/verify_golden_master.py`, `tools/audit_doc_style.py`).
- Never claim validation passed unless the command was run successfully and relevant output was checked.

## Change hygiene

- Python: PEP 8, 4 spaces, `pathlib`, structured `logging`, type annotations for core models, and repository-root resolution via `Path(__file__).parent.parent`. Use `google-genai` (not legacy SDK).
- Existing `.venv` uses `python3 -m venv` and `requirements.txt`; do not run `uv sync` or `uv add`.
- Theme sources (`theme-*.json`) conform to `MASTER_SCHEMA_V2_3.json`; compiled templates validate against `schema_v2_0.json`.
- If authorized to commit, use focused Conventional Commits: `feat:`, `fix:`, `chore:`, or `docs:`.
