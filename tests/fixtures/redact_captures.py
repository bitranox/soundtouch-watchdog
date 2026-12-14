"""Turn the local 2026-09-27 captures into committable fixtures.

Run once, by hand, from the repository root:

    .venv/bin/python tests/fixtures/redact_captures.py docs/plans/2026-09-27-captures.local.json

It rewrites private values into documentation namespaces and never touches a preset
location's ``data=`` blob, whose base64 JSON holds only a public station name and stream URL:

* RFC 1918 IPv4 addresses -> TEST-NET-1 (192.0.2.0/24), numbered in order of first appearance,
* 12-hex device ids and MACs -> F0F0 followed by a counter,
* serial numbers -> SERIAL-<n>, account ids -> 1000001, 1000002, ...,
* speaker names -> "Speaker 1", "Speaker 2", ...

The mapping is deterministic for one input, so a re-run produces the same files.
"""

from __future__ import annotations

import ipaddress
import json
import re
import sys
from pathlib import Path

OUT = Path(__file__).parent

# Which capture becomes which fixture. Keys are capture names inside the packed file.
TARGETS = {
    "home/health.json": "service/health.json",
    "home/api_setup_version.json": "service/version.json",
    "home/api_control_devices.json": "service/control_devices_home.json",
    "home/speaker31_stored_presets.json": "service/stored_agrees.json",
    "fw20site/adapter100_stored_presets.json": "service/stored_fw20_rows_empty.json",
    "home/speaker31_info_with_headers.txt": "speaker/info_st30.xml",
    "home/speaker31_presets.xml": "speaker/presets_orion.xml",
    "home/speaker31_sources.xml": "speaker/sources_ready.xml",
    "home/speaker31_now_playing.xml": "speaker/now_playing_standby.xml",
    "home/speaker31_clock_time.xml": "speaker/clock_time_ok.xml",
    "fw20site/adapter100_info_with_headers.txt": "speaker/info_fw20.xml",
    "fw20site/adapter100_presets.xml": "speaker/presets_fw20.xml",
    "fw20site/adapter100_sources.xml": "speaker/sources_fw20.xml",
    "fw20site/adapter100_clock_time.xml": "speaker/clock_time_fw20.xml",
}
# Where speaker (room) names are found. Replaced as literal strings afterwards, so a station name
# in a preset or a stored row is never touched by a generic "name" rule.
_SPEAKER_NAMES = (
    re.compile(r'<info deviceID="[^"]*"><name>([^<]+)</name>'),
    re.compile(r'"info":\{"device_id":"[^"]*","name":"([^"]+)"'),
)

_IPV4 = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")
_HEX12 = re.compile(r"(?<![0-9A-Fa-f])([0-9A-F]{12})(?![0-9A-Fa-f])")
_SERIAL = re.compile(
    r'("(?:device_serial_number|product_serial_number|serial_number)":")([^"]*)(")|(<serialNumber>)([^<]*)(</serialNumber>)'
)
_ACCOUNT = re.compile(r'("(?:account_id|marge_account_uuid)":")(\d+)(")|(<margeAccountUUID>)(\d+)(</margeAccountUUID>)')
_DATA_BLOB = re.compile(r"data=[A-Za-z0-9%+/=]+")


class Redactor:
    """Holds the value maps so one value gets the same replacement in every file."""

    def __init__(self, speaker_names: list[str]) -> None:
        self.ips: dict[str, str] = {}
        self.ids: dict[str, str] = {}
        self.serials: dict[str, str] = {}
        self.accounts: dict[str, str] = {}
        self.names = {name: f"Speaker {index}" for index, name in enumerate(dict.fromkeys(speaker_names), start=1)}

    def _ip(self, match: re.Match[str]) -> str:
        ip = match.group(1)
        if not ipaddress.ip_address(ip).is_private or ip.startswith("127."):
            return ip
        return self.ips.setdefault(ip, f"192.0.2.{10 + len(self.ips)}")

    def _hex(self, match: re.Match[str]) -> str:
        return self.ids.setdefault(match.group(1), f"F0F0{len(self.ids) + 1:08X}")

    @staticmethod
    def _pair(table: dict[str, str], make: str, match: re.Match[str]) -> str:
        opening, value, closing = [g for g in match.groups() if g is not None]
        return f"{opening}{table.setdefault(value, make.format(n=len(table) + 1))}{closing}"

    def redact(self, text: str) -> str:
        """Redact one body, leaving every data= blob byte-identical."""
        blobs: list[str] = []

        def park(match: re.Match[str]) -> str:
            blobs.append(match.group(0))
            return f"\x00BLOB{len(blobs) - 1}\x00"

        text = _DATA_BLOB.sub(park, text)
        for real in sorted(self.names, key=len, reverse=True):
            text = text.replace(real, self.names[real])
        text = _IPV4.sub(self._ip, text)
        text = _HEX12.sub(self._hex, text)
        text = _SERIAL.sub(lambda m: self._pair(self.serials, "SERIAL-{n}", m), text)
        text = _ACCOUNT.sub(lambda m: self._pair(self.accounts, "100000{n}", m), text)
        for index, blob in enumerate(blobs):
            text = text.replace(f"\x00BLOB{index}\x00", blob)
        return text


def _body_only(text: str) -> str:
    """Drop the HTTP header block a `curl -i` capture starts with."""
    if not text.startswith("HTTP/"):
        return text
    for separator in ("\r\n\r\n", "\n\n"):
        if separator in text:
            return text.split(separator, 1)[1]
    return text


def main(argv: list[str]) -> int:
    packed: dict[str, str] = json.loads(Path(argv[1]).read_text(encoding="utf-8"))["files"]
    names = [m.group(1) for text in packed.values() for pattern in _SPEAKER_NAMES for m in pattern.finditer(text)]
    redactor = Redactor(names)
    for source, target in TARGETS.items():
        (OUT / target).parent.mkdir(parents=True, exist_ok=True)
        (OUT / target).write_text(redactor.redact(_body_only(packed[source])).strip() + "\n", encoding="utf-8")
    counts = f"ips={len(redactor.ips)} ids={len(redactor.ids)} names={len(redactor.names)}"
    sys.stderr.write(f"{len(TARGETS)} fixtures written; {counts}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
