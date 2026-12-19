"""Cross-realm registry, fail-closed routing, secret redaction, and transfer staging.

This module stays within `celestia/` (independent of Paimon's `core/` and
`tools/` registries). Peer bearer tokens live strictly in env/host config and
are never exposed in prompts, task rows, approvals, or audit logs.
"""
from __future__ import annotations

import json
import re
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping
from uuid import uuid4

from .realm import PERSONAL, RealmConfig, RealmValidationError, validate_realm_config


_REALM_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")
_PMN_TOKEN_RE = re.compile(r"pmn_[A-Za-z0-9_-]+")
_PAIR_CODE_RE = re.compile(r"pair_[A-Za-z0-9_-]+")
_BEARER_RE = re.compile(r"(Bearer\s+)[^\s\"']+", re.IGNORECASE)

_AMBIGUOUS_TARGETS = frozenset({
    "",
    "auto",
    "any",
    "both",
    "either",
    "all",
    "other",
    "unknown",
    "default",
    "ask",
})
_AMBIGUITY_PHRASES = (
    "both realms",
    "either realm",
    "which realm",
    "other realm",
    "all realms",
    "personal or office",
    "office or personal",
    "personal and office",
    "office and personal",
)

TRANSFER_PENDING = "pending"
TRANSFER_APPROVED = "approved"
TRANSFER_REJECTED = "rejected"
TRANSFER_EXPIRED = "expired"
VALID_TRANSFER_STATUSES = frozenset({
    TRANSFER_PENDING,
    TRANSFER_APPROVED,
    TRANSFER_REJECTED,
    TRANSFER_EXPIRED,
})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def redact_secrets(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Remove bearer tokens, pairing codes, and known secrets from text."""
    result = str(text or "")
    if not result:
        return ""
    unique_secrets = sorted(
        {str(secret) for secret in extra_secrets if secret and len(str(secret)) >= 4},
        key=len,
        reverse=True,
    )
    for secret in unique_secrets:
        if secret in result:
            result = result.replace(secret, "[REDACTED]")
    result = _BEARER_RE.sub(r"\1[REDACTED]", result)
    result = _PMN_TOKEN_RE.sub("[REDACTED]", result)
    result = _PAIR_CODE_RE.sub("[REDACTED]", result)
    return result


def redact_value(value: Any, extra_secrets: Iterable[str] = ()) -> Any:
    """Recursively redact secrets inside JSON-like structures."""
    if isinstance(value, str):
        return redact_secrets(value, extra_secrets)
    if isinstance(value, list):
        return [redact_value(item, extra_secrets) for item in value]
    if isinstance(value, tuple):
        return [redact_value(item, extra_secrets) for item in value]
    if isinstance(value, dict):
        return {
            str(k): (
                "[REDACTED]"
                if str(k).lower() in {"token", "api_token", "bearer", "authorization", "bootstrap_token", "secret"}
                else redact_value(v, extra_secrets)
            )
            for k, v in value.items()
        }
    return value


def parse_peer_tokens(
    raw_tokens: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Parse PAIMON_PEER_TOKENS and PAIMON_PEER_TOKEN_<REALM> into {realm: token}."""
    tokens: dict[str, str] = {}
    raw = str(raw_tokens or "").strip()
    if raw:
        for item in raw.split(";"):
            entry = item.strip()
            if not entry:
                continue
            if "=" not in entry:
                raise RealmValidationError("peer tokens must use realm=token pairs separated by semicolons")
            realm_part, token_part = entry.split("=", 1)
            realm_name = realm_part.strip().lower()
            token_value = token_part.strip()
            if not _REALM_NAME_RE.fullmatch(realm_name):
                raise RealmValidationError(f"invalid peer realm name in peer tokens: {realm_part!r}")
            if token_value:
                tokens[realm_name] = token_value

    if env is not None:
        prefix = "PAIMON_PEER_TOKEN_"
        for key, value in env.items():
            key_str = str(key or "").strip()
            if not key_str.upper().startswith(prefix):
                continue
            realm_name = key_str[len(prefix):].strip().lower()
            token_value = str(value or "").strip()
            if not realm_name:
                continue
            if not _REALM_NAME_RE.fullmatch(realm_name):
                raise RealmValidationError(f"invalid peer realm name in env key {key_str!r}")
            if token_value:
                tokens[realm_name] = token_value
    return tokens


@dataclass(frozen=True)
class PeerRealm:
    """Descriptor for a configured peer realm. Token is excluded from repr/dicts."""

    name: str
    url: str
    label: str = ""
    color: str = "#5b5f66"
    notice: str = ""
    token: str = field(default="", repr=False, compare=True)
    require_transfer_approval: bool = True

    def __post_init__(self) -> None:
        clean_name = str(self.name or "").strip().lower()
        if not clean_name or not _REALM_NAME_RE.fullmatch(clean_name):
            raise RealmValidationError("peer realm name must be alphanumeric with optional '-' or '_'")
        object.__setattr__(self, "name", clean_name)
        object.__setattr__(self, "url", str(self.url or "").strip().rstrip("/"))
        object.__setattr__(self, "label", str(self.label or clean_name).strip()[:40] or clean_name)

    @property
    def has_token(self) -> bool:
        return bool(str(self.token or "").strip())

    def to_public_dict(self) -> dict[str, Any]:
        """Return safe non-secret metadata for UI/API/tool display."""
        return {
            "name": self.name,
            "label": self.label,
            "color": self.color,
            "url": self.url,
            "notice": self.notice,
            "has_token": self.has_token,
            "require_transfer_approval": self.require_transfer_approval,
        }


class CrossRealmRegistry:
    """Trusted host-side registry of the home realm and configured peer realms."""

    def __init__(
        self,
        *,
        home_realm: str = PERSONAL,
        home_label: str | None = None,
        home_color: str | None = None,
        coordinator_enabled: bool | None = None,
        peers: Iterable[PeerRealm] = (),
    ):
        clean_home = str(home_realm or PERSONAL).strip().lower()
        if not clean_home or not _REALM_NAME_RE.fullmatch(clean_home):
            raise RealmValidationError("home realm name must be alphanumeric with optional '-' or '_'")
        self.home_realm = clean_home
        self.home_label = str(home_label or clean_home).strip() or clean_home
        self.home_color = str(home_color or ("#1f5fbf" if clean_home == PERSONAL else "#b3261e"))
        self.coordinator_enabled = (clean_home == PERSONAL) if coordinator_enabled is None else bool(coordinator_enabled)

        by_name: dict[str, PeerRealm] = {}
        for peer in peers:
            if peer.name == self.home_realm:
                raise RealmValidationError("peer realm cannot have the same name as the home realm")
            by_name[peer.name] = peer
        self._peers = by_name

    @classmethod
    def from_realm_config(
        cls,
        realm_config: RealmConfig,
        *,
        peer_tokens: Mapping[str, str] | None = None,
        env: Mapping[str, str] | None = None,
        extra_peers: Iterable[PeerRealm] = (),
        coordinator_enabled: bool | None = None,
    ) -> "CrossRealmRegistry":
        validated = validate_realm_config(realm_config)
        home_name = validated.name.strip().lower()
        merged_tokens: dict[str, str] = {}
        if env is not None:
            merged_tokens.update(parse_peer_tokens(env.get("PAIMON_PEER_TOKENS"), env=env))
        if peer_tokens:
            for k, v in peer_tokens.items():
                clean_k = str(k or "").strip().lower()
                clean_v = str(v or "").strip()
                if clean_k and clean_v:
                    merged_tokens[clean_k] = clean_v

        defaults = {"office": "#b3261e", "personal": "#1f5fbf"}
        peers: list[PeerRealm] = []
        for link in validated.links:
            pname = link.name.strip().lower()
            peers.append(
                PeerRealm(
                    name=pname,
                    url=link.url,
                    label=pname.capitalize() if pname in defaults else pname,
                    color=defaults.get(pname, "#5b5f66"),
                    token=merged_tokens.get(pname, ""),
                    require_transfer_approval=True,
                )
            )
        for peer in extra_peers:
            token = peer.token or merged_tokens.get(peer.name, "")
            peers.append(
                PeerRealm(
                    name=peer.name,
                    url=peer.url,
                    label=peer.label,
                    color=peer.color,
                    notice=peer.notice,
                    token=token,
                    require_transfer_approval=peer.require_transfer_approval,
                )
            )
        return cls(
            home_realm=home_name,
            home_label=validated.label or home_name,
            home_color=validated.color or defaults.get(home_name, "#5b5f66"),
            coordinator_enabled=coordinator_enabled,
            peers=peers,
        )

    def list_peers(self) -> list[PeerRealm]:
        return [self._peers[name] for name in sorted(self._peers)]

    def get_peer(self, name: str) -> PeerRealm | None:
        return self._peers.get(str(name or "").strip().lower())

    def public_peers(self) -> list[dict[str, Any]]:
        return [peer.to_public_dict() for peer in self.list_peers()]

    def all_secrets(self) -> tuple[str, ...]:
        return tuple(peer.token for peer in self._peers.values() if peer.token)

    def known_realm_names(self) -> tuple[str, ...]:
        return (self.home_realm, *sorted(self._peers))


@dataclass(frozen=True)
class RoutingDecision:
    status: str  # "local" | "peer" | "ambiguous" | "unpaired" | "unknown" | "forbidden"
    target_realm: str | None = None
    peer: PeerRealm | None = None
    question: str = ""
    candidates: tuple[str, ...] = ()
    reason: str = ""


def _prompt_realm_mentions(prompt: str, registry: CrossRealmRegistry) -> set[str]:
    text = str(prompt or "").lower()
    if not text:
        return set()
    matched: set[str] = set()
    candidates: list[tuple[str, str]] = [(registry.home_realm, registry.home_realm)]
    if registry.home_label.lower() != registry.home_realm:
        candidates.append((registry.home_label.lower(), registry.home_realm))
    for peer in registry.list_peers():
        candidates.append((peer.name, peer.name))
        if peer.label.lower() != peer.name:
            candidates.append((peer.label.lower(), peer.name))
    for needle, realm_name in candidates:
        if re.search(rf"(?<![a-z0-9_-]){re.escape(needle)}(?![a-z0-9_-])", text):
            matched.add(realm_name)
    return matched


def resolve_realm_route(
    registry: CrossRealmRegistry,
    *,
    target_realm: str | None = None,
    prompt: str = "",
    allow_auto_detect: bool = False,
) -> RoutingDecision:
    """Resolve target realm strictly and fail closed on ambiguity."""
    candidates = registry.known_realm_names()

    if target_realm is not None:
        raw_target = str(target_realm).strip().lower()
        if (
            raw_target in _AMBIGUOUS_TARGETS
            or any(sep in raw_target for sep in (",", "/", "|", ";"))
            or " or " in raw_target
            or " and " in raw_target
            or " vs " in raw_target
        ):
            return RoutingDecision(
                status="ambiguous",
                candidates=candidates,
                reason="target realm was ambiguous",
                question=(
                    f"Target realm '{target_realm}' is ambiguous. "
                    f"Please specify exactly one realm ({', '.join(candidates)})."
                ),
            )
        if raw_target == registry.home_realm:
            return RoutingDecision(
                status="local",
                target_realm=registry.home_realm,
                candidates=candidates,
                reason="target matches local realm",
            )
        if not registry.coordinator_enabled:
            return RoutingDecision(
                status="forbidden",
                target_realm=raw_target,
                candidates=(registry.home_realm,),
                reason="current realm is not a cross-realm coordinator",
                question=(
                    f"Realm '{registry.home_realm}' cannot delegate tasks to '{raw_target}'. "
                    "Use the personal home realm to coordinate cross-realm requests."
                ),
            )
        peer = registry.get_peer(raw_target)
        if peer is None:
            return RoutingDecision(
                status="unknown",
                target_realm=raw_target,
                candidates=candidates,
                reason="target realm is not configured",
                question=(
                    f"Unknown target realm '{raw_target}'. "
                    f"Please choose a configured realm: {', '.join(candidates)}."
                ),
            )
        if not peer.url:
            return RoutingDecision(
                status="unpaired",
                target_realm=peer.name,
                peer=peer,
                candidates=candidates,
                reason="peer realm has no URL configured",
                question=f"Peer realm '{peer.name}' has no URL configured.",
            )
        if not peer.has_token:
            return RoutingDecision(
                status="unpaired",
                target_realm=peer.name,
                peer=peer,
                candidates=candidates,
                reason="peer realm has no bearer token configured",
                question=(
                    f"Peer realm '{peer.name}' is not connected with a bearer token yet. "
                    f"Configure a token for '{peer.name}' before delegating tasks."
                ),
            )
        return RoutingDecision(
            status="peer",
            target_realm=peer.name,
            peer=peer,
            candidates=candidates,
            reason="resolved unambiguous peer realm",
        )

    if not allow_auto_detect:
        return RoutingDecision(
            status="ambiguous",
            candidates=candidates,
            reason="target realm was not specified",
            question=f"Which realm should handle this? Choose one of: {', '.join(candidates)}.",
        )

    lowered = str(prompt or "").lower()
    if any(phrase in lowered for phrase in _AMBIGUITY_PHRASES):
        return RoutingDecision(
            status="ambiguous",
            candidates=candidates,
            reason="prompt contains ambiguous multi-realm wording",
            question=(
                "Your request mentions multiple or ambiguous realms. "
                f"Please tell me explicitly which realm to use: {', '.join(candidates)}."
            ),
        )

    mentioned = _prompt_realm_mentions(prompt, registry)
    if len(mentioned) != 1:
        return RoutingDecision(
            status="ambiguous",
            candidates=candidates,
            reason="prompt did not uniquely identify one realm",
            question=(
                "I cannot tell which realm should run this task without guessing. "
                f"Please pick one realm: {', '.join(candidates)}."
            ),
        )

    chosen = next(iter(mentioned))
    return resolve_realm_route(registry, target_realm=chosen, prompt=prompt, allow_auto_detect=False)


@dataclass
class CrossRealmTransfer:
    """Staged office-to-personal transfer awaiting explicit per-transfer approval."""

    id: str
    approval_id: str
    task_id: str
    source_realm: str
    target_realm: str
    remote_task_id: str
    transfer_kind: str  # "session_result" | "tool_result"
    summary: str
    preview: str
    payload: str
    status: str = TRANSFER_PENDING
    session_id: str | None = None
    created_at: str = field(default_factory=_now)
    decided_at: str | None = None

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "approval_id": self.approval_id,
            "task_id": self.task_id,
            "session_id": self.session_id,
            "source_realm": self.source_realm,
            "target_realm": self.target_realm,
            "remote_task_id": self.remote_task_id,
            "transfer_kind": self.transfer_kind,
            "summary": self.summary,
            "preview": self.preview,
            "status": self.status,
            "created_at": self.created_at,
            "decided_at": self.decided_at,
        }


