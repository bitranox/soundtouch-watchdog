"""Render what ``accept`` decided: lines for the owner, or one JSON envelope for machines.

Every name a speaker or the service reported is stripped of control characters before it joins a
line (it is untrusted text on a real terminal), and every account id is shortened to its last four
characters, as in the watchdog's messages (decision 13).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from soundtouch_watchdog.domain.baseline import account_ending_width, shortened_account
from soundtouch_watchdog.domain.readings import ServiceStatus

from . import safe_console
from .json_output import terminal_json
from .json_records import device_json

if TYPE_CHECKING:
    from soundtouch_watchdog.application.accept import AcceptOutcome
    from soundtouch_watchdog.domain.accept import Acceptance, AcceptedSpeaker
    from soundtouch_watchdog.domain.readings import DeviceRef
    from soundtouch_watchdog.domain.watch import AlertKey, Baseline

__all__ = ["changes", "render_accept_json", "render_accept_text", "succeeded"]

_RETIRED_WHY = "no longer in the service's device list"
_NOT_RETIRED = "no speaker retired: the service did not answer, so its device list was not read"
_PARTLY_READ = (
    "no speaker retired: the service's device list holds entries that are not addresses ({entries});"
    " a speaker may be one of them"
)
_KEPT_WHY = "the reading still raises them"
_LABEL_WIDTH = 13


def changes(speaker: AcceptedSpeaker, *, account_ending_chars: int) -> list[str]:
    """What taking this speaker's reading changes in its last-known-good, one item per change.

    Args:
        speaker: One accepted speaker.
        account_ending_chars: The fewest last characters of an account id shown; more when the
            old and the new account end alike (``alerts.account_ending_chars``).

    Returns:
        The buttons, a station swapped on a button, the account and the name, each as
        ``before -> after``; the buttons taken when it had no last-known-good; ``[]`` when
        nothing changed.
    """
    before, after = speaker.before, speaker.after
    if before is None:
        return [f"first last-known-good, buttons {_slots(after)}"]
    found: list[str] = []
    if _slots(before) != _slots(after):
        found.append(f"buttons {_slots(before)} -> {_slots(after)}")
    swapped = _swapped(before, after)
    if swapped:
        found.append(f"button(s) {', '.join(map(str, swapped))} hold another station")
    if before.account != after.account:
        width = account_ending_width((before.account, after.account), shortest=account_ending_chars)
        found.append(f"account {_account(before.account, width)} -> {_account(after.account, width)}")
    if before.device.name != after.device.name:
        found.append(f"name {_clean(before.device.name)} -> {_clean(after.device.name)}")
    return found


def render_accept_text(outcome: AcceptOutcome, *, account_ending_chars: int) -> str:
    """One line per speaker accepted, retired or not accepted, the cleared and kept keys, and what was saved.

    The state file's own line is printed by the command before anything is read. Accounts show
    at least ``account_ending_chars`` last characters (``alerts.account_ending_chars``).
    """
    acceptance = outcome.acceptance
    lines = [
        _line(
            "accepted",
            speaker.after.device,
            "; ".join(changes(speaker, account_ending_chars=account_ending_chars)) or "unchanged",
        )
        for speaker in acceptance.accepted
    ]
    lines.extend(_line("retired", baseline.device, _RETIRED_WHY) for baseline in acceptance.retired)
    lines.extend(_line("not accepted", refused.device, refused.reason.value) for refused in acceptance.not_accepted)
    if not acceptance.retiring_judged:
        lines.append(_not_retired(outcome))
    lines.append(_keys("cleared", acceptance, acceptance.cleared))
    if acceptance.kept:
        lines.append(f"{_keys('kept', acceptance, acceptance.kept)}: {_KEPT_WHY}")
    lines.append(_verdict(outcome))
    return "\n".join(lines)


def render_accept_json(outcome: AcceptOutcome, *, account_ending_chars: int) -> str:
    """The envelope ``{ok, command, data, skipped}``; ``ok`` when it saved or, dry, would save.

    Accounts show at least ``account_ending_chars`` last characters (``alerts.account_ending_chars``).
    """
    acceptance = outcome.acceptance
    data: dict[str, Any] = {
        "state_file": str(outcome.state_path),
        "dry_run": outcome.dry_run,
        "saved": outcome.saved,
        "stopped": outcome.stopped,
        "service": outcome.site.service.status.value,
        "accepted": [_accepted_json(speaker, account_ending_chars) for speaker in acceptance.accepted],
        "retired": [device_json(baseline.device) for baseline in acceptance.retired],
        "not_accepted": [
            {**device_json(refused.device), "reason": refused.reason.value} for refused in acceptance.not_accepted
        ],
        "retiring_judged": acceptance.retiring_judged,
        "cleared": [_key_json(key) for key in acceptance.cleared],
        "kept": [_key_json(key) for key in acceptance.kept],
    }
    envelope: dict[str, Any] = {"ok": succeeded(outcome), "command": "accept", "data": data, "skipped": []}
    return terminal_json(envelope)


def succeeded(outcome: AcceptOutcome) -> bool:
    """It saved, or as a dry run would have: something was decided and no stop came first."""
    return outcome.acceptance.decided and not outcome.stopped


def _line(label: str, device: DeviceRef, what: str) -> str:
    return f"{label:<{_LABEL_WIDTH}} {_clean(device.name)} ({device.device_id}): {what}"


def _not_retired(outcome: AcceptOutcome) -> str:
    site = outcome.site
    if site.service.status is not ServiceStatus.UP:
        return _NOT_RETIRED
    # repr() as the device-entry finding shows them: whatever the service sent, on one line.
    return _PARTLY_READ.format(entries=_clean(", ".join(map(repr, site.unreadable_device_entries))))


def _keys(what: str, acceptance: Acceptance, keys: tuple[AlertKey, ...]) -> str:
    if not keys:
        return f"alert keys {what}: 0"
    named = ", ".join(f"{key.kind.value}: {_subject_name(acceptance, key.subject)}" for key in keys)
    return f"alert keys {what}: {len(keys)} ({named})"


def _key_json(key: AlertKey) -> dict[str, Any]:
    return {"kind": key.kind.value, "subject": key.subject}


def _subject_name(acceptance: Acceptance, subject: str) -> str:
    for speaker in acceptance.accepted:
        if speaker.device_id == subject:
            return _clean(speaker.after.device.name)
    for baseline in acceptance.retired:
        if baseline.device.device_id == subject:
            return _clean(baseline.device.name)
    return _clean(subject)


def _verdict(outcome: AcceptOutcome) -> str:
    if outcome.stopped:
        return "stopped: nothing saved"
    if not outcome.acceptance.decided:
        return "nothing to accept: nothing saved"
    return "dry run: nothing saved" if outcome.dry_run else "saved"


def _accepted_json(speaker: AcceptedSpeaker, account_ending_chars: int) -> dict[str, Any]:
    before = speaker.before
    # One width for both sides, so an account that changed is told apart in "before" and "after" too.
    accounts = (speaker.after.account, *(() if before is None else (before.account,)))
    width = account_ending_width(accounts, shortest=account_ending_chars)
    return {
        **device_json(speaker.after.device),
        "before": None if before is None else _baseline_json(before, width),
        "after": _baseline_json(speaker.after, width),
        "changes": changes(speaker, account_ending_chars=account_ending_chars),
    }


def _baseline_json(baseline: Baseline, width: int) -> dict[str, Any]:
    return {
        "name": baseline.device.name,
        "account": _account(baseline.account, width),
        "buttons": [preset.slot for preset in baseline.presets],
    }


def _slots(baseline: Baseline) -> str:
    return ", ".join(str(preset.slot) for preset in baseline.presets) or "none"


def _swapped(before: Baseline, after: Baseline) -> list[int]:
    held = {preset.slot: preset.stream for preset in before.presets}
    return [preset.slot for preset in after.presets if preset.slot in held and held[preset.slot] != preset.stream]


def _account(account: str, width: int) -> str:
    return shortened_account(account, width=width) if account else "none"


def _clean(text: str) -> str:
    return safe_console.strip_control_characters(text)
