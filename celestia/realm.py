"""Realm configuration validation for Celestia-managed Paimon nodes.

Realm validation is deliberately plain data for now. It does not import
Paimon's runtime config, load skills, or mutate environment variables.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


PERSONAL = "personal"
OFFICE = "office"

_REALM_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


class RealmValidationError(ValueError):
    """Raised when a realm config would violate Celestia isolation rules."""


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
