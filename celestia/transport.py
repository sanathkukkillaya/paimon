"""Stable private phone transport validation and templates for Celestia/Paimon.

Paimon's built-in HTTP server always binds to loopback only and never terminates
TLS directly. Phone access uses either:
  - A Cloudflare Named Tunnel on an owned domain, or
  - Tailscale Serve (never Tailscale Funnel) on a private tailnet.

This module validates transport configs and renders templates without starting
processes or modifying loopback-only server invariants.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .realm import RealmConfig, RealmValidationError, parse_allowed_origins, parse_realm_links, validate_realm_config
from .tokens import FileTokenStore


_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}
_REALM_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_TUNNEL_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
_DNS_LABEL_RE = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$")


class TransportValidationError(ValueError):
    """Raised when a phone transport configuration violates security invariants."""


def _is_enabled(value: str | bool | None, *, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _validate_realm_name(realm: str) -> str:
    clean = str(realm or "").strip().lower()
    if not _REALM_NAME_RE.fullmatch(clean):
        raise TransportValidationError("realm name must match ^[a-z0-9][a-z0-9_-]*$")
    return clean


def _validate_port(port: int | str, *, label: str = "port") -> int:
    try:
        value = int(port)
    except (TypeError, ValueError) as exc:
        raise TransportValidationError(f"{label} must be an integer between 1 and 65535") from exc
    if not 1 <= value <= 65535:
        raise TransportValidationError(f"{label} must be between 1 and 65535")
    return value


def validate_loopback_upstream(bind_host: str, port: int) -> str:
    """Validate that an upstream target stays strictly on HTTP loopback."""
    host = str(bind_host or "").strip().lower()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if host not in _LOOPBACK_HOSTS:
        raise TransportValidationError("built-in Paimon upstream must remain on loopback (127.0.0.1, localhost, or ::1)")
    valid_port = _validate_port(port, label="upstream port")
    formatted_host = "[::1]" if host == "::1" else host
    return f"http://{formatted_host}:{valid_port}"


def validate_stable_hostname(
    hostname: str,
    *,
    allow_trycloudflare: bool = False,
    require_ts_net: bool = False,
) -> str:
    """Validate a bare DNS hostname for stable HTTPS transport."""
    raw = str(hostname or "").strip().rstrip(".").lower()
    if not raw or len(raw) > 253:
        raise TransportValidationError("hostname must be a non-empty DNS name (max 253 characters)")
    if any(ch in raw for ch in ("/", ":", "@", "?", "#", " ", "\t", "\r", "\n")) or any(ord(ch) < 32 for ch in raw):
        raise TransportValidationError("hostname must be a bare domain name without scheme, port, path, or whitespace")
    try:
        ipaddress.ip_address(raw)
    except ValueError:
        pass
    else:
        raise TransportValidationError("hostname must be a DNS domain name, not a raw IP address")

    if raw in _LOOPBACK_HOSTS:
        raise TransportValidationError("remote phone transport hostname cannot be localhost")
    labels = raw.split(".")
    if len(labels) < 2 or not all(_DNS_LABEL_RE.fullmatch(label) for label in labels):
        raise TransportValidationError(f"invalid DNS hostname: {raw}")

    if raw == "trycloudflare.com" or raw.endswith(".trycloudflare.com"):
        if not allow_trycloudflare:
            raise TransportValidationError("stable transport cannot use ephemeral *.trycloudflare.com quick-tunnel hosts")
    if require_ts_net and (not raw.endswith(".ts.net") or len(labels) < 3):
        raise TransportValidationError("Tailscale Serve hostname must be a MagicDNS name such as <machine>.<tailnet>.ts.net")
    return raw


@dataclass(frozen=True)
class CloudflareNamedTunnelConfig:
    realm: str
    tunnel_name: str
    hostname: str
    port: int = 8765
    bind_host: str = "127.0.0.1"
    credentials_file: str | Path | None = None


def validate_cloudflare_named_tunnel(config: CloudflareNamedTunnelConfig) -> CloudflareNamedTunnelConfig:
    realm = _validate_realm_name(config.realm)
    tunnel_name = str(config.tunnel_name or "").strip()
    if not _TUNNEL_NAME_RE.fullmatch(tunnel_name):
        raise TransportValidationError(
            "tunnel_name must be 1-64 characters starting with alphanumeric and using only letters, digits, '.', '_', or '-'"
        )
    hostname = validate_stable_hostname(config.hostname, allow_trycloudflare=False)
    port = _validate_port(config.port)
    validate_loopback_upstream(config.bind_host, port)
    creds = str(config.credentials_file).strip() if config.credentials_file is not None else None
    if creds is not None:
        if not creds or any(ord(ch) < 32 for ch in creds):
            raise TransportValidationError("credentials_file path cannot be empty or contain control characters")
    return CloudflareNamedTunnelConfig(
        realm=realm,
        tunnel_name=tunnel_name,
        hostname=hostname,
        port=port,
        bind_host=str(config.bind_host or "127.0.0.1").strip().lower(),
        credentials_file=creds,
    )


def _yaml_scalar(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def render_cloudflare_tunnel_config(config: CloudflareNamedTunnelConfig) -> str:
    """Validate and render a cloudflared named-tunnel YAML ingress config."""
    cfg = validate_cloudflare_named_tunnel(config)
    upstream = validate_loopback_upstream(cfg.bind_host, cfg.port)
    lines = [
        f"# Paimon {cfg.realm} realm — stable Cloudflare Named Tunnel config",
        "# Built-in Paimon server remains bound to loopback only.",
        f"tunnel: {_yaml_scalar(cfg.tunnel_name)}",
    ]
    if cfg.credentials_file:
        lines.append(f"credentials-file: {_yaml_scalar(str(cfg.credentials_file))}")
    lines.extend([
        "ingress:",
        f"  - hostname: {_yaml_scalar(cfg.hostname)}",
        f"    service: {_yaml_scalar(upstream)}",
        "  - service: http_status:404",
    ])
    return "\n".join(lines) + "\n"


def validate_cloudflare_tunnel_yaml(content: str) -> dict[str, str]:
    """Validate a rendered cloudflared YAML config for loopback and ingress invariants."""
    text = str(content or "")
    tunnel_match = re.search(r"(?m)^[ \t]*tunnel:[ \t]*(.+?)[ \t]*$", text)
    if not tunnel_match:
        raise TransportValidationError("cloudflared config must specify 'tunnel:'")
    tunnel_name = tunnel_match.group(1).strip().strip('"').strip("'")
    if not _TUNNEL_NAME_RE.fullmatch(tunnel_name):
        raise TransportValidationError("cloudflared config has an invalid tunnel name")

    host_match = re.search(r"(?m)^[ \t]*-[ \t]*hostname:[ \t]*(.+?)[ \t]*$", text)
    if not host_match:
        raise TransportValidationError("cloudflared config must include an ingress '- hostname:' rule")
    hostname = validate_stable_hostname(host_match.group(1).strip().strip('"').strip("'"))

    service_matches = re.findall(r"(?m)^[ \t]*(?:-[ \t]*)?service:[ \t]*(.+?)[ \t]*$", text)
    cleaned_services = [item.strip().strip('"').strip("'") for item in service_matches]
    if not cleaned_services or cleaned_services[-1] != "http_status:404":
        raise TransportValidationError("cloudflared ingress must end with catch-all 'service: http_status:404'")
    if len(cleaned_services) < 2:
        raise TransportValidationError("cloudflared ingress must include an upstream loopback service")

    for upstream in cleaned_services[:-1]:
        parsed = urlsplit(upstream)
        if parsed.scheme != "http" or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise TransportValidationError("cloudflared upstream service must be plain loopback http://<loopback>:<port>")
        if parsed.path not in {"", "/"}:
            raise TransportValidationError("cloudflared upstream service must point to the loopback origin root")
        validate_loopback_upstream(parsed.hostname or "", parsed.port or 0)

    return {"tunnel": tunnel_name, "hostname": hostname, "upstream": cleaned_services[0]}


@dataclass(frozen=True)
class TailscaleServeConfig:
    realm: str
    hostname: str
    port: int = 8765
    bind_host: str = "127.0.0.1"
    https_port: int = 443
    funnel: bool = False


def validate_tailscale_serve_config(config: TailscaleServeConfig) -> TailscaleServeConfig:
    realm = _validate_realm_name(config.realm)
    if config.funnel:
        raise TransportValidationError("Tailscale Funnel is forbidden for Paimon; use private Tailscale Serve only")
    hostname = validate_stable_hostname(config.hostname, allow_trycloudflare=False, require_ts_net=True)
    port = _validate_port(config.port)
    https_port = _validate_port(config.https_port, label="https_port")
    validate_loopback_upstream(config.bind_host, port)
    return TailscaleServeConfig(
        realm=realm,
        hostname=hostname,
        port=port,
        bind_host=str(config.bind_host or "127.0.0.1").strip().lower(),
        https_port=https_port,
        funnel=False,
    )


def render_tailscale_serve_commands(config: TailscaleServeConfig) -> dict[str, object]:
    """Validate and return safe Tailscale Serve CLI argument lists and URL."""
    cfg = validate_tailscale_serve_config(config)
    upstream = validate_loopback_upstream(cfg.bind_host, cfg.port)
    public_url = f"https://{cfg.hostname}/" if cfg.https_port == 443 else f"https://{cfg.hostname}:{cfg.https_port}/"
    return {
        "realm": cfg.realm,
        "public_url": public_url,
        "upstream": upstream,
        "start_argv": ["tailscale", "serve", f"--https={cfg.https_port}", "--bg", upstream],
        "stop_argv": ["tailscale", "serve", f"--https={cfg.https_port}", "off"],
        "status_argv": ["tailscale", "serve", "status"],
    }


def validate_realm_transport_env(
    realm: str,
    settings: dict[str, str | None],
    *,
    tokens_path: str | Path | None = None,
    require_stable_links: bool = False,
) -> dict[str, object]:
    """Validate .env.<realm> settings for safe loopback + private HTTPS phone transport."""
    clean_realm = _validate_realm_name(realm)
    pwa_enabled = _is_enabled(settings.get("PAIMON_PWA_ENABLED"), default=False)
    if not pwa_enabled:
        raise TransportValidationError(f"PAIMON_PWA_ENABLED=true is required for realm '{clean_realm}'")
    token_auth_enabled = _is_enabled(settings.get("PAIMON_TOKEN_AUTH_ENABLED"), default=True)
    if not token_auth_enabled:
        raise TransportValidationError("PAIMON_TOKEN_AUTH_ENABLED=true is required for phone transport")

    bind_host = str(settings.get("PAIMON_API_BIND_HOST") or "127.0.0.1").strip().lower()
    raw_port = settings.get("PAIMON_API_PORT")
    port = _validate_port(raw_port if raw_port not in (None, "") else 8765, label="PAIMON_API_PORT")
    upstream = validate_loopback_upstream(bind_host, port)

    bootstrap_token = str(settings.get("PAIMON_API_TOKEN") or "").strip()
    active_device_tokens = 0
    if tokens_path is not None:
        active_device_tokens = len(FileTokenStore(tokens_path).list(status="active"))
    if not bootstrap_token and active_device_tokens == 0:
        raise TransportValidationError(
            "no authentication credentials configured; set PAIMON_API_TOKEN or issue a device token first"
        )

    raw_links = str(settings.get("PAIMON_REALM_LINKS") or "").strip() or None
    raw_origins = str(
        settings.get("PAIMON_ALLOWED_ORIGINS")
        or settings.get("ALLOWED_ORIGINS")
        or ""
    ).strip() or None
    try:
        links = parse_realm_links(raw_links)
        allowed_origins = parse_allowed_origins(raw_origins)
        validate_realm_config(
            RealmConfig(
                name=clean_realm,
                api_bind_host=bind_host,
                pwa_enabled=pwa_enabled,
                token_auth_enabled=token_auth_enabled,
                private_transport_enabled=_is_enabled(settings.get("PAIMON_PRIVATE_TRANSPORT_ENABLED"), default=False),
                label=(str(settings.get("PAIMON_REALM_LABEL") or "").strip() or None),
                color=(str(settings.get("PAIMON_REALM_COLOR") or "").strip() or None),
                links=links,
                notice=str(settings.get("PAIMON_REALM_NOTICE") or "").strip(),
                allowed_origins=allowed_origins,
            )
        )
    except RealmValidationError as exc:
        raise TransportValidationError(str(exc)) from exc

    if require_stable_links:
        for link in links:
            host = (urlsplit(link.url).hostname or "").lower()
            if host == "trycloudflare.com" or host.endswith(".trycloudflare.com"):
                raise TransportValidationError(
                    f"realm link '{link.name}' uses ephemeral trycloudflare.com; replace it with a stable domain or Tailscale URL"
                )

    return {
        "realm": clean_realm,
        "upstream": upstream,
        "port": port,
        "has_bootstrap_token": bool(bootstrap_token),
        "active_device_tokens": active_device_tokens,
        "links": [{"name": link.name, "url": link.url} for link in links],
    }


def _read_dotenv_simple(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
            val = val[1:-1]
        values[key] = val
    return values


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Validate and render Paimon stable phone transport configs")
    sub = parser.add_subparsers(dest="command", required=True)

    cf = sub.add_parser("cloudflare-config", help="Validate and render cloudflared named-tunnel YAML")
    cf.add_argument("--realm", required=True)
    cf.add_argument("--tunnel-name", required=True)
    cf.add_argument("--domain", required=True)
    cf.add_argument("--port", type=int, default=8765)
    cf.add_argument("--bind-host", default="127.0.0.1")
    cf.add_argument("--credentials-file", default=None)
    cf.add_argument("--out", default=None, help="Optional output file path for rendered YAML")

    ts = sub.add_parser("tailscale-commands", help="Validate and print Tailscale Serve commands")
    ts.add_argument("--realm", required=True)
    ts.add_argument("--domain", required=True)
    ts.add_argument("--port", type=int, default=8765)
    ts.add_argument("--https-port", type=int, default=443)
    ts.add_argument("--bind-host", default="127.0.0.1")

    val = sub.add_parser("validate-realm", help="Validate .env.<realm> transport readiness")
    val.add_argument("--realm", required=True)
    val.add_argument("--root", default=".")
    val.add_argument("--require-stable-links", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.command == "cloudflare-config":
            rendered = render_cloudflare_tunnel_config(
                CloudflareNamedTunnelConfig(
                    realm=args.realm,
                    tunnel_name=args.tunnel_name,
                    hostname=args.domain,
                    port=args.port,
                    bind_host=args.bind_host,
                    credentials_file=args.credentials_file,
                )
            )
            validate_cloudflare_tunnel_yaml(rendered)
            if args.out:
                out_path = Path(args.out)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(rendered, encoding="utf-8")
            else:
                sys.stdout.write(rendered)
            return 0
        if args.command == "tailscale-commands":
            payload = render_tailscale_serve_commands(
                TailscaleServeConfig(
                    realm=args.realm,
                    hostname=args.domain,
                    port=args.port,
                    bind_host=args.bind_host,
                    https_port=args.https_port,
                )
            )
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return 0
        if args.command == "validate-realm":
            root = Path(args.root).resolve()
            clean_realm = _validate_realm_name(args.realm)
            env_file = root / f".env.{clean_realm}"
            if not env_file.is_file():
                raise TransportValidationError(f"realm env file not found: {env_file}")
            settings = _read_dotenv_simple(env_file)
            tokens_path = root / "data" / "realms" / clean_realm / "tokens.json"
            summary = validate_realm_transport_env(
                clean_realm,
                settings,
                tokens_path=tokens_path,
                require_stable_links=args.require_stable_links,
            )
            print(json.dumps(summary, indent=2, ensure_ascii=False))
            return 0
    except TransportValidationError as exc:
        print(f"Transport validation error: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
