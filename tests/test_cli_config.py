"""CLI config stories: display, JSON format, sections, deploy, profile, generate-examples, redaction."""

from __future__ import annotations

import dataclasses
import errno
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click.exceptions
import pydantic_core
import pytest

from soundtouch_watchdog.adapters import cli as cli_mod
from soundtouch_watchdog.adapters.config import loader as config_mod
from soundtouch_watchdog.composition import build_production

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from click.testing import CliRunner, Result
    from lib_layered_config import Config


@pytest.mark.os_agnostic
def test_when_config_is_invoked_it_displays_configuration(
    cli_runner: CliRunner,
    production_factory: Callable[[], Any],
) -> None:
    """Verify config command displays configuration."""
    result: Result = cli_runner.invoke(cli_mod.cli, ["config"], obj=production_factory)

    assert result.exit_code == 0
    # With default config (all commented), output may be empty or show only log messages


@pytest.mark.os_agnostic
def test_when_config_is_invoked_with_json_format_it_outputs_json(
    cli_runner: CliRunner,
    production_factory: Callable[[], Any],
) -> None:
    """Verify config --format json outputs JSON."""
    result: Result = cli_runner.invoke(cli_mod.cli, ["config", "--format", "json"], obj=production_factory)

    assert result.exit_code == 0
    # Use result.stdout to avoid async log messages from stderr
    assert "{" in result.stdout


@pytest.mark.os_agnostic
def test_when_config_is_invoked_with_nonexistent_section_it_fails(
    cli_runner: CliRunner,
    production_factory: Callable[[], Any],
) -> None:
    """Verify config with nonexistent section returns error."""
    result: Result = cli_runner.invoke(
        cli_mod.cli, ["config", "--section", "nonexistent_section_that_does_not_exist"], obj=production_factory
    )

    assert result.exit_code != 0
    assert "not found" in result.stderr


@pytest.mark.os_agnostic
def test_when_config_is_invoked_with_mocked_data_it_displays_sections(
    cli_runner: CliRunner,
    config_cli_context: Callable[[dict[str, Any]], Callable[[], Any]],
) -> None:
    """Verify config displays sections from mocked configuration."""
    factory = config_cli_context(
        {
            "test_section": {
                "setting1": "value1",
                "setting2": 42,
            }
        }
    )

    result: Result = cli_runner.invoke(cli_mod.cli, ["config"], obj=factory)

    assert result.exit_code == 0
    assert "test_section" in result.output
    assert "setting1" in result.output
    assert "value1" in result.output


@pytest.mark.os_agnostic
def test_when_config_is_invoked_with_json_format_and_section_it_shows_section(
    cli_runner: CliRunner,
    config_cli_context: Callable[[dict[str, Any]], Callable[[], Any]],
) -> None:
    """Verify JSON format displays specific section content."""
    factory = config_cli_context(
        {
            "email": {
                "smtp_hosts": ["smtp.test.com:587"],
                "from_address": "test@example.com",
            }
        }
    )

    result: Result = cli_runner.invoke(cli_mod.cli, ["config", "--format", "json", "--section", "email"], obj=factory)

    assert result.exit_code == 0
    assert "email" in result.output
    assert "smtp_hosts" in result.output
    assert "smtp.test.com:587" in result.output


@pytest.mark.os_agnostic
def test_when_config_is_invoked_with_json_format_and_nonexistent_section_it_fails(
    cli_runner: CliRunner,
    config_cli_context: Callable[[dict[str, Any]], Callable[[], Any]],
) -> None:
    """Verify JSON format with nonexistent section returns error."""
    factory = config_cli_context(
        {
            "email": {
                "smtp_hosts": ["smtp.test.com:587"],
            }
        }
    )

    result: Result = cli_runner.invoke(
        cli_mod.cli, ["config", "--format", "json", "--section", "nonexistent"], obj=factory
    )

    assert result.exit_code != 0
    assert "not found" in result.stderr


@pytest.mark.os_agnostic
def test_when_config_is_invoked_with_section_showing_complex_values(
    cli_runner: CliRunner,
    config_cli_context: Callable[[dict[str, Any]], Callable[[], Any]],
) -> None:
    """Verify human format with section containing lists and dicts."""
    factory = config_cli_context(
        {
            "email": {
                "smtp_hosts": ["smtp1.test.com:587", "smtp2.test.com:587"],
                "from_address": "test@example.com",
                "metadata": {"key1": "value1", "key2": "value2"},
                "timeout": 60.0,
            }
        }
    )

    result: Result = cli_runner.invoke(cli_mod.cli, ["config", "--section", "email"], obj=factory)

    assert result.exit_code == 0
    assert "[email]" in result.output
    assert "smtp_hosts" in result.output
    assert "smtp1.test.com:587" in result.output
    assert "smtp2.test.com:587" in result.output
    assert "metadata" in result.output
    assert '"test@example.com"' in result.output
    assert "60.0" in result.output


@pytest.mark.os_agnostic
def test_when_config_shows_all_sections_with_complex_values(
    cli_runner: CliRunner,
    config_cli_context: Callable[[dict[str, Any]], Callable[[], Any]],
) -> None:
    """Verify human format showing all sections with lists and dicts."""
    factory = config_cli_context(
        {
            "email": {
                "smtp_hosts": ["smtp.test.com:587"],
                "tags": {"environment": "test", "version": "1.0"},
            },
            "logging": {
                "level": "DEBUG",
                "handlers": ["console", "file"],
            },
        }
    )

    result: Result = cli_runner.invoke(cli_mod.cli, ["config"], obj=factory)

    assert result.exit_code == 0
    assert "[email]" in result.output
    assert "[logging]" in result.output
    assert "smtp_hosts" in result.output
    assert "handlers" in result.output
    assert "tags" in result.output


