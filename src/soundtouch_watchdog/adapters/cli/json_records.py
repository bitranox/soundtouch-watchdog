"""The JSON form of a record more than one command's ``--json`` envelope shows, written once.

Contents
--------
* :func:`latch_json` - a repair latch: since, reason, detail and the hint a person reads beside it
* :func:`open_repair_json` - a repair the state holds as not ended: account, start and speakers
* :func:`open_press_json` - a POWER press the state holds as not ended: device id, name and start
* :func:`held_speaker_json` - a speaker a POWER press did not clear: device id, name, press and result
* :func:`device_json` - a speaker: device id, name and address
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from soundtouch_watchdog.domain.account_report import spread_hint
from soundtouch_watchdog.domain.baseline import shortened_account

if TYPE_CHECKING:
    from soundtouch_watchdog.domain.account_repair import OpenPress, OpenRepair, RepairLatch, WedgeEntry
    from soundtouch_watchdog.domain.readings import DeviceRef

__all__ = ["device_json", "held_speaker_json", "latch_json", "open_press_json", "open_repair_json"]


def latch_json(latch: RepairLatch) -> dict[str, Any]:
    """A repair latch as ``self-check`` and ``repair-reset`` show it.

    Examples:
        >>> from soundtouch_watchdog.domain.account_repair import LatchReason, RepairLatch
        >>> latch_json(RepairLatch(since=60, reason=LatchReason.INTERRUPTED, detail="interrupted"))
        {'since': 60, 'reason': 'interrupted', 'detail': 'interrupted', 'hint': None}
    """
    return {"since": latch.since, "reason": latch.reason.value, "detail": latch.detail, "hint": spread_hint(latch)}


def open_repair_json(repair: OpenRepair, *, width: int) -> dict[str, Any]:
    """A repair not ended, its account shown by its last ``width`` characters.

    Examples:
        >>> from soundtouch_watchdog.domain.account_repair import OpenRepair
        >>> open_repair_json(OpenRepair("1000001", 60, ("F0F000000001",)), width=4)
        {'account': '...0001', 'at': 60, 'speakers': ['F0F000000001']}
    """
    return {
        "account": shortened_account(repair.account, width=width),
        "at": repair.at,
        "speakers": list(repair.speakers),
    }


def open_press_json(press: OpenPress) -> dict[str, Any]:
    """A POWER press not ended, by its speaker, as ``self-check`` and ``repair-reset`` name one.

    Examples:
        >>> from soundtouch_watchdog.domain.account_repair import OpenPress
        >>> open_press_json(OpenPress(device_id="F0F000000001", name="Kitchen", at=60))
        {'device_id': 'F0F000000001', 'name': 'Kitchen', 'at': 60}
    """
    return {"device_id": press.device_id, "name": press.name, "at": press.at}


def held_speaker_json(entry: WedgeEntry) -> dict[str, Any]:
    """A speaker a POWER press did not clear, as ``self-check`` and ``release-speaker`` name it.

    Examples:
        >>> from soundtouch_watchdog.domain.account_repair import WedgeEntry
        >>> from soundtouch_watchdog.domain.wedge_repair import AfterPress, WedgeRecord, WedgeResult
        >>> stuck = WedgeRecord(
        ...     at=60, name="Kitchen", account=None, result=WedgeResult.DID_NOT_HOLD, after=AfterPress.STILL_WEDGED
        ... )
        >>> held_speaker_json(WedgeEntry("F0F000000001", stuck))
        {'device_id': 'F0F000000001', 'name': 'Kitchen', 'at': 60, 'result': 'did-not-hold'}
    """
    record = entry.record
    return {"device_id": entry.device_id, "name": record.name, "at": record.at, "result": record.result.value}


def device_json(device: DeviceRef) -> dict[str, str]:
    """A speaker by its device id, name and address.

    Examples:
        >>> from soundtouch_watchdog.domain.readings import DeviceRef
        >>> device_json(DeviceRef(ip="192.0.2.11", device_id="F0F000000001", name="Kitchen"))
        {'device_id': 'F0F000000001', 'name': 'Kitchen', 'ip': '192.0.2.11'}
    """
    return {"device_id": device.device_id, "name": device.name, "ip": device.ip}
