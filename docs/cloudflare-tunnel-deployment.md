# Cloudflare Tunnel Deployment (PAIMON)

Documents the production topology and tunnel setup currently in use.

## Topology

| Machine | Role | Realm | LLM Backend | Availability |
|---------|------|-------|-------------|--------------|
| Office desktop | Always-on host | Office (`data/realms/office`) | Local Ollama (`gemma4:12b`) | Always on |
| Personal laptop | On-demand host | Personal (`data/realms/personal`) | Office desktop Ollama via Cloudflare Tunnel | When in use |
| Phone | Remote client | Both realms via Cloudflare Tunnel URLs | N/A | When connected |

- Office desktop is the always-on host for the office realm.
- Personal laptop runs the personal realm only when needed; it does not run Ollama locally.
- Personal realm LLM calls route to office desktop Ollama through a Cloudflare Tunnel.

## Cloudflare Tunnel — Ollama (LLM inference)

Purpose: Let the personal laptop reach Ollama running on the office desktop.

Run on the **office desktop**:

```powershell
# Make Ollama listen on all interfaces, not just localhost
$env:OLLAMA_HOST="0.0.0.0:11434"
ollama serve
```

Start the tunnel (from the office desktop):

```powershell
cloudflared tunnel --url http://127.0.0.1:11434 --http-host-header 127.0.0.1:11434
```

**Critical:** Ollama rejects requests whose `Host` header is not local. The `--http-host-header 127.0.0.1:11434` flag forces cloudflared to send the correct `Host` header, avoiding a 403.

The tunnel prints a public URL like:

```
https://tower-longitude-compliant-tag.trycloudflare.com
```

### `.env.personal` LLM settings

```ini
LLM_BASE_URL=https://<tunnel-url>/v1
LLM_API_KEY=ollama
LLM_MODEL=gemma4:12b
```

- `LLM_BASE_URL` includes `/v1` because the tunnel origin is `http://127.0.0.1:11434` (no `/v1` in origin); the code appends `/chat/completions`.
- Do **not** add a second `/v1` — that produces `/v1/v1/chat/completions`.

### `.env.personal` note

Quick `trycloudflare.com` URLs change every time `cloudflared` restarts. Update `LLM_BASE_URL` in `.env.personal` after each restart. For a stable URL, use `cloudflared tunnel create` (named tunnel) with your own domain.

To capture the URL from the cloudflared log and update only that setting, use
`scripts/update-quick-tunnel-url.ps1`. For the Ollama tunnel, redirect its output
to a log file when starting it, then run:

```powershell
cloudflared tunnel --url http://127.0.0.1:11434 --http-host-header 127.0.0.1:11434 *> ollama-tunnel.log
```

In another PowerShell window (or after stopping the tunnel), update the personal
LLM endpoint:

```powershell
.\scripts\update-quick-tunnel-url.ps1 -Realm personal -Key LLM_BASE_URL `
    -LogPath ollama-tunnel.log
```

For a phone tunnel, use its `cloudflared.log` and point the other realm's link at
the new URL. For example, on the office node:

```powershell
.\scripts\update-quick-tunnel-url.ps1 -Realm office -Key PAIMON_REALM_LINKS `
    -LinkRealm personal -LogPath data\realms\office\logs\cloudflared.log -DryRun
```

Remove `-DryRun` to write. The helper accepts only HTTPS `*.trycloudflare.com`
URLs, makes a `.env.<realm>.bak` copy, and changes only the named setting (or
the selected realm entry in `PAIMON_REALM_LINKS`). It prints no env contents or
secrets.

## Cloudflare Tunnel — Paimon PWA/API (phone + browser access)

Purpose: Expose the loopback-only Paimon PWA server to a phone or remote browser.

Run on the **office desktop** for the office realm:

```powershell
.\scripts\start-phone-cloudflared.ps1 -Realm office
```

Or with a named tunnel for a stable URL (generates and validates `data\realms\<realm>\cloudflared-named.yml` targeting `http://127.0.0.1:<port>`):

```powershell
.\scripts\start-phone-cloudflared-named.ps1 -Realm office `
    -TunnelName paimon-office `
    -Domain paimon-office.yourdomain.com
```

Run on the **personal laptop** for the personal realm (when the laptop is on):

```powershell
.\scripts\start-phone-cloudflared.ps1 -Realm personal
```