@pytest.mark.os_agnostic
def test_when_config_deploy_is_invoked_without_target_it_fails(
    cli_runner: CliRunner,
    production_factory: Callable[[], Any],
) -> None:
    """Verify config-deploy without --target option fails."""
    result: Result = cli_runner.invoke(cli_mod.cli, ["config-deploy"], obj=production_factory)

    assert result.exit_code != 0
    assert "Missing option" in result.output or "required" in result.output.lower()


@pytest.mark.os_agnostic
def test_when_config_deploy_is_invoked_it_deploys_configuration(
    cli_runner: CliRunner,
    tmp_path: Any,
    inject_deploy_configuration: Callable[[Callable[..., list[Path]]], Callable[[], Any]],
) -> None:
    """Verify config-deploy creates configuration files."""
    deployed_path = tmp_path / "config.toml"
    deployed_path.touch()

    def mock_deploy(
        *,
        targets: Any,
        force: bool = False,
        profile: str | None = None,
        set_permissions: bool | None = None,
        dir_mode: int | None = None,
        file_mode: int | None = None,
        permission_overrides: Mapping[str, object] | None = None,
    ) -> list[Path]:
        return [deployed_path]

    factory = inject_deploy_configuration(mock_deploy)

    result: Result = cli_runner.invoke(cli_mod.cli, ["config-deploy", "--target", "user"], obj=factory)

    assert result.exit_code == 0
    assert "Configuration deployed successfully" in result.output
    assert str(deployed_path) in result.output
    # The output must survive a console with a narrower encoding (cp1252 here): a non-ASCII
    # marker would crash config-deploy with a UnicodeEncodeError even though the files were
    # already written. Keep the deploy report ASCII-only.
    result.output.encode("cp1252")


@pytest.mark.os_agnostic
def test_when_config_deploy_finds_no_files_to_create_it_informs_user(
    cli_runner: CliRunner,
    inject_deploy_configuration: Callable[[Callable[..., list[Path]]], Callable[[], Any]],
) -> None:
    """Verify config-deploy reports when no files are created."""

    def mock_deploy(
        *,
        targets: Any,
        force: bool = False,
        profile: str | None = None,
        set_permissions: bool | None = None,
        dir_mode: int | None = None,
        file_mode: int | None = None,
        permission_overrides: Mapping[str, object] | None = None,
    ) -> list[Path]:
        return []

    factory = inject_deploy_configuration(mock_deploy)

    result: Result = cli_runner.invoke(cli_mod.cli, ["config-deploy", "--target", "user"], obj=factory)

    assert result.exit_code == 0
    assert "No files were created" in result.output
    assert "--force" in result.output


@pytest.mark.os_agnostic
def test_when_a_forced_config_deploy_finds_every_file_identical_it_says_nothing_was_written(
    cli_runner: CliRunner,
    production_factory: Callable[[], Any],
    user_layer_in_tmp_path: Path,
) -> None:
    """A second forced deploy writes nothing, and does not suggest the --force it was given."""
    command = ["config-deploy", "--target", "user", "--force"]
    first: Result = cli_runner.invoke(cli_mod.cli, command, obj=production_factory)
    written = [Path(line.removeprefix("  + ")) for line in first.output.splitlines() if line.startswith("  + ")]
    assert first.exit_code == 0
    assert written  # liveness: the first deploy writes the files the second one finds identical
    assert all(path.resolve().is_relative_to(user_layer_in_tmp_path.resolve()) for path in written)

    second: Result = cli_runner.invoke(cli_mod.cli, command, obj=production_factory)

    assert second.exit_code == 0
    assert "No files were written: every target file is already identical" in second.output
    assert "--force" not in second.output


@pytest.mark.os_agnostic
def test_when_config_deploy_encounters_permission_error_it_handles_gracefully(
    cli_runner: CliRunner,
    inject_deploy_configuration: Callable[[Callable[..., list[Path]]], Callable[[], Any]],
) -> None:
    """Verify config-deploy handles PermissionError gracefully."""

    def mock_deploy(
        *,
        targets: Any,
        force: bool = False,
        profile: str | None = None,
        set_permissions: bool | None = None,
        dir_mode: int | None = None,
        file_mode: int | None = None,
        permission_overrides: Mapping[str, object] | None = None,
    ) -> list[Any]:
        raise PermissionError("Permission denied")

    factory = inject_deploy_configuration(mock_deploy)

    result: Result = cli_runner.invoke(cli_mod.cli, ["config-deploy", "--target", "app"], obj=factory)

    assert result.exit_code != 0
    assert "Permission denied" in result.stderr
    assert "sudo" in result.stderr.lower()


@pytest.mark.os_agnostic
def test_when_config_deploy_encounters_os_error_it_exits_with_general_error(
    cli_runner: CliRunner,
    inject_deploy_configuration: Callable[[Callable[..., list[Path]]], Callable[[], Any]],
) -> None:
    """A non-permission OSError from deploy_configuration (a full disk) still reports and
    exits GENERAL_ERROR, the same as before the handler was narrowed to (OSError, ValueError)."""

    def mock_deploy(
        *,
        targets: Any,
        force: bool = False,
        profile: str | None = None,
        set_permissions: bool | None = None,
        dir_mode: int | None = None,
        file_mode: int | None = None,
        permission_overrides: Mapping[str, object] | None = None,
    ) -> list[Any]:
        raise OSError("Disk full")

    factory = inject_deploy_configuration(mock_deploy)

    result: Result = cli_runner.invoke(cli_mod.cli, ["config-deploy", "--target", "user"], obj=factory)

    assert result.exit_code == 1  # GENERAL_ERROR
    assert "Failed to deploy configuration" in result.stderr
    assert "Disk full" in result.stderr


