"""Every committed fixture is free of private network identifiers.

The fixtures are redacted copies of real speaker and service bodies. This test is the gate that
keeps a future capture from being committed unredacted: it fails on any RFC 1918 address, any
device id, MAC or serial that is not in the redacted namespace the tool writes, any account id or
speaker (room) name that is not a placeholder, any linked-streaming-account name in a
``sourceAccount`` XML attribute or ``SourceAccount``/``sourceAccount`` JSON key, any separated
MAC address outside the redacted namespace, and any Wi-Fi network name (an XML ``ssid`` attribute or
an ``iw`` ``SSID:`` line) that is not the placeholder. Text captures (``.txt``) are checked as well as
JSON and XML.
"""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
_IPV4 = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")
# Device ids and MACs are 12 hex digits; the tool rewrites every one into F0F0xxxxxxxx.
_HEX12 = re.compile(r"(?<![0-9A-Fa-f])([0-9A-Fa-f]{12})(?![0-9A-Fa-f])")
_SERIAL_FIELD = re.compile(
    r'(?:serial_number|serialNumber|device_serial_number|product_serial_number)"?[:>]\s*"?([^"<,}]+)'
)

# Account ids: the JSON keys the redaction tool knows, plus the XML element. The XML form can be
# empty (some firmware never links an account), which is a valid placeholder too.
_ACCOUNT_ID_JSON = re.compile(r'"(?:account_id|marge_account_uuid)":"([^"]*)"')
_ACCOUNT_ID_XML = re.compile(r"<margeAccountUUID>([^<]*)</margeAccountUUID>")
_ACCOUNT_ID_ALLOWED = re.compile(r"^$|^100000\d+$")

# Speaker (room) names sit in exactly two structural places. A bare "name" key elsewhere is a
# public station name (e.g. in a stored-preset row) and must not be flagged.
_SPEAKER_NAME_XML = re.compile(r'<info deviceID="[^"]*"><name>([^<]+)</name>')
_SPEAKER_NAME_JSON = re.compile(r'"info":\{"device_id":"[^"]*","name":"([^"]+)"')
_SPEAKER_NAME_ALLOWED = re.compile(r"^Speaker \d+$")

# A linked streaming account would put a real user name in a /sources XML sourceAccount
# attribute or in a service JSON SourceAccount/sourceAccount key; generic defaults and the
# empty string are fine.
_SOURCE_ACCOUNT_XML = re.compile(r'sourceAccount="([^"]*)"')
_SOURCE_ACCOUNT_JSON = re.compile(r'"[Ss]ourceAccount":"([^"]*)"')
_SOURCE_ACCOUNT_ALLOWED = re.compile(r"^$|^AUX$|^[A-Za-z0-9]*UserName$")

# A separated MAC (colon- or hyphen-delimited) is allowed only in the redacted F0:F0 / F0-F0
# namespace; the backreference on the separator keeps a match from mixing colons and hyphens.
_SEPARATED_MAC = re.compile(r"[0-9A-Fa-f]{2}([:-])[0-9A-Fa-f]{2}(?:\1[0-9A-Fa-f]{2}){4}")

# A Wi-Fi network name sits in a /networkInfo XML ``ssid`` attribute (the lookbehind keeps a
# ``bssid`` attribute out) or on an ``iw dev <if> link`` ``SSID:`` line. Only the placeholder or an
# empty value may be committed; fullmatch, so a trailing newline inside a value is not waved through.
_SSID_XML = re.compile(r'(?<![A-Za-z])ssid="([^"]*)"')
_SSID_IW = re.compile(r"^[ \t]*SSID:[ \t]*(.*?)[ \t\r]*$", re.MULTILINE)
_SSID_ALLOWED = re.compile(r"(?:Example-SSID(?:-[0-9]+)?)?")


def _fixture_files() -> list[Path]:
    return sorted(p for p in FIXTURES.rglob("*") if p.is_file() and p.suffix in {".json", ".xml", ".txt"})


