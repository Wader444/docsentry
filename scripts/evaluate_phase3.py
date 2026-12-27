"""Phase 3 evaluation: critic fault injection, refinement recovery,
patch invariant, and token discipline. Offline and deterministic."""
import asyncio
import json
import time

from docsentry.core.budget import DraftCache, TokenBudget
from docsentry.critic import DeterministicCritic
from docsentry.generation.refiner import refine
from docsentry.llm.mock_provider import MockProvider
from docsentry.llm.schemas import DocumentationContext, GeneratedDocumentation, ValidationResult
from docsentry.patching import apply_many, documentation_only_invariant
from docsentry.sync import run_sync

PARAMS = [{"name": "price", "description": "Unit price."},
          {"name": "tax", "description": "Tax rate."}]


def ctx():
    return DocumentationContext(
        file="calc.py", qualified_name="calculate_total", symbol_type="function",
        new_signature="def calculate_total(price, tax=0.0) -> float",
        new_param_names=["price", "tax"], removed_params=["discount"],
        return_annotation="float",
        source_code="def calculate_total(price, tax=0.0) -> float:\n    return price * (1 + tax)",
        change_types=["parameter_added"])


def good():
    return GeneratedDocumentation(
        symbol="calculate_total", summary="Calculate the total price including tax.",
        parameters=PARAMS, returns="The total.", raises=[],
        docstring="Calculate the total.\n\nArgs:\n    price: Unit price.\n    tax: Tax rate.\n\nReturns:\n    The total.",
        provider="test")


FAULTS = {
    "removed_parameter_described": lambda d: d.model_copy(update={
        "docstring": d.docstring + "\n    discount: Old rate."}),
    "invented_exception": lambda d: d.model_copy(update={"raises": ["ValueError"]}),
    "exception_named_in_prose": lambda d: d.model_copy(update={
        "summary": "Calculate the total; raises RuntimeError on bad input."}),
    "stale_marker_copied": lambda d: d.model_copy(update={
        "docstring": d.docstring + "\n    # STALE: tax not documented"}),
    "empty_summary": lambda d: d.model_copy(update={"summary": "Calc."}),
    "return_claim_without_return": None,  # handled with its own context
}


async def main():
    critic = DeterministicCritic()
    valid = ValidationResult(is_valid=True, symbol="calculate_total")
    caught = {}
    for name, mutate in FAULTS.items():
        if mutate is None:
            void_ctx = ctx().model_copy(update={
                "return_annotation": None,
                "source_code": "def calculate_total(price, tax=0.0):\n    print(price)"})
            result = await critic.review(void_ctx, good(), valid)
        else:
            result = await critic.review(ctx(), mutate(good()), valid)
        caught[name] = not result.passed
    clean = await critic.review(ctx(), good(), valid)

    class Flaky:
        name = "groq"
        def __init__(self): self.calls = 0
        async def generate(self, context):
            self.calls += 1
            if self.calls == 1:
                return FAULTS["removed_parameter_described"](good())
            return good()

    provider = Flaky()
    recovered = await refine(provider, ctx(), budget=TokenBudget(), cache=DraftCache())

    before = {"calculator.py": open("sample_repo/before/calculator.py").read()}
    after = {"calculator.py": open("sample_repo/after/calculator.py").read()}
    start = time.monotonic()
    sync = await run_sync(before, after, provider=MockProvider())
    elapsed_ms = round((time.monotonic() - start) * 1000, 1)
    patched = sync["patched_files"]["calculator.py"]

    print(json.dumps({
        "critic_faults_caught": f"{sum(caught.values())}/{len(caught)}",
        "fault_detail": caught,
        "clean_draft_passes": clean.passed,
        "refinement_recovered": recovered.approved,
        "refinement_attempts": recovered.attempts,
        "sample_approved": sync["approved"],
        "sample_human_review": sync["human_review"],
        "patch_invariant_ok": documentation_only_invariant(after["calculator.py"], patched),
        "stale_markers_removed": "STALE" not in patched,
        "sample_sync_ms": elapsed_ms,
        "model_calls_offline": sync["model_calls"],
    }, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
