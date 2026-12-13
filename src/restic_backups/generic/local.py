"""Local restic repository operations."""

from __future__ import annotations

import os
import shutil
import stat
from typing import Any

from ..errors import BackupError
from . import repository


def is_initialized(restic_repository: dict[str, Any], storage: dict[str, Any]) -> bool:
    """Return whether the local repository has a Restic config file."""
    return (repository.local_path(restic_repository, storage) / "config").is_file()


def usage_bytes(restic_repository: dict[str, Any], storage: dict[str, Any]) -> int:
    """Sum file lengths under the repository without following internal symlinks."""
    pending = [str(repository.local_path(restic_repository, storage))]
    total = 0
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(entry.path)
                    elif stat.S_ISREG(info.st_mode):
                        total += info.st_size
        except FileNotFoundError:
            continue
    return total


def delete_repository(
    restic_repository: dict[str, Any], storage: dict[str, Any]
) -> int:
    """Permanently delete a local restic repository directory."""
    path = repository.local_path(restic_repository, storage)
    if path.is_symlink() or not path.is_dir():
        raise BackupError(f"local restic repository does not exist: {path}")
    entries = sum(1 for _ in path.rglob("*"))
    shutil.rmtree(path)
    return entries
