"""DocSentry FastAPI application.

Phase 1 routes (unchanged):
    GET  /health
    POST /analyze

Phase 2 routes (new):
    POST /generate-docs
    POST /analyze-and-generate
"""
from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from docsentry.app.schemas import (
    AnalyzeAndGenerateRequest,
    AnalyzeAndGenerateResponse,
    AnalyzeRequest,
    AnalyzeResponse,
    GenerateDocsRequest,
    GenerateDocsResponse,
    GenerationResult,
)
from docsentry.ast_engine.models import ChangeRecord, DocumentationImpact
from docsentry.change_engine.detector import analyze_repository
from docsentry.generation.generator import generate_for_all_changes, generate_for_change
from docsentry.llm.provider_factory import get_provider

logger = logging.getLogger(__name__)

app = FastAPI(
    title="DocSentry",
    description="AST-Aware Agent for Automated Code–Documentation Synchronization",
    version="4.0.0",
)


# ── Phase 1 ───────────────────────────────────────────────────────────────────

@app.get("/health")
def health():
    return {"status": "ok", "phase": "3", "version": "4.0.0"}


@app.post("/analyze", response_model=AnalyzeResponse)
def analyze(request: AnalyzeRequest):
    repo_path = Path(request.repo_path)
    if not repo_path.exists():
        return JSONResponse(status_code=404, content={"detail": "Repository not found"})

    def read_tree(root: Path) -> dict[str, str]:
        found: dict[str, str] = {}
        for path in sorted(root.rglob("*.py")):
            if {".venv", "site-packages", "__pycache__"} & set(path.parts):
                continue
            try:
                found[str(path.relative_to(root))] = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                logger.warning("Skipping unreadable file %s: %s", path, exc)
        return found

    before_dir, after_dir = repo_path / "before", repo_path / "after"
    if before_dir.is_dir() and after_dir.is_dir():
        results = analyze_repository(read_tree(before_dir), read_tree(after_dir))
    else:
        # Single snapshot: inventory every symbol instead of diffing the
        # repository against itself (which always reported zero changes).
        results = analyze_repository({}, read_tree(repo_path))
    summary = {
        "total": len(results),
        "high": sum(1 for r in results if r.documentation_impact == DocumentationImpact.HIGH),
        "medium": sum(1 for r in results if r.documentation_impact == DocumentationImpact.MEDIUM),
        "low": sum(1 for r in results if r.documentation_impact == DocumentationImpact.LOW),
        "none": sum(1 for r in results if r.documentation_impact == DocumentationImpact.NONE),
    }
    return AnalyzeResponse(repository=str(repo_path), results=results, summary=summary)


# ── Phase 2 ───────────────────────────────────────────────────────────────────

@app.post("/generate-docs", response_model=GenerateDocsResponse)
async def generate_docs(request: GenerateDocsRequest):
    """Generate documentation for a single ChangeRecord supplied by the caller."""
    try:
        provider = get_provider(request.provider_name)
        generated, validation = await generate_for_change(
            change_record=request.change_record,
            before_source=request.before_source,
            after_source=request.after_source,
            provider=provider,
        )
        return GenerateDocsResponse(
            change_record=request.change_record,
            generated=generated,
            validation=validation,
        )
    except Exception as exc:
        logger.exception("Error in /generate-docs")
        return GenerateDocsResponse(
            change_record=request.change_record,
            error=str(exc),
        )


@app.post("/analyze-and-generate", response_model=AnalyzeAndGenerateResponse)
async def analyze_and_generate(request: AnalyzeAndGenerateRequest):
    """Run Phase 1 analysis on provided file contents, then generate documentation
    for all symbols with HIGH or MEDIUM documentation impact.
    """
    # Phase 1 — deterministic change detection
    change_records: list[ChangeRecord] = analyze_repository(
        request.before_files, request.after_files
    )

    impact_filter: set[str] = (
        set(request.impact_filter) if request.impact_filter else {"HIGH", "MEDIUM"}
    )

    provider = get_provider(request.provider_name)

    # Phase 2 — documentation generation + validation
    raw_results = await generate_for_all_changes(
        change_records=change_records,
        before_files=request.before_files,
        after_files=request.after_files,
        provider=provider,
        impact_filter=impact_filter,
    )

    results: list[GenerationResult] = [
        GenerationResult(
            change_record=r["change_record"],
            generated=r.get("generated"),
            validation=r.get("validation"),
            error=r.get("error"),
        )
        for r in raw_results
    ]

    return AnalyzeAndGenerateResponse(
        total_changes=len(change_records),
        generated_count=sum(1 for r in results if r.generated is not None),
        skipped_count=len(change_records) - len(results),
        results=results,
    )
