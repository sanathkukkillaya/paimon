# Paimon Phone Access Handoff

Status: December 13, 2026. The user reports phone access to both realms works through Cloudflare quick tunnels. The Paimon bearer token is the only access gate; Cloudflare Access is not configured. This handoff tracks the remaining deployment and multi-realm work.

## Current State

- Desktop tray and browser PWA share the same task/approval UI and per-realm CLI worker.
- Daily briefing uses the direct read-only workflow. Approved tasks resume and the PWA shows completed replies.
- The terminal and personal realm now use installed Ollama model `gemma4:latest` (8B). A Paimon turn took about 3â€“5 seconds in recent smoke checks; `gemma4:12b` took about four minutes on this PC.
- The PWA server is opt-in and binds to loopback only. Phone access to personal and office realms has been confirmed by the user through Cloudflare quick tunnels, gated only by the Paimon bearer token.
- User manually confirmed the tray and recent changes are mostly working. The full 122-test unittest suite, PWA JavaScript checks, actual temporary-realm subprocess completion, and real process-tree cancellation passed locally. LLM-backed approval continuation, cancellation races, and phone flows still need validation.

## Start and Check Local PWA

1. Start the server from the repository root:

   ```powershell
   .\venv\Scripts\python.exe .\pwa_server.py --realm personal
   ```

2. Open `http://127.0.0.1:8765/` and enter the access token stored in `.env.personal` (`PAIMON_API_TOKEN`). Keep the token private.
3. Verify task submission, result display, approval continuation, rejection, and cancellation locally.

Do not open `ui/pwa/index.html` with `file://`. Do not bind the built-in server to a LAN address or expose plain HTTP publicly.

## Switching Realms

- Install each realm's PWA from its own tunnel hostname. The realm banner, icon, and app name identify the active realm; the **Switch** menu navigates to the other realm's origin.
- Each realm requires its own access token. Tokens are not copied between origins. Optional “Remember this device (14 days)” is browser-side only, expires 14 days from when it is ticked, and does not extend on reconnect or revoke a token on the server.
- Quick-tunnel `trycloudflare.com` URLs change when `cloudflared` restarts. Update `PAIMON_REALM_LINKS` in each affected realm env file and restart that node. A remembered token is tied to its old origin and will not carry to the new address.
- The office realm notice appears above the task box before submission so personal content is not sent to office infrastructure without a visible reminder.

Quick-tunnel URLs and the unrestricted-LAN proxy described below are temporary/testing guidance. The only access gate on the current phone tunnels is the Paimon bearer token; Cloudflare Access is not configured. Stable named-tunnel hostnames and Tailscale Serve are deferred.

## Private Phone Transport: Tailscale Serve

The included `scripts/start-phone-tailscale.ps1` configures **Tailscale Serve**, not Tailscale Funnel. Paimon remains on `127.0.0.1`; Tailscale terminates private HTTPS on your tailnet and forwards to the selected loopback port. No public internet listener, LAN bind, or Paimon TLS server is added. The launcher never prints `PAIMON_API_TOKEN`; it can generate and store a random URL-safe token in the per-realm env file when one is absent.

### Prerequisites

