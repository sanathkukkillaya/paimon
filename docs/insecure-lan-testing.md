# Temporary plain-HTTP LAN testing

> **Insecure testing only.** This is not private transport, not PWA-ready secure access, and not suitable for secrets, office realms, production, shared/guest networks, or anything exposed to the internet. Use a throwaway scratch realm and token on a trusted private LAN. Stop the test and revoke access afterward.

If you explicitly accept that limitation, no Tailscale/Caddy installation is needed for a **basic browser test**. The included opt-in `scripts/insecure_lan_http_test_proxy.py` listens on one private LAN IP and forwards to Paimon on `127.0.0.1`.

**Paimon itself remains loopback-only.** No LAN mode was added to `pwa_server.py`, and `validate_loopback_bind()` remains unchanged. `PAIMON_PRIVATE_TRANSPORT_ENABLED` must remain `false`; plain HTTP does not satisfy Celestia private transport.

## What can and cannot work

- Basic page loading, task submission, result display, approval/rejection, and cancellation can be tested over plain HTTP if the phone can reach the PC and Windows Firewall permits it.
- The access token, prompts, results, approvals, and all other traffic can be read or changed by anyone able to observe or inject LAN traffic.
- **PWA installation and service-worker/offline support are not available on insecure origins.** The app disables service-worker registration outside secure contexts. Browsers may reject PWA installation.
- Browser secure-context APIs have a task-ID fallback for testing, but JavaScript cannot make insecure transport secure.
- Do not reuse an LLM/provider key. Do not put sensitive data in test tasks.

## Create a scratch realm

Copy `.env.example` to `.env.lan-test`, then set:

```text
PAIMON_PWA_ENABLED=true
PAIMON_TOKEN_AUTH_ENABLED=true
PAIMON_API_TOKEN=<throwaway-random-token>
PAIMON_PRIVATE_TRANSPORT_ENABLED=false
```

Generate a random throwaway token rather than reusing an existing secret. Do not print it into shared logs. `pwa_server.py --realm lan-test` derives separate realm data/skills paths under `data/realms/lan-test`, `skills/realms/lan-test`, separate ledger/approvals, `.env.lan-test`, and realm-scoped credentials. Do not reuse personal or office credentials. Remove `.env.lan-test`, realm data/skills, logs, and browser session data after testing if it contains anything sensitive.

## Find the PC's private LAN IP

```powershell
$Ip = (Get-NetIPAddress -AddressFamily IPv4 -AddressState Preferred |
    Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } |
    Select-Object -First 1).IPAddress
$Ip
```

Use a trusted private LAN address. The proxy accepts only numeric private/link-local addresses and refuses public addresses, loopback, `0.0.0.0`, and `::`. `0.0.0.0`/`::` are not accepted as listen hosts.

## Start Paimon and the insecure test proxy

```powershell
# Terminal 1: Paimon remains on 127.0.0.1
.\venv\Scripts\python.exe .\pwa_server.py --realm lan-test --port 8765
```

```powershell
# Terminal 2: explicitly insecure, opt-in test proxy on private LAN IP only
.\venv\Scripts\python.exe .\scripts\insecure_lan_http_test_proxy.py `
    --listen-host $Ip `
    --listen-port 8766 `
    --target http://127.0.0.1:8765 `
    --i-understand-insecure-testing
```

The proxy **refuses to start without `--i-understand-insecure-testing`.** It forwards only to loopback Paimon, accepts only HTTP targets, strips incoming forged `X-Forwarded-For`, `X-Real-IP`, and `Tailscale-User-Login`, inserts observed peer identity for per-peer rate limits, forwards application `Authorization`, preserves query strings, discards fragments, restricts forwarded request targets to local paths on the configured loopback origin, caps request bodies at 1 MiB, and does not log tokens, bodies, responses, or URLs. It intentionally does **not** provide TLS. Its response cache is disabled.

## Temporary Windows Firewall rule

Permit only trusted LAN testing on proxy port `8766`, restricted to `LocalSubnet`, only while testing. Prefer specific phone IP addresses where possible. Do not create router port forwarding. Delete/disable the rule afterward.

```powershell
# Run elevated only if you choose to create the temporary rule.
New-NetFirewallRule -DisplayName 'Paimon insecure LAN test' `
    -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8766 `
    -RemoteAddress LocalSubnet
```

```powershell
# Remove the temporary rule.
Remove-NetFirewallRule -DisplayName 'Paimon insecure LAN test'
```

## Connect phone

On a phone on the **same trusted private LAN**, open `http://<PC-LAN-IP>:8766/` and enter only the throwaway scratch token. `http://127.0.0.1:8765/` on the phone refers to the phone itself, not this PC. Do not expose this listener to guests, shared networks, the internet, office data, or production data.

## Stop and revoke

1. Stop both Paimon and proxy processes.
2. Remove/disable the temporary firewall rule.
3. Clear the browser tab or use **Lock**; clear session storage if required.
4. Rotate or discard the scratch token; restart Paimon if a token on a real realm was changed.
5. Remove scratch realm files if no longer needed.

For real phone access, use private HTTPS—for example `docs/handoffs/paimon-phone-access.md` **Private Phone Transport: Tailscale Serve**, or another trusted private HTTPS reverse proxy/overlay. Do not expose plain HTTP publicly.