@pytest.mark.os_agnostic
def test_when_config_deploy_encounters_value_error_it_exits_with_general_error(
    cli_runner: CliRunner,
    inject_deploy_configuration: Callable[[Callable[..., list[Path]]], Callable[[], Any]],
) -> None:
    """A ValueError from deploy_configuration (an invalid profile name) still reports and exits
    GENERAL_ERROR, the same as before the handler was narrowed to (OSError, ValueError)."""

    def mock_deploy(
        *,
        targets: Any,
        force: bool = False,
        profile: str | None = None,
        set_permissions: bool | None = None,
        dir_mode: int | None = None,
        file_mode: int | None = None,
        permission_overrides: Mapping[str, object] | None = None,
    ) -> list[Any]:
        raise ValueError("invalid profile name")

    factory = inject_deploy_configuration(mock_deploy)

    result: Result = cli_runner.invoke(cli_mod.cli, ["config-deploy", "--target", "user"], obj=factory)

    assert result.exit_code == 1  # GENERAL_ERROR
    assert "Failed to deploy configuration" in result.stderr
    assert "invalid profile name" in result.stderr


@pytest.mark.os_agnostic
def test_when_config_deploy_lets_a_click_exit_propagate_with_its_own_code(
    cli_runner: CliRunner,
    inject_deploy_configuration: Callable[[Callable[..., list[Path]]], Callable[[], Any]],
) -> None:
    """A click.exceptions.Exit raised inside the try body must propagate with its own exit
    code, not be swallowed as GENERAL_ERROR."""

    def mock_deploy(
        *,
        targets: Any,
        force: bool = False,
        profile: str | None = None,
        set_permissions: bool | None = None,
        dir_mode: int | None = None,
        file_mode: int | None = None,
        permission_overrides: Mapping[str, object] | None = None,
    ) -> list[Any]:
        raise click.exceptions.Exit(42)

    factory = inject_deploy_configuration(mock_deploy)

    result: Result = cli_runner.invoke(cli_mod.cli, ["config-deploy", "--target", "user"], obj=factory)

    assert result.exit_code == 42
    assert "Failed to deploy configuration" not in result.stderr


@pytest.mark.os_agnostic
def test_when_config_deploy_encounters_a_symlink_loop_it_exits_with_general_error(
    cli_runner: CliRunner,
    inject_deploy_configuration: Callable[[Callable[..., list[Path]]], Callable[[], Any]],
) -> None:
    """A self-referential config.toml symlink makes the deploy's write fail with ELOOP: it gets the
    same clean message and exit code as the other deploy failures."""

    def mock_deploy(
        *,
        targets: Any,
        force: bool = False,
        profile: str | None = None,
        set_permissions: bool | None = None,
        dir_mode: int | None = None,
        file_mode: int | None = None,
        permission_overrides: Mapping[str, object] | None = None,
    ) -> list[Any]:
        raise OSError(errno.ELOOP, "Too many levels of symbolic links", "config.toml")

    factory = inject_deploy_configuration(mock_deploy)

    result: Result = cli_runner.invoke(cli_mod.cli, ["config-deploy", "--target", "user"], obj=factory)

    assert result.exit_code == 1  # GENERAL_ERROR
    assert "Failed to deploy configuration" in result.stderr
    assert "Too many levels of symbolic links" in result.stderr


@pytest.mark.os_agnostic
@pytest.mark.parametrize("programming_error", [NotImplementedError, RecursionError])
def test_when_config_deploy_hits_a_programming_error_it_does_not_relabel_it(
    cli_runner: CliRunner,
    inject_deploy_configuration: Callable[[Callable[..., list[Path]]], Callable[[], Any]],
    programming_error: type[Exception],
) -> None:
    """A programming error is no deploy failure: it propagates with its own traceback instead of
    being relabelled, exactly like click.exceptions.Exit does."""

    def mock_deploy(
        *,
        targets: Any,
        force: bool = False,
        profile: str | None = None,
        set_permissions: bool | None = None,
        dir_mode: int | None = None,
        file_mode: int | None = None,
        permission_overrides: Mapping[str, object] | None = None,
    ) -> list[Any]:
        raise programming_error("this deploy port stub was never implemented")

    factory = inject_deploy_configuration(mock_deploy)

    result: Result = cli_runner.invoke(cli_mod.cli, ["config-deploy", "--target", "user"], obj=factory)

    assert isinstance(result.exception, programming_error)
    assert "Failed to deploy configuration" not in result.stderr


@pytest.mark.os_agnostic
def test_when_config_deploy_supports_multiple_targets(
    cli_runner: CliRunner,
    tmp_path: Any,
    inject_deploy_configuration: Callable[[Callable[..., list[Path]]], Callable[[], Any]],
) -> None:
    """Verify config-deploy accepts multiple --target options."""
    from soundtouch_watchdog.domain.enums import DeployTarget

    path1 = tmp_path / "config1.toml"
    path2 = tmp_path / "config2.toml"
    path1.touch()
    path2.touch()

    deployed = {"user": path1, "host": path2}
    seen: list[str] = []

    def mock_deploy(
        *,
        targets: Any,
        force: bool = False,
        profile: str | None = None,
        set_permissions: bool | None = None,
        dir_mode: int | None = None,
        file_mode: int | None = None,
        permission_overrides: Mapping[str, object] | None = None,
    ) -> list[Path]:
        target_values = [t.value if isinstance(t, DeployTarget) else t for t in targets]
        seen.extend(target_values)
        return [deployed[value] for value in target_values]

    factory = inject_deploy_configuration(mock_deploy)

    result: Result = cli_runner.invoke(
        cli_mod.cli, ["config-deploy", "--target", "user", "--target", "host"], obj=factory
    )

    assert result.exit_code == 0
    assert seen == ["user", "host"]
    assert str(path1) in result.output
    assert str(path2) in result.output


