"""Last-known-good: what only a remembered healthy speaker can reveal, and when to take a new one.

The stored-copy comparison sees a button the speaker lost while the service still holds it. It
cannot see one BOTH sides lost, because they agree; only the speaker's last-known-good remembers
the button was there. The same memory tells a lost or changed account binding apart from one that
was never set, and keeps a speaker the service stopped listing on watch.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings
from soundtouch_watchdog.domain.baseline import baseline_findings, merge_findings, promote
from soundtouch_watchdog.domain.findings import Finding, FindingKind
from soundtouch_watchdog.domain.observe import observe
from soundtouch_watchdog.domain.readings import (
    RADIO_SOURCE,
    DeviceListing,
    DeviceRef,
    Preset,
    RowVerdict,
    ServiceReading,
    ServiceStatus,
    SiteReading,
    SpeakerInfo,
    SpeakerReading,
    StoredRow,
)
from soundtouch_watchdog.domain.watch import AlertKey, Baseline

K = FindingKind
UP = ServiceReading(ServiceStatus.UP, version="v0.137.1")
DOWN = ServiceReading(ServiceStatus.DOWN, error="connection refused")
ONE = DeviceRef("192.0.2.11", "F0F000000001", "Speaker 1")
ACCOUNT = "1000001"
ENDING = WatchdogSettings().alerts.account_ending_chars
TWO = DeviceRef("192.0.2.12", "F0F000000002", "Speaker 2")
LISTED = DeviceListing((ONE,))
NOW = 1_790_519_117


def _preset(slot: int) -> Preset:
    return Preset(slot, f"Radio {slot}", RADIO_SOURCE, "", f"http://radio.example/{slot}")


def _row(slot: int) -> StoredRow:
    return StoredRow(slot - 1, slot, RowVerdict.OK, f"http://radio.example/{slot}", "")


def _reading(slots: tuple[int, ...], *, stored: tuple[int, ...] | None, account: str = ACCOUNT) -> SpeakerReading:
    return SpeakerReading(
        device=ONE,
        reachable=True,
        info=SpeakerInfo(ONE.device_id, ONE.name, account, "http://192.0.2.10:8000"),
        presets=tuple(_preset(s) for s in slots),
        radio_ready=True,
        clock_epoch=NOW,
        stored_rows=None if stored is None else tuple(_row(s) for s in stored),
    )


def _baseline(*slots: int, account: str = ACCOUNT) -> Baseline:
    return Baseline(device=ONE, account=account, presets=tuple(_preset(s) for s in slots), taken_at=NOW - 3600)


def _findings(
    reading: SpeakerReading,
    baseline: Baseline,
    *,
    service: ServiceReading = UP,
    listing: DeviceListing = LISTED,
    others: tuple[SpeakerReading, ...] = (),
) -> list[tuple[FindingKind, str]]:
    site = SiteReading(service, (reading, *others))
    return [
        (f.kind, f.detail)
        for f in baseline_findings(site, {ONE.device_id: baseline}, listing=listing, account_ending_chars=ENDING)
    ]


# --- presets -----------------------------------------------------------------------------------


def test_a_button_both_sides_lost_is_short() -> None:
    # Button 3 is gone from the speaker AND the service's copy: they agree, so the stored-copy
    # comparison is clean. Only the last-known-good knows it was there.
    found = _findings(_reading((1, 2), stored=(1, 2)), _baseline(1, 2, 3))
    assert found == [(K.SHORT, "button(s) 3 gone from the speaker and the service since last-known-good")]


def test_a_button_the_service_still_holds_is_left_to_the_stored_copy_comparison() -> None:
    assert _findings(_reading((1, 2), stored=(1, 2, 3)), _baseline(1, 2, 3)) == []


def test_a_button_the_speaker_still_holds_is_not_short() -> None:
    assert _findings(_reading((1, 2, 3), stored=(1, 2)), _baseline(1, 2, 3)) == []


def test_a_speaker_with_no_account_says_nothing_about_lost_buttons() -> None:
    # The service files such a speaker under 'default', a copy that is not this speaker's, so
    # "gone from the service" would be a claim about somebody else's presets.
    reading = _reading((1, 2), stored=(1, 2), account="")
    assert _findings(reading, _baseline(1, 2, 3, account="")) == []


@pytest.mark.parametrize(
    "reading",
    [
        _reading((1, 2), stored=(1, 2)),
        _reading((1, 2), stored=(1, 2), account=""),
        _reading((1, 2), stored=(1, 2), account="2000002"),
        _reading((1, 2), stored=None),
    ],
    ids=["account", "no-account", "other-account", "no-stored-rows"],
)
def test_every_speaker_finding_from_the_last_known_good_is_one_the_pass_can_clear(reading: SpeakerReading) -> None:
    # A finding judged from the READING (the account binding, lost buttons) must be one that
    # reading could also clear by its absence, or it is a claim the reading was not in a position
    # to make. The device-list cause is judged from the list instead, so the speaker stays listed
    # here and the list cannot raise anything.
    site = SiteReading(UP, (reading,))
    seen = observe(site, expected=frozenset({ONE.device_id}), last_seen={}, stations_probed=False)
    for finding in baseline_findings(
        site, {ONE.device_id: _baseline(1, 2, 3)}, listing=LISTED, account_ending_chars=ENDING
    ):
        assert seen.covers(AlertKey.of(finding)), finding


def test_a_speaker_read_without_its_stored_rows_says_nothing_about_lost_buttons() -> None:
    assert _findings(_reading((1, 2), stored=None), _baseline(1, 2, 3)) == []


def test_presets_of_a_speaker_whose_radio_is_not_ready_are_not_judged() -> None:
    reading = replace(_reading((), stored=()), radio_ready=False)
    assert _findings(reading, _baseline(1, 2, 3)) == []


def test_presets_of_a_wedged_speaker_are_not_judged() -> None:
    reading = replace(_reading((), stored=()), wedged=True)
    assert _findings(reading, _baseline(1, 2, 3)) == []


# --- the account binding -----------------------------------------------------------------------


def test_a_lost_account_binding_has_fallen_off() -> None:
    found = _findings(_reading((1,), stored=(1,), account=""), _baseline(1))
    assert found == [(K.FELL_OFF, "account binding lost (was ...0001)")]


def test_a_changed_account_binding_has_fallen_off_and_names_both_shortened() -> None:
    found = _findings(_reading((1,), stored=(1,), account="2000002"), _baseline(1))
    assert found == [(K.FELL_OFF, "account binding changed (was ...0001, now ...0002)")]


def test_a_changed_account_ending_like_the_old_one_shows_enough_to_tell_them_apart() -> None:
    found = _findings(_reading((1,), stored=(1,), account="2000001"), _baseline(1))
    assert found == [(K.FELL_OFF, "account binding changed (was ...1000001, now ...2000001)")]


def test_the_account_detail_shows_the_configured_number_of_last_characters() -> None:
    reading = _reading((1,), stored=(1,), account="2000002")
    site = SiteReading(UP, (reading,))
    found = baseline_findings(site, {ONE.device_id: _baseline(1)}, listing=LISTED, account_ending_chars=6)
    assert [f.detail for f in found] == ["account binding changed (was ...000001, now ...000002)"]
    lost = SiteReading(UP, (_reading((1,), stored=(1,), account=""),))
    found = baseline_findings(lost, {ONE.device_id: _baseline(1)}, listing=LISTED, account_ending_chars=6)
    assert [f.detail for f in found] == ["account binding lost (was ...000001)"]


@pytest.mark.parametrize(
    "unsettled",
    [
        replace(_reading((1,), stored=(1,), account=""), radio_ready=False),
        replace(_reading((1,), stored=(1,), account=""), wedged=True),
    ],
    ids=["radio-not-ready", "wedged"],
)
def test_the_account_binding_is_not_judged_while_the_speaker_is_unsettled(unsettled: SpeakerReading) -> None:
    # Nothing a speaker says about its stored state is judged while its source mounts or it is
    # wedged, and a pass that does not judge the binding must not clear a standing fell-off either.
    assert _findings(unsettled, _baseline(1)) == []
    seen = observe(
        SiteReading(UP, (unsettled,)), expected=frozenset({ONE.device_id}), last_seen={}, stations_probed=False
    )
    assert not seen.covers(AlertKey(K.FELL_OFF, ONE.device_id))


def test_a_finding_names_the_speaker_as_it_calls_itself_now() -> None:
    renamed = replace(
        _reading((1,), stored=(1,), account="2000002"), info=SpeakerInfo(ONE.device_id, "Kitchen", "2000002", "")
    )
    site = SiteReading(UP, (renamed,))
    assert [
        f.subject_name
        for f in baseline_findings(site, {ONE.device_id: _baseline(1)}, listing=LISTED, account_ending_chars=ENDING)
    ] == ["Kitchen"]


def test_a_speaker_that_did_not_answer_says_nothing_about_its_account() -> None:
    gone = SpeakerReading(device=ONE, reachable=False)
    assert _findings(gone, _baseline(1)) == []


# --- missing from the device list ------------------------------------------------------------


def test_a_known_speaker_the_service_no_longer_lists_has_fallen_off() -> None:
    found = _findings(_reading((1,), stored=None), _baseline(1), listing=DeviceListing(()))
    assert found == [(K.FELL_OFF, "no longer in the service's device list")]


def _at(ref: DeviceRef, ip: str) -> DeviceRef:
    return replace(ref, ip=ip)


def _address_only(ip: str) -> DeviceRef:
    return DeviceRef(ip, ip, ip)


def test_a_speaker_whose_address_went_to_a_listed_box_has_fallen_off() -> None:
    # The service dropped speaker 1 and DHCP gave its address to speaker 2, listed under its own
    # id. Speaker 1's address is in the listing, but as somebody else's.
    elsewhere = _at(TWO, ONE.ip)
    at_its_address = SpeakerReading(device=ONE, reachable=False, error="another speaker answers")
    found = _findings(at_its_address, _baseline(1), listing=DeviceListing((elsewhere,)))
    assert found == [(K.FELL_OFF, "no longer in the service's device list")]


def test_a_speaker_answering_where_the_list_names_another_id_has_fallen_off() -> None:
    # Speaker 1 still answers at its address, but the service files that address under speaker 2:
    # only an entry without an id stands for whoever answers there, so speaker 1 is not listed.
    answering = _reading((1,), stored=None)
    found = _findings(answering, _baseline(1), listing=DeviceListing((_at(TWO, ONE.ip),)))
    assert found == [(K.FELL_OFF, "no longer in the service's device list")]


def test_a_speaker_that_moved_to_an_address_only_entry_is_still_listed() -> None:
    # Speaker 1 now answers at .13, which the service lists without info, so under the address.
    moved = replace(_reading((1,), stored=None), device=_at(ONE, "192.0.2.13"))
    at_old_address = SpeakerReading(device=ONE, reachable=False)
    found = _findings(
        at_old_address, _baseline(1), listing=DeviceListing((_address_only("192.0.2.13"),)), others=(moved,)
    )
    assert found == []


def test_a_silent_speaker_at_an_address_only_entry_cannot_be_told_off_the_list() -> None:
    # Nothing answered at speaker 1's last address, which the service lists without info: it may
    # be speaker 1, so nothing is claimed either way.
    gone = SpeakerReading(device=ONE, reachable=False)
    assert _findings(gone, _baseline(1), listing=DeviceListing((_address_only(ONE.ip),))) == []


def test_an_address_only_entry_another_box_answered_at_does_not_list_the_speaker() -> None:
    gone = SpeakerReading(device=ONE, reachable=False, error="another speaker answers")
    other = replace(
        _reading((1,), stored=None), device=_at(TWO, ONE.ip), info=SpeakerInfo(TWO.device_id, TWO.name, "", "")
    )
    found = _findings(gone, _baseline(1), listing=DeviceListing((_address_only(ONE.ip),)), others=(other,))
    assert found == [(K.FELL_OFF, "no longer in the service's device list")]


def test_a_speaker_that_answered_elsewhere_is_not_listed_by_its_old_address() -> None:
    # Its old address is an address-only entry, but it answered at .13, which nothing lists. The
    # finding names it as it calls itself now, not as its last-known-good remembers it.
    moved = replace(
        _reading((1,), stored=None),
        device=_at(ONE, "192.0.2.13"),
        info=SpeakerInfo(ONE.device_id, "Kitchen", ACCOUNT, ""),
    )
    at_old_address = SpeakerReading(device=ONE, reachable=False)
    site = SiteReading(UP, (at_old_address, moved))
    found = baseline_findings(
        site,
        {ONE.device_id: _baseline(1)},
        listing=DeviceListing((_address_only(ONE.ip),)),
        account_ending_chars=ENDING,
    )
    assert [(f.kind, f.subject_name, f.detail) for f in found] == [
        (K.FELL_OFF, "Kitchen", "no longer in the service's device list")
    ]


def test_an_unread_device_list_says_nothing_about_who_is_listed() -> None:
    assert _findings(_reading((1,), stored=None), _baseline(1), service=DOWN, listing=DeviceListing(())) == []


def test_a_speaker_without_a_last_known_good_has_nothing_to_compare() -> None:
    site = SiteReading(UP, (_reading((), stored=()),))
    assert baseline_findings(site, {}, listing=LISTED, account_ending_chars=ENDING) == ()


# --- merging -----------------------------------------------------------------------------------


def test_two_findings_for_one_key_merge_into_one_naming_both() -> None:
    first = Finding(K.SHORT, ONE.device_id, ONE.name, "button(s) 2 missing on the speaker")
    second = Finding(K.SHORT, ONE.device_id, ONE.name, "button(s) 3 gone from the speaker and the service")
    other = Finding(K.WEDGED, ONE.device_id, ONE.name, "answers, but refuses")
    assert merge_findings([first, other, second, first]) == (
        replace(first, detail=f"{first.detail}; {second.detail}"),
        other,
    )


def test_a_detail_that_itself_holds_a_separator_is_still_told_apart() -> None:
    both = Finding(K.DISAGREES, ONE.device_id, ONE.name, "button 1: speaker has A; service has B")
    one = Finding(K.DISAGREES, ONE.device_id, ONE.name, "service has B")
    assert merge_findings([both, one])[0].detail == f"{both.detail}; {one.detail}"


# --- promotion ---------------------------------------------------------------------------------


def _promoted(reading: SpeakerReading, *findings: Finding, service: ServiceReading = UP) -> dict[str, Baseline]:
    return dict(promote({}, SiteReading(service, (reading,)), findings, now=NOW))


def test_a_clean_complete_reading_becomes_the_last_known_good() -> None:
    promoted = _promoted(_reading((1, 2), stored=(1, 2)))
    assert promoted == {ONE.device_id: Baseline(ONE, ACCOUNT, (_preset(1), _preset(2)), NOW)}


def test_a_speaker_with_any_finding_this_pass_is_not_promoted() -> None:
    finding = Finding(K.CLOCK_RESET, ONE.device_id, ONE.name, "clock is off")
    assert _promoted(_reading((1,), stored=(1,)), finding) == {}


def test_a_finding_about_another_subject_does_not_hold_back_promotion() -> None:
    other = Finding(K.UNREACHABLE, "F0F000000002", "Speaker 2", "did not answer")
    assert set(_promoted(_reading((1,), stored=(1,)), other)) == {ONE.device_id}


def test_a_speaker_with_no_account_is_promoted_despite_its_expected_unregistered() -> None:
    # Firmware 20 reports no account, and `unregistered` never reaches the owner. Without a
    # last-known-good this speaker would stop being watched the day the service drops it.
    reading = _reading((1,), stored=(1,), account="")
    expected = Finding(K.UNREGISTERED, ONE.device_id, ONE.name, "/info reports no account")
    assert _promoted(reading, expected) == {ONE.device_id: Baseline(ONE, "", (_preset(1),), NOW)}


def test_a_reading_the_pass_could_not_complete_is_not_promoted() -> None:
    complete = _reading((1,), stored=(1,))
    for incomplete in (
        replace(complete, stored_rows=None),
        replace(complete, radio_ready=False),
        replace(complete, wedged=True),
        replace(complete, info=None),
        replace(complete, reachable=False),
    ):
        assert _promoted(incomplete) == {}, incomplete


def test_a_speaker_known_only_by_its_address_is_never_promoted() -> None:
    by_address = DeviceRef(ONE.ip, ONE.ip, ONE.ip)
    reading = replace(_reading((1,), stored=(1,)), device=by_address, info=SpeakerInfo("", "", ACCOUNT, ""))
    assert _promoted(reading) == {}


def test_a_speaker_listed_by_its_address_is_promoted_under_its_own_id() -> None:
    reading = replace(_reading((1,), stored=(1,)), device=DeviceRef(ONE.ip, ONE.ip, ONE.ip))
    assert set(_promoted(reading)) == {ONE.device_id}


def test_a_speaker_not_promoted_keeps_its_last_known_good() -> None:
    old = _baseline(1, 2, 3)
    site = SiteReading(UP, (SpeakerReading(device=ONE, reachable=False),))
    assert promote({ONE.device_id: old}, site, (), now=NOW) == {ONE.device_id: old}


def test_a_service_row_that_cannot_recall_the_button_does_not_hold_it() -> None:
    # The service still has a row at button 3, but an empty one: nothing recalls that button.
    reading = replace(
        _reading((1, 2), stored=(1, 2)),
        stored_rows=(_row(1), _row(2), StoredRow(2, 3, RowVerdict.EMPTY_CONTENT, "", "")),
    )
    found = _findings(reading, _baseline(1, 2, 3))
    assert found == [(K.SHORT, "button(s) 3 gone from the speaker and the service since last-known-good")]


@pytest.mark.parametrize(
    ("reading", "listing", "kind"),
    [
        (_reading((1, 2), stored=(1, 2)), LISTED, K.SHORT),
        (_reading((1, 2, 3), stored=(1, 2, 3), account="2000002"), LISTED, K.FELL_OFF),
        (_reading((1, 2, 3), stored=(1, 2, 3)), DeviceListing(()), K.FELL_OFF),
    ],
    ids=["short", "binding-changed", "unlisted"],
)
def test_every_difference_against_last_known_good_is_one_accept_may_fix(
    reading: SpeakerReading, listing: DeviceListing, kind: FindingKind
) -> None:
    # accept makes the reading the new last-known-good, so it settles exactly these findings.
    site = SiteReading(UP, (reading,))
    found = baseline_findings(site, {ONE.device_id: _baseline(1, 2, 3)}, listing=listing, account_ending_chars=ENDING)
    assert [f.kind for f in found] == [kind]
    assert found[0].accept_may_fix is True


def test_merged_findings_keep_accept_may_fix_when_any_of_them_has_it() -> None:
    plain = Finding(FindingKind.SHORT, "F0F000000001", "Speaker 1", "button(s) 3 missing on the speaker")
    settled = Finding(
        FindingKind.SHORT, "F0F000000001", "Speaker 1", "button(s) 3 gone since last-known-good", accept_may_fix=True
    )
    assert merge_findings([plain, settled])[0].accept_may_fix is True
    assert merge_findings([plain, plain])[0].accept_may_fix is False