def _extract_account_ids(text: str) -> list[str]:
    return _ACCOUNT_ID_JSON.findall(text) + _ACCOUNT_ID_XML.findall(text)


def _invalid_account_ids(text: str) -> list[str]:
    return [value for value in _extract_account_ids(text) if not _ACCOUNT_ID_ALLOWED.match(value)]


def _extract_speaker_names(text: str) -> list[str]:
    return _SPEAKER_NAME_XML.findall(text) + _SPEAKER_NAME_JSON.findall(text)


def _invalid_speaker_names(text: str) -> list[str]:
    return [value for value in _extract_speaker_names(text) if not _SPEAKER_NAME_ALLOWED.match(value)]


def _extract_source_accounts(text: str) -> list[str]:
    return _SOURCE_ACCOUNT_XML.findall(text) + _SOURCE_ACCOUNT_JSON.findall(text)


def _invalid_source_accounts(text: str) -> list[str]:
    return [value for value in _extract_source_accounts(text) if not _SOURCE_ACCOUNT_ALLOWED.match(value)]


def _extract_separated_macs(text: str) -> list[str]:
    return [match.group(0) for match in _SEPARATED_MAC.finditer(text)]


def _invalid_macs(text: str) -> list[str]:
    return [mac for mac in _extract_separated_macs(text) if not mac.upper().startswith(("F0:F0", "F0-F0"))]


def _extract_ssids(text: str) -> list[str]:
    return _SSID_XML.findall(text) + _SSID_IW.findall(text)


def _invalid_ssids(text: str) -> list[str]:
    return [value for value in _extract_ssids(text) if not _SSID_ALLOWED.fullmatch(value)]


def test_there_are_fixtures_to_check() -> None:
    assert len(_fixture_files()) >= 10