@pytest.mark.os_agnostic
def test_when_config_deploy_is_invoked_with_profile_it_passes_profile(
    cli_runner: CliRunner,
    tmp_path: Any,
    inject_deploy_with_profile_capture: Callable[[Path, list[str | None]], Callable[[], Any]],
) -> None:
    """Verify config-deploy passes profile to deploy_configuration."""
    deployed_path = tmp_path / "config.toml"
    deployed_path.touch()
    captured_profile: list[str | None] = []

    factory = inject_deploy_with_profile_capture(deployed_path, captured_profile)

    result: Result = cli_runner.invoke(
        cli_mod.cli, ["config-deploy", "--target", "user", "--profile", "production"], obj=factory
    )

    assert result.exit_code == 0
    assert captured_profile == ["production"]
    assert "(profile: production)" in result.output


@pytest.mark.os_agnostic
def test_when_config_is_invoked_with_profile_it_passes_profile_to_get_config(
    cli_runner: CliRunner,
    config_factory: Callable[[dict[str, Any]], Config],
    inject_config_with_profile_capture: Callable[[Config, list[str | None]], Callable[[], Any]],
) -> None:
    """Verify config command passes --profile to get_config."""
    captured_profiles: list[str | None] = []
    config = config_factory({"test_section": {"key": "value"}})

    factory = inject_config_with_profile_capture(config, captured_profiles)

    result: Result = cli_runner.invoke(cli_mod.cli, ["config", "--profile", "staging"], obj=factory)

    assert result.exit_code == 0
    assert "staging" in captured_profiles


@pytest.mark.os_agnostic
def test_when_config_is_invoked_without_profile_it_passes_none(
    cli_runner: CliRunner,
    config_factory: Callable[[dict[str, Any]], Config],
    inject_config_with_profile_capture: Callable[[Config, list[str | None]], Callable[[], Any]],
) -> None:
    """Verify config command passes None when no --profile specified."""
    captured_profiles: list[str | None] = []
    config = config_factory({"test_section": {"key": "value"}})

    factory = inject_config_with_profile_capture(config, captured_profiles)

    result: Result = cli_runner.invoke(cli_mod.cli, ["config"], obj=factory)

    assert result.exit_code == 0
    assert None in captured_profiles


@pytest.mark.os_agnostic
def test_when_config_deploy_is_invoked_without_profile_it_passes_none(
    cli_runner: CliRunner,
    tmp_path: Any,
    inject_deploy_with_profile_capture: Callable[[Path, list[str | None]], Callable[[], Any]],
) -> None:
    """Verify config-deploy passes None when no --profile specified."""
    deployed_path = tmp_path / "config.toml"
    deployed_path.touch()
    captured_profiles: list[str | None] = []

    factory = inject_deploy_with_profile_capture(deployed_path, captured_profiles)

    result: Result = cli_runner.invoke(cli_mod.cli, ["config-deploy", "--target", "user"], obj=factory)

    assert result.exit_code == 0
    assert captured_profiles == [None]
    assert "(profile:" not in result.output


# ======================== Config Display Redaction Tests ========================


@pytest.mark.os_agnostic
def test_when_config_displays_human_format_it_redacts_password(
    cli_runner: CliRunner,
    config_cli_context: Callable[[dict[str, Any]], Callable[[], Any]],
) -> None:
    """Human-readable output must redact sensitive keys like smtp_password."""
    factory = config_cli_context(
        {
            "email": {
                "smtp_password": "super_secret_123",
                "from_address": "test@example.com",
            }
        }
    )

    result: Result = cli_runner.invoke(cli_mod.cli, ["config"], obj=factory)

    assert result.exit_code == 0
    assert "super_secret_123" not in result.output
    assert "***REDACTED***" in result.output
    assert "from_address" in result.output
    assert "test@example.com" in result.output


@pytest.mark.os_agnostic
def test_when_config_displays_json_format_it_redacts_password(
    cli_runner: CliRunner,
    config_cli_context: Callable[[dict[str, Any]], Callable[[], Any]],
) -> None:
    """JSON output must redact sensitive keys like smtp_password."""
    factory = config_cli_context(
        {
            "email": {
                "smtp_password": "super_secret_123",
                "from_address": "test@example.com",
            }
        }
    )

    result: Result = cli_runner.invoke(cli_mod.cli, ["config", "--format", "json"], obj=factory)

    assert result.exit_code == 0
    assert "super_secret_123" not in result.stdout
    assert "***REDACTED***" in result.stdout
    assert "from_address" in result.stdout


@pytest.mark.os_agnostic
def test_when_config_displays_non_sensitive_values_it_shows_them(
    cli_runner: CliRunner,
    config_cli_context: Callable[[dict[str, Any]], Callable[[], Any]],
) -> None:
    """Non-sensitive keys must show their real values, not be redacted."""
    factory = config_cli_context(
        {
            "logging": {
                "level": "DEBUG",
                "service": "my_app",
            }
        }
    )

    result: Result = cli_runner.invoke(cli_mod.cli, ["config"], obj=factory)

    assert result.exit_code == 0
    assert "DEBUG" in result.output
    assert "my_app" in result.output
    assert "***REDACTED***" not in result.output


