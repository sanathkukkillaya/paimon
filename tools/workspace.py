"""Policy-gated read-only local workspace & notes search and file reader tools.

Security invariants:
- Strictly READ_ONLY; never writes or modifies files.
- Fail-closed path scoping: only resolves paths inside explicitly allowed roots
  (the active realm's notes directory plus any configured PAIMON_WORKSPACE_PATHS).
- Path-traversal-safe: normalizes with Path.resolve(), enforces is_relative_to(root),
  rejects NUL bytes, Windows alternate data streams, and symlink/junction escapes.
- Secret/runtime-safe: refuses reading `.env*` (except `.env.example`), key/cert files,
  `.git/`, `venv/`, `node_modules/`, `.agent-reviews/`, and Paimon runtime ledger/approval/
  audit/proposal/memory JSON files even if a user configures a broad workspace root.
"""
from __future__ import annotations

import fnmatch
import os
from pathlib import Path
from typing import Iterable

from core import config
from core.memory import Memory
from tools import register

_memory: Memory | None = None
_explicit_roots: tuple[Path, ...] | None = None

_MAX_FILE_BYTES = 512 * 1024
_MAX_OUTPUT_CHARS = 10_000
_MAX_READ_LINES = 400
_MAX_SEARCH_RESULTS = 50
_MAX_LIST_RESULTS = 100

_BLOCKED_DIRS = frozenset({
    ".git",
    ".hg",
    ".svn",
    "venv",
    ".venv",
    "node_modules",
    "__pycache__",
    ".agent-reviews",
})

_BLOCKED_EXACT_NAMES = frozenset({
    "approvals.json",
    "audit.jsonl",
    "celestia-ledger.json",
    "ledger.json",
    "fact_proposals.json",
    "skill_proposals.json",
    "facts.json",
    "history.json",
    "reminders.json",
    "credentials.json",
    "secrets.json",
    "secrets.yaml",
    "secrets.yml",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "voice_device.json",
})

_BLOCKED_SUFFIXES = frozenset({
    ".pem",
    ".key",
    ".pfx",
    ".p12",
    ".kdbx",
})


def set_memory(memory: Memory | None) -> None:
    global _memory
    _memory = memory


def set_workspace_roots(roots: Iterable[str | Path] | None) -> None:
    """Explicitly override allowed workspace roots (intended for tests or host setup)."""
    global _explicit_roots
    if roots is None:
        _explicit_roots = None
        return
    resolved: list[Path] = []
    seen: set[Path] = set()
    for item in roots:
        raw = str(item or "").strip()
        if not raw:
            continue
        p = Path(raw).expanduser().resolve(strict=False)
        if p not in seen:
            seen.add(p)
            resolved.append(p)
    _explicit_roots = tuple(resolved)


def get_notes_dir() -> Path:
    env_notes = os.getenv("PAIMON_NOTES_DIR", "").strip()
    if env_notes:
        candidate = Path(env_notes).expanduser()
        if not candidate.is_absolute():
            candidate = config.ROOT / candidate
        return candidate.resolve(strict=False)
    if _memory is not None:
        return (_memory.dir / "notes").resolve(strict=False)
    return config.NOTES_DIR.resolve(strict=False)


def get_allowed_roots() -> tuple[Path, ...]:
    if _explicit_roots is not None:
        return _explicit_roots
    roots: list[Path] = [get_notes_dir()]
    seen: set[Path] = {roots[0]}
    raw_env = os.getenv("PAIMON_WORKSPACE_PATHS", "").strip()
    extra = config._parse_workspace_paths(raw_env) if raw_env else config.WORKSPACE_PATHS
    for root in extra:
        resolved = root.resolve(strict=False)
        if resolved not in seen:
            seen.add(resolved)
            roots.append(resolved)
    return tuple(roots)


def _has_unsafe_raw_syntax(raw_path: str) -> str | None:
    if "\x00" in raw_path:
        return "invalid NUL byte in path"
    # Reject Windows Alternate Data Streams (e.g. "note.txt:hidden" or "C:\dir\file.txt:stream")
    tail = raw_path[2:] if len(raw_path) >= 2 and raw_path[1] == ":" and raw_path[0].isalpha() else raw_path
    if ":" in tail:
        return "alternate data streams are not allowed"
    return None


