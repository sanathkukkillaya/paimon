# Paimon Phone Access Handoff

Status: December 11, 2026. The user reports the tray app and recent changes are mostly working. Keep this as the next setup checkpoint; changes are still uncommitted on `celestia-dev`.

## Current State

- Desktop tray and browser PWA share the same task/approval UI and per-realm CLI worker.
- Daily briefing uses the direct read-only workflow. Approved tasks resume and the PWA shows completed replies.
- The terminal and personal realm now use installed Ollama model `gemma4:latest` (8B). A Paimon turn took about 3â€“5 seconds in recent smoke checks; `gemma4:12b` took about four minutes on this PC.
- The PWA server is opt-in and binds to loopback only. No phone HTTPS overlay/proxy has been configured.
- User manually confirmed the tray and recent changes are mostly working. The full 122-test unittest suite, PWA JavaScript checks, actual temporary-realm subprocess completion, and real process-tree cancellation passed locally. LLM-backed approval continuation, cancellation races, and phone flows still need validation.

## Start and Check Local PWA

1. Start the server from the repository root:

   ```powershell
   .\venv\Scripts\python.exe .\pwa_server.py --realm personal
   ```

2. Open `http://127.0.0.1:8765/` and enter the access token stored in `.env.personal` (`PAIMON_API_TOKEN`). Keep the token private.
3. Verify task submission, result display, approval continuation, rejection, and cancellation locally.

Do not open `ui/pwa/index.html` with `file://`. Do not bind the built-in server to a LAN address or expose plain HTTP publicly.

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

To revoke phone access, remove/log out the phone in Tailscale, rotate `PAIMON_API_TOKEN`, restart Paimon PWA, and use **Lock** in the browser tab. Rotating `.env.personal` alone does not update an already running server. If this PC was already using Tailscale Serve for other services, inspect `tailscale serve status` first; do not run `tailscale serve reset`, which would remove unrelated mappings.

**Transport setup is implemented, but phone installation has not been verified.** Tailscale CLI, tailscaled, HTTPS certificates, MagicDNS, ACLs, private-network reachability, and phone behavior must be checked in the intended tailnet. This PC currently has no Tailscale CLI or other private transport installed.

## Temporary Plain-HTTP LAN Testing

If you explicitly accept **no encryption, no PWA installation/service worker, possible token/task exposure, trusted scratch realm only, and trusted LAN only**, an included opt-in reverse proxy can test basic task/approval/cancellation flows by PC IP **without Tailscale**. Paimon remains loopback-only; a separate insecure proxy supplies no security. Full instructions: `docs/insecure-lan-testing.md`. Real phone access should use private HTTPS.

## Other Follow-Up

- Full `.\venv\Scripts\python.exe -m unittest discover -s tests -v` passed: 122 tests. The earlier Codex venv `Access is denied` issue is not reproducible in this checkout.
- Exercise per-realm isolation, subprocess lifecycle, approval resume, and hard cancellation against a configured LLM realm; local non-LLM completion/cancellation and unit-level approval recovery checks passed.
- Improve shared live progress/elapsed-time display for long PWA and desktop tasks.
- Later roadmap work includes a higher-concurrency SQLite ledger, retention/backup decisions, and Windows sandbox design. These are not prerequisites for local PWA use.

## Continuation Notes

Continue in `D:\Sandbox\skukkillaya-paimon` on `celestia-dev`. Read `AGENTS.md`, `docs/celestia-plan.md`, and this file. Preserve all existing modifications and untracked realm data; do not reset or clean the checkout. Do not commit unless asked. The current local `.env` and `.env.personal` select `gemma4:latest`; switching back to `gemma4:12b` restores the much slower behavior observed on this PC.
