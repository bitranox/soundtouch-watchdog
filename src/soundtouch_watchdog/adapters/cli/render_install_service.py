"""Render what ``install-service`` wrote and found: the files for ``--print``, lines for the owner, one JSON envelope.

Every line for the terminal goes through the control-character stripper: a problem line quotes
what ``self-check`` or systemctl said. The ``--print`` output is the files themselves, each under a
``#`` header naming its path, so the unit part can be read (or saved) as a unit.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from soundtouch_watchdog.application.install_ports import StopSource
from soundtouch_watchdog.application.install_verdict import Verification
from soundtouch_watchdog.application.systemd_unit import site_said

from . import safe_console
from .json_output import terminal_json

if TYPE_CHECKING:
    from soundtouch_watchdog.application.install_ports import InstallPlan, PlannedFile
    from soundtouch_watchdog.application.install_service import InstallOutcome

__all__ = ["render_install_json", "render_install_text", "render_plan_text"]

_COMMAND = "install-service"
_LABEL_WIDTH = 15


def render_plan_text(plan: InstallPlan) -> str:
    """The unit and the drop-in that would be written, each under a ``# <path>`` header."""
    return "\n".join([*_file_lines(plan.unit), "", *_file_lines(plan.dropin)])


def render_install_text(outcome: InstallOutcome) -> str:
    """What was written and started, every problem, and the outcome's last line.

    Only an install renders this, and every install writes (or finds unchanged) both files before
    anything else can fail.
    """
    plan = outcome.plan
    written = {file.path: file.changed for file in outcome.written}
    lines = [
        _line("unit", f"{plan.unit.path} ({_written(written[plan.unit.path])})"),
        _line("config drop-in", f"{plan.dropin.path} ({_written(written[plan.dropin.path])})"),
        _line("runs as", f"{plan.identity.user}:{plan.identity.group}"),
        _line("executable", str(plan.executable)),
        _line("stop timeout", _stop_timeout(plan)),
        _line("started", "yes" if outcome.started else "no"),
    ]
    # Reported by the check before the start, which they did not stop: serve clears them once it
    # runs, so after the start they count only from the first pass since the start.
    lines.extend(_line("earlier passes", problem) for problem in outcome.before_start)
    # Reported again after a pass since the start, about the same notifier or corrupt file: it
    # stood before the install, so it does not fail it.
    lines.extend(_line("stood before", problem) for problem in outcome.stood_before)
    # Never fails an install, before or after the start: a rollback cannot repair what it names (a
    # damaged sample database moved aside). Not history either: it may have been found at this start.
    lines.extend(_line("never blocks", problem) for problem in outcome.never_blocking)
    label = "pending" if outcome.verification is Verification.NOT_YET_RUN else "problem"
    lines.extend(_line(label, problem) for problem in outcome.problems)
    lines.append(safe_console.strip_control_characters(outcome.summary))
    return "\n".join(lines)


def render_install_json(outcome: InstallOutcome, *, printed_only: bool) -> str:
    """The envelope ``{ok, command, data, skipped}``: the paths, the texts, what was done, the verification."""
    plan = outcome.plan
    data: dict[str, Any] = {
        "printed_only": printed_only,
        "unit_name": plan.unit_name,
        "unit_path": str(plan.unit.path),
        "unit": plan.unit.text,
        "dropin_path": str(plan.dropin.path),
        "dropin": plan.dropin.text,
        "user": plan.identity.user,
        "group": plan.identity.group,
        "executable": str(plan.executable),
        "state_directory": str(plan.state_directory),
        "stop_latency_s": plan.stop.latency_s,
        "timeout_stop_s": plan.timeout_stop_s,
        "stop": {
            "from": plan.stop_source.value,
            "speaker_waves": plan.stop.site.speakers,
            "stream_waves": plan.stop.site.streams,
            "speakers_in_state": plan.stop.speakers_in_state,
        },
        "written": [
            {
                "path": str(file.path),
                "changed": file.changed,
                "replaced": file.replaced,
                "settings_changed": file.settings_changed,
            }
            for file in outcome.written
        ],
        "started": outcome.started,
        "verification": {
            "outcome": outcome.verification.value,
            "exit_code": outcome.exit_code,
            "problems": list(outcome.problems),
            "before_start": list(outcome.before_start),
            "stood_before": list(outcome.stood_before),
            "never_blocking": list(outcome.never_blocking),
            "summary": outcome.summary,
        },
    }
    envelope: dict[str, Any] = {"ok": outcome.exit_code == 0, "command": _COMMAND, "data": data, "skipped": []}
    return terminal_json(envelope)


def _stop_timeout(plan: InstallPlan) -> str:
    whose = (
        f"self-check as {plan.identity.user}"
        if plan.stop_source is StopSource.SELF_CHECK
        else "this command's reading of the configuration"
    )
    return (
        f"{plan.timeout_stop_s} s: the longest stop of serve is {plan.stop.latency_s:g} s, {site_said(plan.stop)} "
        f"(from {whose}); a larger site needs --speakers / --streams"
    )


def _file_lines(planned: PlannedFile) -> list[str]:
    return [f"# {safe_console.strip_control_characters(str(planned.path))}", planned.text.rstrip("\n")]


def _line(label: str, what: str) -> str:
    return safe_console.strip_control_characters(f"{label + ':':<{_LABEL_WIDTH}} {what}")


def _written(changed: bool) -> str:
    return "written" if changed else "unchanged"