@pytest.mark.os_agnostic
def test_when_config_displays_token_and_secret_keys_it_redacts_them(
    cli_runner: CliRunner,
    config_cli_context: Callable[[dict[str, Any]], Callable[[], Any]],
) -> None:
    """Keys containing 'token', 'secret', or 'credential' must be redacted."""
    factory = config_cli_context(
        {
            "auth": {
                "api_token": "tok_abc123",
                "client_secret": "sec_xyz789",
                "username": "admin",
            }
        }
    )

    result: Result = cli_runner.invoke(cli_mod.cli, ["config"], obj=factory)

    assert result.exit_code == 0
    assert "tok_abc123" not in result.output
    assert "sec_xyz789" not in result.output
    assert "admin" in result.output


@pytest.mark.os_agnostic
def test_when_config_displays_password_in_list_of_dicts_it_redacts(
    cli_runner: CliRunner,
    config_cli_context: Callable[[dict[str, Any]], Callable[[], Any]],
) -> None:
    """Sensitive keys inside dicts nested in lists must be redacted."""
    factory = config_cli_context(
        {
            "connections": {
                "servers": [
                    {"host": "smtp.example.com", "password": "secret123"},
                    {"host": "backup.example.com", "password": "secret456"},
                ],
                "name": "production",
            }
        }
    )

    result: Result = cli_runner.invoke(cli_mod.cli, ["config", "--format", "json"], obj=factory)

    assert result.exit_code == 0
    assert "secret123" not in result.stdout
    assert "secret456" not in result.stdout
    assert "smtp.example.com" in result.stdout
    assert "REDACTED" in result.stdout


@pytest.mark.os_agnostic
def test_when_config_generate_examples_is_invoked_it_creates_files(
    cli_runner: CliRunner,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    production_factory: Callable[[], Any],
) -> None:
    """Verify config-generate-examples creates files in the target directory."""
    created_file = tmp_path / "example.toml"
    created_file.touch()

    def mock_generate_examples(
        destination: str | Path, *, slug: str, vendor: str, app: str, force: bool = False, platform: str | None = None
    ) -> list[Path]:
        return [created_file]

    monkeypatch.setattr("soundtouch_watchdog.adapters.cli.commands.config.generate_examples", mock_generate_examples)

    result: Result = cli_runner.invoke(
        cli_mod.cli,
        ["config-generate-examples", "--destination", str(tmp_path)],
        obj=production_factory,
    )

    assert result.exit_code == 0
    assert "Generated 1 example file(s)" in result.output
    assert str(created_file) in result.output


@pytest.mark.os_agnostic
def test_when_config_generate_examples_has_no_files_it_informs_user(
    cli_runner: CliRunner,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    production_factory: Callable[[], Any],
) -> None:
    """Verify config-generate-examples reports when all files already exist."""

    def mock_generate_examples(
        destination: str | Path, *, slug: str, vendor: str, app: str, force: bool = False, platform: str | None = None
    ) -> list[Path]:
        return []

    monkeypatch.setattr("soundtouch_watchdog.adapters.cli.commands.config.generate_examples", mock_generate_examples)

    result: Result = cli_runner.invoke(
        cli_mod.cli,
        ["config-generate-examples", "--destination", str(tmp_path)],
        obj=production_factory,
    )

    assert result.exit_code == 0
    assert "No files generated" in result.output
    assert "--force" in result.output


@pytest.mark.os_agnostic
def test_when_config_generate_examples_missing_destination_it_fails(
    cli_runner: CliRunner,
    production_factory: Callable[[], Any],
) -> None:
    """Verify config-generate-examples without --destination fails."""
    result: Result = cli_runner.invoke(cli_mod.cli, ["config-generate-examples"], obj=production_factory)

    assert result.exit_code != 0
    assert "Missing option" in result.output or "required" in result.output.lower()


@pytest.mark.os_agnostic
def test_when_config_generate_examples_with_force_it_passes_force_flag(
    cli_runner: CliRunner,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    production_factory: Callable[[], Any],
) -> None:
    """Verify config-generate-examples passes --force flag to generate_examples."""
    captured_force: list[bool] = []
    created_file = tmp_path / "example.toml"
    created_file.touch()

    def mock_generate_examples(
        destination: str | Path, *, slug: str, vendor: str, app: str, force: bool = False, platform: str | None = None
    ) -> list[Path]:
        captured_force.append(force)
        return [created_file]

    monkeypatch.setattr("soundtouch_watchdog.adapters.cli.commands.config.generate_examples", mock_generate_examples)

    result: Result = cli_runner.invoke(
        cli_mod.cli,
        ["config-generate-examples", "--destination", str(tmp_path), "--force"],
        obj=production_factory,
    )

    assert result.exit_code == 0
    assert captured_force == [True]


@pytest.mark.os_agnostic
def test_when_config_generate_examples_without_force_it_defaults_to_false(
    cli_runner: CliRunner,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    production_factory: Callable[[], Any],
) -> None:
    """Verify config-generate-examples defaults force=False."""
    captured_force: list[bool] = []
    created_file = tmp_path / "example.toml"
    created_file.touch()

    def mock_generate_examples(
        destination: str | Path, *, slug: str, vendor: str, app: str, force: bool = False, platform: str | None = None
    ) -> list[Path]:
        captured_force.append(force)
        return [created_file]

    monkeypatch.setattr("soundtouch_watchdog.adapters.cli.commands.config.generate_examples", mock_generate_examples)

    result: Result = cli_runner.invoke(
        cli_mod.cli,
        ["config-generate-examples", "--destination", str(tmp_path)],
        obj=production_factory,
    )

    assert result.exit_code == 0
    assert captured_force == [False]


