"""One account of two speakers whose service copy lost a button, built by hand for the repair tests.

Test support that lives in ``src`` by ADR 0001, like the other doubles here. The planning, account
view and choice tests all judge the same picture: two speakers of one account, each holding six
Orion stations, and the account's stored copy without button 3. Building it in one place keeps
those tests from drifting apart in how a preset, a stored row or a reading is spelled.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING

from soundtouch_watchdog.adapters.memory.site import FakeSite, FakeSpeaker
from soundtouch_watchdog.domain.ahead_note import NotedTime
from soundtouch_watchdog.domain.findings import FindingKind
from soundtouch_watchdog.domain.locations import orion_location
from soundtouch_watchdog.domain.readings import DeviceRef, Preset, RowVerdict, SpeakerInfo, SpeakerReading, StoredRow
from soundtouch_watchdog.domain.repair import RepairPlan
from soundtouch_watchdog.domain.repair_types import AccountView, RepairAction, RepairWrite, SpeakerView

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "ACCOUNT",
    "NOW",
    "OTHER_ACCOUNT",
    "PEER",
    "SERVICE",
    "SIX",
    "STREAMS",
    "TARGET",
    "THIN_AT_3",
    "account_plan",
    "account_site",
    "account_view",
    "add_other_account",
    "adopt_write",
    "orion_preset",
    "orion_row",
    "orion_rows",
    "presets_body",
    "slot_times",
    "speaker_reading",
    "stored_body",
    "with_slot_times",
]

#: The service as the watchdog and the speakers reach it.
SERVICE = "http://192.0.2.10:8000"
#: The account both speakers belong to.
ACCOUNT = "1000001"
#: A second account, ending like :data:`ACCOUNT` in its last six characters.
OTHER_ACCOUNT = "2000001"
#: The pass's epoch seconds.
NOW = 1_790_519_117
#: The six stations, button 1 to 6.
STREAMS = tuple(f"https://radio{n}.example.com/live" for n in range(1, 7))
#: The speaker a repair would adopt from.
TARGET = DeviceRef(ip="192.0.2.11", device_id="F0F000000001", name="Speaker 1")
#: The other speaker of the account.
PEER = DeviceRef(ip="192.0.2.12", device_id="F0F000000002", name="Speaker 2")


def orion_preset(
    slot: int, stream: str, *, location: str | None = None, name: str | None = None, service: str = ""
) -> Preset:
    """Button ``slot`` holding ``stream`` as an Orion station named ``Station <slot>``.

    Args:
        slot: The button.
        stream: The stream the station plays.
        location: The location as written; the Orion location of ``stream`` when ``None``.
        name: The station name; ``Station <slot>`` when ``None``.
        service: Spell the Orion location absolute at this service; relative when empty.

    Returns:
        The preset.

    Examples:
        >>> orion_preset(3, STREAMS[2]).name
        'Station 3'
    """
    station = name if name is not None else f"Station {slot}"
    where = location if location is not None else orion_location(stream, station, service=service)
    return Preset(slot=slot, name=station, source="LOCAL_INTERNET_RADIO", location=where, stream=stream)


def orion_row(slot: int, stream: str, verdict: RowVerdict = RowVerdict.OK) -> StoredRow:
    """The service's copy holding ``stream`` for button ``slot``, judged ``verdict``.

    Examples:
        >>> orion_row(2, STREAMS[1]).index
        1
    """
    location = orion_location(stream, f"Station {slot}")
    return StoredRow(index=slot - 1, slot=slot, verdict=verdict, location=location, name=f"Station {slot}")


def orion_rows(*missing: int) -> tuple[StoredRow, ...]:
    """The account's copy of the six stations without the buttons in ``missing``.

    Examples:
        >>> [row.slot for row in orion_rows(3)]
        [1, 2, 4, 5, 6]
    """
    return tuple(orion_row(slot, stream) for slot, stream in enumerate(STREAMS, start=1) if slot not in missing)


#: Every button of a speaker of the account.
SIX = tuple(orion_preset(slot, stream) for slot, stream in enumerate(STREAMS, start=1))
#: The account's copy lost button 3: what every speaker of the account reads, since it is shared.
THIN_AT_3 = orion_rows(3)


def stored_body(rows: tuple[StoredRow, ...]) -> bytes:
    """The service's stored-presets answer holding ``rows``, as ``FakeSite.stored`` serves it.

    Examples:
        >>> b'"slot":3' in stored_body(orion_rows())
        True
    """
    data = [
        {"index": r.index, "slot": r.slot, "location": r.location, "name": r.name, "verdict": r.verdict.value}
        for r in rows
    ]
    return json.dumps({"success": True, "data": {"available": True, "rows": data}}, separators=(",", ":")).encode()


def speaker_reading(
    device: DeviceRef,
    *,
    presets: tuple[Preset, ...] = SIX,
    rows: tuple[StoredRow, ...] | None = THIN_AT_3,
    account: str = ACCOUNT,
) -> SpeakerReading:
    """``device`` answering as itself with ``presets``, its radio source READY, and ``rows`` as its copy.

    Args:
        device: The speaker.
        presets: Its buttons.
        rows: The service's copy for it; ``None`` when the copy was not read.
        account: The account it reports.

    Returns:
        The reading.

    Examples:
        >>> speaker_reading(TARGET).info.account
        '1000001'
    """
    return SpeakerReading(
        device=device,
        reachable=True,
        info=SpeakerInfo(device_id=device.device_id, name=device.name, account=account, marge_url=SERVICE),
        presets=presets,
        radio_ready=True,
        stored_rows=rows,
    )


def account_view(
    *,
    at: int,
    slot_since: Mapping[str, Mapping[int, int]],
    devices: tuple[DeviceRef, ...] = (TARGET, PEER),
    presets: tuple[Preset, ...] = SIX,
    rows: tuple[StoredRow, ...] = THIN_AT_3,
) -> AccountView:
    """Every speaker in ``devices`` seen holding ``presets`` with ``rows`` as its copy, unchanged since ``at``.

    Args:
        at: When the account last changed.
        slot_since: Each speaker's slot times, by device id; a speaker not named has none.
        devices: The speakers of the account.
        presets: What each of them holds.
        rows: The account's copy, as each of them reads it.

    Returns:
        The view.

    Examples:
        >>> sorted(account_view(at=NOW, slot_since={}).speakers) == [TARGET.device_id, PEER.device_id]
        True
    """
    speakers = {
        d.device_id: SpeakerView(presets=presets, stored=rows, slot_since=_taken(slot_since.get(d.device_id, {})))
        for d in devices
    }
    return AccountView(NotedTime(at), speakers)


def _taken(slot_since: Mapping[int, int]) -> dict[int, NotedTime]:
    return {slot: NotedTime(at) for slot, at in slot_since.items()}


def with_slot_times(view: AccountView, slot_since: Mapping[str, Mapping[int, int]]) -> AccountView:
    """``view`` with every speaker's slot times replaced by ``slot_since`` (none for a speaker not named).

    Examples:
        >>> slot_times(with_slot_times(account_view(at=NOW, slot_since={}), {TARGET.device_id: {3: NOW}}))
        {'F0F000000001': {3: 1790519117}}
    """
    speakers = {
        device_id: replace(speaker, slot_since=_taken(slot_since.get(device_id, {})))
        for device_id, speaker in view.speakers.items()
    }
    return replace(view, speakers=speakers)


def slot_times(view: AccountView) -> dict[str, dict[int, int]]:
    """Every speaker of ``view`` that has a slot time, with its slot times as they were taken, to compare.

    Examples:
        >>> slot_times(account_view(at=NOW, slot_since={PEER.device_id: {3: NOW}}))
        {'F0F000000002': {3: 1790519117}}
    """
    return {
        device_id: {slot: since.own for slot, since in speaker.slot_since.items()}
        for device_id, speaker in view.speakers.items()
        if speaker.slot_since
    }


def adopt_write(slot: int = 3, *, device: DeviceRef = TARGET) -> RepairWrite:
    """The adopt of ``device``'s own station on button ``slot``.

    Examples:
        >>> adopt_write().name
        'Station 3'
    """
    preset = orion_preset(slot, STREAMS[slot - 1])
    return RepairWrite(
        action=RepairAction.ADOPT,
        device=device,
        slot=slot,
        location=preset.location,
        name=preset.name,
    )


def account_plan(*slots: int, quiet_since: int = NOW - 600) -> RepairPlan:
    """The plan adopting ``slots`` (button 3 when none) from :data:`TARGET` into the account's copy.

    Made from the target's reading with the copy lost button 3, the account last changed at
    ``quiet_since``.

    Examples:
        >>> [write.slot for write in account_plan().writes]
        [3]
    """
    return RepairPlan(
        account=ACCOUNT,
        kind=FindingKind.ACCOUNT_SHORT,
        target=TARGET,
        writes=tuple(adopt_write(slot) for slot in slots or (3,)),
        planned_from=speaker_reading(TARGET),
        account_devices=(TARGET, PEER),
        quiet_view=account_view(at=quiet_since, slot_since={}),
    )


def presets_body(presets: tuple[Preset, ...] = SIX) -> bytes:
    """A speaker's ``/presets`` answer holding ``presets``.

    Examples:
        >>> presets_body().count(b"<preset ")
        6
    """
    items = "".join(
        f'<preset id="{p.slot}" createdOn="1" updatedOn="1"><ContentItem source="{p.source}" type="stationurl" '
        f'location="{p.location}"><itemName>{p.name}</itemName></ContentItem></preset>'
        for p in presets
    )
    return f'<?xml version="1.0" encoding="UTF-8" ?><presets>{items}</presets>'.encode()


def _info_body(device: DeviceRef) -> bytes:
    return (
        f'<?xml version="1.0" encoding="UTF-8" ?><info deviceID="{device.device_id}"><name>{device.name}</name>'
        f"<type>SoundTouch 30</type><margeAccountUUID>{ACCOUNT}</margeAccountUUID><margeURL>{SERVICE}</margeURL>"
        "</info>"
    ).encode()


def _fake_speaker(device: DeviceRef) -> FakeSpeaker:
    return FakeSpeaker(
        device_id=device.device_id,
        name=device.name,
        info=_info_body(device),
        presets=presets_body(),
        sources=(
            f'<?xml version="1.0" encoding="UTF-8" ?><sources deviceID="{device.device_id}">'
            '<sourceItem source="LOCAL_INTERNET_RADIO" status="READY" isLocal="false" multiroomallowed="true" />'
            "</sources>"
        ).encode(),
        now_playing=(
            f'<?xml version="1.0" encoding="UTF-8" ?><nowPlaying deviceID="{device.device_id}" source="STANDBY">'
            '<ContentItem source="STANDBY" isPresetable="false" /></nowPlaying>'
        ).encode(),
        clock_time=f'<?xml version="1.0" encoding="UTF-8" ?><clockTime utcTime="{NOW}" />'.encode(),
    )


def add_other_account(site: FakeSite) -> tuple[str, str]:
    """Two more speakers in :data:`OTHER_ACCOUNT`, modelled on the first two, its copy also without button 3.

    Returns:
        Their addresses, the first one modelled on :data:`TARGET`.

    Examples:
        >>> site = account_site()
        >>> add_other_account(site)
        ('192.0.2.21', '192.0.2.22')
    """
    ips = ("192.0.2.21", "192.0.2.22")
    for ip, (ref, number) in zip(ips, ((TARGET, "000021"), (PEER, "000022")), strict=True):
        model = site.speakers[ref.ip]
        device_id = f"F0F000{number}"
        site.add_speaker(
            ip,
            FakeSpeaker(
                device_id=device_id,
                name=f"Other {number}",
                info=model.info.replace(ref.device_id.encode(), device_id.encode())
                .replace(ref.name.encode(), f"Other {number}".encode())
                .replace(ACCOUNT.encode(), OTHER_ACCOUNT.encode()),
                presets=model.presets,
                sources=model.sources.replace(ref.device_id.encode(), device_id.encode()),
                now_playing=model.now_playing.replace(ref.device_id.encode(), device_id.encode()),
                clock_time=model.clock_time,
            ),
        )
        site.stored[ip] = stored_body(THIN_AT_3)
    return ips


def account_site() -> FakeSite:
    """The account served over HTTP: both speakers holding :data:`SIX`, the service's copy without button 3.

    Examples:
        >>> sorted(account_site().speakers) == [TARGET.ip, PEER.ip]
        True
    """
    site = FakeSite(SERVICE)
    for device in (TARGET, PEER):
        site.add_speaker(device.ip, _fake_speaker(device))
        site.stored[device.ip] = stored_body(THIN_AT_3)
    return site
