# Tailscale Serve Template & Checklist (Per-Realm Private HTTPS)

Paimon remains bound to `127.0.0.1:<port>` only. Tailscale Serve terminates private
HTTPS on your tailnet and forwards to loopback. **Never enable Tailscale Funnel.**

## 1. Prerequisites

1. Install Tailscale on the Windows host and on each phone.
2. Sign both into the same private tailnet and keep Tailscale ACLs restrictive.
3. Enable **MagicDNS** and **HTTPS certificates** in Tailscale Admin.
4. Copy `.env.example` to `.env.<realm>` (e.g., `.env.personal`).

## 2. Issue a Per-Device Revocable Token

```powershell
.\venv\Scripts\python.exe .\pwa_server.py tokens issue --realm personal --label "My Phone" --expires-days 30
```

(Or sign in with `PAIMON_API_TOKEN` once on desktop and pair phones from the **Paired Devices** tab in the PWA.)

## 3. Validate & Preview Commands (No Changes Applied)

```powershell
.\venv\Scripts\python.exe .\pwa_server.py transport validate --realm personal
.\venv\Scripts\python.exe .\pwa_server.py transport tailscale-commands `
  --realm personal `
  --domain <machine>.<tailnet>.ts.net `
  --port 8765
```

## 4. Start

```powershell
.\scripts\start-phone-tailscale.ps1 -Realm personal
```

Equivalent `tailscale serve` command (executed by the launcher):

```powershell
tailscale serve --https=443 --bg http://127.0.0.1:8765
```

## 5. Stop / Revoke One Device

```powershell
# Remove only Paimon's HTTPS 443 mapping (do not run 'tailscale serve reset' if sharing other services)
tailscale serve --https=443 off

# Revoke one stolen/retired phone token without locking out other devices:
.\venv\Scripts\python.exe .\pwa_server.py tokens list --realm personal
.\venv\Scripts\python.exe .\pwa_server.py tokens revoke --realm personal --id <device-id>
```
