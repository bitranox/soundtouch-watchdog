"""A wedge step that sent no key and a due account repair share one pass's repair budget.

A step that sent no key leaves the account step free on that pass, on what it left of the
budget, and its back-off is shorter than a pass, so a slow one can recur on every regular pass.
At the budget the load's own refusal names (the documented way to size it), the account repair
must still get its due pass: driven through ``run_pass`` with the real adapters, the in-process
site and the real state file, over two regular passes whose wedge steps both read at their bound.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError

from soundtouch_watchdog.adapters.config.watchdog import WatchdogSettings, load_watchdog_settings, pass_config
from soundtouch_watchdog.adapters.memory.account_fixtures import (
    PEER,
    SERVICE,
    TARGET,
    account_site,
    add_other_account,
    orion_rows,
    stored_body,
)
from soundtouch_watchdog.adapters.memory.site import FakeSite, FixedClock, ManualMonotonic
from soundtouch_watchdog.adapters.site_access import site_opener
from soundtouch_watchdog.adapters.speaker.key_presser import HttpKeyPresser
from soundtouch_watchdog.adapters.state import state_store_opener
from soundtouch_watchdog.application.account_repair import AccountRepairPorts
from soundtouch_watchdog.application.watch_pass import PassKind, PassOutcome, PassPorts, run_pass
from soundtouch_watchdog.application.wedge_repair import WedgePorts
from soundtouch_watchdog.composition import writer_for
from soundtouch_watchdog.domain.wedge_repair import WedgeResult

if TYPE_CHECKING:
    from pathlib import Path

NOW = 1_790_519_400
#: Room for any budget the refusal names: the deadline and the interval are not under test here.
INTERVALS = {"site_pass_s": 1800, "pass_deadline_s": 1500}
STEP_S = INTERVALS["site_pass_s"]
STEP_LOGGER = "soundtouch_watchdog.application.watch_pass"
WHOLE = stored_body(orion_rows())
#: The account's copy lost every button: the plan the load sizes the account repair for.
WIPED = stored_body(orion_rows(1, 2, 3, 4, 5, 6))
BUDGET_REFUSAL = re.compile(r"repair\.repair_budget_s \(\d+ s\) to cover .*?: at least (\d+)")


def _config(tmp_path: Path, *, budget_s: int) -> dict[str, Any]:
    repair = {
        "enabled": True,
        "dry_run": False,
        "kinds": ["account-short", "wedged"],
        "speaker_service_url": SERVICE,
        "repair_budget_s": budget_s,
        "account": {"dry_run": False},
        "wedged": {"dry_run": False},
    }
    watchdog = {
        "service_url": SERVICE,
        "intervals": INTERVALS,
        "alerts": {"site": "lab", "confirm_hold_s": 300},
        "state": {"directory": str(tmp_path / "state")},
        "repair": repair,
    }
    return {"watchdog": watchdog}


def _load(tmp_path: Path, *, budget_s: int) -> WatchdogSettings:
    return load_watchdog_settings(_config(tmp_path, budget_s=budget_s), resolve=lambda _host: ("192.0.2.10",))


def _named_budget(tmp_path: Path) -> int:
    # What the refusal of a too-small budget says to set: the largest budget any of its lines names.
    # 76 s passes the field's own bound (settle_s plus the last verify_after_s) and nothing more.
    with pytest.raises(ValidationError) as refused:
        _load(tmp_path, budget_s=76)
    named = [int(least) for least in BUDGET_REFUSAL.findall(str(refused.value))]
    assert named, f"no budget refusal named a figure: {refused.value}"
    return max(named)


def _pass(settings: WatchdogSettings, site: FakeSite, *, at: int) -> PassOutcome:
    # The wedge step's two reads both run to their bound (30 s each) around its 5 s settle: the
    # settle's wait advances the step's clock by all three, 65 s, as a weak-Wi-Fi speaker costs it.
    monotonic = ManualMonotonic()
    read_s = settings.timeouts.speaker_budget_s
    presser = HttpKeyPresser(timeout_s=8.0, budget_s=30.0, transport=site.transport())
    wedge = WedgePorts(presser=presser, wait=lambda s: monotonic.advance(s + 2 * read_s), monotonic=monotonic)
    writer = writer_for(settings, transport=site.transport())
    assert writer is not None, "the live account repair builds a writer"
    account = AccountRepairPorts(writer=writer, wait=lambda _s: None, monotonic=ManualMonotonic())
    store = state_store_opener(clock=FixedClock(NOW))(settings, create=True)
    opener = site_opener(transport=site.transport(), clock=FixedClock(at))
    with opener(settings) as access:
        return run_pass(
            access,
            store,
            kind=PassKind.SITE,
            config=pass_config(settings, notifiers=("email",)),
            ports=PassPorts(account_repair=account, wedge_repair=wedge),
        )


def _wedged_then_clear(site: FakeSite, ip: str, device_id: str) -> None:
    # The pass's own read and the step's first read find it wedged; the step's second read does not.
    setup = (200, f'<nowPlaying deviceID="{device_id}" source="SETUP"/>'.encode())
    standby = (200, f'<nowPlaying deviceID="{device_id}" source="STANDBY"/>'.encode())
    site.speakers[ip].now_playing_next = [setup, setup, standby]


def test_a_slow_step_that_sent_no_key_never_costs_a_due_account_repair_its_pass(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    budget_s = _named_budget(tmp_path)
    settings = _load(tmp_path, budget_s=budget_s)
    site = account_site()
    wedged_ip, _ = add_other_account(site)
    wedged = site.speakers[wedged_ip]
    # Every copy whole and the other account's speaker in standby: the first pass takes every last-known-good.
    site.stored.update(dict.fromkeys(site.stored, WHOLE))
    setup = f'<nowPlaying deviceID="{wedged.device_id}" source="SETUP"/>'.encode()
    _pass(settings, site, at=NOW - STEP_S)
    # The other account's speaker wedges; two passes confirm its alert (threshold 2, 300 s hold).
    wedged.now_playing = setup
    _pass(settings, site, at=NOW)
    # The first account's copy is wiped as its wedged alert is confirmed: account-short is due a pass later.
    site.stored.update({TARGET.ip: WIPED, PEER.ip: WIPED})
    site.adopt(TARGET.ip, then={TARGET.ip: WHOLE, PEER.ip: WHOLE})
    _pass(settings, site, at=NOW + STEP_S)
    caplog.set_level(logging.INFO, logger=STEP_LOGGER)
    caplog.clear()
    for n in (2, 3):
        _wedged_then_clear(site, wedged_ip, wedged.device_id)
        _pass(settings, site, at=NOW + n * STEP_S)
    assert site.keys == []
    no_key = [r.getMessage() for r in caplog.records if r.getMessage().startswith("wedge repair of ")]
    assert len(no_key) == 2, no_key
    assert all(f": {WedgeResult.CLEARED.value}, " in line for line in no_key), no_key
    starved = [r.getMessage() for r in caplog.records if "refused, no-time" in r.getMessage()]
    assert starved == []
    assert sorted(slot for _ip, slot in site.adopted) == [1, 2, 3, 4, 5, 6]
