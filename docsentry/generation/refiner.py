"""Bounded, token-disciplined refinement loop.

Generate -> deterministic Validate -> Critic -> regenerate with only the
failed checks as feedback. At most MAX_REFINEMENT_ATTEMPTS regenerations.
Approval requires validation AND critic to pass. Cache hits and budget
exhaustion are first-class outcomes, reported in the history, and budget
exhaustion routes to human review rather than overspending.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from docsentry.core.budget import DraftCache, TokenBudget, context_cost
from docsentry.critic.critic import CriticResult, get_critic
from docsentry.llm.base import LLMProvider
from docsentry.llm.schemas import DocumentationContext, GeneratedDocumentation, ValidationResult
from docsentry.validation.documentation import DocumentationValidator

MAX_REFINEMENT_ATTEMPTS = 2
APPROVED = "APPROVED"
HUMAN_REVIEW_REQUIRED = "HUMAN_REVIEW_REQUIRED"


@dataclass
class RefinementResult:
    status: str
    draft: GeneratedDocumentation
    validation: ValidationResult
    critic: CriticResult
    attempts: int
    history: list[str] = field(default_factory=list)
    cached: bool = False
    estimated_tokens: int = 0

    @property
    def approved(self) -> bool:
        return self.status == APPROVED


def _compact_feedback(items: list[str]) -> list[str]:
    seen, out = set(), []
    for item in items:
        text = " ".join(str(item).split())[:240]
        if text and text not in seen:
            seen.add(text)
            out.append(text)
        if len(out) == 6:
            break
    return out


async def refine(
    provider: LLMProvider,
    context: DocumentationContext,
    validator: DocumentationValidator | None = None,
    critic=None,
    max_attempts: int = MAX_REFINEMENT_ATTEMPTS,
    budget: TokenBudget | None = None,
    cache: DraftCache | None = None,
) -> RefinementResult:
    validator = validator or DocumentationValidator()
    critic = critic or get_critic(getattr(provider, "name", None))
    history: list[str] = []
    spent = 0

    if cache is not None:
        hit = cache.get(context)
        if hit is not None:
            validation = validator.validate(hit, context)
            verdict = await critic.review(context, hit, validation)
            if validation.is_valid and verdict.passed:
                return RefinementResult(APPROVED, hit, validation, verdict, 0,
                                        ["cache hit: zero model calls"], cached=True)

    feedback: list[str] = []
    draft = validation = verdict = None
    for attempt in range(max_attempts + 1):
        cost = context_cost(context)
        if budget is not None and getattr(provider, "name", "") != "mock":
            if not budget.try_spend(cost):
                history.append(f"token budget exhausted before attempt {attempt}")
                if draft is None:
                    # No draft at all: fail closed with an empty, invalid one.
                    draft = GeneratedDocumentation(
                        symbol=context.qualified_name, summary="",
                        docstring="", provider=getattr(provider, "name", "unknown"))
                    validation = validator.validate(draft, context)
                    verdict = CriticResult(
                        passed=False, score=0.0,
                        critique="Token budget exhausted; human review required.",
                        issues=["Token budget exhausted before generation."])
                return RefinementResult(HUMAN_REVIEW_REQUIRED, draft, validation,
                                        verdict, attempt, history, estimated_tokens=spent)
            spent += cost
        context.validation_feedback = feedback
        draft = await provider.generate(context)
        validation = validator.validate(draft, context)
        verdict = await critic.review(context, draft, validation)
        history.append(
            f"attempt {attempt}: validation={'pass' if validation.is_valid else 'fail'}, "
            f"critic={'pass' if verdict.passed else 'fail'} (score {verdict.score:.2f})"
        )
        if validation.is_valid and verdict.passed:
            if cache is not None:
                cache.put(context, draft)
            return RefinementResult(APPROVED, draft, validation, verdict, attempt,
                                    history, estimated_tokens=spent)
        feedback = _compact_feedback(
            validation.errors + verdict.issues + verdict.suggested_improvements)
        if not feedback:
            feedback = ["Critic rejected the draft; rewrite strictly from the supplied facts."]

    return RefinementResult(HUMAN_REVIEW_REQUIRED, draft, validation, verdict,
                            max_attempts, history, estimated_tokens=spent)