@pytest.mark.os_agnostic
def test_when_config_generate_examples_encounters_error_it_exits_with_general_error(
    cli_runner: CliRunner,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    production_factory: Callable[[], Any],
) -> None:
    """Verify config-generate-examples handles exceptions gracefully."""

    def mock_generate_examples(
        destination: str | Path, *, slug: str, vendor: str, app: str, force: bool = False, platform: str | None = None
    ) -> list[Path]:
        raise OSError("Disk full")

    monkeypatch.setattr("soundtouch_watchdog.adapters.cli.commands.config.generate_examples", mock_generate_examples)

    result: Result = cli_runner.invoke(
        cli_mod.cli,
        ["config-generate-examples", "--destination", str(tmp_path)],
        obj=production_factory,
    )

    assert result.exit_code == 1  # GENERAL_ERROR
    assert "Disk full" in result.stderr


@pytest.mark.os_agnostic
def test_when_config_generate_examples_it_passes_correct_metadata(
    cli_runner: CliRunner,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    production_factory: Callable[[], Any],
) -> None:
    """Verify config-generate-examples passes correct slug, vendor, app from __init__conf__."""
    from soundtouch_watchdog import __init__conf__

    captured_params: list[dict[str, Any]] = []
    created_file = tmp_path / "example.toml"
    created_file.touch()

    def mock_generate_examples(
        destination: str | Path, *, slug: str, vendor: str, app: str, force: bool = False, platform: str | None = None
    ) -> list[Path]:
        captured_params.append({"slug": slug, "vendor": vendor, "app": app, "destination": str(destination)})
        return [created_file]

    monkeypatch.setattr("soundtouch_watchdog.adapters.cli.commands.config.generate_examples", mock_generate_examples)

    result: Result = cli_runner.invoke(
        cli_mod.cli,
        ["config-generate-examples", "--destination", str(tmp_path)],
        obj=production_factory,
    )

    assert result.exit_code == 0
    assert len(captured_params) == 1
    assert captured_params[0]["slug"] == __init__conf__.LAYEREDCONF_SLUG
    assert captured_params[0]["vendor"] == __init__conf__.LAYEREDCONF_VENDOR
    assert captured_params[0]["app"] == __init__conf__.LAYEREDCONF_APP
    assert captured_params[0]["destination"] == str(tmp_path)


def test_when_generate_examples_destination_has_a_surrogate_escaped_byte_it_still_echoes(
    cli_runner: CliRunner,
    tmp_path: Any,
    production_factory: Callable[[], Any],
) -> None:
    """A destination path decoded with surrogateescape (a raw non-UTF-8 filename byte, as a
    real filesystem can hand back) must not crash the path echo: files are written and the
    command still exits 0, with the un-encodable byte replaced rather than raising."""
    raw_component = os.fsdecode(b"ex" + bytes([0xFF]))
    destination = tmp_path / raw_component

    result: Result = cli_runner.invoke(
        cli_mod.cli,
        ["config-generate-examples", "--destination", str(destination)],
        obj=production_factory,
    )

    assert result.exit_code == 0
    assert "Generated" in result.output
    # The printed path shows the un-encodable byte replaced, with the rest of the name intact.
    assert "ex?" in result.output
    assert destination.exists()
    assert any(destination.rglob("*.toml"))


@pytest.mark.os_agnostic
def test_when_config_generate_examples_creates_multiple_files_it_lists_all(
    cli_runner: CliRunner,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    production_factory: Callable[[], Any],
) -> None:
    """Verify config-generate-examples lists all created files."""
    file1 = tmp_path / "config.toml"
    file2 = tmp_path / "config.d" / "50-email.toml"
    file1.touch()
    file2.parent.mkdir(parents=True)
    file2.touch()

    def mock_generate_examples(
        destination: str | Path, *, slug: str, vendor: str, app: str, force: bool = False, platform: str | None = None
    ) -> list[Path]:
        return [file1, file2]

    monkeypatch.setattr("soundtouch_watchdog.adapters.cli.commands.config.generate_examples", mock_generate_examples)

    result: Result = cli_runner.invoke(
        cli_mod.cli,
        ["config-generate-examples", "--destination", str(tmp_path)],
        obj=production_factory,
    )

    assert result.exit_code == 0
    assert "Generated 2 example file(s)" in result.output
    assert str(file1) in result.output
    assert str(file2) in result.output


#: A name holding what click's CSI-only stripping lets through: a carriage return, BEL and an
#: OSC title sequence. Printed as text, it rewrites the operator's terminal title.
_HOSTILE_NAME = "a\rb\x07c\x1b]0;title\x07d"
_HOSTILE_NAME_STRIPPED = "abc]0;titled"


def _assert_no_control_characters(written: bytes) -> None:
    for control in (b"\r", b"\x07", b"\x1b"):
        assert control not in written


@pytest.mark.os_agnostic
def test_config_deploy_reports_a_deployed_path_without_its_control_characters(
    cli_runner: CliRunner, clear_config_cache: None
) -> None:
    """A deployed path is built from the environment (HOME, XDG_CONFIG_HOME), not by the watchdog."""
    deployed = Path("/srv") / _HOSTILE_NAME / "config.toml"

    def deploy(**_kwargs: object) -> list[Path]:
        return [deployed]

    services = dataclasses.replace(build_production(), deploy_configuration=deploy)

    result: Result = cli_runner.invoke(cli_mod.cli, ["config-deploy", "--target", "user"], obj=lambda: services)

    assert result.exit_code == 0, result.output
    assert _HOSTILE_NAME_STRIPPED in result.stdout
    _assert_no_control_characters(result.stdout_bytes)


