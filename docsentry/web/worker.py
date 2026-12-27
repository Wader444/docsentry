"""Isolated process: parse, detect, generate, validate, critic-review,
refine (bounded), and preview the documentation-only patch."""
import asyncio
import json
import sys
import time

from docsentry.ast_engine.parser import PythonASTParser
from docsentry.change_engine.detector import compare_symbol
from docsentry.core.budget import DraftCache, TokenBudget
from docsentry.generation.context_builder import build_context
from docsentry.generation.refiner import refine
from docsentry.llm.provider_factory import get_provider
from docsentry.patching import apply_docstring


async def analyze(name, before, after, skipped, comparison, start):
    provider = get_provider()
    budget, cache = TokenBudget(), DraftCache()
    rows, symbols, parsed, eligible = [], 0, 0, 0
    for path in sorted(before.keys() | after.keys()):
        try:
            def parse(source):
                return {s.qualified_name: s for s in PythonASTParser(source, path).extract_symbols()}
            old = parse(before.get(path, ""))
            new = parse(after.get(path, ""))
        except (SyntaxError, ValueError, RecursionError) as exc:
            skipped.append(f"{path} ({type(exc).__name__}, line {getattr(exc, 'lineno', '?')})")
            continue
        parsed += 1
        symbols += len(new)
        for key in sorted(old.keys() | new.keys()):
            change = compare_symbol(old.get(key), new.get(key))
            if not change:
                continue
            eligible += 1
            if len(rows) >= 300:
                continue
            ctx = build_context(change, old, new)
            item = new.get(key) or old[key]
            if not comparison:
                ctx.added_params = []
                ctx.old_docstring = item.docstring
                ctx.change_types = ["snapshot"]

            row = dict(file=path, symbol=key, line=item.line_start,
                       signature=ctx.new_signature, previous=ctx.old_signature,
                       kind=item.symbol_type.value,
                       impact=change.documentation_impact.value,
                       confidence=change.confidence,
                       changes=change.changes if comparison else
                       ["documented" if item.docstring else "missing_docstring"],
                       status="Removed", draft="", checks=[],
                       original=item.docstring or "", critic=None,
                       attempts=0, patch_diff="")
            if key in new:
                row["status"] = "Pending"
                if provider.name == "mock" or len(rows) < 15:
                    try:
                        result = await refine(provider, ctx, budget=budget, cache=cache)
                        patch_diff = ""
                        if result.approved and after.get(path):
                            try:
                                patch_diff = apply_docstring(
                                    after[path], key, result.draft.docstring, path).diff
                            except ValueError:
                                patch_diff = ""
                        row.update(
                            status="Approved" if result.approved else "Human review",
                            draft=result.draft.docstring,
                            checks=[c.model_dump() for c in result.validation.checks],
                            critic=result.critic.model_dump(),
                            attempts=result.attempts,
                            history=result.history,
                            patch_diff=patch_diff,
                        )
                    except Exception:
                        row["status"] = "Provider error"
            rows.append(row)
    return dict(name=name, comparison=comparison, files=parsed, symbols=symbols,
                rows=rows, skipped=skipped, total=eligible,
                provider=provider.name, phase=3,
                seconds=round(time.monotonic() - start, 2), **budget.report(),
                cache_hits=cache.hits)


def main():
    if sys.platform.startswith("linux"):
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (75, 80))
        resource.setrlimit(resource.RLIMIT_AS, (600 * 1024**2, 600 * 1024**2))
    payload = json.load(sys.stdin)
    json.dump(asyncio.run(analyze(*payload)), sys.stdout)


if __name__ == "__main__":
    main()