def _is_blocked_name(name: str) -> bool:
    low = name.lower()
    if not low:
        return False
    if low.startswith(".env") and low != ".env.example":
        return True
    if low in _BLOCKED_EXACT_NAMES:
        return True
    if any(low.endswith(sfx) for sfx in _BLOCKED_SUFFIXES):
        return True
    return False


def _is_blocked_relpath(rel: Path, *, is_dir: bool = False) -> bool:
    parts = [p for p in rel.parts if p not in ("", ".")]
    dir_parts = parts if is_dir else parts[:-1]
    for part in dir_parts:
        if part.lower() in _BLOCKED_DIRS:
            return True
    # Protect data/realms/<other> if a user ever points workspace at repo root.
    low_parts = [p.lower() for p in parts]
    if len(low_parts) >= 2 and low_parts[0] == "data" and low_parts[1] == "realms":
        return True
    if not is_dir and parts and _is_blocked_name(parts[-1]):
        return True
    return False


def _match_root(resolved: Path, roots: tuple[Path, ...]) -> Path | None:
    # Prefer the deepest matching root so notes_dir under data/realms/<realm>/notes still matches.
    matches = [root for root in roots if resolved.is_relative_to(root)]
    if not matches:
        return None
    matches.sort(key=lambda r: len(r.parts), reverse=True)
    return matches[0]


def _resolve_scoped_path(
    raw_path: str,
    *,
    roots: tuple[Path, ...] | None = None,
    must_exist: bool = True,
) -> tuple[Path, Path]:
    """Return `(resolved_path, matched_root)` or raise PermissionError/FileNotFoundError/ValueError."""
    raw = str(raw_path or "").strip()
    if not raw:
        raise ValueError("path cannot be empty")
    unsafe = _has_unsafe_raw_syntax(raw)
    if unsafe:
        raise PermissionError(f"Access denied: {unsafe}.")

    active_roots = roots if roots is not None else get_allowed_roots()
    if not active_roots:
        raise PermissionError("Access denied: no workspace or notes roots are configured.")

    if raw.startswith(("\\\\", "//")):
        # Allow UNC only if an explicitly configured root uses the same UNC prefix.
        candidate_unc = Path(raw).resolve(strict=False)
        if _match_root(candidate_unc, active_roots) is None:
            raise PermissionError("Access denied: UNC network paths outside allowed roots are not allowed.")

    candidate_input = Path(raw).expanduser()
    if candidate_input.is_absolute():
        resolved = candidate_input.resolve(strict=False)
        matched_root = _match_root(resolved, active_roots)
        if matched_root is None:
            raise PermissionError("Access denied: path is outside allowed workspace/notes roots.")
        rel = resolved.relative_to(matched_root)
        if _is_blocked_relpath(rel, is_dir=resolved.is_dir()):
            raise PermissionError("Access denied: path points to a restricted or sensitive file.")
        if must_exist and not resolved.exists():
            raise FileNotFoundError(f"Path not found: {raw}")
        return resolved, matched_root

    # Relative path: check against each allowed root without ever falling back to cwd.
    in_scope_candidates: list[tuple[Path, Path]] = []
    escaped = False
    for root in active_roots:
        raw_candidate = root / candidate_input
        resolved = raw_candidate.resolve(strict=False)
        if not resolved.is_relative_to(root):
            if raw_candidate.exists() or raw_candidate.is_symlink():
                escaped = True
            continue
        in_scope_candidates.append((resolved, root))
        if resolved.exists():
            rel = resolved.relative_to(root)
            if _is_blocked_relpath(rel, is_dir=resolved.is_dir()):
                raise PermissionError("Access denied: path points to a restricted or sensitive file.")
            return resolved, root

    if escaped or not in_scope_candidates:
        raise PermissionError("Access denied: path escapes allowed workspace/notes roots.")

    first_resolved, first_root = in_scope_candidates[0]
    rel = first_resolved.relative_to(first_root)
    if _is_blocked_relpath(rel, is_dir=False):
        raise PermissionError("Access denied: path points to a restricted or sensitive file.")
    if must_exist:
        raise FileNotFoundError(f"Path not found in allowed workspace/notes roots: {raw}")
    return first_resolved, first_root


