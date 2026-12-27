"""Composition root wiring adapters to application ports."""

from __future__ import annotations

import logging
import os
import shutil
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .. import __init__conf__

# The names of access points, from this host's own network
from ..adapters.access_points import NetworkNames

# The account repair's writer and the limits of one service call
from ..adapters.aftertouch.client import ServiceCallLimits
from ..adapters.aftertouch.repair_writer import HttpRepairWriter

# The status socket
from ..adapters.api import Answers, SettingsAnswers, SocketConfig, StatusSocket
from ..adapters.config.api_settings import api_socket_path

# Configuration deploy and display
from ..adapters.config.deploy import deploy_configuration
from ..adapters.config.display import display_config

# Configuration services
from ..adapters.config.loader import get_config, get_default_config_path
from ..adapters.config.shown_settings import settings_desk
from ..adapters.config.stored_settings import live_settings, run_settings
from ..adapters.config.watchdog import (
    NameLookupUnavailableError,
    load_watchdog_settings,
    pass_budget,
    pass_config,
    serve_config,
    state_file,
    state_lock_wait_s,
    wifi_report_config,
)

# Email services
from ..adapters.email.sender import (
    load_email_config_from_dict,
    send_email,
    send_notification,
)

# The dead-man heartbeat
from ..adapters.heartbeat import HttpHeartbeat

# Logging services
from ..adapters.logging.setup import check_logging_config, init_logging
from ..adapters.notifiers import EmailNotifier, NtfyNotifier, email_configured
from ..adapters.site_access import SystemClock, site_opener
from ..adapters.speaker.key_presser import HttpKeyPresser
from ..adapters.speaker.preset_storer import HttpPresetStorer
from ..adapters.speaker.ssh import SpeakerShell
from ..adapters.speaker.ssh_clock import SshClockSetter
from ..adapters.speaker.wifi_probe import WifiProbe
from ..adapters.state import check_serve_instance, probe_state_access, serve_instance_lock, state_store_opener
from ..adapters.state.settings_file import SettingsFile
from ..adapters.store.sqlite import DB_FILE_NAME, PerCallWifiSet, WatchdogDb, set_aside_if_damaged
from ..adapters.systemd import production_install_ports
from ..adapters.user_name import this_user
from ..application.accept import AcceptConfig, run_accept
from ..application.account_repair import AccountRepairPorts
from ..application.live_status import ServedSite, StatusBoard
from ..application.pass_guard import ProcessDeadline
from ..application.release_speaker import ReleaseConfig, run_release_speaker
from ..application.repair_command import RepairCommandConfig, run_repair_command
from ..application.repair_reset import ResetConfig, run_repair_reset
from ..application.sampler import Sampler, SamplerConfig, SamplerPorts
from ..application.serve import ServeLoop, ServePorts, ServeSeams
from ..application.settings_feed import SettingsFeed
from ..application.wifi_report import WifiReporter, WifiReportPorts, build_report
from ..application.wifi_view import WifiView, WifiViewConfig

# Static conformance assertions - pyright verifies that each adapter function
# structurally satisfies its corresponding Protocol at type-check time.
if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path
    from typing import Any

    import httpx2
    from btx_lib_mail.lib_mail import Transport

    from ..adapters.config.watchdog import HeartbeatSettings, WatchdogSettings
    from ..adapters.email.config import EmailConfig
    from ..adapters.memory.email import EmailSpy
    from ..adapters.memory.serve import ServeDoubles, SpyHeartbeat
    from ..adapters.memory.site import FakeSite
    from ..application.accept import AcceptOutcome, AcceptRequest
    from ..application.change_settings import SettingsDesk
    from ..application.ports import (
        AccessPointNames,
        BuildServeLoop,
        BuildWifiReport,
        CheckLoggingConfig,
        Clock,
        ClockSetter,
        ConfiguredNotifiers,
        DeployConfiguration,
        DisplayConfig,
        GetConfig,
        GetDefaultConfigPath,
        InitLogging,
        KeyPresser,
        LoadEmailConfigFromDict,
        LoadWatchdogSettings,
        MakeClockSetter,
        MakeHeartbeat,
        MakeInstallPorts,
        MakeKeyPresser,
        MakePresetStorer,
        MakeRepairWriter,
        MakeSampler,
        MakeStatusListener,
        MakeWifiReporter,
        Notifier,
        Now,
        OpenSamples,
        OpenSettings,
        OpenSite,
        OpenStateStore,
        PresetStorer,
        ProbeStateAccess,
        RepairWriter,
        RunAccept,
        RunReleaseSpeaker,
        RunRepair,
        RunRepairReset,
        SendEmail,
        SendNotification,
        StateStore,
        StatusListener,
        Which,
        WhoRuns,
        WifiSetStore,
    )
    from ..application.release_speaker import ReleaseOutcome, ReleaseRequest
    from ..application.repair_command import RepairCommandOutcome, RepairCommandRequest
    from ..application.repair_reset import ResetOutcome, ResetRequest
    from ..domain.wifi_report import DayWindow, WifiReport

    _assert_get_config: GetConfig = get_config
    _assert_get_default_config_path: GetDefaultConfigPath = get_default_config_path
    _assert_deploy_configuration: DeployConfiguration = deploy_configuration
    _assert_display_config: DisplayConfig = display_config
    _assert_send_email: SendEmail = send_email
    _assert_send_notification: SendNotification = send_notification
    _assert_load_email_config_from_dict: LoadEmailConfigFromDict = load_email_config_from_dict
    _assert_init_logging: InitLogging = init_logging
    _assert_check_logging_config: CheckLoggingConfig = check_logging_config
    _assert_load_watchdog_settings: LoadWatchdogSettings = load_watchdog_settings
    _assert_site_opener: OpenSite = site_opener()
    _assert_state_store_opener: OpenStateStore = state_store_opener()
    _assert_http_heartbeat: MakeHeartbeat = HttpHeartbeat
    _assert_probe_state_access: ProbeStateAccess = probe_state_access
    _assert_production_install_ports: MakeInstallPorts = production_install_ports
    _assert_which: Which = shutil.which
    _assert_who_runs: WhoRuns = this_user
    _assert_network_names: AccessPointNames = NetworkNames()


