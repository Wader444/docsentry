"""Token discipline for Phase 3.

Three rules keep a run cheap and in scope:
1. Estimate before spending: every model call is priced from the exact
   context that would be sent (chars/4 heuristic), and a run-wide budget
   (DOCSENTRY_TOKEN_BUDGET, default 60000 estimated tokens) stops new
   calls instead of silently overspending. Exhausted symbols go to human
   review; they are never half-shipped.
2. Cache by facts: an approved draft is keyed by a hash of the structural
   facts that produced it, so re-running on unchanged code costs zero
   model calls.
3. Deterministic first: validation and the deterministic critic run
   before any LLM critic call, and a failure there skips the LLM entirely.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading

from docsentry.llm.schemas import DocumentationContext, GeneratedDocumentation

DEFAULT_TOKEN_BUDGET = 60_000


def estimate_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4)


def context_cost(context: DocumentationContext) -> int:
    payload = context.model_dump_json(exclude={"validation_feedback"})
    return estimate_tokens(payload) + 400  # system prompt + expected reply


class TokenBudget:
    def __init__(self, limit: int | None = None):
        if limit is None:
            try:
                limit = int(os.getenv("DOCSENTRY_TOKEN_BUDGET", DEFAULT_TOKEN_BUDGET))
            except ValueError:
                limit = DEFAULT_TOKEN_BUDGET
        self.limit = limit
        self.spent = 0
        self.calls = 0
        self._lock = threading.Lock()

    def try_spend(self, tokens: int) -> bool:
        with self._lock:
            if self.spent + tokens > self.limit:
                return False
            self.spent += tokens
            self.calls += 1
            return True

    def report(self) -> dict:
        return {"token_budget": self.limit, "estimated_tokens_spent": self.spent,
                "model_calls": self.calls}


class DraftCache:
    """In-process cache of approved drafts keyed by structural facts."""

    def __init__(self):
        self._store: dict[str, GeneratedDocumentation] = {}
        self.hits = 0
        self._lock = threading.Lock()

    @staticmethod
    def key(context: DocumentationContext) -> str:
        facts = {
            "symbol": context.qualified_name,
            "signature": context.new_signature,
            "params": context.new_param_names,
            "removed": context.removed_params,
            "return": context.return_annotation,
            "changes": sorted(context.change_types),
            "source_sha": hashlib.sha256(context.source_code.encode()).hexdigest(),
        }
        return hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest()

    def get(self, context: DocumentationContext) -> GeneratedDocumentation | None:
        with self._lock:
            draft = self._store.get(self.key(context))
            if draft is not None:
                self.hits += 1
            return draft

    def put(self, context: DocumentationContext, draft: GeneratedDocumentation) -> None:
        with self._lock:
            self._store[self.key(context)] = draft
