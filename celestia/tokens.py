"""Realm-scoped per-device revocable bearer token store for Celestia/Paimon.

Tokens are generated as high-entropy URL-safe secrets and returned once at
issuance time. Only a random per-token salt and SHA-256 hash are persisted.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import secrets
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4


TOKEN_PREFIX = "pmn_"
PAIRING_CODE_PREFIX = "pair_"
MAX_LABEL_LENGTH = 80


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _now() -> str:
    return _utcnow().isoformat(timespec="seconds")


def _parse_iso(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _hash_token(salt: str, raw_token: str) -> str:
    payload = f"{salt}:{raw_token}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _validate_label(label: str) -> str:
    cleaned = str(label or "").strip()
    if not cleaned:
        raise ValueError("device label is required")
    if len(cleaned) > MAX_LABEL_LENGTH:
        raise ValueError(f"device label must be at most {MAX_LABEL_LENGTH} characters")
    if any(ord(ch) < 32 for ch in cleaned):
        raise ValueError("device label cannot contain control characters")
    return cleaned


@dataclass(frozen=True)
class PairingCodeRecord:
    id: str
    label: str
    salt: str
    code_hash: str
    created_at: str
    expires_at: str
    expiry_days: float | None = None
    used_at: str | None = None

    def to_public_dict(self, *, at: datetime | None = None) -> dict:
        expired = _is_pair_code_expired(self, at=at)
        used = self.used_at is not None
        return {
            "id": self.id,
            "label": self.label,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "expiry_days": self.expiry_days,
            "used_at": self.used_at,
            "expired": expired,
            "used": used,
            "active": (not used) and (not expired),
        }


@dataclass(frozen=True)
class IssuedPairingCode:
    record: PairingCodeRecord
    code: str


def _is_pair_code_expired(record: PairingCodeRecord, *, at: datetime | None = None) -> bool:
    try:
        expires_at = _parse_iso(record.expires_at)
    except (TypeError, ValueError):
        return True
    if expires_at is None:
        return True
    return (at or _utcnow()) >= expires_at


def _pairing_code_from_dict(raw: object) -> PairingCodeRecord | None:
    if not isinstance(raw, dict):
        return None
    try:
        return PairingCodeRecord(
            id=str(raw["id"]),
            label=str(raw["label"]),
            salt=str(raw["salt"]),
            code_hash=str(raw["code_hash"]),
            created_at=str(raw["created_at"]),
            expires_at=str(raw["expires_at"]),
            expiry_days=float(raw["expiry_days"]) if raw.get("expiry_days") is not None else None,
            used_at=str(raw["used_at"]) if raw.get("used_at") is not None else None,
        )
    except (KeyError, TypeError, ValueError):
        return None


class FilePairingCodeStore:
    """Thread-safe short-lived one-time pairing code store scoped to a realm."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.RLock()

    def _load(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return []
        return data if isinstance(data, list) else []

    def _save(self, records: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f"{self.path.name}.{uuid4().hex[:8]}.tmp")
        tmp.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def create(
        self,
        label: str = "Paired device",
        *,
        ttl_seconds: float = 300.0,
        expiry_days: float | None = 90.0,
    ) -> IssuedPairingCode:
        clean_label = _validate_label(label)
        try:
            ttl = float(ttl_seconds)
        except (TypeError, ValueError) as exc:
            raise ValueError("ttl_seconds must be a positive finite number") from exc
        if not math.isfinite(ttl) or ttl <= 0 or ttl > 3600:
            raise ValueError("ttl_seconds must be between 1 and 3600")
        if expiry_days is not None:
            try:
                days = float(expiry_days)
            except (TypeError, ValueError) as exc:
                raise ValueError("expiry_days must be a positive finite number") from exc
            if not math.isfinite(days) or days <= 0:
                raise ValueError("expiry_days must be a positive finite number")
            clean_expiry_days: float | None = days
        else:
            clean_expiry_days = None

        now = _utcnow()
        expires_at = (now + timedelta(seconds=ttl)).isoformat(timespec="seconds")
        raw_code = f"{PAIRING_CODE_PREFIX}{secrets.token_urlsafe(18)}"
        salt = secrets.token_hex(16)
        code_hash = _hash_token(salt, raw_code)
        record = PairingCodeRecord(
            id=uuid4().hex[:12],
            label=clean_label,
            salt=salt,
            code_hash=code_hash,
            created_at=now.isoformat(timespec="seconds"),
            expires_at=expires_at,
            expiry_days=clean_expiry_days,
            used_at=None,
        )
        with self._lock:
            records = [
                raw
                for raw in self._load()
                if (parsed := _pairing_code_from_dict(raw)) is not None
                and parsed.used_at is None
                and not _is_pair_code_expired(parsed, at=now)
            ]
            records.append(asdict(record))
            self._save(records)
        return IssuedPairingCode(record=record, code=raw_code)

    def consume(self, raw_code: str, *, at: datetime | None = None) -> PairingCodeRecord | None:
        candidate = str(raw_code or "").strip()
        if not candidate:
            return None
        check_at = at or _utcnow()
        with self._lock:
            records = self._load()
            matched_index: int | None = None
            for idx, raw in enumerate(records):
                if not isinstance(raw, dict):
                    continue
                salt = str(raw.get("salt") or "")
                expected_hash = str(raw.get("code_hash") or "")
                if not salt or not expected_hash:
                    continue
                if hmac.compare_digest(_hash_token(salt, candidate), expected_hash):
                    matched_index = idx
            if matched_index is None:
                return None
            record = _pairing_code_from_dict(records[matched_index])
            if record is None or record.used_at is not None or _is_pair_code_expired(record, at=check_at):
                return None
            records[matched_index]["used_at"] = check_at.astimezone(timezone.utc).isoformat(timespec="seconds")
            self._save(records)
            return _pairing_code_from_dict(records[matched_index])


@dataclass(frozen=True)
class DeviceTokenRecord:
    id: str
    label: str
    salt: str
    token_hash: str
    created_at: str
    last_used_at: str | None = None
    expires_at: str | None = None
    revoked_at: str | None = None

    def to_public_dict(self, *, at: datetime | None = None) -> dict:
        expired = _is_expired(self, at=at)
        revoked = self.revoked_at is not None
        return {
            "id": self.id,
            "label": self.label,
            "created_at": self.created_at,
            "last_used_at": self.last_used_at,
            "expires_at": self.expires_at,
            "revoked_at": self.revoked_at,
            "expired": expired,
            "revoked": revoked,
            "active": (not revoked) and (not expired),
        }


@dataclass(frozen=True)
class IssuedDeviceToken:
    record: DeviceTokenRecord
    token: str


def _is_expired(record: DeviceTokenRecord, *, at: datetime | None = None) -> bool:
    if record.expires_at is None:
        return False
    try:
        expires_at = _parse_iso(record.expires_at)
    except (TypeError, ValueError):
        return True
    if expires_at is None:
        return False
    return (at or _utcnow()) >= expires_at


def _record_from_dict(raw: object) -> DeviceTokenRecord | None:
    if not isinstance(raw, dict):
        return None
    try:
        return DeviceTokenRecord(
            id=str(raw["id"]),
            label=str(raw["label"]),
            salt=str(raw["salt"]),
            token_hash=str(raw["token_hash"]),
            created_at=str(raw["created_at"]),
            last_used_at=str(raw["last_used_at"]) if raw.get("last_used_at") is not None else None,
            expires_at=str(raw["expires_at"]) if raw.get("expires_at") is not None else None,
            revoked_at=str(raw["revoked_at"]) if raw.get("revoked_at") is not None else None,
        )
    except KeyError:
        return None


class FileTokenStore:
    """Thread-safe JSON-backed per-device token store scoped to a single realm."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.RLock()

    def _load(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return []
        return data if isinstance(data, list) else []

    def _save(self, records: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f"{self.path.name}.{uuid4().hex[:8]}.tmp")
        tmp.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def issue(
        self,
        label: str,
        *,
        expiry_seconds: float | None = None,
        expiry_days: float | None = None,
        expires_at: str | None = None,
    ) -> IssuedDeviceToken:
        clean_label = _validate_label(label)
        specified = sum(x is not None for x in (expiry_seconds, expiry_days, expires_at))
        if specified > 1:
            raise ValueError("specify at most one of expiry_seconds, expiry_days, or expires_at")

        now = _utcnow()
        computed_expires_at: str | None = None
        if expiry_seconds is not None:
            try:
                seconds = float(expiry_seconds)
            except (TypeError, ValueError) as exc:
                raise ValueError("expiry_seconds must be a positive finite number") from exc
            if not math.isfinite(seconds) or seconds <= 0:
                raise ValueError("expiry_seconds must be a positive finite number")
            computed_expires_at = (now + timedelta(seconds=seconds)).isoformat(timespec="seconds")
        elif expiry_days is not None:
            try:
                days = float(expiry_days)
            except (TypeError, ValueError) as exc:
                raise ValueError("expiry_days must be a positive finite number") from exc
            if not math.isfinite(days) or days <= 0:
                raise ValueError("expiry_days must be a positive finite number")
            computed_expires_at = (now + timedelta(days=days)).isoformat(timespec="seconds")
        elif expires_at is not None:
            try:
                parsed = _parse_iso(expires_at)
            except ValueError as exc:
                raise ValueError("expires_at must be a valid ISO-8601 timestamp") from exc
            if parsed is None or parsed <= now:
                raise ValueError("expires_at must be in the future")
            computed_expires_at = parsed.isoformat(timespec="seconds")

        raw_token = f"{TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
        salt = secrets.token_hex(16)
        token_hash = _hash_token(salt, raw_token)
        record = DeviceTokenRecord(
            id=uuid4().hex[:12],
            label=clean_label,
            salt=salt,
            token_hash=token_hash,
            created_at=now.isoformat(timespec="seconds"),
            last_used_at=None,
            expires_at=computed_expires_at,
            revoked_at=None,
        )
        with self._lock:
            records = self._load()
            records.append(asdict(record))
            self._save(records)
        return IssuedDeviceToken(record=record, token=raw_token)

    def verify(self, raw_token: str, *, at: datetime | None = None) -> DeviceTokenRecord | None:
        candidate = str(raw_token or "").strip()
        if not candidate:
            return None
        with self._lock:
            records = self._load()
            matched_index: int | None = None
            for idx, raw in enumerate(records):
                if not isinstance(raw, dict):
                    continue
                salt = str(raw.get("salt") or "")
                expected_hash = str(raw.get("token_hash") or "")
                if not salt or not expected_hash:
                    continue
                actual_hash = _hash_token(salt, candidate)
                if hmac.compare_digest(actual_hash, expected_hash):
                    matched_index = idx
            if matched_index is None:
                return None
            record = _record_from_dict(records[matched_index])
            if record is None:
                return None
            if record.revoked_at is not None or _is_expired(record, at=at):
                return None
            check_time = (at or _utcnow()).astimezone(timezone.utc).isoformat(timespec="seconds")
            records[matched_index]["last_used_at"] = check_time
            self._save(records)
            return _record_from_dict(records[matched_index])

    def list(
        self,
        *,
        include_revoked: bool = True,
        status: str | None = None,
        at: datetime | None = None,
    ) -> list[DeviceTokenRecord]:
        normalized_status = str(status).strip().lower() if status is not None else None
        if normalized_status not in {None, "all", "active", "revoked", "expired"}:
            raise ValueError("status must be one of: active, revoked, expired, all")

        with self._lock:
            records = [
                rec
                for raw in self._load()
                if (rec := _record_from_dict(raw)) is not None
            ]

        if normalized_status is None and not include_revoked:
            return [rec for rec in records if rec.revoked_at is None]
        if normalized_status in {None, "all"}:
            return records
        if normalized_status == "revoked":
            return [rec for rec in records if rec.revoked_at is not None]
        if normalized_status == "expired":
            return [rec for rec in records if rec.revoked_at is None and _is_expired(rec, at=at)]
        return [rec for rec in records if rec.revoked_at is None and not _is_expired(rec, at=at)]

    def get(self, token_id: str) -> DeviceTokenRecord | None:
        clean_id = str(token_id or "").strip()
        if not clean_id:
            return None
        with self._lock:
            for raw in self._load():
                if isinstance(raw, dict) and raw.get("id") == clean_id:
                    return _record_from_dict(raw)
        return None

    def has_active_tokens(self, *, at: datetime | None = None) -> bool:
        return bool(self.list(status="active", at=at))

    def revoke(self, token_id: str) -> tuple[bool, DeviceTokenRecord | None, str]:
        clean_id = str(token_id or "").strip()
        if not clean_id:
            return False, None, "Device token id is required."
        with self._lock:
            records = self._load()
            for idx, raw in enumerate(records):
                if not isinstance(raw, dict) or raw.get("id") != clean_id:
                    continue
                existing = _record_from_dict(raw)
                if existing is None:
                    return False, None, f"Invalid device token record: {clean_id}"
                if existing.revoked_at is not None:
                    return False, existing, f"Device token {clean_id} is already revoked."
                records[idx]["revoked_at"] = _now()
                self._save(records)
                updated = _record_from_dict(records[idx])
                return True, updated, f"Device token {clean_id} revoked."
        return False, None, f"No device token found for id: {clean_id}"
