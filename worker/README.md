# Delivery worker

This process is separate from the pulse desk. It watches for **Create Doc** and **Create draft** clicks, calls the Google Workspace connector, and records the Doc id and draft id back on the desk.

Mail is never sent. The pulse app still holds no Google login and no connector secret.

## Run locally

```powershell
$env:PULSE_BASE_URL = "http://127.0.0.1:8765"
$env:PULSE_OPERATOR_TOKEN = ""   # needed when the desk is hosted
$env:PULSE_MCP_URL = "https://<mcp-service>.up.railway.app/mcp"
$env:PULSE_MCP_BEARER = "<connector secret>"
python worker/main.py
```

Health: `http://127.0.0.1:8780/health`

## Railway

Start command: `python worker/main.py`  
Health check: `/health`

Set these variables on the worker service only:

- `PULSE_BASE_URL`
- `PULSE_OPERATOR_TOKEN`
- `PULSE_MCP_URL`
- `PULSE_MCP_BEARER`

Do not put those values in git. Do not put the connector secret on the pulse service.
