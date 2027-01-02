# CLAUDE.md — Career Brain (AGENTS.md is a symlink)

## Role and operating rules

- Career Brain is a local Python ETL pipeline that transforms sensitive career documents into JSON knowledge engines and tailored Google Docs.
- Work from an explicit task, target path, diff, failing command, or named invariant.
- Verify against repository files and command output; never infer status from filenames, prior chat, or memory. Mark unverified conclusions as `[inferred]`.
- Make the smallest change that solves the verified problem. No new abstractions, config, wrappers, dependencies, or broad refactors without a concrete need and approval.

## Approval gates

- **Hard gates** (approval every time, once per batch; plan approval never covers them): writes to `source_docs/` or `archive/`; live Gemini calls or Google Docs/Drive access (read or write); changes to `config/ai_sharing_policy.json`; OAuth scopes or credentials; `git push`, deploys, or any other external service.
- An approved plan covers, within its scope: local edits, tests, `--dry-run` runs, Phase 0–4 scripts that hit no hard gate, one focused commit per stage, and `git rm` of files it names.
- Without an approved plan, audit and propose first, then stop for approval. This includes "run the pipeline".
- Before generating or submitting application copy, review every banned-phrase, review-phrase, and overclaim warning; only spelling may be auto-corrected.

## Context and output

- Use the smallest sufficient context: named files, bounded ranges, `git diff`, or narrow `rg -n`.
- Do not ingest `source_docs/` recursively or print raw logs, raw JSON engines, or `Career_Brain_Knowledge.md`. Prefer diffs, redacted samples, and structural summaries.
- Report: findings, changed paths, commands actually run, results, blockers.

## Data and secrets

- `source_docs/` is sensitive: never edit it manually or expose its content beyond approved debugging. `processed/` and `database/` are generated: do not edit manually unless told. `archive/` is legacy: do not re-ingest unless told.
- Raw `source_docs/`, `archive/`, and full database engines or knowledge exports stay local. Never send credentials, government IDs, financial details, home address, or clinical/legal records to any AI target. Share referee contacts only when the task needs them. Other career material, including application drafts, application contact details, and professional lived-experience narratives, is shareable by default without per-item approval, under `config/ai_sharing_policy.json`.
- Secrets use 1Password CLI: `op run --env-file=".env" -- <command>`. `.env` holds only `op://` references; never write raw secrets anywhere.

## Architecture and invariants

- Code: `pipeline/` (Phases 0–4), `tools/` (Phase 5), `config/`, `templates/`, `.claude/skills/`. Full design: `docs/manifesto.md`.
- Phase order: `organise_raw_docs.py` (0), `normalize_vault.py` (1), `compile_brain.py` (2), `curate_narratives.py` (3), `inject_metrics.py` (4), `generate_document.py` (5).
- Engines: `database/career_history_enriched.json`, `ksc_curated.json`, `skills_and_taxonomy.json`. `compile_brain.py` writes only the base files; Phases 3–4 derive the first two.
- After `audit_and_repair_database.py --write`, run `compile_brain.py` before Phase 3 or 4. `curate_narratives.py --write` does not enforce this and overwrites unmerged audit fields.
- `source_lineage` is mandatory on every database node. `needs_review` is pipeline-managed; never remove it manually.
- `tools/lineage_guard.py` (rules: `config/lineage_policy.json`) filters engine content for `generate_document.py`; it never modifies `database/*.json`.
- `database/parsing_errors.log` ihttps://google.com/search?q=Razer+BlackWidow+v4+Low-profile+Tenkeyless+HyperSpeed+Wireless+Yellow+Switch+Mechanical+Keyboard&prds=catalogid%3A2805279835933936253%2Cgpcid%3A2981694689647635261%2CheadlineOfferDocid%3A12642416141308752422%2ClocalAnnotatedOfferId%3A12642416141308752422%2Cmid%3A576462840376294125%2Cproductid%3A1704039983569954391%2Cpvo%3A41%2Cpvt%3Ahg%2Crds%3APC_2981694689647635261%7CPROD_PC_2981694689647635261&ibp=oshop&gemcid=c_7df103affb305a24&gemrid=r_ffcdb868d848fa93&pvo=41&opi=89978449&gl=AU&hl=en&noiga=1&gemsp=AW7k78ZiCYQr2LxrVK0x8tldEg_gQ3SUc_lC-4T3F_rVS_m3rYEJhk237ws truncated by `normalize_vault.py`; an approved run must add no new `### run_id=` block.

## Script write and live-call behaviour

- **Always writes:** `normalize_vault.py`, `compile_brain.py` (neither parses flags, so even `--help` triggers a full run), `compile_theme.py <theme>`.
- **Dry run unless `--write`:** `organise_raw_docs.py` and `clean_knowledge_vault.py` (hard gate: change `source_docs/` and `archive/`), `curate_narratives.py`, `inject_metrics.py`.
- **Needs `--dry-run` or `--write`:** `audit_and_repair_database.py`.
- **Calls Gemini if `GEMINI_API_KEY` is set (hard gate):** `curate_narratives.py --write`, `audit_and_repair_database.py --write`.
- **Live unless `--dry-run` (hard gate):** `generate_document.py`, `build_golden_master.py`.
- **Always live (hard gate):** `verify_golden_master.py`, `audit_doc_style.py`, `check_voice_slop.py`.
- **Writes local bundles unless `--dry-run`:** `export_clean_corpus.py`.

## Validation

- After an approved code change (tests are offline; no end-to-end pipeline coverage):
  ```bash
  .venv/bin/pytest tests/ -q
  .venv/bin/python pipeline/query_brain.py --help
  ```
- Approved Phase 1–2 rebuild: also run `normalize_vault.py`, then `compile_brain.py`.
- Theme work, offline checks: `validate_templates_v2.py`, `validate_template_spec.py`, `theme_fingerprint.py`, `build_golden_master.py --dry-run`.
- Never claim validation passed unless the command ran and its output was checked.

## Change hygiene

- Python: PEP 8, `pathlib`, structured `logging`, type annotations for core models, repo root via `Path(__file__).parent.parent`. Use `google-genai` (not the legacy SDK).
- Use the existing `.venv` and `requirements.txt`; do not run `uv sync` or `uv add`.
- Theme sources (`theme-*.json`) conform to `MASTER_SCHEMA_V2_3.json`; compiled templates to `schema_v2_0.json`.
- If authorised to commit: focused Conventional Commits (`feat:`, `fix:`, `chore:`, `docs:`).