@dataclass(frozen=True, slots=True)
class AppServices:
    """Frozen container holding all application port implementations.

    ``now`` stamps what a command composes or judges by the time (a test message, the age of
    the last pass); ``make_heartbeat`` builds the dead-man heartbeat for settings that name one;
    ``probe_state_access`` proves whether this user may write the state; ``install_ports`` is
    every side effect of ``install-service`` (systemctl, systemd-run, the user database, the unit's
    files) and the host facts it decides on; ``build_wifi_report`` builds the Wi-Fi report of any
    stored days (``wifi report``); ``open_settings`` tells and changes what the status socket can
    change too (``settings``); ``which`` finds a program as this user's ``PATH``
    does (``self-check`` asks it for the clock repair's ssh); ``who_runs`` names who runs a command
    (``repair-reset`` logs and prints it).
    """

    get_config: GetConfig
    get_default_config_path: GetDefaultConfigPath
    deploy_configuration: DeployConfiguration
    display_config: DisplayConfig
    send_email: SendEmail
    send_notification: SendNotification
    load_email_config_from_dict: LoadEmailConfigFromDict
    init_logging: InitLogging
    check_logging_config: CheckLoggingConfig
    load_watchdog_settings: LoadWatchdogSettings
    open_site: OpenSite
    open_state_store: OpenStateStore
    open_settings: OpenSettings
    configured_notifiers: ConfiguredNotifiers
    serve_loop: BuildServeLoop
    run_accept: RunAccept
    run_repair: RunRepair
    run_repair_reset: RunRepairReset
    run_release_speaker: RunReleaseSpeaker
    now: Now
    make_heartbeat: MakeHeartbeat
    probe_state_access: ProbeStateAccess
    install_ports: MakeInstallPorts
    build_wifi_report: BuildWifiReport
    which: Which
    who_runs: WhoRuns


def settings_opener(*, clock: Clock) -> OpenSettings:
    """Build the ``open_settings`` port: the settings file beside the state file, stamped by ``clock``."""

    def open_settings(settings: WatchdogSettings, /) -> SettingsDesk:
        return settings_desk(settings, store=SettingsFile(state_file(settings.state), clock=clock))

    return open_settings


def accept_runner(*, open_site: OpenSite, deadline: ProcessDeadline) -> RunAccept:
    """Build the ``run_accept`` port: one ``accept`` over the site the settings name.

    The site's connections are opened for the run and closed after it; the read, the deadline
    budget and the lock-wait bound come from the settings, as a ``serve`` pass has them.
    ``deadline`` is how a run past its deadline ends the process.
    """

    def run_accept_with(settings: WatchdogSettings, *, store: StateStore, request: AcceptRequest) -> AcceptOutcome:
        config = AcceptConfig(
            max_parallel=settings.timeouts.max_parallel,
            clock_tolerance_s=settings.clock_tolerance_s,
            budget=pass_budget(settings),
            lock_wait_s=state_lock_wait_s(settings),
            deadline=deadline,
        )
        with open_site(settings) as access:
            return run_accept(access, store, config=config, request=request)

    return run_accept_with


