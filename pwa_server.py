"""Start the explicitly enabled, loopback-only PWA/API for one realm."""
from __future__ import annotations

import argparse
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


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run the opt-in Paimon PWA for one realm")
    parser.add_argument("--realm", default="personal", help="Realm name (default: personal)")
    parser.add_argument("--port", type=int, help="Loopback port; defaults to PAIMON_API_PORT or 8765")
    parser.add_argument("--install-autostart", action="store_true",
                        help="Explicitly register Windows logon autostart for this realm's PWA server.")
    parser.add_argument("--uninstall-autostart", action="store_true",
                        help="Remove Windows logon autostart for this realm's PWA server.")
    parser.add_argument("--autostart-status", action="store_true",
                        help="Check Windows logon autostart status for this realm's PWA server.")
    parser.add_argument("--yes", action="store_true",
                        help="Confirm autostart registration/removal without interactive prompt.")
    args = parser.parse_args(argv)
    realm = str(args.realm).strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", realm):
        print("Invalid realm name.", file=sys.stderr)
        return 2

    env_file = ROOT / f".env.{realm}"
    if not env_file.is_file():
        print(f"Realm config not found: {env_file}. Copy .env.example to this path first.", file=sys.stderr)
        return 2
    settings = dotenv_values(env_file)
    token = str(settings.get("PAIMON_API_TOKEN") or "").strip()
    if not token:
        print(f"Set PAIMON_API_TOKEN in {env_file} before starting the PWA.", file=sys.stderr)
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
    from celestia.realm import parse_realm_links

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
    )
    api = build_subprocess_realm_api(config)
    server = create_local_server(api, host="127.0.0.1", port=port)
    print(f"Paimon {realm} PWA: http://127.0.0.1:{port}/")
    print("For phone access, put a private HTTPS overlay/proxy in front of this loopback listener before connecting from a phone.")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Paimon PWA server.")
    finally:
        server.server_close()
        api.worker.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