@pytest.mark.parametrize("path", _fixture_files(), ids=lambda p: p.name)
def test_no_private_ipv4(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    private = [ip for ip in _IPV4.findall(text) if ipaddress.ip_address(ip).is_private and not ip.startswith("127.")]
    # TEST-NET ranges are documentation addresses, reported as private by ipaddress; allow them.
    leaked = [ip for ip in private if not ip.startswith(("192.0.2.", "198.51.100.", "203.0.113."))]
    assert leaked == []


@pytest.mark.parametrize("path", _fixture_files(), ids=lambda p: p.name)
def test_no_real_hardware_ids(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    real_ids = [h for h in _HEX12.findall(text) if not h.upper().startswith("F0F0")]
    assert real_ids == []
    assert all(s.startswith("SERIAL-") for s in _SERIAL_FIELD.findall(text))


@pytest.mark.parametrize("path", _fixture_files(), ids=lambda p: p.name)
def test_account_ids_are_placeholders(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert _invalid_account_ids(text) == []


@pytest.mark.parametrize("path", _fixture_files(), ids=lambda p: p.name)
def test_speaker_names_are_placeholders(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert _invalid_speaker_names(text) == []


@pytest.mark.parametrize("path", _fixture_files(), ids=lambda p: p.name)
def test_source_accounts_are_allowlisted(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert _invalid_source_accounts(text) == []


@pytest.mark.parametrize("path", _fixture_files(), ids=lambda p: p.name)
def test_no_leaked_separated_macs(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert _invalid_macs(text) == []


@pytest.mark.parametrize("path", _fixture_files(), ids=lambda p: p.name)
def test_ssids_are_placeholders(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert _invalid_ssids(text) == []


# Negative controls: each helper must fail closed on a planted leak. These are unit tests on
# crafted strings, not fixture files, so the RED they prove is permanent and needs no file
# mutation to demonstrate.


def test_account_id_helper_rejects_leak() -> None:
    assert _invalid_account_ids('"marge_account_uuid":"4242424"') == ["4242424"]
    assert _invalid_account_ids('"account_id":"4242424"') == ["4242424"]
    assert _invalid_account_ids("<margeAccountUUID>4242424</margeAccountUUID>") == ["4242424"]


def test_account_id_helper_accepts_placeholders() -> None:
    assert _invalid_account_ids('"marge_account_uuid":"1000001"') == []
    assert _invalid_account_ids("<margeAccountUUID></margeAccountUUID>") == []


def test_speaker_name_helper_rejects_leak() -> None:
    assert _invalid_speaker_names('<info deviceID="F0F000000001"><name>Kitchen</name>') == ["Kitchen"]
    assert _invalid_speaker_names('"info":{"device_id":"F0F000000001","name":"Kitchen"') == ["Kitchen"]


def test_speaker_name_helper_accepts_placeholder() -> None:
    assert _invalid_speaker_names('<info deviceID="F0F000000001"><name>Speaker 3</name>') == []


def test_speaker_name_helper_ignores_station_name() -> None:
    # A plain "name" key that is not in either structural place is a station name, not a room.
    assert _extract_speaker_names('{"index":0,"name":"Kitchen","verdict":"ok"}') == []


def test_source_account_helper_rejects_leak() -> None:
    assert _invalid_source_accounts('sourceAccount="jane.doe"') == ["jane.doe"]


def test_source_account_helper_rejects_json_leak() -> None:
    assert _invalid_source_accounts('"SourceAccount":"jane.doe"') == ["jane.doe"]
    assert _invalid_source_accounts('"sourceAccount":"jane.doe"') == ["jane.doe"]


def test_source_account_helper_accepts_defaults() -> None:
    for value in ("", "AUX", "SpotifyConnectUserName", "UPnPUserName", "AirPlay2DefaultUserName"):
        assert _invalid_source_accounts(f'sourceAccount="{value}"') == []


def test_source_account_helper_accepts_json_defaults() -> None:
    for value in ("", "AUX", "SpotifyConnectUserName", "UPnPUserName", "AirPlay2DefaultUserName"):
        assert _invalid_source_accounts(f'"SourceAccount":"{value}"') == []
        assert _invalid_source_accounts(f'"sourceAccount":"{value}"') == []


def test_source_account_helper_extracts_json_values() -> None:
    # Positive control: prove the helper reaches JSON values in the real fixture
    fixture_path = FIXTURES / "service" / "control_devices_home.json"
    text = fixture_path.read_text(encoding="utf-8")
    extracted = _extract_source_accounts(text)
    assert len(extracted) > 0, "Helper must extract at least one SourceAccount value from fixture"


def test_separated_mac_helper_rejects_leak() -> None:
    assert _invalid_macs("0C:12:34:56:78:9A") == ["0C:12:34:56:78:9A"]
    assert _invalid_macs("0c-12-34-56-78-9a") == ["0c-12-34-56-78-9a"]


def test_separated_mac_helper_accepts_redacted_namespace() -> None:
    assert _invalid_macs("F0:F0:00:00:00:01") == []
    assert _invalid_macs("F0-F0-00-00-00-01") == []


def test_ssid_helper_rejects_leak() -> None:
    assert _invalid_ssids('<interface type="WIFI_INTERFACE" ssid="HomeNet-5G" />') == ["HomeNet-5G"]
    assert _invalid_ssids("Connected to f0:f0:00:00:00:01 (on wlan0)\n\tSSID: HomeNet-5G\n") == ["HomeNet-5G"]
    assert _invalid_ssids("\tSSID: Example-SSID-guest\r\n") == ["Example-SSID-guest"]
    assert _invalid_ssids('ssid="Example-SSID\n"') == ["Example-SSID\n"]


def test_ssid_helper_accepts_placeholders() -> None:
    assert _invalid_ssids('<interface ssid="Example-SSID" />') == []
    assert _invalid_ssids('<interface ssid="Example-SSID-2" ssid="" />') == []
    assert _invalid_ssids("\tSSID: Example-SSID\r\n\tSSID:\n") == []


def test_ssid_helper_ignores_bssid_attribute() -> None:
    # A BSSID is a MAC, which the separated-MAC rule judges; read as an SSID it would be flagged twice.
    assert _extract_ssids('bssid="f0:f0:00:00:00:01"') == []
