"""Stage 1+ inert skill-proposal store and trusted host-only installer.

Security invariants:
- Candidate skills remain inert JSON text outside the active `skills/` loader
  directory (`skill_proposals.json` under the realm's memory/data dir).
- Models may only propose declarative skill metadata (name, description,
  instructions, rationale) — never executable Python code.
- Only trusted host code (`decide`, `install_proposal`, `uninstall_proposal`)
  can approve, reject, install, or roll back a skill proposal.
- Installed skill modules contain ONLY deterministic string literals serialized
  via `repr(...)` and `SKILL_TOOLS = []`, never model-authored Python code.
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from core import config, skills

VALID_PROPOSAL_STATUSES = ("pending", "approved", "installed", "rejected", "uninstalled")
_SKILL_SLUG_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$")
_RESERVED_SLUGS = frozenset({"__init__", "briefing"})
_MANAGED_HEADER = "# PAIMON_MANAGED_DECLARATIVE_SKILL"


def validate_skill_slug(name: str) -> str:
    raw = str(name or "").strip()
    if not raw:
        raise ValueError("skill name cannot be empty")
    if "/" in raw or "\\" in raw or ".." in raw:
        raise ValueError("skill name cannot contain path separators or '..'")
    if raw.startswith("_") or raw.lower() in _RESERVED_SLUGS:
        raise ValueError(f"skill name '{raw}' is reserved")
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", raw).strip("_-").lower()
    if not slug or not _SKILL_SLUG_RE.fullmatch(slug):
        raise ValueError("skill name must contain alphanumeric characters (1-48 chars)")
    if slug.startswith("_") or slug in _RESERVED_SLUGS:
        raise ValueError(f"skill name '{slug}' is reserved")
    return slug


class SkillProposalStore:
    """Durable, realm-local inert skill proposal store."""

    def __init__(self, proposals_path: str | Path, skills_dir: str | Path | None = None):
        self.path = Path(proposals_path)
        self.skills_dir = Path(skills_dir) if skills_dir is not None else skills.DEFAULT_SKILLS_DIR
        self._lock = threading.RLock()

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def _load(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return []

    def _save(self, records: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def list(self, status: str | None = None) -> list[dict]:
        with self._lock:
            records = self._load()
        if status is None:
            return records
        return [row for row in records if row.get("status") == status]

    def get(self, proposal_id: str) -> dict | None:
        pid = str(proposal_id or "").strip()
        with self._lock:
            for row in self._load():
                if row.get("id") == pid:
                    return dict(row)
        return None

    def propose(
        self,
        name: str,
        description: str,
        instructions: str,
        *,
        rationale: str = "",
        source: str = "assistant_tool",
    ) -> dict:
        clean_name = " ".join(str(name or "").strip().split())
        if not clean_name or len(clean_name) > 64:
            raise ValueError("skill name must be 1-64 characters")
        slug = validate_skill_slug(clean_name)

        clean_desc = " ".join(str(description or "").strip().split())
        if not clean_desc or len(clean_desc) > 300:
            raise ValueError("skill description must be 1-300 characters")

        clean_instr = str(instructions or "").strip()
        if not clean_instr or len(clean_instr) > 4000:
            raise ValueError("skill instructions must be 1-4000 characters")

        clean_rationale = str(rationale or "").strip()[:500]

        with self._lock:
            records = self._load()
            for row in records:
                if (
                    row.get("status") == "pending"
                    and row.get("slug") == slug
                    and row.get("description") == clean_desc
                    and row.get("instructions") == clean_instr
                ):
                    return dict(row)

            proposal = {
                "id": uuid4().hex[:12],
                "slug": slug,
                "name": clean_name,
                "description": clean_desc,
                "instructions": clean_instr,
                "rationale": clean_rationale,
                "status": "pending",
                "source": str(source or "assistant_tool"),
                "proposed_at": self._now(),
                "decided_at": None,
                "installed_at": None,
                "installed_file": None,
            }
            records.append(proposal)
            self._save(records)
            return dict(proposal)

    def decide(
        self,
        proposal_id: str,
        *,
        approve: bool,
        install: bool = True,
        reload_skills: bool = False,
    ) -> tuple[bool, str, dict | None]:
        """Trusted host-only decision on a pending skill proposal."""
        pid = str(proposal_id or "").strip()
        with self._lock:
            records = self._load()
            target_idx = next((i for i, r in enumerate(records) if r.get("id") == pid), None)
            if target_idx is None:
                return False, f"No skill proposal found for id: {pid}", None
            row = records[target_idx]
            if row.get("status") != "pending":
                return False, f"Skill proposal {pid} is already {row.get('status', 'closed')}.", dict(row)

            row["decided_at"] = self._now()
            if not approve:
                row["status"] = "rejected"
                records[target_idx] = row
                self._save(records)
                return True, f"Skill proposal {pid} rejected: {row.get('name', pid)}", dict(row)

            row["status"] = "approved"
            records[target_idx] = row
            self._save(records)

        if install:
            return self.install_proposal(pid, reload_skills=reload_skills)
        return True, f"Skill proposal {pid} approved (not yet installed): {row.get('name', pid)}", self.get(pid)

    def _safe_skill_target(self, slug: str) -> Path:
        clean_slug = validate_skill_slug(slug)
        root = self.skills_dir.resolve(strict=False)
        target = (root / f"{clean_slug}.py").resolve(strict=False)
        if not target.is_relative_to(root):
            raise ValueError("skill install path escaped skills directory")
        return target

    @staticmethod
    def _render_declarative_module(proposal: dict) -> str:
        # Pure data constants rendered via repr() — zero model-authored Python statements.
        pid = str(proposal.get("id", ""))
        name = str(proposal.get("name", ""))
        desc = str(proposal.get("description", ""))
        instr = str(proposal.get("instructions", ""))
        return (
            f"{_MANAGED_HEADER}\n"
            f'"""User-approved declarative skill installed from proposal {pid}."""\n\n'
            f"SKILL_NAME = {repr(name)}\n"
            f"SKILL_DESCRIPTION = {repr(desc)}\n"
            f"SKILL_INSTRUCTIONS = {repr(instr)}\n"
            "SKILL_TOOLS = []\n"
        )

    def install_proposal(self, proposal_id: str, *, reload_skills: bool = False) -> tuple[bool, str, dict | None]:
        """Trusted host-only installation of an approved declarative skill."""
        pid = str(proposal_id or "").strip()
        with self._lock:
            records = self._load()
            target_idx = next((i for i, r in enumerate(records) if r.get("id") == pid), None)
            if target_idx is None:
                return False, f"No skill proposal found for id: {pid}", None
            row = records[target_idx]
            if row.get("status") != "approved":
                return False, f"Skill proposal {pid} must be approved before install (status: {row.get('status')}).", dict(row)

            try:
                slug = validate_skill_slug(str(row.get("slug") or row.get("name") or ""))
                target = self._safe_skill_target(slug)
            except ValueError as exc:
                return False, f"Cannot install skill proposal {pid}: {exc}", dict(row)

            if target.exists():
                try:
                    existing_text = target.read_text(encoding="utf-8")
                except OSError as exc:
                    return False, f"Cannot inspect existing skill file {target.name}: {exc}", dict(row)
                if not existing_text.startswith(_MANAGED_HEADER):
                    return False, f"Refusing to overwrite non-managed skill file: {target.name}", dict(row)

            self.skills_dir.mkdir(parents=True, exist_ok=True)
            module_text = self._render_declarative_module(row)
            tmp = target.with_suffix(".py.tmp")
            tmp.write_text(module_text, encoding="utf-8")
            tmp.replace(target)

            row["slug"] = slug
            row["status"] = "installed"
            row["installed_at"] = self._now()
            row["installed_file"] = target.name
            records[target_idx] = row
            self._save(records)
            snapshot = dict(row)

        if reload_skills:
            skills.load_skills(skills_dir=self.skills_dir, force=True)
        return True, f"Skill proposal {pid} approved and installed as {target.name}.", snapshot

    def uninstall_proposal(self, proposal_id: str, *, reload_skills: bool = False) -> tuple[bool, str, dict | None]:
        """Trusted host-only rollback of an installed managed skill."""
        pid = str(proposal_id or "").strip()
        with self._lock:
            records = self._load()
            target_idx = next((i for i, r in enumerate(records) if r.get("id") == pid), None)
            if target_idx is None:
                return False, f"No skill proposal found for id: {pid}", None
            row = records[target_idx]
            if row.get("status") != "installed":
                return False, f"Skill proposal {pid} is not installed (status: {row.get('status')}).", dict(row)

            installed_file = str(row.get("installed_file") or "")
            if installed_file:
                root = self.skills_dir.resolve(strict=False)
                target = (root / installed_file).resolve(strict=False)
                if target.is_relative_to(root) and target.is_file():
                    try:
                        if target.read_text(encoding="utf-8").startswith(_MANAGED_HEADER):
                            target.unlink()
                    except OSError as exc:
                        return False, f"Could not remove {installed_file}: {exc}", dict(row)

            skill_name = str(row.get("name", ""))
            row["status"] = "uninstalled"
            row["installed_file"] = None
            records[target_idx] = row
            self._save(records)
            snapshot = dict(row)

        if reload_skills and skill_name:
            skills.unregister_skill(skill_name)
        return True, f"Skill '{skill_name}' uninstalled.", snapshot

    def list_installed_skills_metadata(self, *, active_skills: list[skills.Skill] | None = None) -> list[dict]:
        """Return combined metadata of active loaded skills and managed skill proposals."""
        managed_by_name = {
            str(r.get("name", "")): r
            for r in self.list(status="installed")
        }
        items: list[dict] = []
        seen: set[str] = set()
        for s in active_skills or []:
            seen.add(s.name)
            managed = managed_by_name.get(s.name)
            items.append({
                "name": s.name,
                "description": s.description,
                "instructions": s.instructions,
                "tools": list(s.tools),
                "managed_proposal_id": managed.get("id") if managed else None,
                "installed_file": managed.get("installed_file") if managed else None,
            })
        for name, row in managed_by_name.items():
            if name not in seen:
                items.append({
                    "name": name,
                    "description": str(row.get("description", "")),
                    "instructions": str(row.get("instructions", "")),
                    "tools": [],
                    "managed_proposal_id": row.get("id"),
                    "installed_file": row.get("installed_file"),
                })
        items.sort(key=lambda item: item["name"].lower())
        return items


def default_proposals_path(memory_dir: Path | None = None) -> Path:
    base = Path(memory_dir) if memory_dir is not None else config.DATA_DIR
    return base / "skill_proposals.json"
