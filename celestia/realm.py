"""Realm configuration validation for Celestia-managed Paimon nodes.

Realm validation is deliberately plain data for now. It does not import
Paimon's runtime config, load skills, or mutate environment variables.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable
from urllib.parse import urlsplit


PERSONAL = "personal"
OFFICE = "office"

_REALM_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}
_REALM_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


class RealmValidationError(ValueError):
    """Raised when a realm config would violate Celestia isolation rules."""


@dataclass(frozen=True)
class RealmLink:
    name: str
    url: str


def parse_realm_links(value: str | None) -> tuple[RealmLink, ...]:
    """Parse PAIMON_REALM_LINKS as semicolon-delimited name=URL pairs."""
    raw = str(value or "").strip()
    if not raw:
        return ()
    links = []
    for item in raw.split(";"):
        item = item.strip()
        if not item or "=" not in item:
            raise RealmValidationError("realm links must use name=https://host pairs separated by semicolons")
        name, url = item.split("=", 1)
        links.append(RealmLink(name.strip(), url.strip()))
    return tuple(links)


def parse_allowed_origins(value: str | None) -> tuple[str, ...]:
    """Parse and validate PAIMON_ALLOWED_ORIGINS as comma- or semicolon-delimited origins."""
    raw = str(value or "").strip()
    if not raw:
        return ()
    origins: list[str] = []
    seen: set[str] = set()
    for part in re.split(r"[,;]", raw):
        item = part.strip().rstrip("/")
        if not item:
            continue
        if item == "*":
            raise RealmValidationError("allowed_origins cannot use wildcard '*'")
        try:
            parsed = urlsplit(item)
            origin_host = (parsed.hostname or "").lower()
            parsed.port
        except ValueError as exc:
            raise RealmValidationError("allowed_origins entry is invalid") from exc
        if parsed.username is not None or parsed.password is not None:
            raise RealmValidationError("allowed_origins entry cannot contain userinfo")
        if parsed.query or parsed.fragment or not origin_host:
            raise RealmValidationError("allowed_origins entry must be a bare origin (scheme://host[:port])")
        if parsed.scheme != "https" and not (parsed.scheme == "http" and origin_host in _LOOPBACK_HOSTS):
            raise RealmValidationError("allowed_origins entries must use HTTPS (HTTP is allowed only for loopback)")
        normalized = f"{parsed.scheme}://{parsed.netloc}".lower()
        if normalized in seen:
            continue
        seen.add(normalized)
        origins.append(normalized)
    return tuple(origins)


@dataclass(frozen=True)
class RealmConfig:
    name: str = PERSONAL
    env_file: str | Path = ".env"
    data_dir: str | Path = "data"
    skills_dir: str | Path = "skills"
    allowed_apps_unrestricted: bool = False
    api_bind_host: str = "127.0.0.1"
    pwa_enabled: bool = False
    token_auth_enabled: bool = True
    private_transport_enabled: bool = False
    label: str | None = None
    color: str | None = None
    links: tuple[RealmLink, ...] = ()
    notice: str = ""
    allowed_origins: tuple[str, ...] = ()
    realm_id: str | None = None


def _clean_name(name: str) -> str:
    return str(name or "").strip().lower()


def _path_key(path: str | Path) -> str:
    raw = str(path or "").strip()
    if not raw:
        raise RealmValidationError("realm paths cannot be empty")
    return str(Path(raw).expanduser())


def _is_loopback(host: str) -> bool:
    return str(host or "").strip().lower() in _LOOPBACK_HOSTS


def validate_realm_config(config: RealmConfig) -> RealmConfig:
    """Validate one realm and return it unchanged when safe."""
    name = _clean_name(config.name)
    if not name or not _REALM_NAME_RE.match(name):
        raise RealmValidationError("realm name must be alphanumeric with optional '-' or '_'")

    label = config.label
    if label is not None and not isinstance(label, str):
        raise RealmValidationError("realm label must be text")
    if label is not None and len(label) > 40:
        raise RealmValidationError("realm label must be at most 40 characters")
    if config.color is not None and not _REALM_COLOR_RE.fullmatch(str(config.color)):
        raise RealmValidationError("realm color must be a six-digit hex color such as #1f5fbf")
    if not isinstance(config.notice, str) or len(config.notice) > 200:
        raise RealmValidationError("realm notice must be text of at most 200 characters")
    if len(config.links) > 8:
        raise RealmValidationError("realm may have at most 8 links")
    seen_links: set[str] = set()
    for link in config.links:
        if not isinstance(link, RealmLink):
            raise RealmValidationError("realm links must be RealmLink values")
        link_name = _clean_name(link.name)
        if not _REALM_NAME_RE.fullmatch(link_name):
            raise RealmValidationError("realm link names must be alphanumeric with optional '-' or '_'")
        if link_name == name:
            raise RealmValidationError("realm cannot link to itself")
        if link_name in seen_links:
            raise RealmValidationError(f"duplicate realm link name: {link_name}")
        seen_links.add(link_name)
        try:
            raw_url = str(link.url)
            parsed = urlsplit(raw_url)
            hostname = (parsed.hostname or "").lower()
            parsed.port  # Validate malformed/out-of-range ports.
        except ValueError as exc:
            raise RealmValidationError("realm link URL is invalid") from exc
        if parsed.username is not None or parsed.password is not None:
            raise RealmValidationError("realm link URL cannot contain userinfo")
        if "?" in raw_url or "#" in raw_url or not hostname:
            raise RealmValidationError("realm link URL cannot contain a query or fragment")
        if parsed.scheme != "https" and not (parsed.scheme == "http" and hostname in _LOOPBACK_HOSTS):
            raise RealmValidationError("realm links must use HTTPS (HTTP is allowed only for loopback URLs)")

    if config.realm_id is not None and not _REALM_NAME_RE.match(str(config.realm_id).strip()):
        raise RealmValidationError("realm_id must be alphanumeric with optional '-' or '_'")
    for origin in config.allowed_origins:
        raw_origin = str(origin or "").strip()
        if raw_origin == "*":
            raise RealmValidationError("allowed_origins cannot use wildcard '*'")
        try:
            parsed_origin = urlsplit(raw_origin)
            origin_host = (parsed_origin.hostname or "").lower()
            parsed_origin.port
        except ValueError as exc:
            raise RealmValidationError("allowed_origins entry is invalid") from exc
        if parsed_origin.username is not None or parsed_origin.password is not None:
            raise RealmValidationError("allowed_origins entry cannot contain userinfo")
        if parsed_origin.path not in {"", "/"} or parsed_origin.query or parsed_origin.fragment or not origin_host:
            raise RealmValidationError("allowed_origins entry must be a bare origin (scheme://host[:port])")
        if parsed_origin.scheme != "https" and not (parsed_origin.scheme == "http" and origin_host in _LOOPBACK_HOSTS):
            raise RealmValidationError("allowed_origins entries must use HTTPS (HTTP is allowed only for loopback)")

    _path_key(config.env_file)
    _path_key(config.data_dir)
    _path_key(config.skills_dir)

    if name == OFFICE and config.allowed_apps_unrestricted:
        raise RealmValidationError("office realm cannot use unrestricted app launching")

    if config.pwa_enabled:
        if not config.token_auth_enabled:
            raise RealmValidationError("PWA access requires token authentication")

    if not _is_loopback(config.api_bind_host):
        if not config.pwa_enabled:
            raise RealmValidationError("non-PWA API must bind to loopback only")
        if not config.private_transport_enabled:
            raise RealmValidationError("phone access requires TLS or private transport")

    return config


def validate_realm_configs(configs: Iterable[RealmConfig]) -> list[RealmConfig]:
    """Validate a realm set and enforce per-realm file/directory separation."""
    realms = [validate_realm_config(config) for config in configs]
    seen_names: set[str] = set()
    seen_paths: dict[str, tuple[str, str]] = {}

    for realm in realms:
        name = _clean_name(realm.name)
        if name in seen_names:
            raise RealmValidationError(f"duplicate realm name: {name}")
        seen_names.add(name)

        for label, value in (
            ("env_file", realm.env_file),
            ("data_dir", realm.data_dir),
            ("skills_dir", realm.skills_dir),
        ):
            key = _path_key(value)
            existing = seen_paths.get(key)
            if existing is not None:
                other_realm, other_label = existing
                raise RealmValidationError(
                    f"{name}.{label} overlaps {other_realm}.{other_label}: {key}"
                )
            seen_paths[key] = (name, label)

    return realms
