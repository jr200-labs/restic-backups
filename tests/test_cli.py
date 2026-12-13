"""Small command-surface regression check."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import Mock, call, patch

import questionary
import typer
from click import unstyle
from click.testing import CliRunner as ClickCliRunner
from typer.testing import CliRunner

from restic_backups.cli import app, prepare_voice_memos
from restic_backups.cli import interactive_menu as root_menu
from restic_backups.generic.cli import (
    choose_dry_run,
    choose_repositories,
    copy_command,
    destroy_command,
    forget_command,
    init_command,
    probe_repository_initialization,
    repository_menu,
    restic_menu,
    run_args,
)
from restic_backups.jobs import cli as jobs_cli
from restic_backups.jobs.cli import choose_job
from restic_backups.voice_memos.cli import cli as voice_memos_cli
from restic_backups.voice_memos.cli import interactive_menu as voice_memos_menu


def choice_title(choice: questionary.Choice) -> str:
    title = choice.title
    return (
        "".join(part[1] for part in title) if isinstance(title, list) else title or ""
    )


class VoiceMemosCliTest(unittest.TestCase):
    def test_job_menus_follow_workflow_order_and_snapshots_return(self) -> None:
        prompt = Mock()
        prompt.unsafe_ask.side_effect = ["list", "status", "usage", "back"]
        with (
            patch("restic_backups.jobs.cli.select", return_value=prompt) as select,
            patch("restic_backups.jobs.cli.list_command") as list_jobs,
            patch("restic_backups.jobs.cli.status_command") as status,
            patch("restic_backups.jobs.cli.usage_menu") as usage_menu,
        ):
            jobs_cli.interactive_menu()
        top_values = [
            choice.value
            for choice in select.call_args.kwargs["choices"]
            if isinstance(choice, questionary.Choice)
        ]
        self.assertEqual(top_values[:3], ["select", "list", "status"])
        self.assertEqual(
            [
                choice_title(choice).split()[0]
                for choice in select.call_args.kwargs["choices"][:-1]
            ],
            ["Run", "List", "Status", "Usage", "Help", "Back"],
        )
        list_jobs.assert_called_once_with()
        status.assert_called_once_with(None)
        usage_menu.assert_called_once_with()
        self.assertEqual(select.call_count, 4)

        prompt.unsafe_ask.side_effect = [
            "status",
            "snapshots",
            "snapshot-usage",
            "usage",
            "data-dir",
            "back",
        ]
        jobs = {"github": {"type": "github-owner"}}
        with (
            patch("restic_backups.jobs.cli.select", return_value=prompt) as select,
            patch("restic_backups.jobs.cli.validated", return_value=({}, {}, {}, jobs)),
            patch("restic_backups.jobs.cli.status_command") as status,
            patch("restic_backups.jobs.cli.generic_cli.snapshots_command") as snapshots,
            patch(
                "restic_backups.jobs.cli.generic_cli.snapshot_usage_command"
            ) as snapshot_usage,
            patch("restic_backups.jobs.cli.data_dir_command") as data_dir,
            patch("restic_backups.jobs.cli.usage_command") as usage,
        ):
            jobs_cli.job_menu("github")

        first_values = [
            choice.value
            for choice in select.call_args_list[0].kwargs["choices"]
            if isinstance(choice, questionary.Choice)
        ]
        self.assertEqual(
            first_values[:4], ["run", "github-restore", "status", "snapshots"]
        )
        self.assertEqual(
            [
                choice_title(choice).split()[0]
                for choice in select.call_args_list[0].kwargs["choices"][:-1]
            ],
            [
                "Run",
                "Restore",
                "Status",
                "Snapshots",
                "Snapshot",
                "Usage",
                "Restic",
                "Data",
                "Help",
                "Back",
            ],
        )
        status.assert_called_once_with("github")
        snapshots.assert_called_once_with("github")
        snapshot_usage.assert_called_once_with("github")
        data_dir.assert_called_once_with("github")
        usage.assert_called_once_with("github")
        self.assertEqual(select.call_count, 6)

        prompt.unsafe_ask.side_effect = ["back"]
        with (
            patch("restic_backups.jobs.cli.select", return_value=prompt) as select,
            patch(
                "restic_backups.jobs.cli.validated",
                return_value=({}, {}, {}, {"memos": {"type": "voice-memos"}}),
            ),
        ):
            jobs_cli.job_menu("memos")

        voice_values = [
            choice.value
            for choice in select.call_args.kwargs["choices"]
            if isinstance(choice, questionary.Choice)
        ]
        self.assertEqual(
            voice_values[:7],
            [
                "run",
                "voice",
                "status",
                "snapshots",
                "snapshot-usage",
                "usage",
                "restic",
            ],
        )

    def test_voice_memos_uses_configured_summary_directory(self) -> None:
        from restic_backups.voice_memos import pipeline, workflow

        path = Path("/tmp/configured-summaries")
        jobs = {
            "memos": {
                "type": "voice-memos",
                "source": {"summaries-dir": str(path)},
            }
        }
        with (
            patch.dict("os.environ", {}, clear=True),
            patch("restic_backups.cli.validated", return_value=({}, {}, {}, jobs)),
            patch.object(pipeline, "SUMMARIES_DIR"),
            patch.object(workflow, "SUMMARIES_DIR"),
        ):
            prepare_voice_memos()
            self.assertEqual(pipeline.SUMMARIES_DIR, path)
            self.assertEqual(workflow.SUMMARIES_DIR, path)

    def test_voice_memos_resolves_configured_hugging_face_token(self) -> None:
        jobs: dict[str, Any] = {
            "memos": {
                "type": "voice-memos",
                "source": {
                    "summaries-dir": "/tmp/configured-summaries",
                    "authentication": {"hugging-face": {"token": "hf-configured"}},
                },
            }
        }
        with (
            patch.dict("os.environ", {}, clear=True),
            patch("restic_backups.cli.validated", return_value=({}, {}, {}, jobs)),
        ):
            prepare_voice_memos("diarize")
            self.assertEqual(os.environ["HF_TOKEN"], "hf-configured")

        jobs["memos"]["source"]["authentication"]["hugging-face"]["token"] = {
            "env": "MISSING_HF_TOKEN"
        }
        with (
            patch.dict("os.environ", {}, clear=True),
            patch("restic_backups.cli.validated", return_value=({}, {}, {}, jobs)),
        ):
            prepare_voice_memos("snapshots")
            self.assertNotIn("HF_TOKEN", os.environ)

    def test_dry_run_is_a_spacebar_checkbox(self) -> None:
        with patch("restic_backups.generic.cli.checkbox") as prompt:
            prompt.return_value.unsafe_ask.return_value = ["dry-run"]

            self.assertTrue(choose_dry_run("restic backup /data"))

        self.assertEqual(prompt.call_args.args[0], "Options:")
        self.assertEqual(prompt.call_args.kwargs["choices"][0].value, "dry-run")
        self.assertNotIn("required", prompt.call_args.kwargs)

    def test_escape_from_dry_run_goes_back(self) -> None:
        with patch("restic_backups.generic.cli.checkbox") as prompt:
            prompt.return_value.unsafe_ask.return_value = None
            with self.assertRaises(typer.Abort):
                choose_dry_run("restic backup /data")

    def test_backup_repositories_are_explicit_unchecked_choices(self) -> None:
        repositories = {
            "first": {"enabled": True},
            "second": {"enabled": True},
        }
        backups = {"documents": {"restic-repository-ids": ["first", "second"]}}
        with (
            patch("restic_backups.generic.cli.sys.stdin.isatty", return_value=True),
            patch("restic_backups.generic.cli.checkbox") as checkbox,
        ):
            checkbox.return_value.unsafe_ask.return_value = ["second"]
            selected = choose_repositories("documents", None, repositories, backups)

        self.assertEqual(selected, ["second"])
        choices = checkbox.call_args.kwargs["choices"][:-1]
        self.assertEqual([choice.value for choice in choices], ["first", "second"])
        self.assertTrue(all(choice.checked is False for choice in choices))

    def test_single_backup_repository_is_checked_by_default(self) -> None:
        repositories = {"only": {"enabled": True}}
        jobs = {"documents": {"restic-repository-ids": ["only"]}}
        with (
            patch("restic_backups.generic.cli.sys.stdin.isatty", return_value=True),
            patch("restic_backups.generic.cli.checkbox") as checkbox,
        ):
            checkbox.return_value.unsafe_ask.return_value = ["only"]
            selected = choose_repositories("documents", None, repositories, jobs)

        self.assertEqual(selected, ["only"])
        self.assertTrue(checkbox.call_args.kwargs["choices"][0].checked)

    def test_storage_disabled_repository_is_visible_but_unselectable(self) -> None:
        repositories = {
            "available": {"enabled": True},
            "offline": {"enabled": True, "_storage-enabled": False},
        }
        jobs = {"documents": {"restic-repository-ids": ["available", "offline"]}}
        with (
            patch("restic_backups.generic.cli.sys.stdin.isatty", return_value=True),
            patch("restic_backups.generic.cli.checkbox") as checkbox,
        ):
            checkbox.return_value.unsafe_ask.return_value = ["available"]
            selected = choose_repositories("documents", None, repositories, jobs)

        self.assertEqual(selected, ["available"])
        self.assertTrue(checkbox.call_args.kwargs["required"])
        choices = checkbox.call_args.kwargs["choices"][:-1]
        self.assertTrue(choices[0].checked)
        self.assertIn("─ Disabled repositories ─", choice_title(choices[1]))
        self.assertIn("offline", choice_title(choices[2]))
        self.assertIn("(storage disabled)", choice_title(choices[2]))
        self.assertEqual(set(choice_title(choices[3])), {"─"})

    def test_uninitialized_repository_is_visible_but_unselectable(self) -> None:
        repositories = {
            "ready": {"enabled": True},
            "new": {"enabled": True, "_initialized": False},
        }
        jobs = {"documents": {"restic-repository-ids": ["ready", "new"]}}
        with (
            patch("restic_backups.generic.cli.sys.stdin.isatty", return_value=True),
            patch("restic_backups.generic.cli.checkbox") as checkbox,
        ):
            checkbox.return_value.unsafe_ask.return_value = ["ready"]
            selected = choose_repositories("documents", None, repositories, jobs)

        self.assertEqual(selected, ["ready"])
        choices = checkbox.call_args.kwargs["choices"][:-1]
        self.assertIn("new", choice_title(choices[2]))
        self.assertIn("(not initialized)", choice_title(choices[2]))

    def test_repository_initialization_probe_marks_missing_config(self) -> None:
        storage = {"s3": {"type": "s3"}}
        repositories = {
            "ready": {"enabled": True, "storage-id": "s3"},
            "new": {"enabled": True, "storage-id": "s3"},
        }
        with patch(
            "restic_backups.generic.cli.s3.is_initialized",
            side_effect=[True, False],
        ):
            probe_repository_initialization(storage, repositories)

        self.assertTrue(repositories["ready"]["_initialized"])
        self.assertFalse(repositories["new"]["_initialized"])

    def test_job_without_available_repositories_is_visible_but_disabled(self) -> None:
        repositories = {
            "available": {"enabled": True},
            "offline": {"enabled": True, "_storage-enabled": False},
        }
        jobs = {
            "offline": {"type": "files", "restic-repository-ids": ["offline"]},
            "active": {
                "type": "files",
                "description": "Active job.\n",
                "restic-repository-ids": ["available"],
            },
        }
        with (
            patch("restic_backups.jobs.cli.sys.stdin.isatty", return_value=True),
            patch("restic_backups.jobs.cli.select") as select,
        ):
            select.return_value.unsafe_ask.return_value = "active"
            selected = choose_job(None, jobs, repositories)

        self.assertEqual(selected, "active")
        choices = select.call_args.kwargs["choices"]
        self.assertNotIn("\n", choice_title(choices[0]))
        self.assertTrue(choices[0].title[0][1].endswith("  "))
        self.assertIsInstance(choices[1], questionary.Separator)
        self.assertIn("─ Disabled jobs ─", choice_title(choices[1]))
        self.assertIsInstance(choices[2], questionary.Separator)
        self.assertTrue(choice_title(choices[2]).startswith("  offline"))
        self.assertIn("offline", choice_title(choices[2]))
        self.assertIn("no available repositories", choice_title(choices[2]))
        self.assertEqual(set(choice_title(choices[3])), {"─"})

    def test_backup_with_no_enabled_repositories_fails_before_prompt(self) -> None:
        repositories = {"disabled": {"enabled": False}}
        jobs = {"documents": {"restic-repository-ids": ["disabled"]}}
        with (
            patch("restic_backups.generic.cli.sys.stdin.isatty", return_value=True),
            patch("restic_backups.generic.cli.checkbox") as checkbox,
            self.assertRaises(typer.Exit) as raised,
        ):
            choose_repositories("documents", None, repositories, jobs)

        self.assertEqual(raised.exception.exit_code, 1)
        checkbox.assert_not_called()

    def test_root_and_generic_help_expose_subcommands(self) -> None:
        runner = CliRunner()
        root = runner.invoke(app, ["--help"])
        self.assertEqual(root.exit_code, 0, root.output)
        root_help = unstyle(root.output)
        self.assertIn("job", root_help)
        self.assertIn("generic", root_help)
        self.assertNotIn("github-repository  ", root_help)
        self.assertIn("voice-memos", root_help)
        self.assertIn("--verbose", root_help)

        generic = runner.invoke(app, ["generic", "--help"])
        self.assertEqual(generic.exit_code, 0, generic.output)
        generic_help = unstyle(generic.output)
        for command in ("repository", "snapshot", "restic"):
            self.assertIn(command, generic_help)
        for group, commands in {
            "repository": ("list", "init", "prime-cache", "prune", "destroy"),
            "snapshot": ("list", "forget"),
            "restic": ("run",),
        }.items():
            result = runner.invoke(app, ["generic", group, "--help"])
            self.assertEqual(result.exit_code, 0, result.output)
            help_text = unstyle(result.output)
            for command in commands:
                self.assertIn(command, help_text)

    def test_job_list_includes_every_job_type(self) -> None:
        jobs = {
            "documents": {
                "type": "files",
                "source": {"paths": ["/data"]},
                "restic-repository-ids": ["repo"],
            },
            "source-code": {
                "type": "github-repository",
                "source": {"repository-urls": ["git@github.com:example/repo.git"]},
                "restic-repository-ids": ["repo"],
            },
            "organization": {
                "type": "github-owner",
                "source": {"owner-url": "https://github.com/example"},
                "restic-repository-ids": ["repo"],
            },
            "memos": {
                "type": "voice-memos",
                "source": {},
                "restic-repository-ids": ["repo"],
            },
        }
        with patch(
            "restic_backups.jobs.cli.validated",
            return_value=({}, {}, {"repo": {"enabled": True}}, jobs),
        ):
            result = CliRunner().invoke(app, ["job", "list"])

        self.assertEqual(result.exit_code, 0, result.output)
        for value in (
            "documents",
            "source-co",
            "organizat",
            "memos",
            "github-re",
            "github-ow",
        ):
            self.assertIn(value, unstyle(result.output))

    def test_help_exposes_workflows(self) -> None:
        result = ClickCliRunner().invoke(voice_memos_cli, ["--help"])
        self.assertEqual(result.exit_code, 0, result.output)
        for command in ("transcribe", "diarize-parallel", "restore"):
            self.assertIn(command, result.output)

    def test_voice_memos_help_does_not_require_config(self) -> None:
        runner = CliRunner()
        for args in (["--help"], []):
            result = runner.invoke(app, ["voice-memos", *args])
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertIn("transcribe", result.output)

        root = runner.invoke(app, [])
        self.assertEqual(root.exit_code, 0, root.output)
        self.assertIn("generic", root.output)

    @patch("restic_backups.cli.jobs_cli.interactive_menu")
    @patch("restic_backups.cli.select")
    def test_root_menu_selects_described_workflow(self, select, jobs_menu) -> None:
        select.return_value.unsafe_ask.side_effect = ["jobs", "exit"]

        root_menu()

        choices = select.call_args.kwargs["choices"]
        self.assertIn("every configured job", choice_title(choices[0]))
        self.assertIn("destroy repositories", choice_title(choices[1]))
        title = choices[0].title
        self.assertIsInstance(title, list)
        assert isinstance(title, list)
        self.assertNotEqual(title[0][0], title[1][0])
        self.assertIsInstance(choices[-1], questionary.Separator)
        self.assertEqual(choices[-1].title, " ")
        jobs_menu.assert_called_once_with()

    def test_voice_memos_menu_describes_and_prints_command(self) -> None:
        with (
            patch.dict(
                "os.environ",
                {
                    "RESTIC_BACKUPS_CONFIG": "/tmp/config.sops.yaml",
                    "RESTIC_BACKUPS_SOPS": "1",
                },
            ),
            patch("restic_backups.voice_memos.cli.select") as select,
            patch("restic_backups.voice_memos.cli.checkbox") as checkbox,
            patch("restic_backups.voice_memos.cli.questionary.text") as arguments,
            patch("restic_backups.voice_memos.cli.click.echo") as echo,
            patch.object(voice_memos_cli, "main") as main,
        ):
            select.return_value.unsafe_ask.side_effect = ["status", "run"]
            checkbox.return_value.unsafe_ask.return_value = ["print"]
            arguments.return_value.unsafe_ask.return_value = ""

            voice_memos_menu()

        choices = select.call_args_list[0].kwargs["choices"]
        status_choice = next(choice for choice in choices if choice.value == "status")
        self.assertIn("Show total", choice_title(status_choice))
        output = "\n".join(str(item.args[0]) for item in echo.call_args_list)
        self.assertIn("Usage:", output)
        self.assertIn(
            f"uv run restic-backups --config {Path('/tmp/config.sops.yaml').resolve()} "
            "--sops voice-memos status",
            output,
        )
        main.assert_not_called()

    def test_voice_memos_status_returns_to_voice_menu(self) -> None:
        with (
            patch("restic_backups.voice_memos.cli.select") as select,
            patch("restic_backups.voice_memos.cli.checkbox") as checkbox,
            patch("restic_backups.voice_memos.cli.questionary.text") as arguments,
            patch.object(voice_memos_cli, "main") as main,
        ):
            select.return_value.unsafe_ask.side_effect = ["status", "run", "back"]
            checkbox.return_value.unsafe_ask.return_value = []
            arguments.return_value.unsafe_ask.return_value = ""

            voice_memos_menu()

        main.assert_called_once()
        self.assertEqual(select.call_count, 3)

    def test_voice_memos_dry_run_is_last_on_final_screen(self) -> None:
        with (
            patch("restic_backups.voice_memos.cli.select") as select,
            patch("restic_backups.voice_memos.cli.checkbox") as checkbox,
            patch("restic_backups.voice_memos.cli.questionary.text") as arguments,
            patch.object(voice_memos_cli, "main") as main,
        ):
            select.return_value.unsafe_ask.side_effect = ["prune-index", "run"]
            arguments.return_value.unsafe_ask.return_value = ""
            checkbox.return_value.unsafe_ask.return_value = ["dry-run"]

            voice_memos_menu()

        choices = checkbox.call_args.kwargs["choices"]
        self.assertEqual(choices[-2].value, "dry-run")
        self.assertEqual(main.call_args.kwargs["args"], ["prune-index", "--dry-run"])

    def test_voice_memos_selects_repository_before_final_screen(self) -> None:
        with (
            patch.dict("os.environ", {"RESTIC_BACKUPS_CONFIG": "/tmp/config.yaml"}),
            patch("restic_backups.voice_memos.cli.select") as select,
            patch("restic_backups.voice_memos.cli.checkbox") as checkbox,
            patch("restic_backups.voice_memos.cli.questionary.text") as arguments,
            patch(
                "restic_backups.voice_memos.cli.choose_repository",
                return_value="second",
            ) as choose_repository,
            patch("restic_backups.voice_memos.cli.click.echo") as echo,
        ):
            select.return_value.unsafe_ask.side_effect = ["snapshots", "run"]
            arguments.return_value.unsafe_ask.return_value = ""
            checkbox.return_value.unsafe_ask.return_value = ["print"]

            voice_memos_menu()

        choose_repository.assert_called_once_with()
        output = "\n".join(str(item.args[0]) for item in echo.call_args_list)
        self.assertIn("voice-memos snapshots --repository second", output)

    @patch("restic_backups.cli.generic_cli.print_typer_help")
    @patch("restic_backups.cli.select")
    def test_root_help_returns_to_root_menu(self, select, print_help) -> None:
        select.return_value.unsafe_ask.side_effect = ["help", "exit"]

        root_menu()

        print_help.assert_called_once_with(app, "restic-backups")

    @patch("restic_backups.cli.check_config_command")
    @patch("restic_backups.cli.select")
    def test_root_check_config_returns_to_root_menu(self, select, check_config) -> None:
        select.return_value.unsafe_ask.side_effect = ["check-config", "exit"]

        root_menu()

        check_config.assert_called_once_with()

    @patch("restic_backups.generic.cli.select")
    @patch("restic_backups.generic.cli.repository_list_command")
    @patch("restic_backups.generic.cli.repository_usage_command")
    def test_repository_reports_return_to_repository_menu(
        self, usage_command, list_command, select
    ) -> None:
        select.return_value.unsafe_ask.side_effect = ["list", "usage", "back"]

        repository_menu()

        list_command.assert_called_once_with()
        usage_command.assert_called_once_with()
        self.assertEqual(
            [
                choice.value
                for choice in select.call_args_list[0].kwargs["choices"][:-1]
            ],
            [
                "list",
                "usage",
                "prime-cache",
                "copy",
                "prune",
                "init",
                "destroy",
                "help",
                "back",
            ],
        )

    def test_copy_dry_run_does_not_write(self) -> None:
        repositories = {
            repository_id: {
                "id": repository_id,
                "enabled": True,
                "storage-id": "disk",
            }
            for repository_id in ("source", "destination")
        }
        with (
            patch(
                "restic_backups.generic.cli.validated",
                return_value=({}, {"disk": {}}, repositories, {}),
            ),
            patch(
                "restic_backups.generic.cli.restic.copy_repository", return_value=0
            ) as copy,
        ):
            copy_command("source", "destination", ["abc123"], dry_run=True)

        copy.assert_called_once_with(
            repositories["source"],
            {},
            repositories["destination"],
            {},
            ["abc123"],
            dry_run=True,
        )

    def test_initialize_menu_offers_source_repository_mode(self) -> None:
        with (
            patch("restic_backups.generic.cli.select") as select,
            patch("restic_backups.generic.cli.init_from_menu") as init_from,
        ):
            select.return_value.unsafe_ask.side_effect = ["init", "from-existing"]

            repository_menu()

        init_from.assert_called_once_with()
        choices = select.call_args_list[1].kwargs["choices"]
        self.assertEqual(
            [choice.value for choice in choices[:-1]],
            ["empty", "from-existing", "help", "back"],
        )

    def test_initialize_from_source_can_copy_selected_snapshots(self) -> None:
        repositories = {
            repository_id: {
                "id": repository_id,
                "enabled": True,
                "storage-id": "disk",
            }
            for repository_id in ("source", "destination")
        }
        with (
            patch(
                "restic_backups.generic.cli.validated",
                return_value=({}, {"disk": {}}, repositories, {}),
            ),
            patch(
                "restic_backups.generic.cli.restic.copy_repository", return_value=0
            ) as copy,
        ):
            init_command(
                "destination",
                from_repository="source",
                copy_snapshots=["abc123", "def456"],
                dry_run=True,
            )

        copy.assert_called_once_with(
            repositories["source"],
            {},
            repositories["destination"],
            {},
            ["abc123", "def456"],
            dry_run=True,
        )

    def test_restic_help_does_not_load_configuration(self) -> None:
        with (
            patch(
                "restic_backups.generic.cli.restic.available_commands",
                return_value=[("list", "List objects in the repository")],
            ),
            patch(
                "restic_backups.generic.cli.restic.command_usage",
                return_value="restic list [flags] [objects]",
            ),
            patch(
                "restic_backups.generic.cli.restic.command_help",
                return_value="full restic list help",
            ) as command_help,
            patch("restic_backups.generic.cli.validated") as validated,
            patch("restic_backups.generic.cli.select") as select,
        ):
            select.return_value.unsafe_ask.side_effect = [
                "list",
                "help",
                "back",
                "back",
            ]

            restic_menu()

        command_help.assert_called_once_with("list")
        validated.assert_not_called()

    def test_voice_memos_help_does_not_prepare_configuration(self) -> None:
        before_run = Mock()
        with (
            patch("restic_backups.voice_memos.cli.select") as select,
            patch("restic_backups.voice_memos.cli.questionary.text") as arguments,
        ):
            select.return_value.unsafe_ask.side_effect = [
                "transcribe",
                "help",
                "back",
                "back",
            ]

            voice_memos_menu(before_run)

        before_run.assert_not_called()
        arguments.assert_not_called()

    def test_config_path_option_and_environment_variable(self) -> None:
        config = """\
