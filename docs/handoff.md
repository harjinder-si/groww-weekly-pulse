# Hand-off — Groww Weekly Review Pulse

Use this note in a new agent window. Read it first, then [deployment-plan.md](deployment-plan.md), [runbook.md](runbook.md), and [implementation-plan.md](implementation-plan.md).

Workspace: `d:\AI Agent\AI Agent`  
Date of this hand-off: 25 Dec 2026

## What this product is

Local weekly pipeline for Groww Play reviews (`com.nextbillion.groww`):

1. Fetch public reviews into `data/inbox/groww_reviews.csv`.
2. Keep 8–12 weeks, drop identity columns, redact identifiers.
3. Cluster into at most 5 themes: Onboarding, KYC, Payments, Statements, Withdrawals.
4. Write a one-page note: top 3 themes, 3 verbatim quotes, 3 actions, ≤ 250 words.
5. Gate the note.
6. After the gate, the **agent** publishes a Google Doc and creates an **unsent** Gmail draft through MCP.

Python never calls Google. Mail is never sent. There is no OAuth client or Google REST client in `src/`.

Operator surfaces:

- CLI: `python src/run.py --mode local`
- Local desk: `python src/web.py` → `http://127.0.0.1:8765/`
- Stakeholder page: `http://127.0.0.1:8765/pulse`

## Hard rules

- Do not add Google OAuth, token files, or Docs/Gmail REST clients in `src/`.
- Do not call `send_email`, send-draft, schedule, or forward. Use `create_gmail_draft` only.
- Do not put `GROQ_API_KEY`, `PULSE_OPERATOR_TOKEN`, `.env`, `data/`, or MCP bearer headers in git.
- Do not put the MCP bearer token on the pulse host.
- Do not call Railway MCP from the pulse Python process.
- Quotes, counts, theme names, ranking, and the title line stay code-built. LLM may word summary, insights, and actions only.
- Stay out of Play Console login and store OAuth.
- Do not commit unless the user asks.

## Current status

Phases 0–8 of the implementation plan are done on this machine. Local weekly run, gate, Doc, unsent draft, and acceptance already passed for earlier weeks.

Hosting work:

| Item | Status |
| --- | --- |
| D1 host-safe process | Done for a generic hosted bind: `PORT`, `0.0.0.0` when hosted, `/health`, empty `data/` dirs, `google-play-scraper==1.2.7` |
| D2 volume store / artifacts | Volume mounted at `/app/data`. Desk download of gated files exists |
| D3 operator lock | Done: `PULSE_OPERATOR_TOKEN` on operator routes; `/pulse` and `/health` stay open |
| Deployment plan | Rewritten for **Railway Free + volume**. Render Free is no longer the target |
| Railway code follow-ups | Done in this pass: `RAILWAY_ENVIRONMENT` hosted bind, volume store copy, `railway.json` sketch |
| D4 Railway MCP hand-off | Done for hosted week `2026-W52`: Doc created, unsent draft created, ids recorded on the volume |
| D5 first hosted week | Done. Pulse URL is `https://groww-weekly-pulse-production.up.railway.app`. Volume `/app/data` kept the gated note and recorded ids across restart |
| Runbook / README | Hosted URLs, MCP URL, token location, volume mount, wake wait, and never-send reminder are in place |

Tests: `python -m pytest -q` → 203 passed after the Railway D1–D2 follow-ups.

Local console may already be running on `127.0.0.1:8765`. Check before starting another.

## Hosting decision

The user rejected Render Free because files vanish after idle and the weekly copy-off is too manual.

New target: **Railway Free with a volume**.

- Pulse app: Railway Free web service
- Persistent disk: volume mounted at `/app/data`
- MCP: already on Railway; the URL is in the agent MCP connector config, not in this repo
- After sleep, volume files stay, so `/pulse` can show the same gated note after wake
- Download from the desk is optional
- Local CLI remains a valid weekly path

Source of truth for hosting: [deployment-plan.md](deployment-plan.md).

