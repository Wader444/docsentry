# DocSentry deployment checklist (GitHub -> Vercel)

## Already prepared in this repo
- `api/index.py` — Vercel ASGI entry point for the FastAPI workbench.
- `vercel.json` — rewrites all routes to the function, bundles
  `docsentry/**` and `sample_repo/**`, 60s max duration.
- Serverless mode runs analysis in-process (no worker subprocess), so
  keep inputs small and the workspace password on for public deploys.
- Verified locally in serverless mode: `/health`, sample run
  (3 Approved), home page and static assets.

## Human steps (in order)
1. Connect GitHub to Muse and select the DocSentry repository
   (or create a new empty repo and tell bt its `owner/name`).
2. Connect Vercel to Muse; confirm the team and project name.
3. bt pushes this code to the repo and creates the Vercel project
   linked to it. First deploy uses the offline mock provider, so it
   works with zero API keys.
4. Add environment variables in Vercel (below), then redeploy.

## Environment variables (add in Vercel -> Project -> Settings)
| Name | Needed for | Value |
|---|---|---|
| `LLM_PROVIDER` | choosing provider | `mock` (default, free) or `groq` |
| `WORKSPACE_PASSWORD` | protecting the public workbench | a password you choose; required if `LLM_PROVIDER=groq` |
| `GROQ_API_KEY` | live Groq drafting + critic | from console.groq.com; never paste in chat |
| `GROQ_MODEL` | model choice | `llama-3.3-70b-versatile` (default) |
| `DOCSENTRY_TOKEN_BUDGET` | run cost cap | e.g. `60000` (default) |
| `GITHUB_TOKEN` | draft-PR sync CLI only | not needed by the web app; only for `python -m docsentry.sync --execute` |

## After deploy, verify
- Open the deployment URL, sign in with user `developer` + your
  `WORKSPACE_PASSWORD` (if set), run the sample, expect 3 Approved.
- `/health` returns `{"status":"ok"}` without sign-in.
