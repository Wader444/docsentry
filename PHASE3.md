# DocSentry Phase 3 — Critic, Refinement, Patching, GitHub PR, Dashboard

**Status: complete (v4.0.0).** Phases 1–3 are implemented and verified:
44/44 tests, critic fault injection 6/6, sample sync 3 approved /
0 human-review, documentation-only patch invariant verified.

## The workflow (what a developer actually runs)

```
Parse -> Detect -> Generate -> Validate -> Critic -> Refine (max 2)
      -> Approve -> Patch (docstrings only) -> Draft PR -> Dashboard audit
```

1. **Parse / Detect (Phase 1, deterministic).** AST facts only; formatting
   and comment noise never reaches a model.
2. **Generate (Phase 2).** The model receives symbol-scoped facts, never
   the whole repository. Context is capped (source 6k chars, old docstring
   1.2k) so one huge function cannot blow up a run.
3. **Validate (Phase 2, deterministic).** Six structural checks. A failure
   here skips the LLM critic entirely — no tokens spent re-judging a draft
   that cannot be approved.
4. **Critic (Phase 3).** Faithfulness review: removed parameters still
   described, invented exceptions, return claims with no return value,
   stale markers, empty summaries. Deterministic offline; Groq critic adds
   semantic review only when Groq is configured, and fails closed.
5. **Refine (Phase 3, bounded).** Only the failed checks go back as
   feedback (deduplicated, max 6 items). `MAX_REFINEMENT_ATTEMPTS = 2`.
   Exhaustion means `HUMAN_REVIEW_REQUIRED` — never a silent ship.
6. **Patch (Phase 3).** Approved docstrings are spliced into the exact AST
   line range. Before returning, the invariant is verified: original and
   patched ASTs are identical once docstrings are stripped. A patch that
   would touch code is refused.
7. **GitHub PR (Phase 3).** Dry-run by default. Real execution needs
   `--execute` **and** `GITHUB_TOKEN`; it creates a
   `docsentry/doc-sync-*` branch, commits only patched files, and opens a
   **draft** PR with the validation/critic table. It never pushes to the
   base branch and never merges.
8. **Dashboard (Phase 3).** The workbench shows Approved / Human review,
   critic score and issues, refinement attempts, and the patch diff
   preview for every symbol.

## Token discipline (why a run stays cheap)

- **Estimate before spending.** Each call is priced from the exact context
  (chars/4 heuristic). A run-wide budget
  (`DOCSENTRY_TOKEN_BUDGET`, default 60000 estimated tokens) stops new
  calls; remaining symbols go to human review instead of overspending.
- **Cache by facts.** Approved drafts are keyed by a hash of the structural
  facts + source. Re-running on unchanged code costs zero model calls.
- **Deterministic first.** Validation/critic failures never reach the LLM
  critic. Offline mock mode costs zero tokens end to end.
- **Bounded everything.** Max 2 refinements, max 15 model-drafted rows per
  workbench run, max 300 findings shown, capped context and feedback.

## Scope guards (why nothing goes out of scope)

- Only `.py` files, only top-level functions/classes/immediate methods.
- Only APPROVED drafts are patched; human-review items are listed, not shipped.
- Patches are documentation-only by verified invariant, not by trust.
- GitHub writes are opt-in, branch-only, draft-PR-only.
- Secrets stay in `.env` / environment; never in code, prompts, or reports.

## Run it

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env

# Dashboard
.venv\Scripts\python -m uvicorn docsentry.web.server:app --port 8000
# open http://127.0.0.1:8000

# End-to-end sync, dry-run patch preview
.venv\Scripts\python -m docsentry.sync --before sample_repo\before --after sample_repo\after

# Write patched files to a folder
.venv\Scripts\python -m docsentry.sync --before old --after new --write patched

# GitHub draft PR: plan first (dry-run), then execute with a token
.venv\Scripts\python -m docsentry.sync --before old --after new --github owner/repo --base main
$env:GITHUB_TOKEN = "<token with repo contents + pull-request write>"
.venv\Scripts\python -m docsentry.sync --before old --after new --github owner/repo --base main --execute

# Verify
.venv\Scripts\python -m pytest -q
$env:PYTHONPATH = "."; .venv\Scripts\python scripts\evaluate_phase3.py
```

## Deployment plan

| Stage | Setup | Notes |
|---|---|---|
| Local demo | uvicorn + mock provider | Zero tokens, zero keys; the submission demo path |
| Team pilot | Docker/Render + Groq key in env | Set `DOCSENTRY_TOKEN_BUDGET`; watch human-review rate |
| Repo automation | GitHub Actions workflow (included) | Draft PR report on demand; enable Actions PR creation |
| Production | GitHub App instead of PAT, queue + Postgres audit log | Future work; see paper §Future Work |

Rollback is trivial by design: DocSentry only ever opens draft PRs, so
rejecting a sync is closing a PR. Nothing lands without a human merge.
