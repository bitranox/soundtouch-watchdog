# Fixture provenance

Every file under `service/` and `speaker/` is redacted before it is committed. The 14 base
fixtures come from a live capture (`docs/plans/2026-09-27-captures.local.json`, read-only GETs
against AfterTouch v0.137.1 at two sites, 2026-09-27, git-ignored and never committed) run through
`redact_captures.py`, which rewrites private addresses, device ids, serials, account ids and room
names into documentation namespaces and never touches a preset location's `data=` blob. The
remaining files are derived from a redacted base fixture by a small, one-off script (kept outside
this repository, not part of this package) that changes exactly the field named below and nothing
else.

`tests/test_fixtures_redacted.py` is the gate that gets to say a fixture is clean; this table is
provenance, not a substitute for that check.

## service/

| File                           | Provenance                                                                                                                                                                                                      | Stands for                                                                                          |
|--------------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|-----------------------------------------------------------------------------------------------------|
| `health.json`                  | captured 2026-09-27, redacted                                                                                                                                                                                   | the AfterTouch health endpoint, service up                                                          |
| `version.json`                 | captured 2026-09-27, redacted                                                                                                                                                                                   | the AfterTouch version endpoint                                                                     |
| `control_devices_home.json`    | captured 2026-09-27, redacted                                                                                                                                                                                   | one site's `/api/control/devices` body                                                              |
| `stored_agrees.json`           | captured 2026-09-27, redacted                                                                                                                                                                                   | a speaker's stored presets, all six rows agree with the speaker                                     |
| `stored_fw20_rows_empty.json`  | captured 2026-09-27, redacted                                                                                                                                                                                   | a Wireless Link Adapter's stored presets, `disagrees` true, no rows ours-present                    |
| `stored_one_slot_differs.json` | derived from `stored_agrees.json`: row index 1 (button 2, slot 2) given row index 4's `location` and `name`                                                                                                     | the service stores slot 5's station on button 2                                                     |
| `stored_no_slot_row.json`      | derived from `stored_agrees.json`: appended a seventh row `{"index":6,"button":"","slot":0,"source":"LOCAL_INTERNET_RADIO","location":"","name":"stray","verdict":"no-slot"}`                                   | a stored row with no matching speaker slot                                                          |
| `stored_rows_empty.json`       | derived from `stored_agrees.json`: `"rows":[]`                                                                                                                                                                  | a registered speaker whose service copy is gone (account-short shape)                               |
| `stored_five_rows.json`        | derived from `stored_agrees.json`: row index 2 (slot 3) removed                                                                                                                                                 | speaker has the preset, service lost it, on one button                                              |
| `registry_ok.json`             | SYNTHETIC: no capture exists; the `GET /bmx/registry/v1/services` shape (`bmx_services[].id.name`, `baseUrl`) observed at the site where a foreign registry was found, reduced to the fields the watchdog reads | a registry advertising the service's own host `192.0.2.10:8000`                                     |
| `registry_foreign.json`        | SYNTHETIC: `registry_ok.json` with every host replaced by `198.51.100.20:8000`                                                                                                                                  | a registry advertising a host nobody at the site uses (a cloned container's persisted `server_url`) |
| `registry_dns_mode.json`       | SYNTHETIC: the `TUNEIN` and `LOCAL_INTERNET_RADIO` entries of `registry_ok.json`, based on `https://content.api.bose.io`                                                                                        | a registry in AfterTouch's DNS mode, which the watchdog does not judge                              |

## speaker/

| File                            | Provenance                                                                                                                                                                                                                                | Stands for                                                                                |
|---------------------------------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|-------------------------------------------------------------------------------------------|
| `info_st30.xml`                 | captured 2026-09-27, redacted                                                                                                                                                                                                             | a SoundTouch 30's `/info` body                                                            |
| `info_st30_bose_marge.xml`      | derived from `info_st30.xml`: `<margeURL>` set to `https://streaming.bose.com`                                                                                                                                                            | a speaker still pointed at the Bose cloud, not migrated                                   |
| `info_fw20.xml`                 | captured 2026-09-27, redacted                                                                                                                                                                                                             | a Wireless Link Adapter's `/info` body                                                    |
| `presets_orion.xml`             | captured 2026-09-27, redacted                                                                                                                                                                                                             | a speaker's `/presets` body, all six slots on the self-hosted Orion adapter               |
| `presets_legacy.xml`            | derived from `presets_orion.xml`: slot 6's location rewritten into the legacy form `http://<host>/custom/v1/playback/<b64>?name=S`, where `<b64>` is `base64.urlsafe_b64encode(b"http://dfm.hostingradio.ru/montecarlo96.aacp").decode()` | a preset never migrated from the old custom-playback URL shape                            |
| `presets_bose_host.xml`         | derived from `presets_orion.xml`: slot 1's host replaced by `content.api.bose.io`                                                                                                                                                         | an unmigrated preset, same blob, cloud host                                               |
| `presets_relative.xml`          | derived from `presets_orion.xml`: every location's `http://<host>/core02/svc-bmx-adapter-orion/prod/orion` prefix removed, leaving `/station?data=<blob>` with the blob untouched                                                         | a speaker's `/presets` body in the relative Orion form AfterTouch writes from v0.138.0 on |
| `presets_five.xml`              | derived from `presets_orion.xml`: the `<preset id="3">` element removed                                                                                                                                                                   | a speaker with only five of six preset slots filled                                       |
| `presets_fw20.xml`              | captured 2026-09-27, redacted                                                                                                                                                                                                             | a Wireless Link Adapter's `/presets` body                                                 |
| `sources_ready.xml`             | captured 2026-09-27, redacted                                                                                                                                                                                                             | a speaker's `/sources` body, `LOCAL_INTERNET_RADIO` ready                                 |
| `sources_radio_unavailable.xml` | derived from `sources_ready.xml`: the `LOCAL_INTERNET_RADIO` item's `status="READY"` changed to `status="UNAVAILABLE"`                                                                                                                    | the self-hosted radio source gone from a speaker                                          |
| `sources_fw20.xml`              | captured 2026-09-27, redacted                                                                                                                                                                                                             | a Wireless Link Adapter's `/sources` body                                                 |
| `now_playing_standby.xml`       | captured 2026-09-27, redacted                                                                                                                                                                                                             | a speaker's `/now_playing` body while idle                                                |
| `now_playing_setup.xml`         | SYNTHETIC: no capture exists; this is the shape the owner's private guard documents for a speaker stuck in setup mode. Replace it with a real body the next time a speaker wedges.                                                        | a speaker wedged in `SETUP`                                                               |
| `clock_time_ok.xml`             | captured 2026-09-27, redacted                                                                                                                                                                                                             | a speaker's `/clockTime` body, synced                                                     |
| `clock_time_2015.xml`           | derived from `clock_time_ok.xml`: `utcTime="1436214410"`                                                                                                                                                                                  | the 2015-07-06 reset a power cut produces                                                 |
| `clock_time_fw20.xml`           | captured 2026-09-27, redacted                                                                                                                                                                                                             | a Wireless Link Adapter's `/clockTime` body                                               |

`network_info_wifi.xml` and `network_info_wired.xml` are re-typed, not run through
`redact_captures.py`: their structure is the `/networkInfo` answer measured on two speakers on
2026-12-05 (design `docs/plans/2026-12-05-wifi-sampler-design.md`, section 2): `<networkInfo
wifiProfileCount="1"><interfaces>`, one `<interface>` per interface with `type`, `name`,
`macAddress`, `ipAddress` and `state`, and on a Wi-Fi interface `ssid`, `frequencyKHz`, `signal`
and `mode`. The interface names, states, the Wi-Fi interface's `frequencyKHz` and `signal` are the
measured ones; MACs are in the `F0F0` namespace, addresses in `192.0.2.0/24`, the SSID is the
placeholder. The `type` and `mode` values and the disconnected interfaces' `frequencyKHz` and
`signal` are placeholders (the design does not record them); the parser reads only `type`, `name`,
`state` and `ipAddress`, and the judgement only `name` and `state`.

| File                     | Provenance                         | Stands for                                                                    |
|--------------------------|------------------------------------|-------------------------------------------------------------------------------|
| `network_info_wifi.xml`  | re-typed in the measured structure | a Wi-Fi speaker: `eth0` disconnected, `wlan0` connected, `wlan1` disconnected |
| `network_info_wired.xml` | re-typed in the measured structure | a wired speaker: `eth0` connected, `wlan0` disconnected with no address       |

## wifi/

Re-typed, not run through `redact_captures.py`: the format (line by line, tabs kept, including the
station dump's `signal:` key with two spaces and a tab) is that of `iw` output captured on a
SoundTouch speaker; the BSSID is in the `f0:f0` namespace and the SSID is the placeholder
`Example-SSID`.

| File                        | Provenance                                                                                                               | Stands for                                                    |
|-----------------------------|--------------------------------------------------------------------------------------------------------------------------|---------------------------------------------------------------|
| `iw_link_connected.txt`     | re-typed in the captured format                                                                                          | `iw dev wlan0 link` of an associated speaker                  |
| `iw_link_not_connected.txt` | re-typed in the captured format                                                                                          | `iw dev wlan0 link` of a speaker with no association          |
| `iw_station_dump.txt`       | re-typed in the captured format; `signal` and `tx bitrate` differ from the link view's, so a test can tell the two apart | `iw dev wlan0 station dump` of the same speaker's one station |

## former_companions/

`60-watchdog-0.1.0.toml` and `60-watchdog-0.1.1.toml` are the bytes `config-deploy` of those releases
wrote into a `config.d`: `commented_example` of the packaged `60-watchdog.toml` at the release
commit. They hold only the package's own defaults and examples, nothing captured.

## Redaction rules

* RFC 1918 IPv4 addresses become TEST-NET-1 (`192.0.2.0/24`), numbered in order of first
  appearance.
* 12-hex device ids and MAC addresses become `F0F0` followed by a counter.
* Serial numbers become `SERIAL-<n>`; account ids become `1000001`, `1000002`, ...
* Speaker (room) names become `Speaker 1`, `Speaker 2`, ... everywhere they occur.
* Wi-Fi network names (SSIDs) become `Example-SSID` (or `Example-SSID-<n>`).
* A preset location's `data=` blob is never touched: its base64-encoded JSON holds only a
  public internet radio station name and stream URL (for example `Superfly FM`,
  `TechnikumCity`, `OE3 direct`, `88.6 direct`, `FFH Schlagerkult Direct`, `Monte Carlo 102.1`),
  which are public station names, not private data, and stay so a fixture keeps the property
  that a stored row's `name` matches the speaker's `itemName` for that station.