def repair_runner(
    *,
    open_site: OpenSite,
    deadline: ProcessDeadline,
    make_writer: MakeRepairWriter | None = None,
    make_storer: MakePresetStorer | None = None,
    wait: Callable[[float], None] = time.sleep,
) -> RunRepair:
    """Build the ``run_repair`` port: one ``repair`` over the site the settings name.

    The site's connections are opened for the run and closed after it. The pass's settings, the
    deadline budget and the lock-wait bound come from the settings, as a ``serve`` pass has them;
    the writer is ``make_writer``'s (:func:`writer_for` when ``None``), which makes one only while the
    account repair is live, and a dry run gets none; the storer likewise is ``make_storer``'s
    (:func:`preset_storer_for` when ``None``), made only while the short repair is live.
    ``deadline`` is how a run past its deadline ends the process; ``wait`` sleeps the quiet wait
    and the settle.
    """

    def run_repair_with(
        settings: WatchdogSettings, *, store: StateStore, request: RepairCommandRequest
    ) -> RepairCommandOutcome:
        config = RepairCommandConfig(
            passes=pass_config(settings, notifiers=()),
            budget=pass_budget(settings),
            lock_wait_s=state_lock_wait_s(settings),
            deadline=deadline,
            wait=wait,
        )
        make = writer_for if make_writer is None else make_writer
        make_store = preset_storer_for if make_storer is None else make_storer
        writer = None if request.dry_run else make(settings)
        storer = None if request.dry_run else make_store(settings)
        ports = (
            None if writer is None and storer is None else AccountRepairPorts(writer=writer, storer=storer, wait=wait)
        )
        with open_site(settings) as access:
            return run_repair_command(access, store, config=config, request=request, ports=ports)

    return run_repair_with


def repair_reset_runner(*, deadline: ProcessDeadline) -> RunRepairReset:
    """Build the ``run_repair_reset`` port: one ``repair-reset`` with the settings' deadline and lock-wait bound.

    ``deadline`` is how a run past its deadline ends the process.
    """

    def run_repair_reset_with(settings: WatchdogSettings, *, store: StateStore, request: ResetRequest) -> ResetOutcome:
        config = ResetConfig(
            budget=pass_budget(settings),
            lock_wait_s=state_lock_wait_s(settings),
            ending_chars=settings.alerts.account_ending_chars,
            deadline=deadline,
        )
        return run_repair_reset(store, config=config, request=request)

    return run_repair_reset_with


def release_speaker_runner(*, deadline: ProcessDeadline) -> RunReleaseSpeaker:
    """Build the ``run_release_speaker`` port: one ``release-speaker`` with the settings' deadline and lock-wait bound.

    ``deadline`` is how a run past its deadline ends the process.
    """

    def run_release_speaker_with(
        settings: WatchdogSettings, *, store: StateStore, request: ReleaseRequest
    ) -> ReleaseOutcome:
        config = ReleaseConfig(budget=pass_budget(settings), lock_wait_s=state_lock_wait_s(settings), deadline=deadline)
        return run_release_speaker(store, config=config, request=request)

    return run_release_speaker_with


def clock_setter_for(settings: WatchdogSettings, /, *, speaker_shell: SpeakerShell) -> ClockSetter | None:
    """The ssh clock setter ``serve`` repairs reset clocks through, only while that repair is live.

    Live means enabled, not a dry run, and ``clock-reset`` in the repair kinds
    (:attr:`~..adapters.config.watchdog.RepairSettings.sets_clocks`); otherwise there is no setter,
    and an enabled clock repair runs dry. ``check`` and ``accept`` never get one.

    Args:
        settings: The watchdog settings: ``[watchdog.repair]``.
        speaker_shell: The speaker shell ``serve`` holds, logging in as ``[watchdog.ssh]`` says and keeping
            the speakers' ``known_hosts`` beside the state file; every ssh ``serve`` runs goes through it.

    Returns:
        The setter, or ``None``.
    """
    if not settings.repair.sets_clocks:
        return None
    return SshClockSetter(settings.repair.clock, speaker_shell=speaker_shell)


def writer_for(settings: WatchdogSettings, /, *, transport: httpx2.BaseTransport | None = None) -> RepairWriter | None:
    """The writer an account repair adopts presets through, only while that repair is live.

    Live means enabled, ``account-short`` in the kinds, and neither ``dry_run`` nor
    ``account.dry_run`` set (:attr:`~..adapters.config.watchdog.RepairSettings.writes_accounts`);
    otherwise there is no writer, and an enabled account repair runs dry. It reaches the service at
    ``service_url``, as this host does. ``check`` and ``accept`` never get one.

    Args:
        settings: The watchdog settings.
        transport: The HTTP transport; the deadline-bounded one when ``None``.

    Returns:
        The writer, or ``None``.
    """
    if not settings.repair.writes_accounts:
        return None
    timeouts = settings.timeouts
    limits = ServiceCallLimits(budget_s=timeouts.service_call_budget_s, max_body_bytes=timeouts.service_max_bytes)
    return HttpRepairWriter(settings.service_url, timeout_s=timeouts.service_s, limits=limits, transport=transport)


def key_presser_for(
    settings: WatchdogSettings, /, *, transport: httpx2.BaseTransport | None = None
) -> KeyPresser | None:
    """The presser a wedge repair presses POWER through, only while that repair is live.

    Live means enabled, ``wedged`` in the kinds, and neither ``dry_run`` nor ``wedged.dry_run``
    set (:attr:`~..adapters.config.watchdog.RepairSettings.presses_power`); otherwise there is no
    presser, and an enabled wedge repair runs dry. The press and its release are bounded like one speaker
    read (``timeouts.speaker_s`` per read, ``timeouts.speaker_budget_s`` over both).

    Args:
        settings: The watchdog settings.
        transport: The HTTP transport; the deadline-bounded one when ``None``.

    Returns:
        The presser, or ``None``.
    """
    if not settings.repair.presses_power:
        return None
    timeouts = settings.timeouts
    return HttpKeyPresser(timeout_s=timeouts.speaker_s, budget_s=timeouts.speaker_budget_s, transport=transport)


