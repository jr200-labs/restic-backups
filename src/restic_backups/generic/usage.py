"""Read and format repository storage usage."""

from __future__ import annotations

import logging
from typing import Any

from .. import config
from ..errors import BackupError
from . import local, s3

logger = logging.getLogger(__name__)


def measure(restic_repository: dict[str, Any], storage: dict[str, Any]) -> int | None:
    """Return a byte count, or log an unavailable measurement without failing a job."""
    backend = local if storage["type"] == "local" else s3
    try:
        config.ensure_repository_ready(restic_repository, storage)
        return backend.usage_bytes(restic_repository, storage)
    except (BackupError, config.ConfigError, OSError) as exc:
        logger.warning(
            "%s: storage usage unavailable: %s", restic_repository["id"], exc
        )
        return None


def format_bytes(size: int | None) -> str:
    if size is None:
        return "unavailable"
    if size < 1_000:
        return f"{size} B"
    scaled, unit = float(size), "B"
    for next_unit in ("kB", "MB", "GB", "TB", "PB", "EB"):
        if round(scaled, 2) < 1_000:
            break
        scaled /= 1_000
        unit = next_unit
    amount = f"{scaled:.2f}".rstrip("0").rstrip(".")
    return f"{amount} {unit}"


def format_change(size: int | None) -> str:
    if size is None or size == 0:
        return format_bytes(size)
    return ("+" if size > 0 else "-") + format_bytes(abs(size))