1. Install [Tailscale](https://tailscale.com/download) on this Windows PC and on your phone.
2. Sign both into the **same private tailnet**; keep Tailscale ACLs restrictive. Do not enable Funnel.
3. Enable **MagicDNS** and **HTTPS certificates** in Tailscale admin. See Tailscaleâ€™s [Serve setup](https://tailscale.com/docs/features/tailscale-serve) and [HTTPS certificate setup](https://tailscale.com/docs/how-to/set-up-https-certificates).
4. Create `.env.personal` from `.env.example`. Keep `PAIMON_API_TOKEN` private and never reuse an LLM/provider key.
5. Stop or leave running an existing Paimon PWA on the chosen port; the launcher reuses it when its realm matches.

### Start

```powershell
.\scripts\start-phone-tailscale.ps1 -Realm personal
```

The launcher checks Tailscale, sets `PAIMON_PWA_ENABLED`, `PAIMON_TOKEN_AUTH_ENABLED`, and `PAIMON_PRIVATE_TRANSPORT_ENABLED`, runs:

```powershell
tailscale serve --https=443 --bg http://127.0.0.1:8765
```

and starts `pwa_server.py` unless it is already ready. `-Port N` changes the loopback port; `-NoStartPwa` requires an already running matching PWA. Use `-Realm office` only with a separately isolated office realm. Keep **one HTTPS origin and one credential per realm node**; do not share a realm token across realms.

The printed URL has the form `https://<machine>.<tailnet>.ts.net/`. On the phone, open it, install the PWA, enter the `PAIMON_API_TOKEN` from `.env.personal`, and verify **login, task/result, approval, rejection, cancellation, reconnect, and expired approval**. The access token is held only in browser-tab session storage; service-worker caching excludes `/api/`. Tailscale identity is not a substitute for Paimon's bearer token. Per-peer limits use Tailscale-identified private-proxy users when supplied, otherwise the loopback peer.

### Stop and revoke

```powershell
# Remove only Paimon's root mapping on HTTPS port 443.
tailscale serve --https=443 off
```

To revoke a single phone without rotating the realm's bootstrap `PAIMON_API_TOKEN` or locking out other devices:

```powershell
.\venv\Scripts\python.exe .\pwa_server.py tokens list --realm personal
.\venv\Scripts\python.exe .\pwa_server.py tokens revoke --realm personal --id <device-id>
```

(Or revoke directly in the PWA **Paired Devices** tab, then remove/log out the phone in Tailscale if needed.) Rotating `PAIMON_API_TOKEN` in `.env.<realm>` and restarting `pwa_server.py` revokes the bootstrap token.

**Transport setup and config validation are implemented (`celestia/transport.py`, `docs/templates/tailscale-serve.md`, `docs/templates/cloudflared-named-tunnel.yml.template`), while live phone installation in a user tailnet remains user-environment dependent.** Tailscale CLI, tailscaled, HTTPS certificates, MagicDNS, ACLs, private-network reachability, and phone behavior must be checked in the intended tailnet.

## Temporary Plain-HTTP LAN Testing

If you explicitly accept **no encryption, no PWA installation/service worker, possible token/task exposure, trusted scratch realm only, and trusted LAN only**, an included opt-in reverse proxy can test basic task/approval/cancellation flows by PC IP **without Tailscale**. Paimon remains loopback-only; a separate insecure proxy supplies no security. Full instructions: `docs/insecure-lan-testing.md`. Real phone access should use private HTTPS.

## Ollama Tunnel Status

The office Ollama tunnel works using cloudflared's `--http-host-header 127.0.0.1:11434` rewrite so Ollama receives the local Host header it requires. The tunnel is separate from PWA phone access. Ollama has no native authentication; adding an authentication gate is deferred for now at the user's direction.

## Other Follow-Up

- Full `.\venv\Scripts\python.exe -m unittest discover -s tests -v` passed: 122 tests. The earlier Codex venv `Access is denied` issue is not reproducible in this checkout.
- Exercise per-realm isolation, subprocess lifecycle, approval resume, and hard cancellation against a configured LLM realm; local non-LLM completion/cancellation and unit-level approval recovery checks passed.
- Live progress now uses the existing task-events route and five-second refresh. Manual check list:
  1. Start a deliberately slow task and confirm the active card and task row say “Still working,” show elapsed time, and update every five seconds.
  2. Confirm the stage changes from thinking to the tool name and then summarizing as ledger progress events arrive.
  3. Repeat from the desktop tray app and from a phone PWA; confirm both display the same stages.
  4. Complete, cancel, or pause at an approval and confirm the heartbeat disappears when the task stops running.
- Later roadmap work includes a higher-concurrency SQLite ledger, retention/backup decisions, and Windows sandbox design. These are not prerequisites for local PWA use.

## Continuation Notes

Continue in `D:\Sandbox\skukkillaya-paimon` on the current feature branch. Read `AGENTS.md`, `docs/celestia-plan.md`, and this file. Preserve all existing modifications and untracked realm data; do not reset or clean the checkout. Do not commit unless asked. The current local `.env` and `.env.personal` select `gemma4:latest`; switching back to `gemma4:12b` restores the much slower behavior observed on this PC.