def preset_storer_for(
    settings: WatchdogSettings, /, *, transport: httpx2.BaseTransport | None = None
) -> PresetStorer | None:
    """The storer a short repair stores a speaker's preset through, only while that repair is live.

    Live means enabled, ``short`` in the kinds, and neither ``dry_run`` nor ``short.dry_run`` set
    (:attr:`~..adapters.config.watchdog.RepairSettings.stores_presets`); otherwise there is no
    storer, and an enabled short repair runs dry. A store is bounded like one speaker read
    (``timeouts.speaker_s`` per request, ``timeouts.speaker_budget_s`` over the call), the figure
    the load sizes the repair budget by.

    Args:
        settings: The watchdog settings.
        transport: The HTTP transport; the deadline-bounded one when ``None``.

    Returns:
        The storer, or ``None``.
    """
    if not settings.repair.stores_presets:
        return None
    timeouts = settings.timeouts
    return HttpPresetStorer(timeout_s=timeouts.speaker_s, budget_s=timeouts.speaker_budget_s, transport=transport)


_DAY_S = 86_400


def sampler_for(settings: WatchdogSettings, /, *, speaker_shell: SpeakerShell, db_path: Path, clock: Clock) -> Sampler:
    """The Wi-Fi sampler ``serve`` runs while ``[watchdog.wifi] enabled`` is on.

    It samples on the grid of ``sample_interval_s``, in waves of ``max_parallel``, keeps
    ``retention_days`` and warns about a changed host key once per local day of ``alerts.timezone``.
    Its thread opens the database at ``db_path`` (created 0600 by the first open) and closes it
    when it ends; each probe is a :class:`~..adapters.speaker.wifi_probe.WifiProbe` whose ssh runs
    through ``speaker_shell``.

    Args:
        settings: The watchdog settings: ``[watchdog.wifi]`` and ``alerts.timezone``.
        speaker_shell: The speaker shell ``serve`` holds, the one the clock repair's ssh runs through
            too: a speaker's first contact is serialised across both.
        db_path: The database file, ``watchdog.sqlite`` in the state directory.
        clock: The wall clock the grid is read on and a migration is stamped with.

    Returns:
        The sampler, not started.
    """
    wifi = settings.wifi
    config = SamplerConfig(
        interval_s=wifi.sample_interval_s,
        exclude=frozenset(wifi.exclude),
        max_parallel=wifi.max_parallel,
        retention_s=wifi.retention_days * _DAY_S,
        tz=settings.alerts.zone(),
    )
    prober = WifiProbe(speaker_shell, tcp_timeout_s=wifi.tcp_timeout_s, ssh_timeout_s=wifi.ssh_timeout_s)
    return Sampler(
        config,
        SamplerPorts(
            open_store=lambda: WatchdogDb.open(db_path, now=clock.now),
            prober=prober,
            clock=clock,
            monotonic=time.monotonic,
        ),
    )


def wifi_reporter_for(
    settings: WatchdogSettings, /, *, db_path: Path, names: AccessPointNames | None = None
) -> WifiReporter:
    """What builds the daily Wi-Fi report ``serve`` sends while ``[watchdog.wifi] enabled`` is on.

    Args:
        settings: The watchdog settings: ``[watchdog.wifi]``, ``alerts.timezone`` and ``alerts.site``.
        db_path: The database file, opened for reading only.
        names: Looks access points up; this host's own network when ``None``. Not asked while
            ``access_point_dns`` is off.

    Returns:
        The reporter; nothing was read yet.
    """
    return WifiReporter(wifi_report_config(settings), _wifi_report_ports(settings, db_path=db_path, names=names))


@dataclass(frozen=True, slots=True, kw_only=True)
class StatusHost:
    """What the status socket takes from the host it runs on.

    Attributes:
        names: Looks access points up.
        runtime_directory: The directory made for the service, empty for none.
    """

    names: AccessPointNames
    runtime_directory: str

    @classmethod
    def this_one(cls) -> StatusHost:
        """This host's own network, and the directory systemd put into the environment."""
        return cls(names=NetworkNames(), runtime_directory=os.environ.get("RUNTIME_DIRECTORY", ""))


