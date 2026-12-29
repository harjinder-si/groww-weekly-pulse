# Operator runbook — Groww weekly review pulse

One weekly run: fetch public reviews, build the note, pass the gate, publish a Google Doc, create a Gmail draft, then score acceptance. Mail is **never** sent by this pipeline: it only creates a draft, and the operator sends it by hand if at all.

Python never calls Google. Docs and Gmail are reached by the agent through the Google Workspace MCP tools (`create_google_doc`, `replace_google_doc_body`, `get_google_doc`, `create_gmail_draft`). There is no OAuth client or Google REST client in `src/`.

## Before the first run

- Python 3.12 with `pip install -e .[dev]` (or `pip install -r requirements.txt google-play-scraper==1.2.7`).
- `config/pipeline.yaml`: `package_id: com.nextbillion.groww`, `window_weeks` 8–12, `allow_short_export: false`. Leave `recipient` blank in the yaml and set the real mailbox or alias as `PULSE_RECIPIENT=...` in the gitignored `.env` (or the environment). A non-blank yaml `recipient` overrides it.
- Optional LLM wording: set `GROQ_API_KEY` in the environment, or put `GROQ_API_KEY=...` in a `.env` file at the project root (gitignored). Without it the note uses code-built text.
- Deliver mode only: the Google Workspace MCP connector is connected and authenticated in Grok Build.

## 1. Local run (no Google calls)

```powershell
python src/run.py --mode local
```

This fetches the newest public reviews into `data/inbox/groww_reviews.csv`, paging back until the `window_weeks` window is covered, then ingests, redacts, themes, composes, and runs the gate.