def _iter_scoped_files(
    target_dir: Path,
    root: Path,
    glob_pattern: str = "*",
) -> list[tuple[Path, str]]:
    results: list[tuple[Path, str]] = []
    pattern = str(glob_pattern or "*").strip() or "*"
    if not target_dir.is_dir():
        return results
    for current, dirnames, filenames in os.walk(target_dir, followlinks=False):
        cur_path = Path(current)
        # Prune blocked or escaping subdirectories in-place.
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if d.lower() in _BLOCKED_DIRS:
                continue
            sub_resolved = (cur_path / d).resolve(strict=False)
            if not sub_resolved.is_relative_to(root):
                continue
            rel_dir = sub_resolved.relative_to(root)
            if _is_blocked_relpath(rel_dir, is_dir=True):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            fpath = cur_path / fname
            if fpath.is_symlink():
                f_resolved = fpath.resolve(strict=False)
                if not f_resolved.is_relative_to(root):
                    continue
            else:
                f_resolved = fpath.resolve(strict=False)
            if not f_resolved.is_relative_to(root):
                continue
            rel = f_resolved.relative_to(root)
            if _is_blocked_relpath(rel, is_dir=False):
                continue
            rel_posix = rel.as_posix()
            if fnmatch.fnmatch(fname, pattern) or fnmatch.fnmatch(rel_posix, pattern):
                results.append((f_resolved, rel_posix))
    return results


def _is_binary_bytes(sample: bytes) -> bool:
    return b"\x00" in sample


def _display_label(rel_posix: str, root: Path, roots: tuple[Path, ...]) -> str:
    if len(roots) == 1:
        return rel_posix
    return f"{root.name}/{rel_posix}" if rel_posix else root.name


@register(
    "list_workspace_files",
    "List readable files in your scoped notes/workspace directories.",
    "path: optional str, glob: optional str, max_results: optional int",
)
def list_workspace_files(path: str = "", glob: str = "*", max_results: int = 50) -> str:
    roots = get_allowed_roots()
    limit = max(1, min(int(max_results or 50), _MAX_LIST_RESULTS))
    pattern = str(glob or "*").strip() or "*"

    targets: list[tuple[Path, Path]] = []
    if str(path or "").strip():
        try:
            resolved, root = _resolve_scoped_path(path, roots=roots, must_exist=True)
        except (PermissionError, FileNotFoundError, ValueError) as exc:
            return f"Error: {exc}"
        if resolved.is_file():
            rel = resolved.relative_to(root).as_posix()
            return _display_label(rel, root, roots)
        targets.append((resolved, root))
    else:
        for root in roots:
            if root.is_dir():
                targets.append((root, root))

    entries: list[str] = []
    for target_dir, root in targets:
        for _fpath, rel_posix in _iter_scoped_files(target_dir, root, pattern):
            entries.append(_display_label(rel_posix, root, roots))
            if len(entries) >= limit:
                break
        if len(entries) >= limit:
            break

    if not entries:
        return "No files found in scoped notes/workspace directories."
    header = f"Files ({len(entries)}" + ("+, capped" if len(entries) >= limit else "") + "):"
    return header + "\n" + "\n".join(f"- {e}" for e in entries)


