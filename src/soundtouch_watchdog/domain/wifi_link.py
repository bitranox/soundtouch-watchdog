"""The ``wifi-link`` finding: a speaker whose Wi-Fi link was lost for too much of the last hour.

The sampler (:mod:`~soundtouch_watchdog.application.sampler`) stores one sample per speaker and grid
minute. A pass reads each speaker's last hour as one :class:`LinkWindow` and judges it by a
:class:`LinkPolicy`: the link is bad when more than ``lost_minutes`` of the hour are lost and it is not
back, and it is back once every sample of the latest ``back_minutes`` got in. Both are minutes, a sample
standing for its interval, so the rule holds for every sampling interval. The hour
slides with the pass: a clock hour would split an outage that spans its boundary and miss it. Without
the second rule a link that came back would stay a finding for as long as the hour still holds the
lost samples.

Only ``ok`` and ``lost`` say anything about the link. A minute with no sample, or with one that says
nothing (a changed host key, a refused login, no ssh program), is missing. A window with too many of
those is neither bad nor good: its finding stays as it is.

The newest grid minute counts only once it has a sample or is over. The sampler writes a round when it
is done, so a pass that starts within a minute reads before that minute's samples are stored, and a
running minute counted as missing would keep a link from ever being back.

Memory: one outcome per grid minute of one hour (at most 121) while a speaker is read, one window per
speaker after that.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .findings import Finding, FindingKind
from .wifi import HOUR_S, SshOutcome, excludes

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping

    from .watch import AlertKey, KeyState
    from .wifi_report import Reading

__all__ = [
    "NO_LINKS",
    "LinkPolicy",
    "LinkView",
    "LinkWindow",
    "judged_links",
    "link_findings",
    "link_window",
    "sampled",
]

_HOUR_MIN = HOUR_S // 60
_INFORMATIVE = frozenset({SshOutcome.OK, SshOutcome.LOST})


@dataclass(frozen=True, slots=True, kw_only=True)
class LinkPolicy:
    """When a speaker's Wi-Fi link is bad, and when it is back.

    Attributes:
        lost_minutes: The most minutes of an hour that may be lost; more is a finding.
        back_minutes: The latest minutes whose samples must all have got in for the link to be back.
        interval_s: Seconds between two samples; divides an hour.
        exclude: Speaker names and device ids that are not sampled.

    Raises:
        ValueError: The interval does not divide an hour, or a number of minutes is not 1 to 59.

    Examples:
        >>> rule = LinkPolicy(lost_minutes=20, back_minutes=10, interval_s=300)
        >>> rule.per_hour, rule.back_samples
        (12, 2)
    """

    lost_minutes: int
    back_minutes: int
    interval_s: int
    exclude: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        """Refuse a rule that no hour of samples could ever meet."""
        if self.interval_s < 1 or HOUR_S % self.interval_s:
            raise ValueError(f"the sampling interval must divide {HOUR_S}")
        if not (0 < self.lost_minutes < _HOUR_MIN and 0 < self.back_minutes < _HOUR_MIN):
            raise ValueError(f"the lost minutes and the minutes back must be 1 to {_HOUR_MIN - 1}")

    @property
    def per_hour(self) -> int:
        """How many samples an hour holds."""
        return HOUR_S // self.interval_s

    @property
    def back_samples(self) -> int:
        """How many of the latest samples cover ``back_minutes``."""
        return -(-self.back_minutes * 60 // self.interval_s)

    def too_many(self, samples: int) -> bool:
        """Whether ``samples`` lost ones are more than an hour may lose.

        One sample never is: at a long interval it alone would pass the limit, and a recheck would
        confirm the alert from that same sample.
        """
        return samples > 1 and samples * self.interval_s > self.lost_minutes * 60


@dataclass(frozen=True, slots=True, kw_only=True)
class LinkWindow:
    """One speaker's last hour of samples.

    Attributes:
        lost: Samples whose login was lost.
        informative: Samples that say anything about the link, the lost ones included.
        missing: Grid minutes with no such sample.
        back: Whether every sample of the latest ``back_minutes`` got in.
        link: The newest radio a sample named, as ``<last octet>@<MHz>``; ``None`` when none did.
    """

    lost: int
    informative: int
    missing: int
    back: bool
    link: str | None = None

    def bad(self, policy: LinkPolicy) -> bool:
        """Whether this is a ``wifi-link`` finding."""
        return policy.too_many(self.lost) and not self.back

    def good(self, policy: LinkPolicy) -> bool:
        """Whether this hour says for certain that the link is not bad.

        Too many missing minutes leave both this and :meth:`bad` false: had they been lost, the
        link would be bad.
        """
        return self.back or not policy.too_many(self.lost + self.missing)

    @property
    def detail(self) -> str:
        """What was measured, in one line.

        Examples:
            >>> LinkWindow(lost=27, informative=58, missing=2, back=False, link="5f@5300").detail
            '27 of 58 Wi-Fi checks failed in the last hour (access point 5f@5300)'
        """
        counted = f"{self.lost} of {self.informative} Wi-Fi checks failed in the last hour"
        return counted if self.link is None else f"{counted} (access point {self.link})"


@dataclass(frozen=True, slots=True, kw_only=True)
class LinkView:
    """What one pass read of every sampled speaker's link.

    Attributes:
        windows: Each sampled speaker's last hour, by device id. ``None`` when the samples could
            not be read, which says nothing about any link.
        left_out: The speakers whose samples were read but are not judged in this pass (:meth:`of`).
    """

    windows: Mapping[str, LinkWindow] | None
    left_out: frozenset[str] = frozenset()

    def good(self, policy: LinkPolicy) -> frozenset[str]:
        """The speakers whose link is certainly not bad."""
        windows = self.windows or {}
        return frozenset(device_id for device_id, window in windows.items() if window.good(policy))

    def bad(self, policy: LinkPolicy) -> frozenset[str]:
        """The speakers whose link this pass finds bad."""
        return frozenset(device_id for device_id, window in (self.windows or {}).items() if window.bad(policy))

    def of(self, expected: Collection[str]) -> LinkView:
        """This view of the ``expected`` speakers alone; the others are named in :attr:`left_out`.

        The Wi-Fi set keeps a speaker for about an hour after it was retired, and its samples are all
        lost by then: judged, it would raise an alert for a speaker nobody expects any more.
        """
        if self.windows is None:
            return self
        judged = {each: window for each, window in self.windows.items() if each in expected}
        return LinkView(windows=judged, left_out=self.left_out | (self.windows.keys() - judged.keys()))


#: The view of a pass that read no samples: it says nothing about any link.
NO_LINKS = LinkView(windows=None)


def link_window(readings: Iterable[Reading], *, now: int, policy: LinkPolicy) -> LinkWindow:
    """Fold one speaker's samples into its last hour, ending at ``now``.

    Args:
        readings: The speaker's samples, oldest first; those outside the hour or off the grid (kept
            from another interval) are left out.
        now: Epoch seconds of the pass.
        policy: The rule, for its interval and how many minutes make the link back.

    Returns:
        The window.

    Examples:
        >>> link_window((), now=7200, policy=LinkPolicy(lost_minutes=20, back_minutes=10, interval_s=60))
        LinkWindow(lost=0, informative=0, missing=60, back=False, link=None)
    """
    step = policy.interval_s
    running = now - now % step
    outcomes: dict[int, SshOutcome] = {}
    link: str | None = None
    for reading in readings:
        if reading.ts % step or not running - HOUR_S <= reading.ts <= running:
            continue
        outcomes[reading.ts] = reading.outcome
        if reading.link is not None:
            link = reading.link.key
    newest = running if running in outcomes else running - step
    minutes = [outcomes.get(newest - step * back) for back in range(policy.per_hour)]
    informative = sum(outcome in _INFORMATIVE for outcome in minutes)
    return LinkWindow(
        lost=minutes.count(SshOutcome.LOST),
        informative=informative,
        missing=policy.per_hour - informative,
        back=all(outcome == SshOutcome.OK for outcome in minutes[: policy.back_samples]),
        link=link,
    )


def sampled(device_ids: Iterable[str], names: Mapping[str, str], *, exclude: Collection[str]) -> list[str]:
    """The speakers of ``device_ids`` the rule judges: all but those ``exclude`` names by id or name."""
    return [d for d in device_ids if not excludes(exclude, device_id=d, name=names.get(d, ""))]


def judged_links(
    keys: Mapping[AlertKey, KeyState],
    view: LinkView,
    names: Mapping[str, str],
    *,
    policy: LinkPolicy | None,
    wired: Collection[str],
) -> Mapping[AlertKey, KeyState]:
    """``keys`` without the ``wifi-link`` ones nothing judges any more.

    A key that no later pass could clear would stay for ever and hold the speaker's ``unreachable``
    alert back with it: sampling is off, the speaker is excluded, it is no longer in the Wi-Fi set, or
    nobody expects it any more. The first two drop the key whatever it still owes. In the other two a
    wired speaker's key stays, since the fold ends it with its recovery, and so does one whose recovery
    is still owed. A speaker still in the Wi-Fi set that this pass does not expect keeps an alert that
    was delivered: the service's list can be empty for one pass, and an alert dropped then would be sent
    again, without its cooldown, by the next one. It ends when the set drops the speaker.

    Args:
        keys: The keys as the previous pass left them.
        view: What this pass read; without windows it drops no speaker for being absent from them.
        names: Each speaker's name, by device id, for an exclusion by name.
        policy: The rule; ``None`` while sampling is off.
        wired: The speakers that answered over a cable.
    """

    def judged(key: AlertKey, state: KeyState) -> bool:
        if key.kind is not FindingKind.WIFI_LINK:
            return True
        if policy is None or not sampled([key.subject], names, exclude=policy.exclude):
            return False
        gone = view.windows is not None and key.subject not in view.windows
        waits = state.alerted and key.subject in view.left_out
        return not gone or waits or key.subject in wired or state.cleared_at is not None

    return {key: state for key, state in keys.items() if judged(key, state)}


def link_findings(view: LinkView, names: Mapping[str, str], *, policy: LinkPolicy) -> tuple[Finding, ...]:
    """The ``wifi-link`` findings of one pass, in device id order.

    Args:
        view: What the pass read.
        names: Each speaker's name, by device id; one without a name is called by its id.
        policy: The rule.

    Returns:
        One finding per speaker whose link is bad.

    Examples:
        >>> bad = LinkWindow(lost=21, informative=60, missing=0, back=False)
        >>> rule = LinkPolicy(lost_minutes=20, back_minutes=10, interval_s=60)
        >>> [f.detail for f in link_findings(LinkView(windows={"F0F000000001": bad}), {}, policy=rule)]
        ['21 of 60 Wi-Fi checks failed in the last hour']
    """
    return tuple(
        Finding(FindingKind.WIFI_LINK, device_id, names.get(device_id) or device_id, window.detail)
        for device_id, window in sorted((view.windows or {}).items())
        if window.bad(policy)
    )
