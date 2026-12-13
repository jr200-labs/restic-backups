"""Storage usage reporting regression checks."""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from restic_backups import config
from restic_backups.generic import restic, s3, usage


def test_usage_formats_variable_units_and_signed_changes() -> None:
    assert usage.format_bytes(999) == "999 B"
    assert usage.format_bytes(1_250) == "1.25 kB"
    assert usage.format_bytes(2_000_000) == "2 MB"
    assert usage.format_change(-3_500_000_000) == "-3.5 GB"
    assert usage.format_change(0) == "0 B"


def test_s3_usage_sums_current_objects_across_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = Mock()
    paginate = client.get_paginator.return_value.paginate
    paginate.return_value = [
        {"Contents": [{"Size": 100}, {"Size": 12}]},
        {},
        {"Contents": [{"Size": 31}]},
    ]
    monkeypatch.setattr(s3, "client", lambda _: client)

    assert s3.usage_bytes({"bucket": "backups", "key_prefix": "/repo/"}, {}) == 143
    client.get_paginator.assert_called_once_with("list_objects_v2")
    paginate.assert_called_once_with(Bucket="backups", Prefix="repo/")


@pytest.mark.skipif(shutil.which("restic") is None, reason="restic is not installed")
def test_local_usage_reports_preview_and_measured_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "document"
    source.write_text("local backup fixture" * 100)
    config_file = tmp_path / "config.yaml"
    monkeypatch.setenv(config.CONFIG_ENV, str(config_file))
    monkeypatch.setenv("RESTIC_BACKUPS_SOPS", "0")
    monkeypatch.setenv("RESTIC_CACHE_DIR", str(tmp_path / "cache"))
    config_file.write_text(
        f"""
storage:
  - id: disk
    type: local
    path: {tmp_path}
restic-repositories:
  - id: first
    storage-id: disk
    enabled: true
    path: first
    password: test-password
  - id: second
    storage-id: disk
    enabled: true
    path: second
    password: test-password
jobs:
  - job-id: documents
    type: files
    restic-repository-ids: [first, second]
    source:
      paths: [{source}]
  - job-id: other
    type: files
    restic-repository-ids: [first]
    source:
      paths: [{source}]
"""
    )
    _, storage, repositories, jobs = config.load_validated()
    for item in repositories.values():
        assert restic.repository_command(item, storage["disk"], ["init"]) == 0

    def disk_bytes(repo_id: str) -> int:
        return sum(
            path.stat().st_size
            for path in (tmp_path / repo_id).rglob("*")
            if path.is_file()
        )

    def cli(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", "-m", "restic_backups.cli", *args],
            check=True,
            capture_output=True,
            text=True,
        )

    before = {repo_id: disk_bytes(repo_id) for repo_id in repositories}
    report = cli("generic", "repository", "usage").stdout
    for repo_id, size in before.items():
        assert repo_id in report
        assert usage.format_bytes(size) in report
    assert "Total" in report
    assert usage.format_bytes(sum(before.values())) in report

    job_args = (
        "job",
        "run",
        "documents",
        "--repository",
        "first",
        "--repository",
        "second",
    )
    messages = cli(*job_args, "--dry-run").stderr.splitlines()
    for repo_id, size in before.items():
        assert any(
            f"documents: {repo_id}: storage before: {usage.format_bytes(size)}"
            in message
            for message in messages
        )
        assert any(
            f"documents: {repo_id}: projected storage after:" in message
            and "estimated change: +" in message
            for message in messages
        )
        assert disk_bytes(repo_id) == size

    output = cli(*job_args).stderr
    for repo_id, size in before.items():
        after = disk_bytes(repo_id)
        assert after > size
        assert (
            f"documents: {repo_id}: storage after: {usage.format_bytes(after)}"
            f" | net change: {usage.format_change(after - size)}" in output
        )

    snapshots = json.loads(
        restic.command_output(
            "documents", ["snapshots", "--json"], storage, repositories, jobs, "first"
        )
    )
    snapshot_id = snapshots[0]["id"][:8]
    report = cli(
        "generic",
        "snapshot",
        "usage",
        "documents",
        snapshot_id,
        "--repository",
        "first",
    ).stdout
    assert "Restore size" in report
    assert usage.format_bytes(source.stat().st_size) in report
    assert "Referenced stored data" in report

    report = cli("job", "status", "documents").stdout
    assert "Stored size" in report
    for repo_id in repositories:
        assert usage.format_bytes(disk_bytes(repo_id)) in report

    cli("job", "run", "documents", "--repository", "first")
    cli("job", "run", "other", "--repository", "first")
    _, snapshots = restic.tagged_snapshots(
        "documents", storage, repositories, jobs, "first"
    )
    assert len(snapshots) == 2
    _, other_snapshots = restic.tagged_snapshots(
        "other", storage, repositories, jobs, "first"
    )
    other_id = other_snapshots[0]["short_id"]

    report = cli("job", "usage", "documents", "--repository", "first").stdout
    assert "documents / first" in report
    assert "documents / second" not in report
    assert other_id not in report
    assert "Added at backup" in report
    for snapshot in snapshots:
        assert snapshot["short_id"] in report
        assert usage.format_bytes(snapshot["summary"]["data_added_packed"]) in report
    total = restic.stats_size(
        "documents",
        "raw-data",
        ["--tag", "documents"],
        storage,
        repositories,
        jobs,
        "first",
    )
    each = [
        restic.stats_size(
            "documents",
            "raw-data",
            [snapshot["id"]],
            storage,
            repositories,
            jobs,
            "first",
        )
        for snapshot in snapshots
    ]
    assert total < sum(each)
    assert any(
        "Job total" in line and usage.format_bytes(total) in line
        for line in report.splitlines()
    )

    report = cli("job", "usage").stdout
    assert "documents / first" in report
    assert "documents / second" in report
    assert "other / first" in report
    assert other_id in report
