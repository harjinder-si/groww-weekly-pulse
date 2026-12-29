# Deployment Plan — Groww Weekly Review Pulse

Host the operator console and the stakeholder pulse page on **Railway Free**, with a volume so weekly files survive sleep, restart, and redeploy. Reach Google Docs and Gmail through the Google Workspace MCP already running on **Railway**. Keep the weekly pipeline, the gate, and MCP delivery on the same rules as [implementation-plan.md](implementation-plan.md) and [runbook.md](runbook.md).

This is a post-acceptance hosting plan. Local CLI and localhost console stay valid. Mail is never sent. Python still never calls Google.

## Railway services

| Piece | Where | Job |
| --- | --- | --- |
| Pulse pipeline, operator desk, `/pulse` | Railway web service + volume | Fetch, gate, keep the week, serve the note |
| Google Workspace MCP | Railway | Create/update the Doc, read it back, create the Gmail draft |
| Delivery worker | Separate Railway service | After Create Doc or Create draft, call MCP and record ids |
| Agent session | Cursor / Grok Build, with the Railway MCP connected | Fallback if the worker is down |

```mermaid
flowchart LR
  operator[Operator] --> pulse[Railway pulse app]
  pulse --> volume[Volume /app/data]
  volume --> agent[Agent]
  agent --> mcp[Railway MCP]
  mcp --> doc[Google Doc]
  mcp --> draft[Gmail draft]
```

The pulse service stops at the artifact. The delivery worker, or an agent fallback, calls Railway MCP. Google credentials stay on the MCP connector. The pulse service does not receive a Google OAuth client, a Google REST client, or the MCP bearer token. The worker holds the operator token and the MCP bearer in its own Railway variables.

The pulse app, MCP, and worker stay separate processes. This plan does not put Docs or Gmail credentials on the pulse service, and it does not call MCP from `src/`.

### Railway MCP

| Field | Value |
| --- | --- |
| Host | `<mcp-service>.up.railway.app` (kept out of this repo) |
| MCP URL | `https://<mcp-service>.up.railway.app/mcp`. The real URL lives in the agent MCP config |
| Auth | Bearer token on the agent’s MCP connector. Store it in the agent MCP config, never in this repo, never on the pulse service |
| Unauthenticated request | `401`. That is the expected closed door |

Tools this weekly path uses:

| Tool | Used for |
| --- | --- |
| `create_google_doc` | First publish of a week (`format="markdown"`, body from `pulse.md`) |
| `replace_google_doc_body` | Same-week Doc update |
| `get_google_doc` | Acceptance read-back |
| `create_gmail_draft` | Unsent draft with the note and Doc URL |

Tools this weekly path never calls: `send_email`, and any send, schedule, or forward action. `append_to_google_doc` stays unused; the weekly note replaces or creates the Doc body as a whole.

Preflight for deliver: the agent session lists the Railway connector and confirms those four tools. If the connector is missing or returns 401, keep the gated artifacts and stop. Do not add a REST fallback.

## Host choice for the pulse app

**Railway Free with one volume.** One Python web service, Python 3.12, persistent disk mounted at `/app/data`.

The app is a long-running stdlib HTTP server (`python src/web.py`) that writes weekly artifacts under `data/`. Fetch pages newest-first until the 8–12 week window is covered (thousands of public reviews). Start run already returns at once and finishes on a background thread, so the desk can poll `/api/run` while fetch runs. Those facts set the host.

A **volume** is a disk that stays attached to the pulse service. Files written under the mount path survive sleep, restart, and redeploy. Railway’s container filesystem without a volume is ephemeral, the same class of limit that made Render Free lose `data/` after idle.

| Need | Railway Free + volume | Render Free | Vercel Hobby |
| --- | --- | --- | --- |
| Process model | One web service process | One web service process | Request-scoped Python functions |
| Artifact store | Volume keeps `data/` | Ephemeral files for the awake session | Read-only filesystem except `/tmp` |
| Full fetch + compose | Background thread | Background thread; HTTP limit 100 minutes | Default 300 seconds |
| In-memory run lock | Same process the desk polls | Same process the desk polls | New invocation may land on a different instance |
| Console today | Bind, auth, volume | Bind, auth, and a copy-off path | Rewrite to FastAPI/Flask plus external storage |
| Weekly copy before idle | Volume already holds the week | Operator must download before spin-down | Not a fit for this pipeline |