or

```powershell
.\scripts\start-phone-cloudflared-named.ps1 -Realm personal `
    -TunnelName paimon-personal `
    -Domain paimon-personal.yourdomain.com
```

See `docs/templates/cloudflared-named-tunnel.yml.template` and `docs/templates/tailscale-serve.md` for templates and checklists, or validate your realm transport config before launching:

```powershell
.\venv\Scripts\python.exe .\pwa_server.py transport validate --realm personal --require-stable-links
```

Each realm gets its own Cloudflare Tunnel URL, its own bootstrap `PAIMON_API_TOKEN` in `.env.<realm>`, and per-device revocable tokens stored as salted SHA-256 hashes in `data/realms/<realm>/tokens.json`:

```powershell
# Issue a revocable token for a phone (secret printed once; never stored in plaintext)
.\venv\Scripts\python.exe .\pwa_server.py tokens issue --realm personal --label "Pixel 9" --expires-days 30
# List or revoke paired devices
.\venv\Scripts\python.exe .\pwa_server.py tokens list --realm personal
.\venv\Scripts\python.exe .\pwa_server.py tokens revoke --realm personal --id <device-id>
```

You can also view, issue, and revoke paired devices in the PWA under **Paired Devices**.

Quick-tunnel `trycloudflare.com` hostnames change whenever `cloudflared` restarts (requiring `PAIMON_REALM_LINKS` updates and origin re-login). For daily-driver phone access, prefer a **Named Cloudflare Tunnel** (`start-phone-cloudflared-named.ps1`) or **Tailscale Serve** (`start-phone-tailscale.ps1`) so the origin stays stable and remembered tokens remain valid until revoked or expired.

## `.env` realm files (example structure)

**Office desktop — `.env.office`:**

```ini
LLM_BASE_URL=http://localhost:11434/v1
LLM_API_KEY=ollama
LLM_MODEL=gemma4:12b
PAIMON_API_TOKEN=<office-token>
PAIMON_PWA_ENABLED=true
PAIMON_TOKEN_AUTH_ENABLED=true
PAIMON_PRIVATE_TRANSPORT_ENABLED=false
PAIMON_API_PORT=8765
PAIMON_REALM_LABEL=Office
PAIMON_REALM_COLOR=#b3261e
PAIMON_REALM_LINKS=personal=https://<personal-quick-tunnel-host>/
PAIMON_REALM_NOTICE=This realm runs on office infrastructure. Do not enter personal content you are not comfortable processing here.
```

**Personal laptop — `.env.personal`:**

```ini
LLM_BASE_URL=https://<ollama-tunnel-url>/v1
LLM_API_KEY=ollama
LLM_MODEL=gemma4:12b
PAIMON_API_TOKEN=<personal-token>
PAIMON_PWA_ENABLED=true
PAIMON_TOKEN_AUTH_ENABLED=true
PAIMON_PRIVATE_TRANSPORT_ENABLED=false
PAIMON_API_PORT=8765
PAIMON_REALM_LABEL=Personal
PAIMON_REALM_COLOR=#1f5fbf
PAIMON_REALM_LINKS=office=https://<office-quick-tunnel-host>/
```

`LLM_BASE_URL` in `.env.office` points to localhost (Ollama runs on the same machine). `LLM_BASE_URL` in `.env.personal` points to the office desktop's Ollama tunnel.

## Notes

- The built-in PWA server binds to `127.0.0.1` only. Cloudflare Tunnel provides the public HTTPS edge; no LAN binding or router port forwarding is needed.
- Phone access has been confirmed by the user for both realms through Cloudflare quick tunnels. The only access gate is the Paimon bearer token; Cloudflare Access is not configured. The switcher uses independent realm origins and credentials.
- Tailscale Serve (`scripts/start-phone-tailscale.ps1`) is included as a future alternative but is not currently configured.
- The corporate McAfee Web Gateway may intercept `trycloudflare.com` URLs for programmatic `curl`/`requests` calls (407 proxy auth). Browser access works because the browser handles the proxy auth. LLM calls from Python (`requests`) go through the same tunnel and work once the tunnel is active.
- The Ollama tunnel works through the `--http-host-header 127.0.0.1:11434` rewrite described above. Ollama has no native authentication; adding a separate authentication gate is deferred for now at the user's direction.