@register(
    "search_workspace",
    "Search scoped local notes/workspace text files for a query string (read-only).",
    "query: str, path: optional str, glob: optional str, max_results: optional int",
)
def search_workspace(query: str, path: str = "", glob: str = "*", max_results: int = 20) -> str:
    needle = str(query or "").strip()
    if not needle:
        return "Error: Search query cannot be empty."
    needle_low = needle.lower()
    roots = get_allowed_roots()
    limit = max(1, min(int(max_results or 20), _MAX_SEARCH_RESULTS))
    pattern = str(glob or "*").strip() or "*"

    candidate_files: list[tuple[Path, str]] = []
    if str(path or "").strip():
        try:
            resolved, root = _resolve_scoped_path(path, roots=roots, must_exist=True)
        except (PermissionError, FileNotFoundError, ValueError) as exc:
            return f"Error: {exc}"
        if resolved.is_file():
            rel = resolved.relative_to(root).as_posix()
            candidate_files.append((resolved, _display_label(rel, root, roots)))
        else:
            for fpath, rel_posix in _iter_scoped_files(resolved, root, pattern):
                candidate_files.append((fpath, _display_label(rel_posix, root, roots)))
    else:
        for root in roots:
            if root.is_dir():
                for fpath, rel_posix in _iter_scoped_files(root, root, pattern):
                    candidate_files.append((fpath, _display_label(rel_posix, root, roots)))

    matches: list[str] = []
    total_chars = 0
    for fpath, label in candidate_files:
        try:
            size = fpath.stat().st_size
            if size > _MAX_FILE_BYTES:
                continue
            raw_bytes = fpath.read_bytes()
        except OSError:
            continue
        if _is_binary_bytes(raw_bytes[:8192]):
            continue
        text = raw_bytes.decode("utf-8", errors="replace")
        for line_no, line in enumerate(text.splitlines(), start=1):
            if needle_low in line.lower():
                snippet = line.strip()
                if len(snippet) > 180:
                    snippet = snippet[:177] + "..."
                entry = f"{label}:{line_no}: {snippet}"
                if total_chars + len(entry) + 1 > _MAX_OUTPUT_CHARS:
                    matches.append("... (output truncated)")
                    return "\n".join(matches)
                matches.append(entry)
                total_chars += len(entry) + 1
                if len(matches) >= limit:
                    return "\n".join(matches)

    if not matches:
        return f"No matches found for '{needle}' in scoped notes/workspace files."
    return "\n".join(matches)


@register(
    "read_workspace_file",
    "Read a line-numbered slice of a text file inside your scoped notes/workspace directories.",
    "path: str, start_line: optional int, max_lines: optional int",
)
def read_workspace_file(path: str, start_line: int = 1, max_lines: int = 200) -> str:
    roots = get_allowed_roots()
    try:
        resolved, root = _resolve_scoped_path(path, roots=roots, must_exist=True)
    except (PermissionError, FileNotFoundError, ValueError) as exc:
        return f"Error: {exc}"

    if resolved.is_dir():
        return "Error: Path is a directory; use list_workspace_files instead."

    try:
        size = resolved.stat().st_size
        if size > _MAX_FILE_BYTES:
            return f"Error: File is too large ({size} bytes; max {_MAX_FILE_BYTES} bytes)."
        raw_bytes = resolved.read_bytes()
    except OSError as exc:
        return f"Error reading file: {exc}"

    if _is_binary_bytes(raw_bytes[:8192]):
        return "Error: Binary files cannot be read as text."

    text = raw_bytes.decode("utf-8", errors="replace")
    lines = text.splitlines()
    total_lines = len(lines)
    start = max(1, int(start_line or 1))
    count = max(1, min(int(max_lines or 200), _MAX_READ_LINES))
    end = min(total_lines, start + count - 1)

    rel_label = _display_label(resolved.relative_to(root).as_posix(), root, roots)
    if total_lines == 0:
        return f"File: {rel_label} (empty file)"
    if start > total_lines:
        return f"File: {rel_label} ({total_lines} lines total; start_line {start} is past end of file)"

    body_lines: list[str] = []
    used_chars = 0
    truncated_by_chars = False
    actual_end = start - 1
    for idx in range(start, end + 1):
        formatted = f"{idx}: {lines[idx - 1]}"
        if used_chars + len(formatted) + 1 > _MAX_OUTPUT_CHARS:
            truncated_by_chars = True
            break
        body_lines.append(formatted)
        used_chars += len(formatted) + 1
        actual_end = idx

    footer = ""
    if actual_end < total_lines or truncated_by_chars:
        footer = f"\n... (showing lines {start}-{actual_end} of {total_lines})"
    return f"File: {rel_label} (lines {start}-{actual_end} of {total_lines})\n" + "\n".join(body_lines) + footer
