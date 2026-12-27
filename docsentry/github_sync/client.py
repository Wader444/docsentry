"""GitHub PR automation for approved documentation patches.

Safety model: dry-run is the default everywhere. A real run needs an
explicit token (GITHUB_TOKEN) and repository, creates a fresh
docsentry/doc-sync-* branch, commits only the patched files through the
Contents API, and opens a draft pull request. It never pushes to the
base branch and never merges.
"""
from __future__ import annotations

import base64
import os
import re
import time
from dataclasses import dataclass, field

import httpx

API = "https://api.github.com"
REPO_RE = re.compile(r"^[\w.-]+/[\w.-]+$")


@dataclass
class SyncPlan:
    repo: str
    base_branch: str
    branch: str
    files: dict[str, str]  # path -> patched source
    title: str
    body: str
    dry_run: bool = True
    pr_url: str | None = None
    details: list[str] = field(default_factory=list)


def format_pr_body(rows: list[dict]) -> str:
    lines = [
        "## DocSentry documentation sync",
        "",
        "Documentation-only patches produced by DocSentry. Every draft passed "
        "deterministic validation and critic review before patching, and each "
        "patch was verified to change docstrings only (AST invariant).",
        "",
        "| Symbol | Impact | Changes | Validation | Critic | Attempts |",
        "|---|---|---|---|---|---|",
    ]
    for row in rows:
        lines.append(
            f"| `{row.get('symbol','')}` | {row.get('impact','')} | "
            f"{', '.join(row.get('changes', []))} | "
            f"{'pass' if row.get('validation_passed') else 'review'} | "
            f"{row.get('critic_score', '')} | {row.get('attempts', '')} |"
        )
    lines += ["", "Please review the docstring diffs before merging."]
    return "\n".join(lines) + "\n"


class GitHubSyncClient:
    def __init__(self, token: str | None = None, transport: httpx.BaseTransport | None = None):
        self.token = token if token is not None else os.getenv("GITHUB_TOKEN", "")
        self._transport = transport

    def _client(self) -> httpx.Client:
        return httpx.Client(
            base_url=API,
            transport=self._transport,
            timeout=30,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )

    def plan(self, repo: str, files: dict[str, str], rows: list[dict],
             base_branch: str = "main", branch: str | None = None) -> SyncPlan:
        if not REPO_RE.match(repo):
            raise ValueError("Repository must look like owner/name")
        if not files:
            raise ValueError("No patched files to sync")
        branch = branch or f"docsentry/doc-sync-{int(time.time())}"
        return SyncPlan(
            repo=repo,
            base_branch=base_branch,
            branch=branch,
            files=files,
            title="docs: synchronize documentation with code (DocSentry)",
            body=format_pr_body(rows),
            details=[f"Would create branch {branch} from {base_branch}",
                     *[f"Would commit {path}" for path in sorted(files)],
                     "Would open a draft pull request"],
        )

    def execute(self, plan: SyncPlan) -> SyncPlan:
        if not self.token:
            raise RuntimeError(
                "GITHUB_TOKEN is not set; refusing to write to GitHub. "
                "Use the dry-run plan instead."
            )
        with self._client() as client:
            ref = client.get(f"/repos/{plan.repo}/git/ref/heads/{plan.base_branch}")
            ref.raise_for_status()
            base_sha = ref.json()["object"]["sha"]

            created = client.post(
                f"/repos/{plan.repo}/git/refs",
                json={"ref": f"refs/heads/{plan.branch}", "sha": base_sha},
            )
            created.raise_for_status()

            for path, content in sorted(plan.files.items()):
                existing = client.get(
                    f"/repos/{plan.repo}/contents/{path}",
                    params={"ref": plan.branch},
                )
                payload = {
                    "message": f"docs: update documentation in {path} (DocSentry)",
                    "content": base64.b64encode(content.encode()).decode(),
                    "branch": plan.branch,
                }
                if existing.status_code == 200:
                    payload["sha"] = existing.json()["sha"]
                put = client.put(f"/repos/{plan.repo}/contents/{path}", json=payload)
                put.raise_for_status()

            pr = client.post(
                f"/repos/{plan.repo}/pulls",
                json={
                    "title": plan.title,
                    "body": plan.body,
                    "head": plan.branch,
                    "base": plan.base_branch,
                    "draft": True,
                },
            )
            pr.raise_for_status()
            plan.pr_url = pr.json().get("html_url")
        plan.dry_run = False
        plan.details = [f"Created branch {plan.branch}",
                        f"Committed {len(plan.files)} file(s)",
                        f"Opened draft PR: {plan.pr_url}"]
        return plan