def test_config_generate_examples_lists_its_files_without_control_characters(
    cli_runner: CliRunner, tmp_path: Path, production_factory: Callable[[], Any]
) -> None:
    destination = tmp_path / _HOSTILE_NAME

    result: Result = cli_runner.invoke(
        cli_mod.cli, ["config-generate-examples", "--destination", str(destination)], obj=production_factory
    )

    assert result.exit_code == 0, result.output
    assert any(destination.rglob("*.toml"))
    assert _HOSTILE_NAME_STRIPPED in result.stdout
    _assert_no_control_characters(result.stdout_bytes)


# ======================== --dir-mode / --file-mode validation ========================


#: Each of these parses cleanly under plain int(value, 8) despite being unfit for a CLI mode
#: literal: int() strips surrounding whitespace, accepts '_' digit-group separators, and
#: converts non-ASCII Unicode decimal digits. lib_layered_config's DeployMode.from_text, which
#: the option callbacks use, must refuse them all.
_BAD_MODES_ONLY_THE_REGEX_CATCHES = (
    " 750",  # leading whitespace int() silently strips
    "7_5_0",  # underscore digit-group separator int() accepts
    "\uff17\uff15\uff10",  # fullwidth digits ("750"), a Unicode decimal digit form int() accepts
    "\u0667\u0665\u0660",  # Arabic-Indic digits ("750"), same reason
)

_BAD_MODES = (
    "-1",
    "+7",
    "10000",
    "77777777777777777777",
    "0x1ff",
    *_BAD_MODES_ONLY_THE_REGEX_CATCHES,
    "0O750",  # capital 'O': only lowercase '0o' is the accepted prefix spelling
    "",  # empty string: no digits at all
    "0o",  # prefix with no digits following it
)

_GOOD_MODES = ("750", "0o750", "700", "0000750", "755")

#: Parse cleanly but are unsafe on a directory that can hold secrets (C1 decision 7), each with
#: the phrase the refusal must name so the owner sees WHICH bit was the problem. Group write
#: counts like world write: a group can be every local account.
_UNSAFE_DIR_MODES = (
    ("7777", "setuid"),
    ("4750", "setuid"),
    ("2750", "setgid"),
    ("1750", "sticky"),
    ("777", "world write"),
    ("770", "group write"),
    ("0", "owner rwx"),
    ("650", "owner rwx"),
)
_UNSAFE_FILE_MODES = (
    ("4640", "setuid"),
    ("666", "world write"),
    ("660", "group write"),
    ("0", "owner rw"),
    ("440", "owner rw"),
    ("750", "execute bit"),
)
_GOOD_FILE_MODES = ("640", "600", "0o644")


@pytest.mark.os_agnostic
@pytest.mark.parametrize("bad_mode", _BAD_MODES)
def test_when_dir_mode_is_out_of_range_or_malformed_it_is_rejected(
    cli_runner: CliRunner,
    inject_deploy_configuration: Callable[[Callable[..., list[Path]]], Callable[[], Any]],
    bad_mode: str,
) -> None:
    """A --dir-mode value outside 0..0o7777, or not a plain octal literal, must be a usage
    error: it must never reach deploy_configuration (which would chmod with it)."""
    called: list[Any] = []

    def mock_deploy(
        *,
        targets: Any,
        force: bool = False,
        profile: str | None = None,
        set_permissions: bool | None = None,
        dir_mode: int | None = None,
        file_mode: int | None = None,
        permission_overrides: Mapping[str, object] | None = None,
    ) -> list[Any]:
        called.append(dir_mode)
        return []

    factory = inject_deploy_configuration(mock_deploy)

    result: Result = cli_runner.invoke(
        cli_mod.cli, ["config-deploy", "--target", "user", "--dir-mode", bad_mode], obj=factory
    )

    assert result.exit_code == 2  # click usage error
    assert not called


@pytest.mark.os_agnostic
@pytest.mark.parametrize("bad_mode", _BAD_MODES)
def test_when_file_mode_is_out_of_range_or_malformed_it_is_rejected(
    cli_runner: CliRunner,
    inject_deploy_configuration: Callable[[Callable[..., list[Path]]], Callable[[], Any]],
    bad_mode: str,
) -> None:
    """Same rejection for --file-mode."""
    called: list[Any] = []

    def mock_deploy(
        *,
        targets: Any,
        force: bool = False,
        profile: str | None = None,
        set_permissions: bool | None = None,
        dir_mode: int | None = None,
        file_mode: int | None = None,
        permission_overrides: Mapping[str, object] | None = None,
    ) -> list[Any]:
        called.append(file_mode)
        return []

    factory = inject_deploy_configuration(mock_deploy)

    result: Result = cli_runner.invoke(
        cli_mod.cli, ["config-deploy", "--target", "user", "--file-mode", bad_mode], obj=factory
    )

    assert result.exit_code == 2  # click usage error
    assert not called


@pytest.mark.os_agnostic
@pytest.mark.parametrize("good_mode", _GOOD_MODES)
def test_when_dir_mode_is_a_valid_octal_literal_it_is_accepted(
    cli_runner: CliRunner,
    inject_deploy_configuration: Callable[[Callable[..., list[Path]]], Callable[[], Any]],
    good_mode: str,
) -> None:
    """A well-formed octal literal within range still deploys."""
    captured: list[int | None] = []

    def mock_deploy(
        *,
        targets: Any,
        force: bool = False,
        profile: str | None = None,
        set_permissions: bool | None = None,
        dir_mode: int | None = None,
        file_mode: int | None = None,
        permission_overrides: Mapping[str, object] | None = None,
    ) -> list[Any]:
        captured.append(dir_mode)
        return []

    factory = inject_deploy_configuration(mock_deploy)

    result: Result = cli_runner.invoke(
        cli_mod.cli, ["config-deploy", "--target", "user", "--dir-mode", good_mode], obj=factory
    )

    expected = int(good_mode[2:], 8) if good_mode.startswith("0o") else int(good_mode, 8)
    assert result.exit_code == 0
    assert captured == [expected]