storage:
  - id: b2
    type: s3
    endpoint: CHANGE_ME
    region: CHANGE_ME
    credentials:
      access-key-id: CHANGE_ME
      secret-access-key: CHANGE_ME
restic-repositories:
  - id: store
    storage-id: b2
    enabled: false
    bucket: CHANGE_ME
    key_prefix: CHANGE_ME
    password: CHANGE_ME
jobs:
  - job-id: voice-memos
    type: voice-memos
    restic-repository-ids: [store]
    source: {}
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            path.write_text(config)
            runner = CliRunner()
            for args, env in (
                (["--config", str(path), "check-config"], None),
                (["check-config"], {"RESTIC_BACKUPS_CONFIG": str(path)}),
            ):
                result = runner.invoke(app, args, env=env)
                self.assertEqual(result.exit_code, 0, result.output)

    def test_init_validates_only_the_selected_repository(self) -> None:
        config = """\
storage:
  - id: aws
    type: s3
    endpoint: https://s3.example.com
    region: us-east-1
    credentials:
      access-key-id: key
      secret-access-key: secret
  - id: disk
    type: local
    path: /Volumes/unfinished
restic-repositories:
  - id: aws-ready
    storage-id: aws
    enabled: true
    bucket: backups
    key_prefix: restic
    password: password
  - id: disk-unfinished
    storage-id: disk
    enabled: true
    path: personal
    password: CHANGE_ME
jobs:
  - job-id: documents
    type: files
    restic-repository-ids: [aws-ready]
    source:
      paths: [/tmp/documents]
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            path.write_text(config)
            runner = CliRunner()
            with patch(
                "restic_backups.generic.cli.restic.repository_command",
                return_value=10,
            ) as command:
                result = runner.invoke(
                    app,
                    [
                        "--config",
                        str(path),
                        "generic",
                        "repository",
                        "init",
                        "aws-ready",
                        "--dry-run",
                    ],
                )

            self.assertEqual(result.exit_code, 0, result.output)
            self.assertIn("would initialize repository", result.output)
            command.assert_called_once()

            check = runner.invoke(app, ["--config", str(path), "check-config"])
            self.assertEqual(check.exit_code, 1, check.output)
            self.assertIn("disk-unfinished", check.output)

    def test_forget_prunes_selected_tagged_snapshot(self) -> None:
        storage: dict[str, dict[str, object]] = {"storage": {}}
        repositories = {"store": {"enabled": True}}
        backups = {"backup": {"restic-repository-ids": ["store"], "tag": "documents"}}
        snapshot_id = "a" * 64
        with (
            patch("restic_backups.generic.cli.sys.stdin.isatty", return_value=True),
            patch(
                "restic_backups.generic.cli.validated",
                return_value=({}, storage, repositories, backups),
            ),
            patch(
                "restic_backups.generic.cli.restic.command_output",
                return_value=json.dumps(
                    [
                        {
                            "id": snapshot_id,
                            "short_id": "aaaaaaaa",
                            "time": "2026-08-01T12:00:00Z",
                            "hostname": "host",
                            "paths": ["/data"],
                        }
                    ]
                ),
            ) as command_output,
            patch("restic_backups.generic.cli.select") as select,
            patch("restic_backups.generic.cli.choose_dry_run", return_value=False),
            patch("restic_backups.generic.cli.questionary.confirm") as confirm,
            patch(
                "restic_backups.generic.cli.restic.command", return_value=0
            ) as command,
        ):
            select.return_value.unsafe_ask.return_value = snapshot_id

            forget_command("backup")
            forget_command("backup", dry_run=True)

        self.assertEqual(
            command_output.call_args_list,
            [
                call(
                    "backup",
                    ["snapshots", "--tag", "documents", "--json"],
                    storage,
                    repositories,
                    backups,
                    "store",
                ),
                call(
                    "backup",
                    ["snapshots", "--tag", "documents", "--json"],
                    storage,
                    repositories,
                    backups,
                    "store",
                ),
            ],
        )
        self.assertEqual(
            command.call_args_list,
            [
                call(
                    "backup",
                    ["forget", snapshot_id, "--prune"],
                    storage,
                    repositories,
                    backups,
                    repository_id="store",
                ),
                call(
                    "backup",
                    ["forget", snapshot_id, "--prune", "--dry-run"],
                    storage,
                    repositories,
                    backups,
                    repository_id="store",
                ),
            ],
        )
        confirm.assert_not_called()

    def test_snapshots_lists_configured_tag_as_table(self) -> None:
        storage: dict[str, dict[str, object]] = {"storage": {}}
        repositories = {"store": {"enabled": True}}
        backups = {"documents": {"restic-repository-ids": ["store"], "tag": "files"}}
        with (
            patch(
                "restic_backups.generic.cli.validated",
                return_value=({}, storage, repositories, backups),
            ),
            patch(
                "restic_backups.generic.cli.restic.command_output",
                return_value=json.dumps(
                    [
                        {
                            "id": "a" * 64,
                            "short_id": "aaaaaaaa",
                            "time": "2026-08-02T12:00:00Z",
                            "hostname": "laptop",
                            "paths": ["/data/documents"],
                            "tags": ["files"],
                        }
                    ]
                ),
            ) as command_output,
        ):
            result = CliRunner().invoke(
                app, ["generic", "snapshot", "list", "documents"]
            )

        self.assertEqual(result.exit_code, 0, result.output)
        for value in ("Snapshots: documents", "aaaaaaaa", "laptop", "files"):
            self.assertIn(value, result.output)
        command_output.assert_called_once_with(
            "documents",
            ["snapshots", "--tag", "files", "--json"],
            storage,
            repositories,
            backups,
            "store",
        )

    def test_generic_backup_uses_configured_paths(self) -> None:
        storage: dict[str, dict[str, object]] = {"storage": {}}
        repositories = {
            item: {"enabled": True, "storage-id": "storage"}
            for item in ("first", "second")
        }
        backups = {
            "documents": {
                "type": "files",
                "restic-repository-ids": ["first", "second"],
                "source": {"paths": ["~/Documents", "/tmp/example"]},
            }
        }
        with (
            patch(
                "restic_backups.jobs.cli.validated",
                return_value=({}, storage, repositories, backups),
            ),
            patch(
                "restic_backups.generic.cli.restic.command", return_value=0
            ) as command,
            patch("restic_backups.jobs.cli.usage.measure", return_value=100),
            patch(
                "restic_backups.jobs.workflow.restic.backup_preview",
                return_value=(0, 25),
            ) as preview,
        ):
            result = CliRunner().invoke(
                app,
                [
                    "job",
                    "run",
                    "documents",
                    "--repository",
                    "first",
                    "--repository",
                    "second",
                ],
            )
            dry_run = CliRunner().invoke(
                app,
                [
                    "job",
                    "run",
                    "documents",
                    "--repository",
                    "first",
                    "--repository",
                    "second",
                    "--dry-run",
                ],
            )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(dry_run.exit_code, 0, dry_run.output)
        self.assertEqual(
            command.call_args_list,
            [
                call(
                    "documents",
                    ["backup", str(Path("~/Documents").expanduser()), "/tmp/example"],
                    storage,
                    repositories,
                    backups,
                    repository_id="first",
                ),
                call(
                    "documents",
                    ["backup", str(Path("~/Documents").expanduser()), "/tmp/example"],
                    storage,
                    repositories,
                    backups,
                    repository_id="second",
                ),
            ],
        )
        self.assertEqual(
            preview.call_args_list,
            [
                call(
                    "documents",
                    ["backup", str(Path("~/Documents").expanduser()), "/tmp/example"],
                    storage,
                    repositories,
                    backups,
                    item,
                )
                for item in ("first", "second")
            ],
        )
        self.assertIn(
            "projected storage after: 125 B | estimated change: +25 B", dry_run.output
        )

    @patch("restic_backups.generic.cli.restic.repository_command", return_value=0)
    @patch("restic_backups.generic.cli.validated")
    def test_prime_cache_checks_repository_with_cache(self, validated, command) -> None:
        storage = {"id": "storage", "type": "s3"}
        restic_repository = {
            "id": "store",
            "enabled": True,
            "storage-id": "storage",
        }
        validated.return_value = (
            {},
            {"storage": storage},
            {"store": restic_repository},
            {},
        )

        result = CliRunner().invoke(
            app, ["generic", "repository", "prime-cache", "store"]
        )

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("store: cache primed", result.output)
        command.assert_called_once_with(
            restic_repository, storage, ["check", "--with-cache"]
        )

    def test_repository_menu_compacts_small_packs_with_dry_run(self) -> None:
        with (
            patch("restic_backups.generic.cli.select") as select,
            patch("restic_backups.generic.cli.questionary.text") as size,
            patch("restic_backups.generic.cli.prune_command") as prune,
        ):
            select.return_value.unsafe_ask.side_effect = ["prune", "small-packs"]
            size.return_value.unsafe_ask.return_value = "20M"

            repository_menu()

        prune.assert_called_once_with(None, repack_smaller_than="20M")

    @patch("restic_backups.generic.cli.restic.repository_command", return_value=0)
    @patch("restic_backups.generic.cli.validated")
    def test_prune_passes_native_restic_options(self, validated, command) -> None:
        storage = {"id": "storage", "type": "s3"}
        restic_repository = {
            "id": "store",
            "enabled": True,
            "storage-id": "storage",
        }
        validated.return_value = (
            {},
            {"storage": storage},
            {"store": restic_repository},
            {},
        )

        result = CliRunner().invoke(
            app,
            [
                "generic",
                "repository",
                "prune",
                "store",
                "--max-unused",
                "unlimited",
                "--repack-cacheable-only",
                "--dry-run",
            ],
        )

        self.assertEqual(result.exit_code, 0, result.output)
        command.assert_called_once_with(
            restic_repository,
            storage,
            [
                "prune",
                "--max-unused",
                "unlimited",
                "--repack-cacheable-only",
                "--dry-run",
            ],
        )

    def test_advanced_restic_can_print_without_running(self) -> None:
        storage: dict[str, dict[str, object]] = {"storage": {}}
        repositories = {"store": {"enabled": True}}
        backups = {"documents": {"restic-repository-ids": ["store"]}}
        with (
            patch(
                "restic_backups.generic.cli.validated",
                return_value=({}, storage, repositories, backups),
            ),
            patch.dict(
                "os.environ",
                {
                    "RESTIC_BACKUPS_CONFIG": "/tmp/config.sops.yaml",
                    "RESTIC_BACKUPS_SOPS": "1",
                },
            ),
            patch("restic_backups.generic.cli.checkbox") as checkbox,
            patch("restic_backups.generic.cli.console.print") as print_line,
            patch("restic_backups.generic.cli.restic.command") as command,
        ):
            checkbox.return_value.unsafe_ask.return_value = ["print"]
            run_args("documents", ["list", "snapshots"], interactive=True)

        command.assert_not_called()
        output = "\n".join(str(item.args[0]) for item in print_line.call_args_list)
        self.assertIn(
            f"uv run restic-backups --config {Path('/tmp/config.sops.yaml').resolve()} "
            "--sops generic restic run --backup documents --repository store list snapshots",
            output,
        )

    def test_advanced_restic_dry_run_is_selected_on_final_screen(self) -> None:
        storage: dict[str, dict[str, object]] = {"storage": {}}
        repositories = {"store": {"enabled": True}}
        jobs = {"documents": {"restic-repository-ids": ["store"]}}
        with (
            patch(
                "restic_backups.generic.cli.validated",
                return_value=({}, storage, repositories, jobs),
            ),
            patch.dict("os.environ", {"RESTIC_BACKUPS_CONFIG": "/tmp/config.yaml"}),
            patch("restic_backups.generic.cli.checkbox") as checkbox,
            patch(
                "restic_backups.generic.cli.restic.command", return_value=0
            ) as command,
        ):
            checkbox.return_value.unsafe_ask.return_value = ["dry-run"]
            with self.assertRaises(typer.Exit):
                run_args(
                    "documents",
                    ["backup", "/data"],
                    interactive=True,
                    allow_dry_run=True,
                )

        command.assert_called_once_with(
            "documents",
            ["backup", "--dry-run", "/data"],
            storage,
            repositories,
            jobs,
            repository_id="store",
        )

    def test_advanced_restic_ls_prompts_for_a_snapshot(self) -> None:
        storage: dict[str, dict[str, object]] = {"storage": {}}
        repositories = {"store": {"enabled": True}}
        jobs = {"documents": {"restic-repository-ids": ["store"]}}
        snapshot_id = "a" * 64
        with (
            patch(
                "restic_backups.generic.cli.validated",
                return_value=({}, storage, repositories, jobs),
            ),
            patch.dict("os.environ", {"RESTIC_BACKUPS_CONFIG": "/tmp/config.yaml"}),
            patch(
                "restic_backups.generic.cli.restic.command_output",
                return_value=json.dumps(
                    [
                        {
                            "id": snapshot_id,
                            "short_id": "aaaaaaaa",
                            "time": "2026-08-02T12:00:00Z",
                            "hostname": "host",
                            "paths": ["/data"],
                        }
                    ]
                ),
            ),
            patch("restic_backups.generic.cli.select") as select,
            patch("restic_backups.generic.cli.checkbox") as checkbox,
            patch("restic_backups.generic.cli.console.print") as print_line,
            patch("restic_backups.generic.cli.restic.command") as command,
        ):
            select.return_value.unsafe_ask.return_value = snapshot_id
            checkbox.return_value.unsafe_ask.return_value = ["print"]
            run_args("documents", ["ls"], interactive=True)

        command.assert_not_called()
        snapshot_choices = select.call_args_list[0].args[1]
        self.assertEqual(snapshot_choices[0].value, snapshot_id)
        output = "\n".join(str(item.args[0]) for item in print_line.call_args_list)
        self.assertIn(f"ls {snapshot_id}", output)

    def test_advanced_restic_picker_includes_github_jobs(self) -> None:
        storage: dict[str, dict[str, object]] = {"storage": {}}
        repositories = {"store": {"enabled": True}}
        backups = {
            "github-repository": {
                "type": "github-repository",
                "restic-repository-ids": ["store"],
                "source": {},
            }
        }
        with (
            patch(
                "restic_backups.generic.cli.validated",
                return_value=({}, storage, repositories, backups),
            ),
            patch("restic_backups.generic.cli.sys.stdin.isatty", return_value=True),
            patch("restic_backups.generic.cli.select") as select,
            patch(
                "restic_backups.generic.cli.restic.command", return_value=0
            ) as command,
        ):
            select.return_value.unsafe_ask.return_value = "github-repository"
            with self.assertRaises(typer.Exit):
                run_args(None, ["list", "snapshots"])

        choices = select.call_args.kwargs["choices"]
        self.assertEqual(choices[0].value, "github-repository")
        command.assert_called_once_with(
            "github-repository",
            ["list", "snapshots"],
            storage,
            repositories,
            backups,
            repository_id="store",
        )

    def test_advanced_restic_menu_adds_selected_dry_run(self) -> None:
        with (
            patch(
                "restic_backups.generic.cli.restic.available_commands",
                return_value=[("backup", "Create a new backup")],
            ),
            patch(
                "restic_backups.generic.cli.restic.command_usage",
                return_value="restic backup [flags] [files]",
            ),
            patch(
                "restic_backups.generic.cli.restic.supports_dry_run",
                return_value=True,
            ),
            patch("restic_backups.generic.cli.select") as select,
            patch("restic_backups.generic.cli.questionary.text") as arguments,
            patch("restic_backups.generic.cli.run_args") as run,
        ):
            select.return_value.unsafe_ask.side_effect = ["backup", "run"]
            arguments.return_value.unsafe_ask.return_value = "/data"

            restic_menu()

        run.assert_called_once_with(
            None,
            ["backup", "/data"],
            interactive=True,
            allow_dry_run=True,
        )

    @patch("restic_backups.generic.cli.restic.repository_command")
    @patch("restic_backups.generic.cli.validated")
    def test_init_skips_existing_repositories(self, validated, command) -> None:
        storage = {
            "existing": {
                "id": "existing",
                "type": "s3",
                "endpoint": "https://existing.example.com",
            },
            "new": {
                "id": "new",
                "type": "s3",
                "endpoint": "https://new.example.com",
            },
        }
        repositories = {
            "existing": {
                "id": "existing",
                "enabled": True,
                "storage-id": "existing",
                "bucket": "bucket",
                "key_prefix": "existing",
            },
            "new": {
                "id": "new",
                "enabled": True,
                "storage-id": "new",
                "bucket": "bucket",
                "key_prefix": "new",
            },
        }
        backups = {
            "first": {
                "type": "files",
                "source": {},
                "restic-repository-ids": ["existing"],
            }
        }
        validated.return_value = ({}, storage, repositories, backups)
        command.side_effect = [0, 10, 0]
        runner = CliRunner()

        repository_list = runner.invoke(app, ["generic", "repository", "list"])
        self.assertEqual(repository_list.exit_code, 0, repository_list.output)
        for text in ("Repositories", "existing", "new"):
            self.assertIn(text, repository_list.output)

        result = runner.invoke(app, ["generic", "repository", "init", "--all"])

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("existing: checking repository", result.output)
        self.assertIn("existing: already initialized; skipping", result.output)
        self.assertIn("new: not initialized; initializing", result.output)
        self.assertIn("new: initialized", result.output)
        self.assertEqual(
            command.call_args_list,
            [
                call(
                    repositories["existing"],
                    storage["existing"],
                    ["cat", "config"],
                    quiet=True,
                ),
                call(
                    repositories["new"],
                    storage["new"],
                    ["cat", "config"],
                    quiet=True,
                ),
                call(repositories["new"], storage["new"], ["init"]),
            ],
        )

        command.reset_mock()
        command.side_effect = [0]
        result = runner.invoke(app, ["generic", "repository", "init", "existing"])
        self.assertEqual(result.exit_code, 0, result.output)
        command.assert_called_once_with(
            repositories["existing"],
            storage["existing"],
            ["cat", "config"],
            quiet=True,
        )

        command.reset_mock()
        command.side_effect = [10]
        result = runner.invoke(
            app, ["generic", "repository", "init", "new", "--dry-run"]
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("dry run; would initialize repository", result.output)
        command.assert_called_once_with(
            repositories["new"], storage["new"], ["cat", "config"], quiet=True
        )

    def test_destroy_dry_run_does_not_delete(self) -> None:
        restic_repository = {
            "id": "store",
            "enabled": True,
            "storage-id": "s3",
            "bucket": "bucket",
            "key_prefix": "restic",
        }
        storage = {
            "s3": {
                "id": "s3",
                "type": "s3",
                "endpoint": "https://s3.example.com",
            }
        }
        with (
            patch("restic_backups.generic.cli.sys.stdin.isatty", return_value=True),
            patch(
                "restic_backups.generic.cli.validated",
                return_value=({}, storage, {"store": restic_repository}, {}),
            ),
            patch("restic_backups.generic.cli.s3.delete_repository") as delete,
            patch("restic_backups.generic.cli.questionary.confirm") as confirm,
        ):
            destroy_command("store", dry_run=True)

        delete.assert_not_called()
        confirm.assert_not_called()

    @patch("restic_backups.generic.cli.sys.stdin.isatty", return_value=True)
    @patch("restic_backups.generic.cli.choose_dry_run", return_value=True)
    @patch("restic_backups.generic.cli.select")
    @patch("restic_backups.generic.cli.restic.repository_command", return_value=10)
    @patch("restic_backups.generic.cli.validated")
    def test_init_prompt_lists_all_first(
        self, validated, command, select, choose_dry_run, _
    ) -> None:
        storage = {"id": "storage", "type": "s3"}
        restic_repository = {
            "id": "store",
            "enabled": True,
            "storage-id": "storage",
            "_initialized": False,
        }
        offline_repository = {
            "id": "offline",
            "enabled": True,
            "_storage-enabled": False,
            "storage-id": "storage",
        }
        validated.return_value = (
            {},
            {"storage": storage},
            {"store": restic_repository, "offline": offline_repository},
            {},
        )
        select.return_value.unsafe_ask.return_value = "store"

        init_command()

        choices = select.call_args.kwargs["choices"]
        self.assertEqual(choice_title(choices[0]), "All uninitialized repositories")
        self.assertEqual(choices[1].value, "store")
        self.assertIn("─ Disabled repositories ─", choice_title(choices[2]))
        self.assertIn("offline", choice_title(choices[3]))
        self.assertIn("(storage disabled)", choice_title(choices[3]))
        self.assertIn("generic repository init store", choose_dry_run.call_args.args[0])
        self.assertEqual(
            command.call_args_list,
            [
                call(restic_repository, storage, ["cat", "config"], quiet=True),
                call(restic_repository, storage, ["cat", "config"], quiet=True),
            ],
        )

    def test_init_groups_initialized_above_disabled_repositories(self) -> None:
        storage = {"id": "storage", "type": "s3"}
        repositories = {
            "fresh": {"id": "fresh", "enabled": True, "storage-id": "storage"},
            "existing": {
                "id": "existing",
                "enabled": True,
                "storage-id": "storage",
            },
            "disabled": {
                "id": "disabled",
                "enabled": False,
                "storage-id": "storage",
            },
        }
        with (
            patch("restic_backups.generic.cli.sys.stdin.isatty", return_value=True),
            patch(
                "restic_backups.generic.cli.validated",
                return_value=({}, {"storage": storage}, repositories, {}),
            ),
            patch(
                "restic_backups.generic.cli.restic.repository_command",
                side_effect=[10, 0, 10],
            ),
            patch("restic_backups.generic.cli.choose_dry_run", return_value=True),
            patch("restic_backups.generic.cli.select") as select,
        ):
            select.return_value.unsafe_ask.return_value = "fresh"
            init_command()

        titles = [choice_title(choice) for choice in select.call_args.kwargs["choices"]]
        self.assertLess(
            titles.index(
                next(title for title in titles if "Initialized repositories" in title)
            ),
            titles.index(
                next(title for title in titles if "Disabled repositories" in title)
            ),
        )
        self.assertIn("existing", "\n".join(titles))
        self.assertIn("already initialized", "\n".join(titles))


if __name__ == "__main__":
    unittest.main()
