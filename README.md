# Groww Weekly Review Pulse

Local weekly pipeline: fetch public Groww Play reviews, redact, theme, compose a one-page note, and gate it. After the gate, the operator clicks Create Doc and Create draft on the desk. A separate delivery worker publishes the Google Doc and creates an unsent Gmail draft. Mail is never sent. Python never calls Google.

## Four checks

1. Import public Groww reviews for the last 8–12 weeks.
2. Cluster them into at most 5 themes.
3. Write a one-page note with top 3 themes, 3 verbatim quotes, and 3 actions.
4. Draft an email with the note or a link to the Doc.

## Local run

```powershell
pip install -r requirements.txt
python src/web.py
```

- Operator desk: http://127.0.0.1:8765/
- Stakeholder page: http://127.0.0.1:8765/pulse
- CLI: `python src/run.py --mode local --skip-fetch --run-date YYYY-MM-DD`

Optional LLM wording: set `GROQ_API_KEY` in the environment or in a gitignored `.env` file.

## Hosted (Railway Free + volume)

See [docs/deployment-plan.md](docs/deployment-plan.md) and [docs/runbook.md](docs/runbook.md). Mount the volume at `/app/data`.

- Stakeholder page: https://groww-weekly-pulse-production.up.railway.app/pulse
- Operator desk: https://groww-weekly-pulse-production.up.railway.app/ (needs `PULSE_OPERATOR_TOKEN`)
- Health: https://groww-weekly-pulse-production.up.railway.app/health

After sleep, wake `/health` and `/pulse` still shows the gated note from the volume. Download is optional. Python never calls Google. Mail is never sent.

Do not commit `.env`, `data/`, or secrets. Do not put the MCP bearer token on the pulse service.