Vercel fits a static read of a note that already exists. Render Free can run this process for one awake session, then forgets the files. This product keeps the inbox CSV, processed JSON, `pulse.*`, and `{week}.json`, then serves `/` and `/pulse` from those files. Railway Free holds that shape across sleep. A paid Render disk is outside this plan.

## Free-plan limits this deploy lives with

Checked against [Railway Free](https://docs.railway.com/pricing/free-plan), [volumes](https://docs.railway.com/volumes), and [healthchecks](https://docs.railway.com/deployments/healthchecks) (December 2026):

| Limit | Effect on this app |
| --- | --- |
| `$0` plan with `$5` of usage each month | CPU, RAM, egress, and volume storage draw from that `$5`. A weekly run plus occasional `/pulse` visits is the intended load. |
| Sleep after 5–10 minutes without outbound traffic | The pulse process stops. Volume files stay. The next visit wakes the service. |
| Volume files survive sleep, restart, and redeploy | Inbox CSV, processed JSON, `pulse.*`, run records, quality scores, and `delivery.json` stay on `/app/data`. |
| Free includes 1 volume of 0.5 GB | Current weekly `data/` is a few megabytes. Stay on the Free volume unless a later week fills it. Free cannot live-resize; Hobby can. |
| 1 project, up to 3 services, 0.5 GB RAM, 1 vCPU | Pulse app is one service. MCP is another if it shares this workspace. Watch memory on a full 8–12 week pull. |
| `$5` used up | Pulse and other Free services stop until the next cycle. Volume files are kept. Use the local CLI that week. |
| Volume redeploy has a short gap | Only one deployment can mount the volume. Expect brief downtime on redeploy. Do not redeploy during a run. |
| Trial volumes deleted 30 days after trial credits expire | After the trial, switch to Free or Hobby so the volume stays. |
| No custom domain on Free container services | Use the `*.up.railway.app` URL. |

`config/pipeline.yaml` lives in the app image, not on the volume. Hosted UI saves of `window_weeks`, `recipient`, `default_run_mode`, and `llm.enabled` last until the next sleep or redeploy. Put the durable values in the committed yaml, except the recipient, which stays in the `PULSE_RECIPIENT` variable.

Durable copies of a week live in three places:

1. The Railway volume at `/app/data`.
2. The Google Doc and the unsent Gmail draft after the agent calls Railway MCP.
3. The operator’s local workspace, if they download a copy.

`/pulse` on Railway is the live stakeholder view. After sleep, wake the service and the same gated note is still there.

## What gets hosted on Railway

| Surface | URL | Who |
| --- | --- | --- |
| Operator desk | `https://<service>.up.railway.app/` | Operator, after auth |
| Stakeholder page | `https://<service>.up.railway.app/pulse` | Anyone with the link, after the service is awake and a gated note is on the volume |
| Health | `https://<service>.up.railway.app/health` | Railway health check and wake |

The stakeholder page keeps the current privacy contract: gated `pulse.txt` / `pulse.md` content, no `source_id`, no delivery ids, no review browser.

The operator desk keeps today’s work: start run, quality scores, hybrid config, delivery prepare, record Doc/draft ids, and download of the gated artifacts. Download is a convenience copy. The volume is the hosted store. Google Docs and Gmail stay on the agent + Railway MCP path. The hosted app writes `data/out/delivery.json` on the volume. It does not grow an OAuth or REST client, and it does not call the MCP host.

After sleep, `/pulse` is quiet until the next visit wakes the service. The note is still on the volume. Stakeholders who want the week without waiting on a cold start use the Doc.

## What stays the same

- Fetch is a public Play pull (`google-play-scraper`), no store login.
- Window, redaction, five-theme codebook, verbatim quotes, 250-word gate.
- `local` vs `deliver`. Deliver refuses until the gate passes.
- Docs create-or-update, Gmail create-draft only. Forbidden tools stay forbidden.
- `GROQ_API_KEY` from the environment. Missing key falls back to code-built text.
- `config/pipeline.yaml` pulse-contract keys stay read-only in the UI.
- Local operator path (`python src/run.py --mode local`, `python src/web.py` on `127.0.0.1:8765`) keeps working. Local `data/` remains a valid weekly store.

## Platform details this plan uses

- Railway injects `PORT`. The pulse process binds `0.0.0.0` and listens on `$PORT`.
- Railway puts the app at `/app`. Mount the volume at `/app/data` so `data/inbox`, `data/processed`, `data/out`, and `data/runs` land on the disk.
- Start command stays `python src/web.py`. Start run stays asynchronous: `POST /api/run` starts the thread; the desk polls `GET /api/run`.
- Keep the operator tab open until the run finishes. Fetch and Groq calls are outbound traffic, which keeps a Free service awake during the run.
- Health check path is `/health`. Railway health checks come from `healthcheck.railway.app`. The pulse app does not filter on Host.
- Volumes mount when the container starts, not during build. Create empty `data/` dirs on boot.
- Volumes mount as root. If the image runs as a non-root user, set `RAILWAY_RUN_UID=0`.
- Railway MCP is a separate service. Pulse sleep does not take Docs or Gmail tools offline.

## Work that must land before the first Railway deploy

D1 and D3 already landed for a hosted process: `PORT`, hosted bind, `/health`, empty `data/` dirs, `google-play-scraper` in `requirements.txt`, and the operator token. Railway still needs the hosted flag to treat Railway as hosted, and D2 needs to treat the volume as the store.

### D1 — Host-safe process

Already in place for a public bind. Before Railway deploy:

- Read `PORT` from the environment. Default remains `8765` locally.
- When a hosted flag is set (`PULSE_HOSTED=1`, `RAILWAY_ENVIRONMENT`, or `RENDER`), bind `0.0.0.0`. Local runs still bind `127.0.0.1`.
- Keep `GET /health` at 200 without reading review files.
- Keep `google-play-scraper==1.2.7` in `requirements.txt`. Keep `pytest` out of the runtime install.
- Keep `.python-version` at `3.12` (`3.12.8` is fine). This project requires `>=3.11,<3.14`.
- On boot, create empty `data/inbox/`, `data/processed/`, `data/out/`, and `data/runs/` on the volume so the first request after a wake does not fail on missing directories.

**Done when.** Local `python src/web.py` still listens on `127.0.0.1:8765`. Hosted bind serves `/health`, `/`, and `/pulse` on `$PORT`. A Railway boot with `PULSE_HOSTED=1` or `RAILWAY_ENVIRONMENT` binds `0.0.0.0`.

### D2 — Volume data

Railway keeps weekly files on the volume across idle, restart, and deploy.

- Mount the Free volume at `/app/data`.
- Write inbox, processed, out, and runs on that volume.
- Keep pulse-contract config in the repo (`config/pipeline.yaml`). Hosted UI saves of the four hybrid keys last until sleep or redeploy. Put the durable values in the committed yaml.
- Keep operator download of the gated set: `pulse.md`, `pulse.txt`, `pulse.json`, `delivery.json`, and `data/runs/{week}.json`. Download is optional. The volume already holds the week.
- After a gate pass, the agent can use the live hosted note and `delivery.json`, or a downloaded copy. Sleep does not require a copy-off.

**Done when.** A fetch writes `data/inbox/groww_reviews.csv` on the volume. After sleep and wake, `/pulse` still shows that gated note. The desk can still download the gated files.

### D3 — Operator lock, public pulse

Hosting without auth would expose the review browser, recipient, delivery ids, Start run, and config writes.

- Require a shared secret (`PULSE_OPERATOR_TOKEN`) on every operator route: `/`, `/api/overview`, `/api/pulse`, `/api/gate`, `/api/delivery*`, `/api/history`, `/api/config`, `/api/reviews`, `/api/run`, `/api/quality`, and artifact download.
- Leave `/pulse`, `/api/public/pulse`, `/static/*` needed by the stakeholder page, and `/health` open.
- Compare the token in constant time. Reject missing or wrong tokens with 401. Do not log the token.
- Localhost without `PULSE_HOSTED` may stay open, matching today’s desk.

**Done when.** An unauthenticated GET of `/api/reviews` fails. `/pulse` still shows the gated note after wake. The stakeholder payload still has no `source_id`.

### D4 — Delivery stays on Railway MCP

Hosted `prepare` writes `data/out/delivery.json` on the volume. The agent still creates the Doc and the draft by calling the Railway MCP URL from its connector config.

Operator path after a hosted gate pass:

1. Wake the pulse service if it slept. Open `/` with the token. Read `/pulse`.
2. On the desk, prepare delivery so `delivery.json` is on the volume.
3. Give the agent `pulse.md` and `delivery.json`. Download them from the desk, or let the agent read the hosted download URLs with the operator token. Sleep does not erase those files.
4. In the agent session that has the Railway MCP connector authenticated, run the deliver steps in [runbook.md](runbook.md):
   - `create_google_doc` or `replace_google_doc_body` with `title`, `body` (`pulse.md`), and `format="markdown"`
   - Record the Doc on the hosted desk, or locally with `python src/deliver.py record-doc --doc-id DOC_ID --doc-url URL`
   - `create_gmail_draft` with `to`, `subject`, `body`, and `html_body` from `delivery.json`
   - Record the draft on the hosted desk, or locally with `python src/deliver.py record-draft --draft-id DRAFT_ID`
5. Keep the Doc URL and draft id on the volume run record. Stakeholders use `/pulse` after wake, or the Doc.

Do not put the MCP bearer token on the pulse service. Do not add Google REST to close this gap. Do not send mail.

**Done when.** A hosted local pass can become a Doc and an unsent draft through the Railway MCP tools. `src/` still has no Google client. After sleep and wake, the volume still holds the week, including `doc_url` and `draft_id` once they are recorded.

## Railway service

| Setting | Value |
| --- | --- |
| Type | Web service |
| Plan | **Free** |
| Runtime | Python 3 via Railpack |
| Branch | the branch that already passed acceptance |
| Python | `3.12` via `.python-version` |
| Build | `pip install -r requirements.txt` |
| Start | `python src/web.py` |
| Health check | `/health` |
| Volume | 0.5 GB Free volume mounted at `/app/data` |
| Replicas | 1 (a volume allows one instance) |

Railway MCP is already deployed. This plan does not recreate it.

### Environment (pulse service)

| Name | Purpose |
| --- | --- |
| `PULSE_HOSTED` | `1` so the process binds `0.0.0.0` and requires the operator token |
| `PULSE_OPERATOR_TOKEN` | Secret for the operator desk |
| `GROQ_API_KEY` | Optional LLM wording. Absent → template prose |
| `RAILWAY_RUN_UID` | `0` if the image runs as a non-root user and cannot write the volume |

Railway sets `PORT`, `RAILWAY_ENVIRONMENT`, `RAILWAY_VOLUME_NAME`, and `RAILWAY_VOLUME_MOUNT_PATH`. Do not upload `.env`. Do not put the Groq key, the operator token, or the MCP bearer in `railway.json`, `config/pipeline.yaml`, or git. The MCP bearer stays on the agent connector only.

### Config sketch

`railway.json` at the repo root records the intended start command and `/health` check. Railway Config as Code is deprecated, and **new services cannot opt into it**. On the first pulse deploy, set those same values on the service in the Railway dashboard (or apply them with Railway IaC). Do not apply a whole-project IaC file that omits the existing MCP service.

```json
{
  "$schema": "https://railway.com/railway.schema.json",
  "build": {
    "builder": "RAILPACK",
    "buildCommand": "pip install -r requirements.txt"
  },
  "deploy": {
    "startCommand": "python src/web.py",
    "healthcheckPath": "/health",
    "restartPolicyType": "ON_FAILURE"
  }
}
```

Create the volume in the Railway project and set its mount path to `/app/data`. Set `PULSE_HOSTED`, `PULSE_OPERATOR_TOKEN`, and optional `GROQ_API_KEY` in the Railway service variables. Do not put the MCP URL or token in repo config.

## Deploy phases

Complete these in order. A phase is done when its exit checks pass.

| Phase | Name | Blocks |
| --- | --- | --- |
| D0 | Readiness | First Railway pulse service |
| D1 | Host-safe process | Public bind |
| D2 | Volume data | Weekly files that survive sleep |
| D3 | Operator lock | Public URL |
| D4 | Railway MCP hand-off | Stakeholder Doc and draft |
| D5 | First hosted week | Hosted ops |

```mermaid
flowchart LR
  d0[D0 Readiness] --> d1[D1 Host-safe process]
  d1 --> d2[D2 Volume data]
  d2 --> d3[D3 Operator lock]
  d3 --> d4[D4 Railway MCP]
  d4 --> d5[D5 First hosted week]
```

D1 and D3 already passed on the Render-oriented hosted process. Railway D1 still needs Railway treated as hosted. D2 changes from session copy-off to volume storage.

### D0 — Readiness

- Railway workspace on the **Free** plan, with room for the pulse service beside the existing MCP service if they share a workspace. Free allows 1 project and 3 services.
- Git repo Railway can read. `data/inbox`, `data/processed`, `data/out`, and `data/runs` stay gitignored. The volume holds the live copies.
- The recipient is a real mailbox, set as `PULSE_RECIPIENT` in Railway variables (and in the local `.env`). The committed yaml leaves `recipient` blank so the address stays out of git. `allow_short_export: false`. Durable hybrid keys (`window_weeks`, `default_run_mode`, `llm.enabled`) live in committed yaml.
- Operator token generated and stored outside the repo.
- Local weekly path still passes on the current machine.
- Agent MCP config points `google-workspace` at the Railway MCP URL (`https://<mcp-service>.up.railway.app/mcp`) with the bearer header. Connector lists `create_google_doc`, `replace_google_doc_body`, `get_google_doc`, and `create_gmail_draft`.

**Done when.** D1 can start. A down MCP connector still allows a hosted local run. Deliver waits until the four tools answer.

### D5 — First hosted week

1. Create the Free pulse service, attach the volume at `/app/data`, set the env vars, and deploy. Open `/health` and wait through the first wake. Confirm 200. Confirm `/` without the token is 401.
2. Open `/` with the token. Confirm the desk loads.
3. Start a local-mode run (fetch on). Leave the desk polling until the gate prints pass or a named fail.
4. Open `/pulse`. Confirm top 3 themes, 3 quotes, 3 actions, ≤ 250 words, no identifier patterns, no `source_id`.
5. Complete Railway MCP deliver per D4 from the hosted artifacts.
6. Wait past sleep, then open `/health` and `/pulse` again. Confirm the same gated note is still there.
7. Privacy spot-check on `pulse.txt`, Doc body, and draft body. Confirm the draft is still unsent.
8. Update [runbook.md](runbook.md) with the Railway pulse URL, MCP URL, token locations, volume mount, wake wait, and the reminder that mail is never sent.

**Done when.** Stakeholders can open the hosted `/pulse` after wake, the Doc matches the note, the draft is unsent, and the volume run record has `doc_url` and `draft_id`.

## Weekly hosted run

```powershell
# Hosted desk: wake /health, open / with the token, start run, prepare delivery.
# Agent: call Railway MCP with pulse.md and delivery.json from the volume or a download.
# Local weekly path:
python src/run.py --mode local
python src/web.py
```

| Step | Where |
| --- | --- |
| Wake the Free service | First hit to `/health` or `/` |
| Fetch, ingest, redact, theme, compose, gate | Hosted desk Start run, or local CLI |
| Read the note | Hosted `/pulse` after wake, or local `data/out/pulse.txt` |
| Keep the week | Railway volume `/app/data` |
| Publish Doc and create draft | Agent session → Railway MCP (URL in the agent connector config) |
| Record ids | Hosted desk, or local `python src/deliver.py record-*` |
| After sleep | Wake the service. `/pulse` still has the note. The Doc is the copy that does not need a wake |
| Acceptance | `get_google_doc` through Railway MCP, then `python src/acceptance.py` on the hosted or local copies, plus human QUAL scores |

A scheduler stays optional. The operator starts the weekly run. Keep-alive pings whose only job is to defeat Free sleep are outside this plan: sleep is fine because the volume keeps `data/`.

Let the pulse service sleep after the week is gated and delivered. Wake it for the next visit or the next week. MCP stays available for the deliver half.

## Failure handling

| Condition | Result |
| --- | --- |
| Bind still localhost-only | Railway health check fails. Fix D1 |
| Missing `google-play-scraper` in the install list | Fetch fails at import. Fix `requirements.txt` |
| Volume not mounted at `/app/data` | Files write to ephemeral disk and vanish on sleep. Fix the mount path |
| Service slept mid-session | Wake it. Volume files are still there. Continue from the desk |
| `$5` monthly usage used up | Free services stop until the next cycle. Volume files are kept. Use the local CLI |
| 0.5 GB RAM is too small for the pull | Run fetch and the pipeline on the local CLI for that week |
| Operator token missing in hosted mode | Desk stays closed. `/pulse` may show the note on the volume |
| Fetch or gate fails | Same named reasons as local. No MCP call |
| Groq key missing | Code-built summary, insights, and actions |
| Railway MCP 401 or tools missing | Keep the volume artifacts. Reconnect the agent connector. No REST fallback |
| Redeploy during a run | Volume deploy has a short gap. Rerun after the new deploy is live |
| Privacy spot-check fails | Do not treat the week as accepted |

## Stay out of this deploy

- Play Console login or store OAuth
- Google OAuth, token files, or REST clients for Docs or Gmail in `src/`
- Putting the MCP bearer on the pulse service or in this repo
- Calling Railway MCP from the pulse Python process
- Sending, scheduling, or forwarding mail
- A second public copy of the operator API without the token
- Committing `data/`, `.env`, `GROQ_API_KEY`, `PULSE_OPERATOR_TOKEN`, or MCP headers
- Rewriting the pipeline as Vercel functions for this hosting pass
- Render Free as the pulse host for this plan
- Free Postgres or a bucket as weekly bookkeeping
- Keep-alive pings whose only job is to defeat Free sleep
- LLM-written quotes, counts, theme names, ranking, or the title line

## File checklist

| File | Phase |
| --- | --- |
| `.python-version` (`3.12`) | D1 |
| `requirements.txt` includes `google-play-scraper==1.2.7` | D1 |
| `src/web.py` `PORT`, hosted bind, `/health`, empty `data/` dirs on boot | D1 |
| `src/web.py` treats Railway as hosted (`RAILWAY_ENVIRONMENT` or `PULSE_HOSTED=1`) | D1 |
| Volume mounted at `/app/data` | D2 |
| Operator artifact download on the desk | D2 |
| `src/web.py` operator token | D3 |
| Agent MCP connector already pointed at the Railway `/mcp` URL | D0, D4 |
| Start command `python src/web.py` and health check `/health` on the Railway service (`railway.json` records the same values; new services cannot opt into Config as Code) | D5 |
| Runbook section for Railway wake, volume, MCP URL, and MCP deliver path | D5 |

## Definition of hosted done

- Railway Free serves `/health`, locked `/`, and public `/pulse` from the volume.
- A hosted local run can fetch and gate on the pulse service.
- `/pulse` shows only a gated, redacted note, including after sleep and wake.
- Weekly files stay on `/app/data` across sleep, restart, and redeploy.
- Docs and the Gmail draft still come from the Railway MCP after the gate.
- The draft is not sent.
- After sleep, the volume and the Doc still hold the week.
- Local CLI and localhost console still work with the same commands as [runbook.md](runbook.md).
- `src/` still has no Google client, and the pulse service holds no MCP bearer.