## What the next agent should do

Hosting D0–D5 is done. Run the next week from [runbook.md](runbook.md) section 5, or from the local CLI. Do not commit unless asked.

### Railway code follow-ups that already landed

These landed:

1. **D1 Railway hosted flag.** `hosted_mode()` treats `PULSE_HOSTED=1`, `RAILWAY_ENVIRONMENT`, or `RENDER`. Local bind stays `127.0.0.1:8765`.
2. **D2 volume store.** Writes still go to project `data/`, which on Railway is `/app/data` when the volume is mounted there. Hosted UI copy talks about the volume, not session-only files. Boot warns if Railway has no volume at `/app/data`.
3. `railway.json` records start `python src/web.py` and health check `/health`. New Railway services cannot opt into Config as Code, so D5 must set those values on the service.
4. `render.yaml` is unused leftover.
5. Tests cover Railway hosted detection, volume warning, and the operator lock.

### Hosted URLs

- Pulse: `https://groww-weekly-pulse-production.up.railway.app`
- `/pulse`: `https://groww-weekly-pulse-production.up.railway.app/pulse`
- MCP: `https://<mcp-service>.up.railway.app/mcp` (real URL in the agent MCP connector config)

First hosted week `2026-W52` is gated on the volume. Its Doc URL and unsent draft id are in the volume run record (`data/runs/2026-W52.json`), not in this repo. This Railway workspace is currently on Trial, so the pulse service stayed awake through a 12-minute idle window. A restart remounted `/app/data` and `/pulse` still showed the same gated note.

Code lives in the public repo https://github.com/harjinder-si/groww-weekly-pulse. The Railway pulse service deploys from `main`, so a push redeploys it. Secrets stay in Railway variables and the agent MCP config, never in the repo.

Weekly hosted runs follow [runbook.md](runbook.md) section 5. Do not commit unless asked. Do not invent tokens.

## MCP tools

Use only:

- `create_google_doc`
- `replace_google_doc_body`
- `get_google_doc`
- `create_gmail_draft`

Never use `send_email` or `append_to_google_doc` on this weekly path.

If the connector is missing or returns 401, keep the gated artifacts and stop.

The connected MCP in this workspace is `user-google-workspace`. Confirm it still points at the Railway `/mcp` URL before a live deliver.

## Secrets and env

| Name | Where |
| --- | --- |
| `GROQ_API_KEY` | Local `.env` or host env. Optional |
| `PULSE_OPERATOR_TOKEN` | Host env only. Needed when hosted |
| `PULSE_HOSTED=1` | Host env so bind is `0.0.0.0` and the desk is locked |
| `PULSE_RECIPIENT` | Local `.env` and Railway variables. Used when yaml `recipient` is blank |
| MCP bearer | Agent MCP config only |

Generate the operator token outside the repo. Do not print it in logs.

## Useful commands

```powershell
python -m pytest -q
python src/run.py --mode local
python src/web.py
python src/deliver.py prepare
python src/deliver.py status
```

Local desk stays open without a token. Hosted desk: `/?token=...` sets the cookie.

## Files that matter

| Path | Role |
| --- | --- |
| `src/run.py` | Weekly pipeline |
| `src/web.py` | Desk, `/pulse`, health, auth, downloads |
| `src/web_data.py` | UI payloads and artifact download |
| `src/deliver.py` | Delivery bookkeeping, no Google client |
| `config/pipeline.yaml` | Pipeline config |
| `web/` | Operator and stakeholder UI |
| `docs/deployment-plan.md` | Railway hosting plan |
| `docs/runbook.md` | Operator steps, including hosted Railway MCP deliver |
| `railway.json` | Intended start and `/health`; new Railway services need those values set on the service |
| `render.yaml` | Leftover Render blueprint; not the current plan |

## Out of scope unless the user asks

- Sending mail
- Rewriting the pipeline as Vercel functions
- Putting MCP on the pulse service
- Changing pulse contract keys
- Updating git remotes or creating commits
