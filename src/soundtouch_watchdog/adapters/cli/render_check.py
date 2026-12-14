"""Render a check result as a table for people or one JSON envelope for machines."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from soundtouch_watchdog.application.check import CheckVerdict

from . import safe_console
from .json_output import terminal_json

if TYPE_CHECKING:
    from collections.abc import Sequence

    from soundtouch_watchdog.application.check import CheckResult
    from soundtouch_watchdog.domain.findings import Finding
    from soundtouch_watchdog.domain.readings import SpeakerReading

__all__ = ["RefusalProblem", "render_error_json", "render_json", "render_table"]

_VERDICT_NAMES = {CheckVerdict.FINE: "fine", CheckVerdict.FINDINGS: "findings", CheckVerdict.UNKNOWN: "unknown"}


def render_json(result: CheckResult, *, stations_probed: bool) -> str:
    """The envelope ``{ok, command, data, skipped}``; enum members are rendered by ``.value``."""
    data: dict[str, Any] = {
        "verdict": _VERDICT_NAMES[result.verdict],
        "reason": result.reason,
        "checked_at": result.checked_at,
        "service": _service_json(result),
        "speakers": [_speaker_json(r, result.findings) for r in result.site.speakers],
        "findings": [_finding_json(f) for f in result.findings],
    }
    envelope = {
        "ok": result.verdict is CheckVerdict.FINE,
        "command": "check",
        "data": data,
        "skipped": [] if stations_probed else ["stations"],
    }
    return terminal_json(envelope)


@dataclass(frozen=True, slots=True)
class RefusalProblem:
    """One problem of a refusal, by its own kind.

    Attributes:
        kind: The problem's kind (``config``, ``state-missing``, ``lookup-unanswered``, ...).
        message: Its line, as the owner reads it.
    """

    kind: str
    message: str


def render_error_json(*, command: str, kind: str, problems: Sequence[RefusalProblem]) -> str:
    """The envelope for a command that failed before it had a result: ``{ok, command, error}``.

    ``error.kind`` is the refusal's, ``error.message`` every problem joined with ``"; "``, and
    ``error.problems`` each problem with its own kind, so a reader can tell problems of different
    kinds apart (a missing state file beside an unanswered lookup); a reader that knows only
    ``kind`` and ``message`` reads the refusal as before.

    Examples:
        >>> import json
        >>> problems = [RefusalProblem("config", "x"), RefusalProblem("lookup-unanswered", "y")]
        >>> envelope = json.loads(render_error_json(command="check", kind="config", problems=problems))
        >>> envelope["ok"], envelope["command"], envelope["error"]["kind"], envelope["error"]["message"]
        (False, 'check', 'config', 'x; y')
        >>> envelope["error"]["problems"]
        [{'kind': 'config', 'message': 'x'}, {'kind': 'lookup-unanswered', 'message': 'y'}]
    """
    listed = [{"kind": problem.kind, "message": problem.message} for problem in problems]
    message = "; ".join(problem.message for problem in problems)
    envelope = {"ok": False, "command": command, "error": {"kind": kind, "message": message, "problems": listed}}
    return terminal_json(envelope)


def render_table(result: CheckResult) -> str:
    """One line per speaker, then each finding with its fix.

    Every field that can hold text a speaker or the AfterTouch service reported (a name, the
    service version, a finding's subject name or detail) is stripped of control characters
    before it joins a line: none of it is trusted, and this is a real terminal, not JSON.
    """
    service = result.site.service
    version = safe_console.strip_control_characters(service.version) or "version unknown"
    lines = [f"service  {service.status.value}  {version}"]
    if result.reason:
        lines.append(f"could not tell: {result.reason}")
    for reading in result.site.speakers:
        kinds = ", ".join(f.kind.value for f in result.findings if f.subject == reading.device.device_id) or "ok"
        name = safe_console.strip_control_characters(reading.device.name)
        lines.append(f"{name:<24} {reading.device.ip:<16} {kinds}")
    for finding in result.findings:
        subject_name = safe_console.strip_control_characters(finding.subject_name)
        detail = safe_console.strip_control_characters(finding.detail)
        lines.extend(("", f"[{finding.kind.value}] {subject_name}: {detail}", f"    fix: {finding.kind.fix}"))
    return "\n".join(lines)


def _service_json(result: CheckResult) -> dict[str, Any]:
    """The service block; ``registry`` is null when the BMX registry could not be read."""
    service = result.site.service
    registry = (
        None if service.registry is None else [{"name": s.name, "base_url": s.base_url} for s in service.registry]
    )
    return {
        "status": service.status.value,
        "version": service.version,
        "error": service.error,
        "url": service.url,
        "registry": registry,
    }


def _speaker_json(reading: SpeakerReading, findings: tuple[Finding, ...]) -> dict[str, Any]:
    return {
        "name": reading.device.name,
        "ip": reading.device.ip,
        "device_id": reading.device.device_id,
        "reachable": reading.reachable,
        "presets": len(reading.presets),
        "radio_ready": reading.radio_ready,
        "findings": [f.kind.value for f in findings if f.subject == reading.device.device_id],
    }


def _finding_json(finding: Finding) -> dict[str, Any]:
    return {
        "kind": finding.kind.value,
        "subject": finding.subject,
        "subject_name": finding.subject_name,
        "detail": finding.detail,
        "fix": finding.kind.fix,
        "alerts": finding.kind.alerts,
    }
