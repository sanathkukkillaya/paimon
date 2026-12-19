"""Opt-in realm host configuration helpers.

This module derives explicit per-realm paths and can construct managed local
workers/APIs without mutating process environment or starting servers.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from celestia.realm import (
    RealmConfig,
    RealmLink,
    parse_allowed_origins,
    parse_realm_links,
    validate_realm_config,
    validate_realm_configs,
)
from celestia.tokens import FilePairingCodeStore, FileTokenStore
from core.cross_realm import CrossRealmCoordinator
from core.local_api import LocalPaimonApi
from core.managed_worker import ManagedPaimonWorker, build_managed_worker


@dataclass(frozen=True)
class RealmHostConfig:
    root: Path
    realm: RealmConfig
    memory_dir: Path
    ledger_path: Path
    approvals_path: Path
    api_token: str
    api_bind_host: str = "127.0.0.1"
    api_port: int = 0
    allowed_tools: tuple[str, ...] | None = None
    tokens_path: Path | None = None
    peer_tokens: tuple[tuple[str, str], ...] = ()
    cross_realm_enabled: bool | None = None


def build_realm_host_config(
    *,
    root: str | Path,
    realm_name: str,
    api_token: str = "",
    allowed_tools: Iterable[str] | None = None,
    allowed_apps_unrestricted: bool = False,
    api_bind_host: str = "127.0.0.1",
    api_port: int = 0,
    pwa_enabled: bool = False,
    token_auth_enabled: bool = True,
    private_transport_enabled: bool = False,
    realm_label: str | None = None,
    realm_color: str | None = None,
    realm_links: Iterable[RealmLink] = (),
    realm_notice: str = "",
    allowed_origins: Iterable[str] | str | None = (),
    allow_empty_bootstrap_token: bool = False,
    peer_tokens: dict[str, str] | Iterable[tuple[str, str]] | None = None,
    cross_realm_enabled: bool | None = None,
) -> RealmHostConfig:
    root = Path(root)
    name = str(realm_name).strip().lower()
    data_dir = root / "data" / "realms" / name
    skills_dir = root / "skills" / "realms" / name
    optional_text = lambda value: str(value).strip() or None if value is not None else None
    if isinstance(realm_links, str) or realm_links is None:
        links = parse_realm_links(realm_links)
    else:
        links = tuple(realm_links)
    if isinstance(allowed_origins, str) or allowed_origins is None:
        origins = parse_allowed_origins(allowed_origins)
    else:
        origins = tuple(str(o).strip().rstrip("/") for o in allowed_origins if str(o).strip())
    realm = RealmConfig(
        name=name,
        env_file=root / f".env.{name}",
        data_dir=data_dir,
        skills_dir=skills_dir,
        allowed_apps_unrestricted=allowed_apps_unrestricted,
        api_bind_host=api_bind_host,
        pwa_enabled=pwa_enabled,
        token_auth_enabled=token_auth_enabled,
        private_transport_enabled=private_transport_enabled,
        label=optional_text(realm_label),
        color=optional_text(realm_color),
        links=links,
        notice=str(realm_notice or "").strip(),
        allowed_origins=origins,
    )
    validate_realm_config(realm)
    token = str(api_token or "").strip()
    if not token and not allow_empty_bootstrap_token:
        raise ValueError("api token cannot be empty")
    allowed = None if allowed_tools is None else tuple(str(tool) for tool in allowed_tools)
    if isinstance(peer_tokens, dict):
        peer_token_pairs = tuple(
            (str(k).strip().lower(), str(v).strip())
            for k, v in sorted(peer_tokens.items())
            if str(k).strip() and str(v).strip()
        )
    elif peer_tokens is not None:
        peer_token_pairs = tuple(
            (str(k).strip().lower(), str(v).strip())
            for k, v in peer_tokens
            if str(k).strip() and str(v).strip()
        )
    else:
        peer_token_pairs = ()
    return RealmHostConfig(
        root=root,
        realm=realm,
        memory_dir=data_dir / "memory",
        ledger_path=data_dir / "celestia-ledger.db",
        approvals_path=data_dir / "approvals.db",
        api_token=token,
        api_bind_host=api_bind_host,
        api_port=int(api_port),
        allowed_tools=allowed,
        tokens_path=data_dir / "tokens.json",
        peer_tokens=peer_token_pairs,
        cross_realm_enabled=cross_realm_enabled,
    )


def _tokens_path(config: RealmHostConfig) -> Path:
    if config.tokens_path is not None:
        return Path(config.tokens_path)
    return Path(config.realm.data_dir) / "tokens.json"


def _pairing_codes_path(config: RealmHostConfig) -> Path:
    return _tokens_path(config).with_name("pairing_codes.json")


def validate_realm_hosts(configs: Iterable[RealmHostConfig]) -> list[RealmHostConfig]:
    hosts = list(configs)
    validate_realm_configs([host.realm for host in hosts])
    return hosts


def _coordinator_for_host(config: RealmHostConfig) -> CrossRealmCoordinator:
    env_override: dict[str, str] = {}
    if config.cross_realm_enabled is not None:
        env_override["PAIMON_CROSS_REALM_ENABLED"] = "true" if config.cross_realm_enabled else "false"
    return CrossRealmCoordinator.from_realm_config(
        config.realm,
        data_dir=config.realm.data_dir,
        env=env_override if env_override else None,
        peer_tokens=dict(config.peer_tokens),
    )


def build_managed_realm_worker(config: RealmHostConfig, llm=None) -> ManagedPaimonWorker:
    validate_realm_host = validate_realm_hosts([config])[0]
    coordinator = _coordinator_for_host(validate_realm_host)
    return build_managed_worker(
        memory_dir=validate_realm_host.memory_dir,
        ledger_path=validate_realm_host.ledger_path,
        approvals_path=validate_realm_host.approvals_path,
        realm=validate_realm_host.realm.name,
        allowed_tools=validate_realm_host.allowed_tools,
        llm=llm,
        realm_config=validate_realm_host.realm,
        coordinator=coordinator,
    )


def build_local_realm_api(config: RealmHostConfig, llm=None) -> LocalPaimonApi:
    managed = build_managed_realm_worker(config, llm=llm)
    return LocalPaimonApi(
        managed.worker,
        token=config.api_token,
        realm_config=config.realm,
        token_store=FileTokenStore(_tokens_path(config)),
        pairing_store=FilePairingCodeStore(_pairing_codes_path(config)),
        coordinator=managed.coordinator,
    )


def build_subprocess_realm_worker(config: RealmHostConfig, **options):
    """Build an opt-in per-realm subprocess worker; legacy entry points are untouched."""
    from core.subprocess_worker import SubprocessPaimonWorkerAdapter

    validate_realm_hosts([config])
    return SubprocessPaimonWorkerAdapter(config, **options)


def build_subprocess_realm_api(config: RealmHostConfig, **options) -> LocalPaimonApi:
    worker = build_subprocess_realm_worker(config, **options)
    return LocalPaimonApi(
        worker,
        token=config.api_token,
        realm_config=config.realm,
        token_store=FileTokenStore(_tokens_path(config)),
        pairing_store=FilePairingCodeStore(_pairing_codes_path(config)),
        coordinator=getattr(worker, "coordinator", None),
    )
