import asyncio
import json
import sys
import base64
import os
import secrets
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from docsentry.core import config
from docsentry.web.sources import ARCHIVE_LIMIT, archive, github

STATIC = Path(__file__).parent / "static"
SAMPLE = Path(__file__).resolve().parents[2] / "sample_repo"
active_runs = 0
MAX_RUNS = 2
app = FastAPI(title="DocSentry Workbench", version="4.0.0", docs_url=None, redoc_url=None)
password = os.getenv("WORKSPACE_PASSWORD", "")
if config.LLM_PROVIDER not in {"mock", "groq"} or (config.LLM_PROVIDER == "groq" and not (password and config.GROQ_API_KEY)):
    raise RuntimeError("Choose mock or configure Groq with GROQ_API_KEY and WORKSPACE_PASSWORD.")


@app.middleware("http")
async def protect(request, next_handler):
    if password and "health" not in request.url.path:
        expected = "Basic " + base64.b64encode(("developer:" + password).encode()).decode()
        if not secrets.compare_digest(request.headers.get("authorization", "").encode(), expected.encode()):
            return PlainTextResponse("Workspace sign-in required", 401, headers={"WWW-Authenticate": 'Basic realm="DocSentry"'})
    response = await next_handler(request)
    response.headers.update({"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store", "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"})
    return response


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/")
def home():
    return FileResponse(STATIC / "index.html")


@app.get("/api/config")
def settings():
    return {"provider": config.LLM_PROVIDER, "model": config.GROQ_MODEL if config.LLM_PROVIDER == "groq" else "Deterministic AST", "pr_ready": bool(os.getenv("GITHUB_TOKEN"))}


async def get_input(request):
    mode = request.query_params.get("mode", "sample")
    if mode == "sample":
        def sample(which):
            return {"calculator.py": (SAMPLE / which / "calculator.py").read_text()}
        return "Calculator / sample", sample("before"), sample("after"), [], True
    if mode == "github":
        repo = request.query_params.get("repo", "")
        head = request.query_params.get("head") or "HEAD"
        base = request.query_params.get("base")
        after, skipped = await github(repo, head)
        before, other = await github(repo, base) if base else ({}, [])
        return f"{repo} @ {head}", before, after, skipped + other, bool(base)
    if mode not in {"python", "zip"}:
        raise HTTPException(422, "Unknown input mode.")
    data = bytearray()
    limit = ARCHIVE_LIMIT if mode == "zip" else 512 * 1024
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > limit:
            raise HTTPException(413, "Input exceeds the allowed size.")
    if mode == "zip":
        files, skipped = await asyncio.to_thread(archive, data)
        return "Uploaded ZIP", {}, files, skipped, False
    try:
        source = data.decode("utf-8-sig")
    except UnicodeError:
        raise HTTPException(422, "Use UTF-8 for a single Python file.")
    if not source.strip():
        raise HTTPException(422, "Enter some Python source.")
    return "Python source", {}, {"input.py": source}, [], False


async def inspect_run(request):
    start = time.monotonic()
    name, before, after, skipped, comparison = await get_input(request)
    if not (before or after):
        raise HTTPException(422, "No readable Python files found.")
    prefix = request.query_params.get("path", "").strip("/")
    if prefix:
        before = {k: v for k, v in before.items() if k == prefix or k.startswith(prefix + "/")}
        after = {k: v for k, v in after.items() if k == prefix or k.startswith(prefix + "/")}
        if not (before or after):
            raise HTTPException(422, "No Python files match that path.")
    if os.getenv("VERCEL"):
        # Serverless: no worker subprocess; run analysis in-process.
        # Isolation limits of the local worker do not apply here, so keep
        # the workspace password on and inputs small.
        from docsentry.web.worker import analyze
        return await analyze(name, before, after, skipped, comparison, start)
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "docsentry.web.worker", stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    payload = json.dumps([name, before, after, skipped, comparison, start]).encode()
    try:
        output, _ = await process.communicate(payload)
        if process.returncode:
            raise HTTPException(422, "Analysis worker stopped. Try a smaller Python package.")
        return json.loads(output)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


@app.post("/api/run")
async def run(request: Request):
    if request.headers.get("x-docsentry") != "workbench":
        raise HTTPException(400, "Supply the X-DocSentry workbench header.")
    global active_runs
    if active_runs >= MAX_RUNS:
        raise HTTPException(429, "Both workers are busy. Retry shortly.")
    active_runs += 1
    try:
        async with asyncio.timeout(180):
            return await inspect_run(request)
    except TimeoutError:
        raise HTTPException(504, "Run timed out. Try a smaller package.")
    finally:
        active_runs -= 1


@app.post("/api/pr")
async def open_pr(request: Request):
    """Run GitHub-mode analysis and open a draft PR with approved patches.

    Without GITHUB_TOKEN this returns the dry-run plan only; nothing is
    written to GitHub. Never merges, never pushes to the base branch.
    """
    if request.headers.get("x-docsentry") != "workbench":
        raise HTTPException(400, "Supply the X-DocSentry workbench header.")
    if request.query_params.get("mode") != "github":
        raise HTTPException(422, "Draft PRs need GitHub mode with repo, base and head.")
    repo = request.query_params.get("repo", "")
    base = request.query_params.get("base") or "main"
    head = request.query_params.get("head") or "HEAD"
    global active_runs
    if active_runs >= MAX_RUNS:
        raise HTTPException(429, "Both workers are busy. Retry shortly.")
    active_runs += 1
    try:
        async with asyncio.timeout(240):
            after, _ = await github(repo, head)
            before, _ = await github(repo, base)
            from docsentry.sync import run_sync
            from docsentry.github_sync.client import GitHubSyncClient
            result = await run_sync(before, after)
            client = GitHubSyncClient()
            plan = client.plan(repo, result["patched_files"], result["rows"],
                               base_branch=head if head != "HEAD" else base)
            executed = False
            if os.getenv("GITHUB_TOKEN") and result["patched_files"]:
                plan = await asyncio.to_thread(client.execute, plan)
                executed = True
            return {"repo": plan.repo, "branch": plan.branch,
                    "dry_run": plan.dry_run, "executed": executed,
                    "pr_url": plan.pr_url, "details": plan.details,
                    "approved": result["approved"],
                    "human_review": result["human_review"],
                    "patched_files": sorted(result["patched_files"])}
    except TimeoutError:
        raise HTTPException(504, "PR run timed out. Try a smaller package.")
    finally:
        active_runs -= 1


app.mount("/static", StaticFiles(directory=STATIC), name="static")
