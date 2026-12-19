"""Opt-in construction helpers for Celestia-managed local Paimon workers."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from celestia.approvals import FileApprovalStore
from celestia.ledger import FileLedger
from celestia.realm import RealmConfig, validate_realm_config
from core.cross_realm import CrossRealmCoordinator
from core.memory import Memory
from core.orchestrator import Orchestrator
from core.worker_adapter import PaimonWorkerAdapter


@dataclass(frozen=True)
class ManagedPaimonWorker:
    worker: PaimonWorkerAdapter
    orchestrator: Orchestrator
    memory: Memory
    ledger: FileLedger
    approval_store: FileApprovalStore
    realm: RealmConfig
    allowed_tools: tuple[str, ...] | None = None
    coordinator: CrossRealmCoordinator | None = None


def build_managed_worker(
    *,
    memory_dir: str | Path,
    ledger_path: str | Path,
    approvals_path: str | Path,
    realm: str = "personal",
    allowed_tools: Iterable[str] | None = None,
    llm=None,
    realm_config: RealmConfig | None = None,
    coordinator: CrossRealmCoordinator | None = None,
) -> ManagedPaimonWorker:
    """Build a managed local Paimon worker from explicit durable paths."""
    memory_dir = Path(memory_dir)
    ledger_path = Path(ledger_path)
    approvals_path = Path(approvals_path)
    allowed = None if allowed_tools is None else tuple(str(tool) for tool in allowed_tools)
    realm_cfg = realm_config or RealmConfig(
        name=realm,
        data_dir=memory_dir,
        env_file=memory_dir / ".env",
        skills_dir=memory_dir / "skills",
    )
    validate_realm_config(realm_cfg)

    memory = Memory(memory_dir)
    ledger = FileLedger(ledger_path)
    approvals = FileApprovalStore(approvals_path, ledger=ledger)
    resolved_coordinator = coordinator or CrossRealmCoordinator.from_realm_config(
        realm_cfg,
        data_dir=memory_dir.parent if memory_dir.name == "memory" else memory_dir,
    )
    orchestrator = Orchestrator(
        llm=llm,
        memory=memory,
        allowed_tools=allowed,
        approval_store=approvals,
        ledger=ledger,
        coordinator=resolved_coordinator,
    )
    worker = PaimonWorkerAdapter(
        orchestrator,
        ledger,
        default_allowed_tools=allowed,
        skills_dir=str(realm_cfg.skills_dir),
        coordinator=resolved_coordinator,
    )
    return ManagedPaimonWorker(
        worker=worker,
        orchestrator=orchestrator,
        memory=memory,
        ledger=ledger,
        approval_store=approvals,
        realm=realm_cfg,
        allowed_tools=allowed,
        coordinator=resolved_coordinator,
    )