- Pass: prints `gate passed (local)` and writes `data/out/pulse.txt`, `data/out/pulse.md` (the same note with headings, bold, and list markers for the Doc and the draft's HTML), `data/out/pulse.json`, and `data/runs/{week}.json` (mode `local`, empty doc and draft ids).
- Fail: prints the failed stage or rules and exits 1. A previous good `pulse.txt` is left untouched and nothing is published.

Useful flags: `--no-llm` (template prose only), `--skip-fetch` (reuse the current inbox export), `--run-date YYYY-MM-DD` (window end), `--export PATH` (offline file).

Read `data/out/pulse.txt` before delivering.

Local operator console (same pipeline, browser UI):

```powershell
python src/web.py
```

Open `http://127.0.0.1:8765/` for the operator desk and `http://127.0.0.1:8765/pulse` for the stakeholder page. The console binds to localhost only. Config on that desk is hybrid: `window_weeks`, `recipient`, `default_run_mode`, and `llm.enabled` can be saved; pulse-contract keys stay read-only. A UI run still uses `src/run.py` rules. After Start run, the header and This week banner show started time, finished time, elapsed time, whether the run fetched or reused the inbox, and the LLM token counts for that run. Refresh reloads the current tab and stamps the last refreshed date and time beside the button. Every tab shows the same weekly steps strip under the header: 1 Run, 2 Score note, 3 Create Doc, 4 Create draft, 5 Final check, 6 Accepted. It marks each step done, current, failed, or not yet, and the Next box under it says what to do and links to the tab where you do it. Mode on This week reads "Build note only (local)" or "Build note and prepare delivery (deliver)"; neither creates the Doc or the draft. Gate has a human quality desk for EV-QUAL-01 to EV-QUAL-04: each eval shows its evidence first, then the score dropdown on the same card (quote and source review, peer reviews, actions, the one-page note). A failed QUAL item puts a Rerun themes and classification button in the Next box. EV-DEL-03 and EV-DEL-04 live on the Final check tab, which stays locked until both the Doc and the draft are recorded on Delivery; a final score saved before the current draft was recorded does not count. A failed final check sends you back to Delivery to update the same Doc and create a new unsent draft. On Delivery, only the buttons the weekly flow needs next are clickable; the others are greyed out with the reason, and the button to press next is highlighted. After the note is scored, click **Create Doc**, open the Doc, then click **Create draft**. A separate delivery worker does the Google calls and records the ids. Prepare delivery is clickable only before delivery is prepared, after a failed Doc or draft attempt, or when Final check marks the Doc or draft as not fit; a new run opens it again. A Doc link or draft id kept from an earlier run is labelled as not yet updated for this week. Record Doc and Record draft stay as a fallback if the worker cannot record the ids. Record Doc failed and Record draft failed ask for confirmation, and a refused action shows one plain-English message instead of an error code. Mail is never sent.

## 2. Deliver (Docs, then Gmail draft)

After a local pass you have read, publish exactly that note:

```powershell
python src/deliver.py prepare
```

This reuses the gated artifacts in `data/out/` with no refetch or recompose. It refuses if the gate has not passed or if `pulse.txt` or `pulse.md` changed since the gate.

`python src/run.py --mode deliver` does the full run (fetch through gate) and then `prepare` in one command. Use it when you do not need to read the note first.

The weekly desk path is: score the note, click **Create Doc**, review the Doc, click **Create draft**, review the draft. Start the worker with `python worker/main.py` after setting `PULSE_BASE_URL`, `PULSE_MCP_URL`, and `PULSE_MCP_BEARER` (and `PULSE_OPERATOR_TOKEN` when the desk is hosted). The worker reads `delivery.json`, calls the Google connector, and records the ids. Mail is never sent.

If the worker is not running, an agent can still work from `data/out/delivery.json`:

1. **Docs step** (`step: "docs"`): call `create_google_doc` (action `create`) or `replace_google_doc_body` (action `update`, same `document_id`) with the `title`, `body`, and `format` (`markdown`) from the payload. The body is `pulse.md`; pass it as `"$file:<project root>\data\out\pulse.md"`.
2. Record the result:
   ```powershell
   python src/deliver.py record-doc --doc-id DOC_ID --doc-url https://docs.google.com/document/d/DOC_ID/edit
   ```
   If the Docs call failed: `python src/deliver.py record-doc-failed --reason "..."` and stop. No draft is created.
3. **Gmail step**: `delivery.json` now holds `step: "gmail"`. Call `create_gmail_draft` with its `to`, `subject`, `body` (the note, a blank line, then the Doc URL), and `html_body` (the same note as HTML, ending with the Doc link). The short-body variant has no `html_body`.
4. Record the result:
   ```powershell
   python src/deliver.py record-draft --draft-id DRAFT_ID
   ```
   If the Gmail call failed: `python src/deliver.py record-draft-failed --reason "..."`. The Doc ids are kept.

Never call `send_email` or any send, schedule, or forward tool. `delivery.json` lists them under `forbidden_tools`.

`python src/deliver.py status` prints the current week's run record.

## 3. Resume after a partial failure

| Situation | What to run |
| --- | --- |
| Gate not passed | `python src/run.py --mode local` first; deliver refuses until it passes |
| Docs failed | `python src/deliver.py prepare` and repeat the Docs step |
| Docs succeeded, Gmail failed | `python src/deliver.py prepare` writes a draft-only payload that reuses the stored Doc; repeat steps 3–4 |
| Same week rerun | Run local, then deliver again; the stored Doc is updated in place and a new draft is created. The previous draft is never sent |
| Short connector body limit | `python src/deliver.py record-doc ... --short-body` drafts a one-line pointer plus the Doc URL; the Doc still holds the full note |

## 4. Acceptance and privacy spot-check

1. Read the Doc back through the Docs MCP tool (`get_google_doc` with the recorded `doc_id`). Save the body to `data/runs/{week}.doc.txt` and note the title.
2. Run:
   ```powershell
   python src/acceptance.py --doc-body-file data/runs/{week}.doc.txt --doc-title "Groww weekly pulse — {week}"
   ```
   This checks the package and 8–12 week window, reruns the gate on the artifacts, scans processed data, `pulse.txt`, the Doc body, and the draft body for identifier patterns and `source_id`, compares the Doc read-back with `pulse.txt`, checks the draft's HTML part is the one rendered from `pulse.md`, checks the title, subject, and recipient against the templates, checks the run record, confirms `src/` has no Google OAuth or REST client, and confirms this runbook exists. It writes `data/runs/{week}.acceptance.json` and exits 1 on any failure.
3. By hand: open the Doc and the Gmail draft. Confirm the draft is still in Drafts (not Sent), and score EV-QUAL-01 to EV-QUAL-04 on the note. Record the result in the acceptance scorecard in `docs/evals.md`.

A week is accepted only when every automated check passes and every human item is marked fit.

## 5. Hosted week (Railway Free + volume)

The pulse app runs on Railway with a volume mounted at `/app/data`. Local CLI and localhost console stay valid.

| Surface | URL |
| --- | --- |
| Health | https://groww-weekly-pulse-production.up.railway.app/health |
| Operator desk | https://groww-weekly-pulse-production.up.railway.app/ |
| Stakeholder pulse | https://groww-weekly-pulse-production.up.railway.app/pulse |
| Google Workspace MCP | `https://<mcp-service>.up.railway.app/mcp` (real URL in the agent MCP connector config) |

`PULSE_OPERATOR_TOKEN` lives in the Railway service variables. Keep a copy outside this repo. Do not commit it or print it. The MCP bearer stays on the delivery worker and in the agent connector, never on the pulse service.

1. Wake the service with `GET /health`. Wait through the cold start. The first request after sleep can take a few seconds or return 502; retry `/health`.
2. Open `/` with the operator token (`/?token=...` sets the cookie). `/` without the token is 401. `/pulse` stays public.
3. Start a **local** mode run. Leave the desk open until the gate prints pass or a named fail.
4. Open `/pulse`. Confirm top 3 themes, 3 quotes, 3 actions, ≤ 250 words, no identifier patterns, no `source_id`.
5. Score the note on Gate. Delivery is already prepared after a deliver-mode run; otherwise click Prepare delivery so `delivery.json` is on the volume.
6. Click **Create Doc**. The delivery worker publishes a new Doc for this week, or updates the stored Doc on a same-week rerun. Open the Doc and check it.
7. Click **Create draft**. The worker creates an unsent Gmail draft and records the draft id. Confirm the draft is still in Drafts. Mail is never sent.
The old fallback still works: download `pulse.md` and `delivery.json`, finish the Docs and Gmail steps in an agent session, then paste the ids on Delivery. Use only `create_google_doc`, `replace_google_doc_body`, `get_google_doc`, and `create_gmail_draft`.
8. After sleep, wake `/health` and open `/pulse` again. The same gated note is still on the volume. The Doc is the copy that does not need a wake.

Railway Free sleeps after 5–10 minutes without outbound traffic. This workspace is currently on a Railway Trial, which does not sleep when idle. After the Trial ends, switch to Free or Hobby so the volume stays. Let the pulse service sleep after the week is gated and delivered. Do not add keep-alive pings whose only job is to defeat sleep.

Python never calls Google. The pulse service does not hold the MCP bearer token. If the connector is missing or returns 401, keep the volume artifacts and stop. There is no REST fallback. Mail is never sent.

Config yaml lives in the app image, not on the volume. Hosted saves of `window_weeks`, `recipient`, `default_run_mode`, and `llm.enabled` last until sleep or redeploy. Durable values stay in the committed `config/pipeline.yaml`. The recipient comes from the `PULSE_RECIPIENT` Railway variable.

Deploys come from GitHub: the pulse service is connected to `harjinder-si/groww-weekly-pulse` on `main`, so every push to `main` redeploys. Do not push while a hosted run is in progress; the redeploy restarts the service and the run must be started again. `railway up` from this folder still works as a manual fallback.

New Railway services cannot opt into Config as Code (`railway.json`). On first deploy, set start command `python src/web.py` and health check `/health` on the service, attach the volume at `/app/data`, and set `PULSE_HOSTED=1`, `PULSE_OPERATOR_TOKEN`, `PULSE_RECIPIENT`, and optional `GROQ_API_KEY` in Railway variables.