def status_listener_for(
    settings: WatchdogSettings,
    /,
    *,
    served: ServedSite,
    clock: Clock,
    host: StatusHost | None = None,
) -> StatusListener | None:
    """The status socket of ``[watchdog.api]``, not open yet; ``None`` where the settings leave none.

    Args:
        settings: The watchdog settings: ``[watchdog.api]`` and ``[watchdog.wifi]``.
        served: The loop it answers for. Each question about the Wi-Fi opens the sample database
            for reading, and only while sampling is on.
        clock: The wall clock of the answers.
        host: What it takes from the host; :meth:`StatusHost.this_one` when ``None``. Its names are
            not asked while ``access_point_dns`` is off.
    """
    api, wifi = settings.api, settings.wifi
    host = host or StatusHost.this_one()
    path = api_socket_path(api, runtime_directory=host.runtime_directory)
    if path is None:
        if api.enabled:
            _logger.info("no status socket: systemd made no runtime directory and [watchdog.api] socket_path is empty")
        return None
    view = None
    db_path = served.state_path.parent / DB_FILE_NAME
    if wifi.enabled:
        config = WifiViewConfig(
            interval_s=wifi.sample_interval_s,
            limits=wifi_report_config(settings).limits,
            access_points=wifi.access_points,
        )
        looked_up = host.names if wifi.access_point_dns else None
        view = WifiView(
            config, open_samples=lambda: WatchdogDb.open(db_path, read_only=True), names=looked_up, clock=clock
        )
    answers = Answers(
        view=lambda: served.board.view,
        wifi=view,
        settings=SettingsAnswers(
            desk=settings_desk(settings, store=SettingsFile(served.state_path, clock=clock)),
            may_change=api.change_settings,
            notifiers=served.notifiers,
        ),
        clock=clock,
        version=__init__conf__.version,
    )
    socket_config = SocketConfig(
        path=path, group=api.group, max_connections=api.max_connections, timeout_s=api.request_timeout_s
    )
    return StatusSocket(socket_config, answers)


def wifi_report_builder(*, names: AccessPointNames | None = None) -> BuildWifiReport:
    """Build the ``build_wifi_report`` port: the report of any days, from the database beside the state file.

    Args:
        names: Looks access points up; this host's own network when ``None``.
    """

    def build(settings: WatchdogSettings, /, *, windows: Sequence[DayWindow]) -> WifiReport:
        db_path = state_file(settings.state).parent / DB_FILE_NAME
        ports = _wifi_report_ports(settings, db_path=db_path, names=names)
        return build_report(wifi_report_config(settings), ports, windows=windows)

    return build


def _sample_opener(db_path: Path) -> OpenSamples:
    return lambda: WatchdogDb.open(db_path, read_only=True)


def _wifi_report_ports(settings: WatchdogSettings, *, db_path: Path, names: AccessPointNames | None) -> WifiReportPorts:
    looked_up = (names or NetworkNames()) if settings.wifi.access_point_dns else None
    return WifiReportPorts(open_samples=_sample_opener(db_path), names=looked_up)


@dataclass(frozen=True, slots=True, kw_only=True)
class _WifiPorts:
    # serve's Wi-Fi ports, all None while sampling is off.
    check_wifi_db: Callable[[int], Path | None] | None = None
    wifi_set: WifiSetStore | None = None
    open_samples: OpenSamples | None = None
    sampler: Sampler | None = None
    wifi_report: WifiReporter | None = None


