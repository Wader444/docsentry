"""End-to-end Phase 3 sync: detect -> generate -> validate -> critic ->
refine (bounded) -> patch approved docstrings -> optional GitHub PR.

Usage:
  python -m docsentry.sync --before sample_repo/before --after sample_repo/after --dry-run
  python -m docsentry.sync --before old/ --after new/ --write patched/
  python -m docsentry.sync --before old/ --after new/ --github owner/repo --base main
      (dry-run plan unless --execute and GITHUB_TOKEN are both supplied)
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from docsentry.change_engine.detector import analyze_repository
from docsentry.core.budget import DraftCache, TokenBudget
from docsentry.generation.context_builder import build_context
from docsentry.generation.generator import _parse_symbol_map
from docsentry.generation.refiner import refine
from docsentry.github_sync.client import GitHubSyncClient
from docsentry.llm.provider_factory import get_provider
from docsentry.patching import apply_many


def _read_tree(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): path.read_text(encoding="utf-8")
        for path in sorted(root.rglob("*.py"))
        if ".venv" not in path.parts and "__pycache__" not in path.parts
    }


async def run_sync(before_files: dict[str, str], after_files: dict[str, str],
                   provider=None) -> dict:
    provider = provider or get_provider()
    budget, cache = TokenBudget(), DraftCache()
    records = analyze_repository(before_files, after_files)
    rows: list[dict] = []
    approved_by_file: dict[str, dict[str, str]] = {}

    for record in records:
        if record.qualified_name == "<file>" or record.change_type == "removed":
            rows.append({"symbol": record.qualified_name, "file": record.file,
                         "impact": record.documentation_impact.value,
                         "changes": record.changes, "status": "SKIPPED",
                         "validation_passed": False, "critic_score": "",
                         "attempts": 0, "issues": []})
            continue
        before_symbols = _parse_symbol_map(record.file, before_files.get(record.file, ""))
        after_symbols = _parse_symbol_map(record.file, after_files.get(record.file, ""))
        context = build_context(record, before_symbols, after_symbols)
        result = await refine(provider, context, budget=budget, cache=cache)
        row = {
            "symbol": record.qualified_name,
            "file": record.file,
            "impact": record.documentation_impact.value,
            "changes": record.changes,
            "status": result.status,
            "validation_passed": result.validation.is_valid,
            "critic_passed": result.critic.passed,
            "critic_score": result.critic.score,
            "critic": result.critic.critic,
            "attempts": result.attempts,
            "issues": result.validation.errors + result.critic.issues,
            "history": result.history,
            "draft": result.draft.docstring,
        }
        rows.append(row)
        if result.approved:
            approved_by_file.setdefault(record.file, {})[record.qualified_name] = (
                result.draft.docstring
            )

    patched_files: dict[str, str] = {}
    diffs: dict[str, str] = {}
    for path, patches in approved_by_file.items():
        patch = apply_many(after_files[path], patches, path)
        if patch.changed:
            patched_files[path] = patch.patched_source
            diffs[path] = patch.diff

    return {"rows": rows, "patched_files": patched_files, "diffs": diffs,
            "provider": provider.name, **budget.report(),
            "cache_hits": cache.hits,
            "approved": sum(1 for r in rows if r["status"] == "APPROVED"),
            "human_review": sum(1 for r in rows if r["status"] == "HUMAN_REVIEW_REQUIRED")}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path, required=True)
    parser.add_argument("--after", type=Path, required=True)
    parser.add_argument("--write", type=Path, help="Write patched files into this directory")
    parser.add_argument("--github", metavar="OWNER/REPO")
    parser.add_argument("--base", default="main")
    parser.add_argument("--execute", action="store_true",
                        help="Actually create the branch/PR (needs GITHUB_TOKEN)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    result = asyncio.run(run_sync(_read_tree(args.before), _read_tree(args.after)))

    if args.write:
        for path, content in result["patched_files"].items():
            target = args.write / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

    plan_info = None
    if args.github:
        client = GitHubSyncClient()
        plan = client.plan(args.github, result["patched_files"], result["rows"],
                           base_branch=args.base)
        if args.execute:
            plan = client.execute(plan)
        plan_info = {"repo": plan.repo, "branch": plan.branch,
                     "dry_run": plan.dry_run, "pr_url": plan.pr_url,
                     "details": plan.details, "body": plan.body}

    if args.json:
        print(json.dumps({**result, "plan": plan_info}, indent=2))
        return
    for row in result["rows"]:
        print(f"{row['status']:<22} {row['symbol']}  impact={row['impact']} "
              f"critic={row['critic_score']} attempts={row['attempts']}")
        for issue in row["issues"]:
            print(f"    - {issue}")
    for path, diff in result["diffs"].items():
        print(f"\n--- patch preview: {path} ---\n{diff}")
    if plan_info:
        print("\nGitHub sync plan:" if plan_info["dry_run"] else "\nGitHub sync done:")
        for line in plan_info["details"]:
            print(f"  {line}")


if __name__ == "__main__":
    main()
