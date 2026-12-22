"""Start the explicitly enabled, loopback-only PWA/API for one realm,
or manage per-device revocable tokens and stable phone transport configs.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

ROOT = Path(__file__).resolve().parent


def _optional_setting(settings, name):
    value = settings.get(name)
    return str(value).strip() or None if value is not None else None


def _enabled(value, default=False) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _handle_autostart_cli(args, *, root: Path, realm: str, target: str) -> int | None:
    if not (args.install_autostart or args.uninstall_autostart or args.autostart_status):
        return None
    from core.windows_scheduler import autostart_status, install_autostart, uninstall_autostart

    if args.autostart_status:
        ok, msg = autostart_status(target=target, realm=realm)
        print(msg)
        return 0 if ok else 1
    if args.uninstall_autostart:
        if not getattr(args, "yes", False):
            reply = input(f"Remove Windows logon autostart task for {target} (realm '{realm}')? [y/N] ").strip().lower()
            if reply != "y":
                print("Canceled.")
                return 0
        ok, msg = uninstall_autostart(target=target, realm=realm)
        print(msg)
        return 0 if ok else 1
    if args.install_autostart:
        if not getattr(args, "yes", False):
            reply = input(
                f"Register Windows logon autostart task for {target} (realm '{realm}')? [y/N] "
            ).strip().lower()
            if reply != "y":
                print("Canceled; Windows startup was not modified.")
                return 0
        ok, msg = install_autostart(root, target=target, realm=realm)
        print(msg)
        return 0 if ok else 1
    return None


def _clean_realm(raw: str) -> str | None:
    realm = str(raw or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", realm):
        return None
    return realm


def _tokens_main(argv: list[str]) -> int:
    from celestia.tokens import FileTokenStore

    parser = argparse.ArgumentParser(
        prog="pwa_server.py tokens",
        description="Issue, list, or revoke per-device bearer tokens for one realm",
    )
    sub = parser.add_subparsers(dest="action", required=True)

    issue_p = sub.add_parser("issue", help="Issue a new per-device token (secret shown once)")
    issue_p.add_argument("--realm", default="personal", help="Realm name (default: personal)")
    issue_p.add_argument("--label", required=True, help="Human-friendly device label, e.g. 'Pixel 9'")
    issue_p.add_argument("--expires-days", type=float, default=None, help="Optional expiry in days")
    issue_p.add_argument("--expires-seconds", type=float, default=None, help="Optional expiry in seconds")
    issue_p.add_argument("--root", default=str(ROOT), help="Workspace root override")
    issue_p.add_argument("--json", action="store_true", help="Output JSON")

    list_p = sub.add_parser("list", help="List device token metadata (no secrets)")
    list_p.add_argument("--realm", default="personal", help="Realm name (default: personal)")
    list_p.add_argument("--status", default="all", choices=["all", "active", "revoked", "expired"])
    list_p.add_argument("--root", default=str(ROOT), help="Workspace root override")
    list_p.add_argument("--json", action="store_true", help="Output JSON")

    revoke_p = sub.add_parser("revoke", help="Revoke a paired device token by id")
    revoke_p.add_argument("--realm", default="personal", help="Realm name (default: personal)")
    revoke_p.add_argument("--id", required=True, dest="token_id", help="Device token id")
    revoke_p.add_argument("--root", default=str(ROOT), help="Workspace root override")
    revoke_p.add_argument("--json", action="store_true", help="Output JSON")

    pair_p = sub.add_parser("pair-code", help="Generate a short-lived one-time pairing code (for QR / copy-paste pairing)")
    pair_p.add_argument("--realm", default="personal", help="Realm name (default: personal)")
    pair_p.add_argument("--label", default="My Phone", help="Default device label (default: 'My Phone')")
    pair_p.add_argument("--ttl-seconds", type=float, default=300.0, help="Code validity in seconds (default: 300)")
    pair_p.add_argument("--expires-days", type=float, default=90.0, help="Issued token expiry in days (default: 90)")
    pair_p.add_argument("--url", default=None, help="Optional realm URL to include in a JSON pairing bundle")
    pair_p.add_argument("--root", default=str(ROOT), help="Workspace root override")
    pair_p.add_argument("--json", action="store_true", help="Output JSON")

    args = parser.parse_args(argv)
    realm = _clean_realm(args.realm)
    if realm is None:
        print("Invalid realm name.", file=sys.stderr)
        return 2

    root = Path(args.root).resolve()
    store = FileTokenStore(root / "data" / "realms" / realm / "tokens.json")
    if args.action == "pair-code":
        from celestia.tokens import FilePairingCodeStore

        pairing_store = FilePairingCodeStore(root / "data" / "realms" / realm / "pairing_codes.json")
        try:
            issued = pairing_store.create(
                args.label,
                ttl_seconds=args.ttl_seconds,
                expiry_days=args.expires_days,
            )
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        payload = {
            "realm": realm,
            "code": issued.code,
            "pairing": issued.record.to_public_dict(),
        }
        if args.url:
            payload["url"] = str(args.url).strip().rstrip("/")
        if args.json:
            print(json.dumps(payload, indent=2, ensure_ascii=False))
        else:
            print(f"Pairing code for realm '{realm}' (expires {issued.record.expires_at}):")
            print(f"  Code:  {issued.code}")
            if args.url:
                print(f"  Bundle: {json.dumps({'url': payload['url'], 'code': issued.code})}")
        return 0

    if args.action == "issue":
        try:
            issued = store.issue(
                args.label,
                expiry_days=args.expires_days,
                expiry_seconds=args.expires_seconds,
            )
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        payload = {"realm": realm, "token": issued.token, "device": issued.record.to_public_dict()}
        if args.json:
            print(json.dumps(payload, indent=2, ensure_ascii=False))
        else:
            dev = issued.record
            print(f"Issued device token for realm '{realm}':")
            print(f"  ID:      {dev.id}")
            print(f"  Label:   {dev.label}")
            print(f"  Expires: {dev.expires_at or 'never'}")
            print(f"  Token:   {issued.token}")
            print("Save this token now; only its salted hash is stored and it cannot be shown again.")
        return 0

    if args.action == "list":
        records = [rec.to_public_dict() for rec in store.list(status=args.status)]
        if args.json:
            print(json.dumps({"realm": realm, "tokens": records}, indent=2, ensure_ascii=False))
        else:
            if not records:
                print(f"No {args.status} device tokens for realm '{realm}'.")
                return 0
            print(f"Device tokens for realm '{realm}':")
            for item in records:
                state = "active" if item["active"] else ("revoked" if item["revoked"] else "expired")
                last_used = item["last_used_at"] or "never"
                expires = item["expires_at"] or "never"
                print(
                    f"  {item['id']}  [{state}]  {item['label']}  "
                    f"created={item['created_at']}  last_used={last_used}  expires={expires}"
                )
        return 0

    if args.action == "revoke":
        ok, record, message = store.revoke(args.token_id)
        if args.json:
            payload = {
                "ok": ok,
                "realm": realm,
                "message": message,
                "device": record.to_public_dict() if record else None,
            }
            print(json.dumps(payload, indent=2, ensure_ascii=False))
        else:
            print(message, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1

    return 2


def _transport_main(argv: list[str]) -> int:
    from celestia.transport import (
        CloudflareNamedTunnelConfig,
        TailscaleServeConfig,
        TransportValidationError,
        render_cloudflare_tunnel_config,
        render_tailscale_serve_commands,
        validate_cloudflare_tunnel_yaml,
        validate_realm_transport_env,
    )

    parser = argparse.ArgumentParser(
        prog="pwa_server.py transport",
        description="Validate stable phone transport settings and render templates",
    )
    sub = parser.add_subparsers(dest="action", required=True)

    val_p = sub.add_parser("validate", help="Validate .env.<realm> transport settings")
    val_p.add_argument("--realm", default="personal")
    val_p.add_argument("--require-stable-links", action="store_true")
    val_p.add_argument("--root", default=str(ROOT))

    cf_p = sub.add_parser("cloudflare-config", help="Render and validate cloudflared named-tunnel YAML")
    cf_p.add_argument("--realm", default="personal")
    cf_p.add_argument("--tunnel-name", required=True)
    cf_p.add_argument("--domain", required=True)
    cf_p.add_argument("--port", type=int, default=8765)
    cf_p.add_argument("--credentials-file", default=None)
    cf_p.add_argument("--write", action="store_true", help="Write to data/realms/<realm>/cloudflared-named.yml")
    cf_p.add_argument("--root", default=str(ROOT))

    ts_p = sub.add_parser("tailscale-commands", help="Validate and render Tailscale Serve commands")
    ts_p.add_argument("--realm", default="personal")
    ts_p.add_argument("--domain", required=True)
    ts_p.add_argument("--port", type=int, default=8765)
    ts_p.add_argument("--https-port", type=int, default=443)

    args = parser.parse_args(argv)
    realm = _clean_realm(args.realm)
    if realm is None:
        print("Invalid realm name.", file=sys.stderr)
        return 2

    try:
        if args.action == "validate":
            root = Path(args.root).resolve()
            env_file = root / f".env.{realm}"
            if not env_file.is_file():
                raise TransportValidationError(f"Realm config not found: {env_file}")
            settings = dotenv_values(env_file)
            tokens_path = root / "data" / "realms" / realm / "tokens.json"
            summary = validate_realm_transport_env(
                realm,
                settings,
                tokens_path=tokens_path,
                require_stable_links=args.require_stable_links,
            )
            print(json.dumps(summary, indent=2, ensure_ascii=False))
            return 0
        if args.action == "cloudflare-config":
            rendered = render_cloudflare_tunnel_config(
                CloudflareNamedTunnelConfig(
                    realm=realm,
                    tunnel_name=args.tunnel_name,
                    hostname=args.domain,
                    port=args.port,
                    credentials_file=args.credentials_file,
                )
            )
            validate_cloudflare_tunnel_yaml(rendered)
            if args.write:
                root = Path(args.root).resolve()
                out_path = root / "data" / "realms" / realm / "cloudflared-named.yml"
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(rendered, encoding="utf-8")
                print(str(out_path))
            else:
                sys.stdout.write(rendered)
            return 0
        if args.action == "tailscale-commands":
            payload = render_tailscale_serve_commands(
                TailscaleServeConfig(
                    realm=realm,
                    hostname=args.domain,
                    port=args.port,
                    https_port=args.https_port,
                )
            )
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return 0
    except TransportValidationError as exc:
        print(f"Transport validation error: {exc}", file=sys.stderr)
        return 2
    return 2


def main(argv=None) -> int:
    argv_list = list(sys.argv[1:] if argv is None else argv)
    if argv_list and argv_list[0] == "tokens":
        return _tokens_main(argv_list[1:])
    if argv_list and argv_list[0] == "transport":
        return _transport_main(argv_list[1:])

    parser = argparse.ArgumentParser(
        description="Run the opt-in Paimon PWA for one realm (or use 'tokens' / 'transport' subcommands)",
    )
    parser.add_argument("--realm", default="personal", help="Realm name (default: personal)")
    parser.add_argument("--port", type=int, help="Loopback port; defaults to PAIMON_API_PORT or 8765")
    relay_group = parser.add_mutually_exclusive_group()
    relay_group.add_argument(
        "--relay",
        action="store_true",
        help="Connect outbound to the configured PAIMON_RELAY_URL cloud relay.",
    )
    relay_group.add_argument(
        "--no-relay",
        action="store_true",
        help="Disable outbound cloud relay even if PAIMON_RELAY_URL/PAIMON_RELAY_ENABLED are set.",
    )
    parser.add_argument("--install-autostart", action="store_true",
                        help="Explicitly register Windows logon autostart for this realm's PWA server.")
    parser.add_argument("--uninstall-autostart", action="store_true",
                        help="Remove Windows logon autostart for this realm's PWA server.")
    parser.add_argument("--autostart-status", action="store_true",
                        help="Check Windows logon autostart status for this realm's PWA server.")
    parser.add_argument("--yes", action="store_true",
                        help="Confirm autostart registration/removal without interactive prompt.")
    args = parser.parse_args(argv_list)
    realm = _clean_realm(args.realm)
    if realm is None:
        print("Invalid realm name.", file=sys.stderr)
        return 2

    env_file = ROOT / f".env.{realm}"
    if not env_file.is_file():
        print(f"Realm config not found: {env_file}. Copy .env.example to this path first.", file=sys.stderr)
        return 2
    settings = dotenv_values(env_file)
    token = str(settings.get("PAIMON_API_TOKEN") or "").strip()
    tokens_path = ROOT / "data" / "realms" / realm / "tokens.json"

    from celestia.tokens import FileTokenStore

    has_device_tokens = FileTokenStore(tokens_path).has_active_tokens()
    if not token and not has_device_tokens:
        print(
            f"Set PAIMON_API_TOKEN in {env_file} or issue a per-device token with "
            f"'pwa_server.py tokens issue --realm {realm} --label \"My Phone\"' before starting the PWA.",
            file=sys.stderr,
        )
        return 2
    if not _enabled(settings.get("PAIMON_PWA_ENABLED")):
        print(f"Set PAIMON_PWA_ENABLED=true in {env_file} to opt in.", file=sys.stderr)
        return 2
    if not _enabled(settings.get("PAIMON_TOKEN_AUTH_ENABLED"), default=True):
        print("PWA access requires PAIMON_TOKEN_AUTH_ENABLED=true.", file=sys.stderr)
        return 2

    autostart_exit = _handle_autostart_cli(args, root=ROOT, realm=realm, target="pwa")
    if autostart_exit is not None:
        return autostart_exit
    port = args.port if args.port is not None else int(settings.get("PAIMON_API_PORT") or 8765)
    if not 1 <= port <= 65535:
        print("Port must be between 1 and 65535.", file=sys.stderr)
        return 2

    # Load this realm before importing any PAIMON runtime module. Clear parent
    # dotenv settings first so an omitted office key cannot inherit personal data.
    from core.realm_environment import REALM_CONFIG_KEYS

    for key in REALM_CONFIG_KEYS:
        os.environ.pop(key, None)
    os.environ["PAIMON_MANAGED_WORKER"] = "1"
    os.environ["PAIMON_ENV_FILE"] = str(env_file.resolve())
    load_dotenv(env_file, override=True)
    os.environ.update({
        "PAIMON_MANAGED_WORKER": "1",
        "PAIMON_ENV_FILE": str(env_file.resolve()),
        "PAIMON_DATA_DIR": str((ROOT / "data" / "realms" / realm).resolve()),
        "PAIMON_SKILLS_DIR": str((ROOT / "skills" / "realms" / realm).resolve()),
    })

    from core.local_server import create_local_server
    from core.realm_launcher import build_realm_host_config, build_subprocess_realm_api
    from core.relay_client import RelayClient, RelayConfigError
    from celestia.cross_realm import parse_peer_tokens
    from celestia.realm import parse_allowed_origins, parse_realm_links

    relay_url = _optional_setting(settings, "PAIMON_RELAY_URL")
    relay_secret = _optional_setting(settings, "PAIMON_RELAY_SECRET")
    relay_enabled_setting = _optional_setting(settings, "PAIMON_RELAY_ENABLED")
    if args.no_relay:
        use_relay = False
    elif args.relay:
        use_relay = True
    elif relay_enabled_setting is not None:
        use_relay = _enabled(relay_enabled_setting)
    else:
        use_relay = bool(relay_url and relay_secret)

    if use_relay and (not relay_url or not relay_secret):
        print(
            f"Cloud relay enabled for realm '{realm}', but PAIMON_RELAY_URL and PAIMON_RELAY_SECRET "
            f"must both be set in {env_file}.",
            file=sys.stderr,
        )
        return 2

    allowed_origins_raw = (
        _optional_setting(settings, "PAIMON_ALLOWED_ORIGINS")
        or _optional_setting(settings, "ALLOWED_ORIGINS")
    )
    peer_tokens = parse_peer_tokens(_optional_setting(settings, "PAIMON_PEER_TOKENS"), env=settings)
    cross_realm_raw = _optional_setting(settings, "PAIMON_CROSS_REALM_ENABLED")
    cross_realm_enabled = _enabled(cross_realm_raw) if cross_realm_raw is not None else None
    config = build_realm_host_config(
        root=ROOT,
        realm_name=realm,
        api_token=token,
        api_bind_host="127.0.0.1",
        api_port=port,
        allowed_apps_unrestricted=str(settings.get("ALLOWED_APPS") or "").strip() == "*",
        pwa_enabled=True,
        token_auth_enabled=True,
        private_transport_enabled=_enabled(settings.get("PAIMON_PRIVATE_TRANSPORT_ENABLED")),
        realm_label=_optional_setting(settings, "PAIMON_REALM_LABEL"),
        realm_color=_optional_setting(settings, "PAIMON_REALM_COLOR"),
        realm_links=parse_realm_links(_optional_setting(settings, "PAIMON_REALM_LINKS")),
        realm_notice=_optional_setting(settings, "PAIMON_REALM_NOTICE") or "",
        allowed_origins=parse_allowed_origins(allowed_origins_raw),
        allow_empty_bootstrap_token=has_device_tokens,
        peer_tokens=peer_tokens,
        cross_realm_enabled=cross_realm_enabled,
    )
    api = build_subprocess_realm_api(config)
    relay_client: RelayClient | None = None
    if use_relay:
        try:
            relay_client = RelayClient(
                relay_url=relay_url or "",
                realm=realm,
                secret=relay_secret or "",
                api=api,
            )
        except RelayConfigError as exc:
            api.worker.close()
            print(f"Invalid cloud relay config: {exc}", file=sys.stderr)
            return 2

    server = create_local_server(api, host="127.0.0.1", port=port)
    print(f"Paimon {realm} PWA: http://127.0.0.1:{port}/")
    if relay_client is not None:
        relay_public_base = (relay_url or "").rstrip("/")
        if relay_public_base.startswith("ws://"):
            relay_public_base = "http://" + relay_public_base[5:]
        elif relay_public_base.startswith("wss://"):
            relay_public_base = "https://" + relay_public_base[6:]
        print(f"Paimon {realm} Cloud Relay: {relay_public_base}/r/{realm}")
        relay_client.start()
    else:
        print("For phone access, put a private HTTPS overlay/proxy in front of this loopback listener before connecting from a phone.")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Paimon PWA server.")
    finally:
        if relay_client is not None:
            relay_client.stop()
        server.server_close()
        api.worker.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