def _wifi_ports(
    settings: WatchdogSettings, *, state_dir: Path, speaker_shell: SpeakerShell, clock: Clock, makers: ServeMakers
) -> _WifiPorts:
    # While sampling is off nothing may open, check or create the database: a site that does not
    # sample keeps its state directory as it was.
    if not settings.wifi.enabled:
        return _WifiPorts()
    path = state_dir / DB_FILE_NAME
    return _WifiPorts(
        check_wifi_db=lambda now: set_aside_if_damaged(path, now=now),
        wifi_set=PerCallWifiSet(path),
        open_samples=_sample_opener(path),
        sampler=makers.sampler(settings, speaker_shell=speaker_shell, db_path=path, clock=clock),
        wifi_report=makers.wifi_report(settings, db_path=path),
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class ServeMakers:
    """What makes ``serve``'s optional ports from their settings sections.

    Attributes:
        heartbeat: Makes the dead-man heartbeat, used only when the settings name its URL.
        clock_setter: Makes the clock setter, or ``None`` while the clock repair is not live.
        repair_writer: Makes the preset writer, or ``None`` while the account repair is not live.
        key_presser: Makes the POWER presser, or ``None`` while the wedge repair is not live.
        preset_storer: Makes the preset storer, or ``None`` while the short repair is not live.
        sampler: Makes the Wi-Fi sampler; asked only while ``[watchdog.wifi] enabled`` is on.
        wifi_report: Makes what builds the daily Wi-Fi report, asked under the same condition.
        status_listener: Makes what answers other programs on this host, or ``None`` where the
            settings leave none.
    """

    heartbeat: MakeHeartbeat = HttpHeartbeat
    clock_setter: MakeClockSetter = clock_setter_for
    repair_writer: MakeRepairWriter = writer_for
    key_presser: MakeKeyPresser = key_presser_for
    preset_storer: MakePresetStorer = preset_storer_for
    sampler: MakeSampler = sampler_for
    wifi_report: MakeWifiReporter = wifi_reporter_for
    status_listener: MakeStatusListener = status_listener_for


def serve_loop_builder(
    *,
    open_site: OpenSite,
    open_state_store: OpenStateStore,
    clock: Clock,
    deadline: ProcessDeadline,
    makers: ServeMakers | None = None,
) -> BuildServeLoop:
    """Build the ``serve_loop`` port: the loop over the site and the state file the settings name.

    The store is ``serve``'s (it creates the state file), and the loop holds that state file's
    instance lock for its run (one ``serve`` per state file); every pass opens the site's connections
    anew and closes them after it. The intervals, the deadline budget and the lock-wait bound come
    from the settings (:func:`~..adapters.config.watchdog.serve_config`); ``deadline`` is how a
    pass past its deadline ends the process. ``makers`` (the production ones when ``None``) makes
    the dead-man heartbeat, only when the settings name its URL, the clock setter and the Wi-Fi
    sampler. Each loop holds one speaker shell, which keeps the speakers' ``known_hosts`` beside the
    state file, and hands it to every maker whose port runs ssh, so they all share it.

    While ``[watchdog.wifi] enabled`` is on, the loop gets the Wi-Fi sample database
    (``watchdog.sqlite`` beside the state file): the start's check that moves a damaged one aside,
    the per-pass store of the Wi-Fi set, the sampler and the daily report. While it is off it gets
    none of them, and nothing opens, checks or creates that file.
    """
    made = makers if makers is not None else ServeMakers()

    def build_serve_loop(settings: WatchdogSettings, *, notifiers: Sequence[Notifier]) -> ServeLoop:
        store = open_state_store(settings, create=True)
        shell = SpeakerShell(settings.ssh, state_dir=store.path.parent)
        wifi = _wifi_ports(settings, state_dir=store.path.parent, speaker_shell=shell, clock=clock, makers=made)
        board = StatusBoard()
        names = tuple(notifier.name for notifier in notifiers)
        served = ServedSite(board=board, state_path=store.path, notifiers=names)
        listener = made.status_listener(settings, served=served, clock=clock)
        feed = SettingsFeed(
            SettingsFile(store.path, clock=clock),
            lambda changes: run_settings(live_settings(settings, changes, notifiers=names), notifiers=names),
        )
        ports = ServePorts(
            open_site=lambda: open_site(settings),
            store=store,
            notifiers=tuple(notifiers),
            clock=clock,
            heartbeat=made.heartbeat(settings.heartbeat) if settings.heartbeat.enabled else None,
            instance=lambda: serve_instance_lock(store.path),
            instance_check=lambda: check_serve_instance(store.path),
            clock_setter=made.clock_setter(settings, speaker_shell=shell),
            repair_writer=made.repair_writer(settings),
            key_presser=made.key_presser(settings),
            preset_storer=made.preset_storer(settings),
            check_wifi_db=wifi.check_wifi_db,
            wifi_set=wifi.wifi_set,
            open_samples=wifi.open_samples,
            sampler=wifi.sampler,
            wifi_report=wifi.wifi_report,
            board=None if listener is None else board,
            listener=listener,
            settings=feed,
        )
        return ServeLoop(ports, serve_config(settings, notifiers=names), seams=ServeSeams(deadline=deadline))

    return build_serve_loop


def configured_notifiers(
    *,
    email: EmailConfig,
    settings: WatchdogSettings,
    email_transport: Transport | None = None,
    ntfy_transport: Callable[[], httpx2.BaseTransport] | None = None,
) -> tuple[Notifier, ...]:
    """The notifiers the configuration makes, email first; empty when it makes none.

    ``serve`` refuses to start without one (exit 78) and ``test-alert`` sends through each, so
    both ask here. Email is a notifier once ``[email]`` names a host, a sender and a recipient
    (anything less is what ``send-email`` refuses as a configuration error); ntfy once
    ``[watchdog.ntfy]`` names a topic. A section that cannot send makes no notifier, rather than
    one that fails every send. Validating the sections themselves is the caller's: each arrives
    already parsed.

    Every notifier is held to a budget of its own (email ``watchdog.timeouts.email_budget_s``,
    ntfy ``watchdog.ntfy.timeout_s``), and ``serve`` extends a pass's deadline by their sum
    before it delivers, so a slow notifier cannot starve the ones after it. Email goes first
    because its bound is the strict one (a worker waited for at most the budget); an ntfy
    publish's name lookup is not interrupted, so ntfy last can only overrun its own share.

    Args:
        email: The parsed ``[email]`` section.
        settings: The ``[watchdog]`` settings: the ntfy section and the email budget.
        email_transport: btx_lib_mail's delivery seam; ``None`` sends over SMTP.
        ntfy_transport: Builds the transport for one ntfy publish; ``None`` uses the deadline
            transport every other HTTP call uses.

    Returns:
        The configured notifiers.
    """
    notifiers: list[Notifier] = []
    if email_configured(email):
        notifiers.append(EmailNotifier(email, budget_s=settings.timeouts.email_budget_s, transport=email_transport))
    ntfy = settings.ntfy
    if ntfy.enabled:
        notifiers.append(NtfyNotifier(ntfy) if ntfy_transport is None else NtfyNotifier(ntfy, transport=ntfy_transport))
    return tuple(notifiers)


if TYPE_CHECKING:
    _assert_configured_notifiers: ConfiguredNotifiers = configured_notifiers


def build_production() -> AppServices:
    """Wire production adapters into an AppServices container."""
    open_site = site_opener()
    open_state_store = state_store_opener()
    deadline = ProcessDeadline()
    clock = SystemClock()
    serve_loop = serve_loop_builder(
        open_site=open_site, open_state_store=open_state_store, clock=clock, deadline=deadline
    )
    return AppServices(
        get_config=get_config,
        get_default_config_path=get_default_config_path,
        deploy_configuration=deploy_configuration,
        display_config=display_config,
        send_email=send_email,
        send_notification=send_notification,
        load_email_config_from_dict=load_email_config_from_dict,
        init_logging=init_logging,
        check_logging_config=check_logging_config,
        load_watchdog_settings=load_watchdog_settings,
        open_site=open_site,
        open_state_store=open_state_store,
        open_settings=settings_opener(clock=clock),
        configured_notifiers=configured_notifiers,
        serve_loop=serve_loop,
        run_accept=accept_runner(open_site=open_site, deadline=deadline),
        run_repair=repair_runner(open_site=open_site, deadline=deadline),
        run_repair_reset=repair_reset_runner(deadline=deadline),
        run_release_speaker=release_speaker_runner(deadline=deadline),
        now=clock.now,
        make_heartbeat=HttpHeartbeat,
        probe_state_access=probe_state_access,
        install_ports=production_install_ports,
        build_wifi_report=wifi_report_builder(),
        which=shutil.which,
        who_runs=this_user,
    )


def _settings_loader(host_addresses: Mapping[str, tuple[str, ...] | None]) -> LoadWatchdogSettings:
    def resolve(host: str) -> tuple[str, ...]:
        addresses = host_addresses.get(host, ())
        if addresses is None:
            raise NameLookupUnavailableError(host)
        return addresses

    def load(config_dict: Mapping[str, Any]) -> WatchdogSettings:
        return load_watchdog_settings(config_dict, resolve=resolve)

    return load


def build_testing(
    *,
    spy: EmailSpy | None = None,
    site: FakeSite | None = None,
    now: int = 1_790_519_120,
    doubles: ServeDoubles | None = None,
    host_addresses: Mapping[str, tuple[str, ...] | None] | None = None,
) -> AppServices:
    """Wire in-memory adapters into an AppServices container.

    Args:
        spy: Optional EmailSpy instance for capturing email operations.
            When None, a fresh EmailSpy is created. Pass your own spy
            to assert on captured emails in tests.
        site: Optional FakeSite serving the service and speakers over
            ``httpx2.MockTransport``. When None, a fresh empty FakeSite is created.
        now: The fixed clock's epoch seconds, for the site's readings and the state store's
            corrupt-file names; defaults to a fixed test instant.
        doubles: The doubles of ``serve``'s optional ports, fresh ones when None: the heartbeat
            ``serve`` and ``test-alert --heartbeat`` ping when the settings name a heartbeat URL, so
            no test reaches a real dead-man service, and the clock setter ``serve`` repairs reset
            clocks through while the settings make the clock repair live, so no test runs ssh; it
            records each speaker shell ``serve`` hands its maker in ``shells``, and the state
            directory of each one it was built for in ``made_for``. The Wi-Fi sampler is the
            production one; ``sampler_shells`` records the shell its maker was handed.
        host_addresses: What each host name resolves to when the settings check
            ``repair.speaker_service_url``, keyed by the name as it is written there, in lower
            case and with no final dot added (``aftertouch.lan``, ``aftertouch``); a name not in it
            does not resolve, and a name mapped to None is a lookup that could not answer now. No
            test waits on DNS or depends on the machine it runs on.

    Returns:
        AppServices container with in-memory adapters.
    """
    from ..adapters.memory import (  # noqa: PLC0415 - deferred: keeps in-memory test doubles out of the production import path
        EmailSpy,
        FakeClock,
        FakeSite,
        FixedClock,
        KnownPrograms,
        RecordingTimers,
        ServeDoubles,
        check_logging_config_in_memory,
        configured_notifiers_in_memory,
        deploy_configuration_in_memory,
        display_config_in_memory,
        get_config_in_memory,
        get_default_config_path_in_memory,
        init_logging_in_memory,
        install_ports_in_memory,
        refuse_exit,
    )

    email_spy = spy if spy is not None else EmailSpy()
    fake = site if site is not None else FakeSite()
    open_site = site_opener(transport=fake.transport(), clock=FixedClock(now))
    open_state_store = state_store_opener(clock=FixedClock(now))
    made = doubles if doubles is not None else ServeDoubles()
    pinged, setter = made.heartbeat, made.clock_setter

    def make_heartbeat(_settings: HeartbeatSettings, /) -> SpyHeartbeat:
        return pinged

    def make_repair_writer(settings: WatchdogSettings, /) -> RepairWriter | None:
        # The production writer and its rule, sending to the fake site: an adopt lands in
        # FakeSite.adopted, and nothing reaches a network.
        return writer_for(settings, transport=fake.transport())

    def make_preset_storer(settings: WatchdogSettings, /) -> PresetStorer | None:
        # The production storer and its rule, sending to the fake site: a store lands in
        # FakeSite.stored_presets, and nothing reaches a network.
        return preset_storer_for(settings, transport=fake.transport())

    def make_sampler(
        settings: WatchdogSettings, /, *, speaker_shell: SpeakerShell, db_path: Path, clock: Clock
    ) -> Sampler:
        # The production sampler, its shell recorded: a test that runs serve with sampling on
        # chooses the ssh its probes run (``[watchdog.ssh] binary``), as it does for any ssh.
        made.sampler_shells.append(speaker_shell)
        return sampler_for(settings, speaker_shell=speaker_shell, db_path=db_path, clock=clock)

    def make_wifi_reporter(settings: WatchdogSettings, /, *, db_path: Path) -> WifiReporter:
        # The production reporter over the real file, its names from the doubles: no test sends a
        # datagram or asks a name service.
        return wifi_reporter_for(settings, db_path=db_path, names=made.access_points)

    def make_status_listener(
        settings: WatchdogSettings, /, *, served: ServedSite, clock: Clock
    ) -> StatusListener | None:
        # The production socket, in the doubles' directory: none under a real /run.
        return status_listener_for(
            settings,
            served=served,
            clock=clock,
            host=StatusHost(names=made.access_points, runtime_directory=made.runtime_directory),
        )

    def make_clock_setter(settings: WatchdogSettings, /, *, speaker_shell: SpeakerShell) -> ClockSetter | None:
        # The same rule as production, but no test runs ssh through it: the shell is recorded, and
        # the directory its known_hosts is kept in, where the real setter's ssh would use it.
        setter.shells.append(speaker_shell)
        if not settings.repair.sets_clocks:
            return None
        setter.made_for.append(speaker_shell.known_hosts.parent)
        return setter

    # ``repair`` waits out the quiet period and the settle on its own clock: each wait moves it on
    # at once, so a test sees the time pass without waiting for it.
    repair_clock = FakeClock(now)
    # A deadline timer that never fires by itself: no test reaches os._exit through serve or accept.
    deadline = ProcessDeadline(timers=RecordingTimers(), exit_process=refuse_exit)
    serve_loop = serve_loop_builder(
        open_site=open_site,
        open_state_store=open_state_store,
        clock=FixedClock(now),
        deadline=deadline,
        makers=ServeMakers(
            heartbeat=make_heartbeat,
            clock_setter=make_clock_setter,
            repair_writer=make_repair_writer,
            preset_storer=make_preset_storer,
            sampler=make_sampler,
            wifi_report=make_wifi_reporter,
            status_listener=make_status_listener,
        ),
    )

    return AppServices(
        get_config=get_config_in_memory,
        get_default_config_path=get_default_config_path_in_memory,
        deploy_configuration=deploy_configuration_in_memory,
        display_config=display_config_in_memory,
        send_email=email_spy.send_email,
        send_notification=email_spy.send_notification,
        # The real translation: an in-memory one would let every CLI test skip it.
        load_email_config_from_dict=load_email_config_from_dict,
        init_logging=init_logging_in_memory,
        check_logging_config=check_logging_config_in_memory,
        load_watchdog_settings=_settings_loader(host_addresses or {}),
        open_site=open_site,
        open_state_store=open_state_store,
        open_settings=settings_opener(clock=FixedClock(now)),
        configured_notifiers=configured_notifiers_in_memory,
        serve_loop=serve_loop,
        run_accept=accept_runner(open_site=open_site, deadline=deadline),
        run_repair=repair_runner(
            open_site=site_opener(transport=fake.transport(), clock=repair_clock),
            deadline=deadline,
            make_writer=make_repair_writer,
            make_storer=make_preset_storer,
            wait=repair_clock.advance,
        ),
        run_repair_reset=repair_reset_runner(deadline=deadline),
        run_release_speaker=release_speaker_runner(deadline=deadline),
        now=FixedClock(now).now,
        make_heartbeat=make_heartbeat,
        probe_state_access=probe_state_access,
        # A host that is neither Linux nor root: no test reaches systemctl or systemd-run by default.
        install_ports=install_ports_in_memory,
        build_wifi_report=wifi_report_builder(names=made.access_points),
        # Finds no program: a test that needs one hands its own KnownPrograms.
        which=KnownPrograms(),
        # The real naming, read from this process: a test that needs a user with no name hands its own.
        who_runs=this_user,
    )


_logger = logging.getLogger(__name__)

__all__ = [
    "AppServices",
    "ServeMakers",
    "accept_runner",
    "build_production",
    "build_testing",
    "check_logging_config",
    "clock_setter_for",
    "configured_notifiers",
    "deploy_configuration",
    "display_config",
    "get_config",
    "get_default_config_path",
    "init_logging",
    "key_presser_for",
    "load_email_config_from_dict",
    "load_watchdog_settings",
    "preset_storer_for",
    "release_speaker_runner",
    "repair_reset_runner",
    "repair_runner",
    "sampler_for",
    "send_email",
    "send_notification",
    "serve_loop_builder",
    "settings_opener",
    "site_opener",
    "state_store_opener",
    "wifi_report_builder",
    "wifi_reporter_for",
    "writer_for",
]
