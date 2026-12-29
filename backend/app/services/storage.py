"""Per-user isolated file storage with path-traversal protection and immutable originals."""

from __future__ import annotations

import os
import re
import shutil
import stat
from pathlib import Path

from app.config import get_settings

_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


def _validate_id(value: str, label: str) -> str:
    if not _SAFE_ID_RE.match(value):
        raise ValueError(f"Invalid {label}")
    return value


def _ensure_within_base(base: Path, target: Path) -> Path:
    resolved_base = base.resolve()
    resolved_target = target.resolve()
    try:
        resolved_target.relative_to(resolved_base)
    except ValueError as exc:
        raise PermissionError("Path traversal attempt blocked") from exc
    return resolved_target


def get_user_root(owner_id: str) -> Path:
    settings = get_settings()
    safe_owner = _validate_id(owner_id, "owner_id")
    root = _ensure_within_base(settings.storage_path, settings.storage_path / "users" / safe_owner)
    root.mkdir(parents=True, exist_ok=True)
    return root


def get_dataset_dir(owner_id: str, dataset_id: str) -> Path:
    user_root = get_user_root(owner_id)
    safe_ds = _validate_id(dataset_id, "dataset_id")
    ds_dir = _ensure_within_base(user_root, user_root / "datasets" / safe_ds)
    ds_dir.mkdir(parents=True, exist_ok=True)
    return ds_dir


def save_original_file(owner_id: str, dataset_id: str, ext: str, content: bytes) -> Path:
    """Save the immutable original upload inside the user's isolated directory."""
    ds_dir = get_dataset_dir(owner_id, dataset_id)
    originals_dir = ds_dir / "original"
    originals_dir.mkdir(parents=True, exist_ok=True)
    clean_ext = ext if ext.startswith(".") else f".{ext}"
    target = _ensure_within_base(ds_dir, originals_dir / f"source{clean_ext.lower()}")
    target.write_bytes(content)
    # Mark read-only so application code cannot accidentally overwrite the original
    try:
        os.chmod(target, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    except OSError:
        pass
    return target


def get_version_parquet_path(owner_id: str, dataset_id: str, version_number: int) -> Path:
    ds_dir = get_dataset_dir(owner_id, dataset_id)
    versions_dir = ds_dir / "versions"
    versions_dir.mkdir(parents=True, exist_ok=True)
    return _ensure_within_base(ds_dir, versions_dir / f"v{int(version_number)}.parquet")


def get_report_path(owner_id: str, report_id: str, ext: str) -> Path:
    user_root = get_user_root(owner_id)
    reports_dir = user_root / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    safe_rep = _validate_id(report_id, "report_id")
    clean_ext = ext if ext.startswith(".") else f".{ext}"
    return _ensure_within_base(user_root, reports_dir / f"{safe_rep}{clean_ext.lower()}")


def delete_dataset_files(owner_id: str, dataset_id: str) -> None:
    ds_dir = get_dataset_dir(owner_id, dataset_id)
    if not ds_dir.exists():
        return

    def _on_rm_error(func, path, _exc):
        try:
            os.chmod(path, stat.S_IWUSR | stat.S_IRUSR)
            func(path)
        except OSError:
            pass

    shutil.rmtree(ds_dir, onerror=_on_rm_error)


def delete_file_if_exists(path_str: str | None) -> None:
    if not path_str:
        return
    settings = get_settings()
    target = Path(path_str)
    if not target.exists():
        return
    try:
        _ensure_within_base(settings.storage_path, target)
    except PermissionError:
        return
    try:
        os.chmod(target, stat.S_IWUSR | stat.S_IRUSR)
    except OSError:
        pass
    target.unlink(missing_ok=True)