def _recording_deploy(captured: list[tuple[int | None, int | None]]) -> Callable[..., list[Path]]:
    def deploy(
        *,
        targets: Any,
        force: bool = False,
        profile: str | None = None,
        set_permissions: bool | None = None,
        dir_mode: int | None = None,
        file_mode: int | None = None,
        permission_overrides: Mapping[str, object] | None = None,
    ) -> list[Path]:
        captured.append((dir_mode, file_mode))
        return []

    return deploy


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("mode", "named"), _UNSAFE_DIR_MODES)
def test_when_dir_mode_is_unsafe_it_is_refused_naming_the_bit(
    cli_runner: CliRunner,
    inject_deploy_configuration: Callable[[Callable[..., list[Path]]], Callable[[], Any]],
    mode: str,
    named: str,
) -> None:
    """C1 decision 7: special bits, world-write and a directory its owner cannot enter are
    refused before anything is created, and the refusal says which bit it was."""
    captured: list[tuple[int | None, int | None]] = []
    factory = inject_deploy_configuration(_recording_deploy(captured))
    result = cli_runner.invoke(cli_mod.cli, ["config-deploy", "--target", "user", "--dir-mode", mode], obj=factory)
    assert result.exit_code == 2
    assert named in result.output
    assert not captured


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("mode", "named"), _UNSAFE_FILE_MODES)
def test_when_file_mode_is_unsafe_it_is_refused_naming_the_bit(
    cli_runner: CliRunner,
    inject_deploy_configuration: Callable[[Callable[..., list[Path]]], Callable[[], Any]],
    mode: str,
    named: str,
) -> None:
    captured: list[tuple[int | None, int | None]] = []
    factory = inject_deploy_configuration(_recording_deploy(captured))
    result = cli_runner.invoke(cli_mod.cli, ["config-deploy", "--target", "user", "--file-mode", mode], obj=factory)
    assert result.exit_code == 2
    assert named in result.output
    assert not captured


@pytest.mark.os_agnostic
@pytest.mark.parametrize("mode", _GOOD_FILE_MODES)
def test_when_file_mode_is_safe_it_is_accepted(
    cli_runner: CliRunner,
    inject_deploy_configuration: Callable[[Callable[..., list[Path]]], Callable[[], Any]],
    mode: str,
) -> None:
    captured: list[tuple[int | None, int | None]] = []
    factory = inject_deploy_configuration(_recording_deploy(captured))
    result = cli_runner.invoke(cli_mod.cli, ["config-deploy", "--target", "user", "--file-mode", mode], obj=factory)
    assert result.exit_code == 0
    assert captured == [(None, int(mode.removeprefix("0o"), 8))]


# ======================== --set override preservation ========================


@pytest.mark.os_agnostic
def test_when_config_subcommand_profile_reloads_it_preserves_root_set_overrides(
    cli_runner: CliRunner,
    config_factory: Callable[[dict[str, Any]], Config],
    monkeypatch: pytest.MonkeyPatch,
    clear_config_cache: None,
    production_factory: Callable[[], Any],
) -> None:
    """Root --set overrides must be reapplied when config --profile reloads config.

    When a user invokes:
        cli --set section.key=override config --profile test

    The subcommand-level profile triggers a config reload. The root-level
    --set overrides must be reapplied to the new config.
    """
    base_config = config_factory({"section": {"key": "original"}})

    # get_config is called twice: first in root.py, second in config.py (profile reload)
    call_count = {"value": 0}

    def mock_get_config(*, profile: str | None = None, **_kwargs: Any) -> Config:
        call_count["value"] += 1
        return base_config

    monkeypatch.setattr(config_mod, "get_config", mock_get_config)

    result: Result = cli_runner.invoke(
        cli_mod.cli,
        ["--set", "section.key=overridden", "config", "--profile", "test", "--format", "json"],
        obj=production_factory,
    )

    assert result.exit_code == 0
    # Override was applied (verify in output)
    assert "overridden" in result.stdout
    # Original value should not appear
    assert '"original"' not in result.stdout


@pytest.mark.os_agnostic
def test_when_config_subcommand_has_no_profile_it_uses_stored_config_with_overrides(
    cli_runner: CliRunner,
    config_cli_context: Callable[[dict[str, Any]], Callable[[], Any]],
) -> None:
    """Without subcommand --profile, config uses already-overridden config from context."""
    factory = config_cli_context({"section": {"key": "original"}})

    result: Result = cli_runner.invoke(
        cli_mod.cli,
        ["--set", "section.key=overridden", "config", "--format", "json"],
        obj=factory,
    )

    assert result.exit_code == 0
    assert "overridden" in result.stdout
    assert '"original"' not in result.stdout


@pytest.mark.os_agnostic
def test_config_shows_a_bidi_override_in_a_value_escaped_in_both_formats(
    cli_runner: CliRunner,
    config_cli_context: Callable[[dict[str, Any]], Callable[[], Any]],
) -> None:
    # The override would reverse the rest of the line on the operator's terminal.
    factory = config_cli_context({"probe": {"name": "left\u202eright"}})

    human = cli_runner.invoke(cli_mod.cli, ["config", "--section", "probe"], obj=factory)
    as_json = cli_runner.invoke(cli_mod.cli, ["config", "--format", "json", "--section", "probe"], obj=factory)

    assert (human.exit_code, as_json.exit_code) == (0, 0)
    assert "\u202e" not in human.stdout
    assert 'name = "left\\u202eright"' in human.stdout
    assert "\u202e" not in as_json.stdout
    assert pydantic_core.from_json(as_json.stdout) == {"probe": {"name": "left\u202eright"}}
