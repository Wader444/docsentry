import asyncio
import json

import httpx
import pytest

from docsentry.core.budget import DraftCache, TokenBudget
from docsentry.critic import DeterministicCritic
from docsentry.generation.refiner import APPROVED, HUMAN_REVIEW_REQUIRED, refine
from docsentry.github_sync import GitHubSyncClient
from docsentry.llm.mock_provider import MockProvider
from docsentry.llm.schemas import DocumentationContext, GeneratedDocumentation, ValidationResult
from docsentry.patching import apply_docstring, apply_many, documentation_only_invariant
from docsentry.sync import run_sync


def context(**overrides):
    base = dict(
        file="calc.py", qualified_name="calculate_total", symbol_type="function",
        new_signature="def calculate_total(price, tax=0.0) -> float",
        new_param_names=["price", "tax"], removed_params=["discount"],
        return_annotation="float",
        source_code="def calculate_total(price, tax=0.0) -> float:\n    return price * (1 + tax)",
        change_types=["parameter_added"],
    )
    base.update(overrides)
    return DocumentationContext(**base)


def draft(**overrides):
    base = dict(
        symbol="calculate_total", summary="Calculate the total price including tax.",
        parameters=[{"name": "price", "description": "Unit price."},
                    {"name": "tax", "description": "Tax rate."}], returns="The total.", raises=[],
        docstring="Calculate the total.\n\nArgs:\n    price: Unit price.\n    tax: Tax rate.\n\nReturns:\n    The total.",
        provider="test",
    )
    base.update(overrides)
    return GeneratedDocumentation(**base)


def valid():
    return ValidationResult(is_valid=True, symbol="calculate_total")


def test_critic_rejects_removed_parameter_and_invented_exception():
    bad = draft(docstring="Uses discount.\n\nArgs:\n    price: p\n    tax: t",
                raises=["ValueError"])
    result = asyncio.run(DeterministicCritic().review(context(), bad, valid()))
    assert not result.passed
    assert any("discount" in i for i in result.issues)
    assert any("ValueError" in i for i in result.issues)


def test_critic_accepts_faithful_draft():
    result = asyncio.run(DeterministicCritic().review(context(), draft(), valid()))
    assert result.passed and result.score == 1.0


class FlakyProvider:
    name = "groq"

    def __init__(self, drafts):
        self.drafts = drafts
        self.calls = 0

    async def generate(self, ctx):
        item = self.drafts[min(self.calls, len(self.drafts) - 1)]
        self.calls += 1
        return item


def test_refinement_recovers_within_bound():
    bad = draft(docstring="Uses discount.\n\nArgs:\n    price: p\n    tax: t")
    provider = FlakyProvider([bad, draft()])
    result = asyncio.run(refine(provider, context()))
    assert result.status == APPROVED
    assert result.attempts == 1 and provider.calls == 2


def test_refinement_exhaustion_routes_to_human_review():
    bad = draft(docstring="Uses discount.\n\nArgs:\n    price: p\n    tax: t")
    provider = FlakyProvider([bad])
    result = asyncio.run(refine(provider, context()))
    assert result.status == HUMAN_REVIEW_REQUIRED
    assert provider.calls == 3  # initial + max 2 refinements, never more


def test_budget_exhaustion_fails_closed():
    provider = FlakyProvider([draft()])
    result = asyncio.run(refine(provider, context(), budget=TokenBudget(limit=1)))
    assert result.status == HUMAN_REVIEW_REQUIRED
    assert provider.calls == 0


def test_cache_hit_costs_zero_calls():
    cache = DraftCache()
    provider = FlakyProvider([draft()])
    first = asyncio.run(refine(provider, context(), cache=cache))
    second = asyncio.run(refine(provider, context(), cache=cache))
    assert first.approved and second.approved and second.cached
    assert provider.calls == 1


def test_patch_replaces_docstring_and_preserves_code():
    source = 'def f(x):\n    """Old."""\n    return x + 1  # keep\n'
    result = apply_docstring(source, "f", "New docs.\n\nArgs:\n    x: value")
    assert result.invariant_ok and "# keep" in result.patched_source
    assert "Old" not in result.patched_source
    assert documentation_only_invariant(source, result.patched_source)


def test_patch_inserts_missing_docstring_for_method():
    source = "class C:\n    def m(self, y):\n        return y\n"
    result = apply_many(source, {"C.m": "M docs.\n\nArgs:\n    y: value"})
    assert '"""M docs.' in result.patched_source
    compile(result.patched_source, "x.py", "exec")


def test_patch_rejects_unknown_symbol():
    with pytest.raises(ValueError):
        apply_docstring("def f():\n    pass\n", "nope", "Docs.")


def test_github_plan_is_dry_run_and_execute_needs_token():
    client = GitHubSyncClient(token="")
    plan = client.plan("owner/repo", {"a.py": "x = 1\n"},
                       [{"symbol": "f", "impact": "HIGH", "changes": [],
                         "validation_passed": True, "critic_score": 1.0, "attempts": 0}])
    assert plan.dry_run and plan.branch.startswith("docsentry/doc-sync-")
    with pytest.raises(RuntimeError):
        client.execute(plan)


def test_github_execute_creates_branch_commit_and_draft_pr():
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.method == "GET" and "/git/ref/" in request.url.path:
            return httpx.Response(200, json={"object": {"sha": "abc"}})
        if request.method == "GET" and "/contents/" in request.url.path:
            return httpx.Response(200, json={"sha": "file-sha"})
        if request.method == "POST" and request.url.path.endswith("/pulls"):
            body = json.loads(request.content)
            assert body["draft"] is True
            return httpx.Response(201, json={"html_url": "https://example.test/pr/1"})
        return httpx.Response(201, json={})

    client = GitHubSyncClient(token="test-token",
                              transport=httpx.MockTransport(handler))
    plan = client.plan("owner/repo", {"a.py": "x = 1\n"}, [])
    done = client.execute(plan)
    assert not done.dry_run and done.pr_url.endswith("/pr/1")
    assert ("POST", "/repos/owner/repo/git/refs") in calls
    assert ("PUT", "/repos/owner/repo/contents/a.py") in calls


def test_end_to_end_sync_approves_and_patches_sample():
    before = {"calculator.py": open("sample_repo/before/calculator.py").read()}
    after = {"calculator.py": open("sample_repo/after/calculator.py").read()}
    result = asyncio.run(run_sync(before, after, provider=MockProvider()))
    assert result["approved"] == 3 and result["human_review"] == 0
    patched = result["patched_files"]["calculator.py"]
    assert "STALE" not in patched
    assert documentation_only_invariant(after["calculator.py"], patched)