class FileTransferStore:
    """Realm-local staging store for pending cross-realm result transfers.

    Staged payloads are NOT stored in shared central memory or `facts.json`.
    They remain isolated here until the creator approves or rejects each
    individual transfer.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.RLock()

    def _load(self) -> list[dict]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return []
        return raw if isinstance(raw, list) else []

    def _save(self, records: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f"{self.path.name}.{uuid4().hex[:8]}.tmp")
        tmp.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    @staticmethod
    def _from_dict(raw: object) -> CrossRealmTransfer | None:
        if not isinstance(raw, dict):
            return None
        try:
            return CrossRealmTransfer(
                id=str(raw["id"]),
                approval_id=str(raw.get("approval_id") or ""),
                task_id=str(raw["task_id"]),
                source_realm=str(raw["source_realm"]),
                target_realm=str(raw["target_realm"]),
                remote_task_id=str(raw.get("remote_task_id") or ""),
                transfer_kind=str(raw.get("transfer_kind") or "session_result"),
                summary=str(raw.get("summary") or ""),
                preview=str(raw.get("preview") or ""),
                payload=str(raw.get("payload") or ""),
                status=str(raw.get("status") or TRANSFER_PENDING),
                session_id=str(raw["session_id"]) if raw.get("session_id") else None,
                created_at=str(raw.get("created_at") or _now()),
                decided_at=str(raw["decided_at"]) if raw.get("decided_at") else None,
            )
        except (KeyError, TypeError, ValueError):
            return None

    def create(
        self,
        *,
        approval_id: str = "",
        task_id: str,
        source_realm: str,
        target_realm: str,
        remote_task_id: str,
        transfer_kind: str,
        summary: str,
        payload: str,
        session_id: str | None = None,
        secrets: Iterable[str] = (),
        transfer_id: str | None = None,
    ) -> CrossRealmTransfer:
        clean_payload = redact_secrets(payload, secrets)
        preview = clean_payload[:240] + ("…" if len(clean_payload) > 240 else "")
        record = CrossRealmTransfer(
            id=transfer_id or f"xfer_{uuid4().hex[:12]}",
            approval_id=str(approval_id or ""),
            task_id=str(task_id),
            source_realm=str(source_realm).strip().lower(),
            target_realm=str(target_realm).strip().lower(),
            remote_task_id=str(remote_task_id),
            transfer_kind=str(transfer_kind),
            summary=redact_secrets(summary, secrets)[:200],
            preview=preview,
            payload=clean_payload,
            status=TRANSFER_PENDING,
            session_id=str(session_id).strip() or None if session_id else None,
            created_at=_now(),
            decided_at=None,
        )
        with self._lock:
            records = self._load()
            records.append(asdict(record))
            self._save(records)
        return record

    def attach_approval_id(self, transfer_id: str, approval_id: str) -> CrossRealmTransfer | None:
        with self._lock:
            records = self._load()
            for item in records:
                if isinstance(item, dict) and item.get("id") == transfer_id:
                    item["approval_id"] = str(approval_id)
                    self._save(records)
                    return self._from_dict(item)
        return None

    def get(self, transfer_id: str) -> CrossRealmTransfer | None:
        with self._lock:
            for item in self._load():
                if isinstance(item, dict) and item.get("id") == transfer_id:
                    return self._from_dict(item)
        return None

    def get_by_approval(self, approval_id: str) -> CrossRealmTransfer | None:
        with self._lock:
            for item in self._load():
                if isinstance(item, dict) and item.get("approval_id") == approval_id:
                    return self._from_dict(item)
        return None

    def list(self, status: str | None = None) -> list[CrossRealmTransfer]:
        with self._lock:
            items = [
                parsed
                for raw in self._load()
                if (parsed := self._from_dict(raw)) is not None
            ]
        if status is not None:
            items = [item for item in items if item.status == status]
        return items

    def mark_approved(self, transfer_id: str) -> CrossRealmTransfer | None:
        with self._lock:
            records = self._load()
            for item in records:
                if isinstance(item, dict) and item.get("id") == transfer_id:
                    if item.get("status") != TRANSFER_PENDING:
                        return None
                    item["status"] = TRANSFER_APPROVED
                    item["decided_at"] = _now()
                    snapshot = self._from_dict(dict(item))
                    # Clear raw payload from staging once approved and handed off.
                    item["payload"] = ""
                    self._save(records)
                    return snapshot
        return None

    def mark_rejected(self, transfer_id: str, *, status: str = TRANSFER_REJECTED) -> CrossRealmTransfer | None:
        if status not in {TRANSFER_REJECTED, TRANSFER_EXPIRED}:
            status = TRANSFER_REJECTED
        with self._lock:
            records = self._load()
            for item in records:
                if isinstance(item, dict) and item.get("id") == transfer_id:
                    if item.get("status") != TRANSFER_PENDING:
                        return None
                    item["status"] = status
                    item["decided_at"] = _now()
                    item["payload"] = ""
                    item["preview"] = "[rejected and discarded]" if status == TRANSFER_REJECTED else "[expired and discarded]"
                    self._save(records)
                    return self._from_dict(item)
        return None
