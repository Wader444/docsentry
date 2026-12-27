# Changes

## 4.0.0 — Phase 3 complete
- Critic (`docsentry/critic/`): deterministic faithfulness review offline, Groq critic when configured, fails closed.
- Bounded refinement (`docsentry/generation/refiner.py`): max 2 regenerations, compact feedback, human-review routing.
- Token discipline (`docsentry/core/budget.py`): run budget, fact-keyed draft cache, deterministic-first critic.
- Patching (`docsentry/patching/`): docstring splice with verified documentation-only AST invariant + diff preview.
- GitHub sync (`docsentry/github_sync/`, `python -m docsentry.sync`): dry-run plan by default, draft PR on explicit execute.
- Dashboard: Approved/Human review status, critic score/issues, attempts, patch preview.
- Tests: 44/44. Critic fault injection 6/6 (`scripts/evaluate_phase3.py`).


## Bug fixes
- `/analyze` compared the repository with itself and always reported zero
  changes. It now compares `before/` vs `after/` when those folders exist,
  otherwise it inventories the snapshot.
- Comment-only and formatting-only edits inside a function were reported as
  `body_modified`. Body comparison now uses an AST fingerprint (docstrings
  removed), so layout and comments cannot trigger a finding.
- A change outside tracked symbols (e.g. an edited import) was blamed on a
  file-level `body_modified` with HIGH impact. It is now reported once as
  `module_level_change`, MEDIUM, and only when module-level code really
  changed.
- Parameter changes were lumped into `parameter_changed`. The detector now
  reports `parameter_added`, `parameter_removed`, `parameter_renamed`
  (same position + kind, confidence 0.85), `parameter_reordered`,
  `parameter_annotation_changed`, `parameter_default_changed`,
  `parameter_kind_changed`, plus `async_changed` and `base_class_changed`.
  Docstring-only edits are LOW impact instead of HIGH.
- The validator let a draft document `self`/`cls` without flagging it as a
  phantom parameter. Fixed.
- Workbench concurrency used a check-then-acquire semaphore pattern with a
  race; replaced with an explicit active-run counter.
- README pointed at the retired Groq model `llama3-70b-8192`; updated to
  `llama-3.3-70b-versatile`. `pyproject.toml` now lists every runtime
  dependency and matches the app version.

## Dependencies (current releases, test suite rerun)
fastapi 0.168.0, pydantic 2.14.4, uvicorn 0.56.0, httpx 0.29.0,
python-dotenv 1.2.4, groq 1.7.0, pytest 9.2.0.

## UI
New "paper & ink" palette (warm paper ground, deep ink, indigo primary,
teal for checked, amber for review, rose for high impact), layered hero
showing source -> AST -> documentation, stat cards, status/impact pills,
change chips, readable check lists, and a "How it works" section. Same
element IDs and API; no build step added.

## Tests and evaluation
- 7 new regression tests (`tests/test_detector_v2.py`); 32/32 pass.
- `scripts/evaluate.py`: 96-case controlled mutation benchmark (all
  categories P/R/F1 = 1.00, with the caveat that ground truth is by
  construction), validator fault injection (5/5 faults caught), and
  offline sample timing (median ~5 ms analysis).
