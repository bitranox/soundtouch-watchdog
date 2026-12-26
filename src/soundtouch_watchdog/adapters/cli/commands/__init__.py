"""CLI command implementations.

Collects all subcommand functions and re-exports them for registration
with the root CLI group.

Contents:
    * Info commands from :mod:`.info`
    * Config commands from :mod:`.config`
    * Email commands from :mod:`.email` (subpackage)
    * The watchdog's commands from :mod:`.check`, :mod:`.serve`, :mod:`.accept`,
      :mod:`.alert_trial` (``test-alert``), :mod:`.mail_preview` (``mail-preview``), :mod:`.self_check`,
      :mod:`.repair` (``repair``), :mod:`.repair_reset` (``repair-reset``), :mod:`.release_speaker`
      (``release-speaker``), :mod:`.wifi` (``wifi report``) and :mod:`.install_service`
"""

from __future__ import annotations

from .accept import cli_accept
from .alert_trial import cli_test_alert
from .check import cli_check
from .config import cli_config, cli_config_deploy, cli_config_generate_examples
from .email import cli_send_email, cli_send_notification
from .info import cli_fail, cli_info
from .install_service import cli_install_service
from .mail_preview import cli_mail_preview
from .release_speaker import cli_release_speaker
from .repair import cli_repair
from .repair_reset import cli_repair_reset
from .self_check import cli_self_check
from .serve import cli_serve
from .settings import cli_settings
from .wifi import cli_wifi

__all__ = [
    "cli_accept",
    "cli_check",
    "cli_config",
    "cli_config_deploy",
    "cli_config_generate_examples",
    "cli_fail",
    "cli_info",
    "cli_install_service",
    "cli_mail_preview",
    "cli_release_speaker",
    "cli_repair",
    "cli_repair_reset",
    "cli_self_check",
    "cli_send_email",
    "cli_send_notification",
    "cli_serve",
    "cli_settings",
    "cli_test_alert",
    "cli_wifi",
]
