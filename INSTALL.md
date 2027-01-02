# Installation

`soundtouch-watchdog` runs on Linux. There are two ways to install it:

- for yourself, to try it or to run single commands: the next two sections;
- for a machine that watches your speakers day and night: [Running as a service](#running-as-a-service),
  which has its own install steps.

## Install or update uv

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

You already have uv? Update it:

```bash
uv self update
```

If that answers "Self-update is only available for uv binaries installed via the standalone
installation scripts", a package manager installed uv: update it there, for example with
`brew upgrade uv`.

## Install soundtouch-watchdog

It runs on Python 3.15. You do not need to install Python yourself, uv brings it along:

```bash
uv tool install --managed-python --python 3.15 --exclude-newer "7 days" --exclude-newer-package "soundtouch-watchdog=false" --exclude-newer-package "btx-lib-mail=false" --exclude-newer-package "lib-cli-exit-tools=false" --exclude-newer-package "lib-layered-config=false" --exclude-newer-package "lib-log-rich=false" soundtouch-watchdog
```

- `--managed-python --python 3.15`: uv downloads its own Python 3.15. The Python of your system is
  not used or changed.
- `--exclude-newer "7 days"`: a cooldown. Packages released in the last seven days are skipped, so a
  hijacked release that is pulled within that time never reaches you. Without it you get the newest
  release of every dependency, also one that was hijacked an hour ago.
- `--exclude-newer-package "soundtouch-watchdog=false"`: the cooldown applies to the dependencies, not
  to the watchdog itself. The other four packages named this way come from the same author. A new
  release of the watchdog often needs a new release of one of them, and without these options uv
  installs an old version of the watchdog instead, without an error.

The command is there under two names, `soundtouch-watchdog` and `soundtouch_watchdog`. Check it:

```bash
soundtouch-watchdog --version
```

If the shell does not find the command, run `uv tool update-shell` and open a new shell.

Try it without installing:

```bash
uvx --managed-python --python 3.15 --exclude-newer "7 days" --exclude-newer-package "soundtouch-watchdog=false" --exclude-newer-package "btx-lib-mail=false" --exclude-newer-package "lib-cli-exit-tools=false" --exclude-newer-package "lib-layered-config=false" --exclude-newer-package "lib-log-rich=false" soundtouch-watchdog --help
```

## Use as a library

What the package offers for import is in [docs/library.md](docs/library.md). A new project with uv's
own Python 3.15:

```bash
uv init --managed-python --python 3.15 myproject
```

Add the cooldown to its `pyproject.toml`:

```toml
[tool.uv]
exclude-newer = "7 days"
python-preference = "only-managed"

[tool.uv.exclude-newer-package]
soundtouch-watchdog = false
btx-lib-mail = false
lib-cli-exit-tools = false
lib-layered-config = false
lib-log-rich = false
```

Then, in the project folder:

```bash
uv add soundtouch-watchdog
```

Commit the `uv.lock` this writes: it pins every package, transitive ones included, to one version and
to the hashes of its files. Update with `uv lock --upgrade-package soundtouch-watchdog` and `uv sync`,
remove with `uv remove soundtouch-watchdog`.

## Update

```bash
uv tool upgrade soundtouch-watchdog
```

uv keeps the options of the install line, the cooldown included. A service is updated as "Update,
go back to an earlier release, uninstall" under route A describes.

## Uninstall

```bash
uv tool uninstall soundtouch-watchdog
```

Configuration files stay. Delete them when you no longer need them: `~/.config/soundtouch-watchdog` and,
if you wrote files for the whole machine, `/etc/xdg/soundtouch-watchdog`. A service also leaves its state
in `/var/lib/soundtouch-watchdog`.

## Run the code of this repository

To run exactly the packages our CI tests, from the committed `uv.lock`:

```bash
git clone https://github.com/bitranox/soundtouch-watchdog.git && cd soundtouch-watchdog && uv sync --locked && uv run soundtouch-watchdog --help
```

The lock has the same cooldown, and uv refuses a file whose hash does not match. To install an
unreleased state of `main` as a program, build a wheel from it, as
[Running an unreleased checkout](#running-an-unreleased-checkout-build-the-wheel) describes.

---

## Running as a service

`soundtouch-watchdog` is a daemon: once it is configured, it needs to be kept running as `serve`,
not invoked by hand. Every `[watchdog]` setting is listed, with its default and what it does, in
the `6*-watchdog-*.toml` files under `src/soundtouch_watchdog/adapters/config/defaultconfig.d/` in
this repository (CONFIG.md, "Where each setting lives", names the file of each table), and in the
commented copies `config-deploy` writes into the layer's `config.d`; and
`soundtouch-watchdog config --section watchdog` shows every key's value and where it came from.
There are two supported routes, and both end up running the same command:

* **systemd**, via the `install-service` command: the primary route on a systemd Linux host.
* **Docker Compose**, via `docs/examples/compose.yaml`: for a non-systemd Linux host, a NAS, or
  anywhere Docker is already how services are run here. It also works in Docker Desktop for
  Windows, but only while a user is signed in there ("Docker Desktop for Windows", at the end of
  Route B).

Upgrading from a release that shipped one `60-watchdog.toml`: `config-deploy` removes the old
`config.d/60-watchdog.toml` an earlier `config-deploy` wrote, as long as it is byte for byte as
that release wrote it (every value commented out, so it sets nothing). One you edited is left in
place, and `config-deploy` names it in a warning: a key you uncommented there still applies, so
move it to `config.toml` (`hosts/<hostname>.toml` for a host layer), then delete the file.

### Running an unreleased checkout: build the wheel

Both routes below install a release from PyPI: Route A with `uv tool install soundtouch-watchdog`,
Route B with `uvx soundtouch-watchdog==0.13.0`. To run a checkout that is not released yet (`main`
between releases), build a wheel from it and run that instead. This is optional; each step below
that differs says so ("from PyPI" / "from the checkout"). Build it in the checkout:

```bash
uv build --wheel
```

Real output, edited: only the last line kept.

```text
Successfully built dist/soundtouch_watchdog-0.13.0-py3-none-any.whl
```

**Rebuilding at the same version.** `soundtouch-watchdog --version` prints only the version, so
two builds of `0.13.0` look the same through it, and uv keeps an unpacked copy of every wheel it
installed. Measured here (uv 0.11.15): a rebuilt wheel at the same path and version was picked up
by a plain re-install, but uv has also been seen serving the previously unpacked build of a
same-version wheel. So when you rebuild without changing the version, re-install with
`--reinstall --no-cache` (Route A, step 1), or give Route B a fresh uv cache volume (its step
list says how), and check which build is installed, as in Route A step 1.

### Route A: systemd (`install-service`)

#### 1. Install the executable outside any home directory

`install-service` writes a unit with `ProtectHome=tmpfs`, which hides every home directory from
the running service, so it refuses (exit 78) an executable it finds under one - including the
default `uv`-managed dev `.venv` this repo's own `.venv/bin/soundtouch-watchdog` sits in. Real
output from this repo's own dev `.venv`, edited: wrapped, and the checkout and home paths
shortened to `/.../`:

```text
$ soundtouch-watchdog install-service --print
Error: the executable /.../.venv/bin/soundtouch-watchdog runs /.../.venv/bin/python (its #!
line), resolving to /home/.../.local/share/uv/python/cpython-3.15.3-linux-x86_64-gnu/bin/python3.15,
under /home, which the unit's ProtectHome= hides from the service (an install as root with uv
tool or pipx lands in /root/.local, and uv's own Python in /root/.local/share): install it
system-wide, with a Python outside every home directory (for example UV_TOOL_BIN_DIR=/usr/local/bin
UV_TOOL_DIR=/opt/uv-tools UV_PYTHON_INSTALL_DIR=/opt/uv-python UV_MANAGED_PYTHON=1 uv tool install
--python 3.15 soundtouch-watchdog), and name it with --exec
```

So install it system-wide, as root, with uv's tool directory, the directory for its executables
and the Python it runs on all outside every home directory. `UV_MANAGED_PYTHON=1` makes uv
install its own Python into `UV_PYTHON_INSTALL_DIR` instead of reusing one it finds on `PATH`,
which can sit under a home directory (a `~/.local/bin/python3.15`, say), and `install-service`
refuses the result. `--python 3.15` picks the version the package needs. `"$(command -v uv)"` hands `sudo` the `uv` you run, since
`sudo`'s own `PATH` may not include it.

From PyPI:

```bash
sudo env UV_TOOL_BIN_DIR=/usr/local/bin UV_TOOL_DIR=/opt/uv-tools \
  UV_PYTHON_INSTALL_DIR=/opt/uv-python UV_MANAGED_PYTHON=1 \
  "$(command -v uv)" tool install --python 3.15 soundtouch-watchdog
```

Or, to run an unreleased checkout, from the wheel built above (in the checkout):

```bash
sudo env UV_TOOL_BIN_DIR=/usr/local/bin UV_TOOL_DIR=/opt/uv-tools \
  UV_PYTHON_INSTALL_DIR=/opt/uv-python UV_MANAGED_PYTHON=1 \
  "$(command -v uv)" tool install --python 3.15 ./dist/soundtouch_watchdog-0.13.0-py3-none-any.whl
```

Check that uv reads the three directory variables (the help of `uv tool install` does not list
them): with them set, `uv tool dir`, `uv tool dir --bin` and `uv python dir` print the paths you
gave, here `/opt/uv-tools`, `/usr/local/bin` and `/opt/uv-python` (checked against uv 0.11.15).
Then confirm the install:

```bash
soundtouch-watchdog --version
```

prints `soundtouch-watchdog version 0.13.0`.

**After rebuilding at the same version** (see "Running an unreleased checkout"), re-install with
`--reinstall --no-cache` added to the `tool install` line above, then compare the files the
installed copy holds with the files the wheel lists: a wheel's `RECORD` names every file it
contains with its hash, and the installed `RECORD` keeps those lines, so the two agree only when
the installed build is this wheel (`unzip` is the `unzip` package):

```bash
diff <(unzip -p dist/soundtouch_watchdog-0.13.0-py3-none-any.whl \
         soundtouch_watchdog-0.13.0.dist-info/RECORD | grep '^soundtouch_watchdog/' | sort) \
     <(grep '^soundtouch_watchdog/' \
         /opt/uv-tools/soundtouch-watchdog/lib/python3.*/site-packages/soundtouch_watchdog-0.13.0.dist-info/RECORD | sort) \
  && echo "the installed build is this wheel"
```

A running service keeps the build it started with: restart it afterwards
(`sudo systemctl restart soundtouch-watchdog.service`), or run `install-service` again, which
restarts the unit it installs.

`install-service` defaults to the executable it is itself running as (`--exec` overrides it),
resolved through the `/usr/local/bin` link, so `sudo soundtouch-watchdog install-service` finds
the install above without `--exec` and the unit starts
`/opt/uv-tools/soundtouch-watchdog/bin/soundtouch-watchdog`; name the path explicitly if you
installed somewhere else.

#### 2. Create the run user and group

`install-service` never creates the account it runs the service as (`soundtouch-watchdog` by
default, `--user`/`--group` to change it): it refuses (exit 78) until both exist, and prints the
exact commands to run, in this order (the group first, since the `useradd` line names it). Both
need root, so run them with `sudo` (the printed lines themselves do not carry it, since
`install-service` does not know whether you already are root):

```bash
sudo groupadd --system soundtouch-watchdog
sudo useradd --system --no-create-home --shell /usr/sbin/nologin --gid soundtouch-watchdog soundtouch-watchdog
```

#### 3. Write the configuration, secrets included

The unit reads no environment file: `serve`, and `self-check`/`test-alert` run as the run user,
read their settings from the configuration's **app layer**, `/etc/xdg/soundtouch-watchdog/`, the
same directory `install-service` writes its drop-in into (`config.d/99-install-service.toml`,
step 4). Put the settings and the secrets (SMTP password, ntfy token, heartbeat URL, admin
password) in `config.toml` there, owned by root and readable by the run group only, never
world-readable:

```bash
sudo install -d -m 0755 /etc/xdg/soundtouch-watchdog
sudo install -m 0640 -o root -g soundtouch-watchdog /dev/null /etc/xdg/soundtouch-watchdog/config.toml
sudoedit /etc/xdg/soundtouch-watchdog/config.toml
stat -c '%U:%G %a' /etc/xdg/soundtouch-watchdog/config.toml   # expect: root:soundtouch-watchdog 640
```

A minimal `config.toml`, with your own values (every `[watchdog]` key, with its default, is in the
`6*-watchdog-*.toml` files under `src/soundtouch_watchdog/adapters/config/defaultconfig.d/` and in
the commented copies `config-deploy` writes into `config.d`; `soundtouch-watchdog config --section
watchdog` shows each one's value and source; a `[watchdog]` key that does not exist is refused,
not ignored):

```toml
[watchdog]
service_url = "http://192.0.2.10:8000"

[watchdog.ntfy]
topic = "replace-with-your-topic"
token = "replace-with-your-ntfy-token"

[email]
smtp_hosts = ["smtp.example.com:587"]
from_address = "watchdog@example.com"
recipients = ["you@example.com"]
smtp_username = "watchdog@example.com"
smtp_password = "replace-with-your-smtp-password"
```

Leave out the notifier you do not use; one of them must be configured. `self-check` run as the
run user (step 6) is the check that the run user can read this file: if it cannot, the command
ends with exit 78 naming the file. Real output with a `config.toml` of mode `000` (edited: the
scratch directory shown as `/etc`):

```text
Error: [Errno 13] Permission denied: '/etc/xdg/soundtouch-watchdog/config.toml'
```

Before the first `serve` starts, refill every preset the way it should be and run `check` as the
run user until it exits 0. A button already missing on both the speaker and the service at the
first pass is never reported:

```bash
sudo -u soundtouch-watchdog soundtouch-watchdog check
```

#### 4. Preview with `--print` before writing anything

`--print` writes, reloads and starts nothing, and none of install-service's own root/systemd/
account checks apply to it; it is also how `--exec` is checked above. It still reads the
configuration first, the same way every command does (`settings_or_exit`, before `--print` is
even looked at), so run it as root, the same as step 3 just wrote the file: step 3's
`config.toml` is `root:soundtouch-watchdog 0640`, unreadable to your own login unless it is also
in that group. Real output from the wheel installed as in step 1, edited: the scratch install's
directories shown as the `/opt/uv-tools` and `/usr/local/bin` step 1 uses:

```text
$ sudo soundtouch-watchdog install-service --print
# /etc/systemd/system/soundtouch-watchdog.service
# Written by `soundtouch-watchdog install-service`; run it again to change this unit.

[Unit]
Description=soundtouch-watchdog: watches Bose SoundTouch speakers and alerts when they break
Documentation=https://github.com/bitranox/soundtouch-watchdog
Wants=network-online.target
After=network-online.target
# The start message goes out at once, often through a mail server on this host: after a
# boot, wait for one that is installed (ordering only; one that is not is ignored).
After=postfix.service exim4.service

[Service]
Type=simple
User=soundtouch-watchdog
Group=soundtouch-watchdog
StateDirectory=soundtouch-watchdog
StateDirectoryMode=0700
UMask=0077
ExecStart="/opt/uv-tools/soundtouch-watchdog/bin/soundtouch-watchdog" serve
# A configuration error (exit 78) does not go away by restarting.
Restart=on-failure
RestartSec=60
RestartPreventExitStatus=78
# The longest stop of serve under its configuration (381 s, sized for 1 wave of speaker reads and 1 wave of stream probes)
# plus 60 s for a name lookup no budget interrupts: a stop lets the running pass finish
# and deliver. A larger site needs install-service again with --speakers / --streams.
TimeoutStopSec=441
KillSignal=SIGTERM
NoNewPrivileges=yes
ProtectSystem=strict
# tmpfs, not yes: lib_layered_config refuses a home it cannot enter; an empty one reads as absent.
ProtectHome=tmpfs
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
LockPersonality=yes
# holds the socket other programs ask for the status.
RuntimeDirectory=soundtouch-watchdog
RuntimeDirectoryMode=0755

[Install]
WantedBy=multi-user.target

# /etc/xdg/soundtouch-watchdog/config.d/99-install-service.toml
# Written by `soundtouch-watchdog install-service`: the state directory the systemd unit's
# StateDirectory= makes, so serve, accept and self-check all use the state file serve writes.
# install-service writes this file again with the same bytes; it refuses to replace other content.

[watchdog.state]
directory = "/var/lib/soundtouch-watchdog"
```

`TimeoutStopSec` above (441 s) is sized for a site read in **one wave** (as many speakers and
streams as `watchdog.timeouts.max_parallel`, default 8). Pass `--speakers N`/`--streams M` to
size it for a larger site; a re-install also sizes it from the speakers the state already knows.
With `[watchdog.wifi] enabled` on it is 30 s longer (471 s): run `install-service` again after
switching Wi-Fi sampling on.
`install-service --help`, verbatim (joined from its wrapped lines): "The stop timeout is the
longest stop of serve under the configuration serve sees (as self-check computes it as the run
user) plus a margin, for the larger of the site --speakers/--streams name and the speakers
serve's state knows; a site never read counts one wave of each." That margin (60 s) and
`RestartSec=` (60 s) come from `[watchdog.service_manager] stop_margin_s` and `restart_sec_s`
(`config.d/67-watchdog-service-manager.toml`); `install-service` writes them into the unit, so run
it again after changing either. `command_timeout_s` (120 s) in the same table bounds each
`systemctl` and `systemd-run` call `install-service` makes, except the restart: it waits for the
old `serve` to stop, which systemd lets take up to `TimeoutStopSec`, so that one call gets
`TimeoutStopSec` plus `command_timeout_s` (441 + 120 = 561 s above, more for a larger site), and
`install-service` prints `stopping the old serve (up to 561 s)` before it starts it (on stderr
with `--json`, so stdout stays the one envelope; not with `--no-start`). A **systemd older than
242** is refused with exit 78 before anything is written (`install-service` checks the service with
`systemd-run --service-type=exec` in the unit's own sandbox, whose `RestrictSUIDSGID=` came in
242): `systemctl --version` on this host reports `systemd 259`, above the floor.

If `LIB_LAYERED_CONFIG_ETC` is set in the environment `install-service` runs in (root's `sudo -E`
carries it; plain `sudo` drops it), it refuses (exit 78) rather than writing a drop-in `serve`
would never read, with this exact message (real output, edited: wrapped):

```text
$ sudo -E LIB_LAYERED_CONFIG_ETC=/tmp/foo soundtouch-watchdog install-service --print ...
Error: LIB_LAYERED_CONFIG_ETC is set (/tmp/foo): it moves the configuration's app layer, so the
drop-in would go where serve, started by systemd without it, never looks. Run install-service
without it (plain sudo drops it; sudo -E keeps it)
```

#### 5. Install

```bash
sudo soundtouch-watchdog install-service
```

Besides `--print`/`--no-start` (write and reload only, nothing enabled or started) and `--wait
SECONDS` (below), `install-service --help` documents every option and outcome accurately against
the code (`adapters/cli/commands/install_service.py`); its exit codes, verbatim:

> Exit codes: 0 verified, or installed and not yet run; 1 problems self-check found, a unit systemd
> reports failed or restarting, or still pending after `--wait`; 2 could not tell (a systemctl call
> failed, self-check printed no report, the command itself failed) or options that cannot go
> together; 75 the resolver could not answer for `repair.speaker_service_url`'s name now and
> nothing it checks before it installs is wrong; it installed nothing (try again later); 78 cannot install (not root, systemd older
> than 242, `LIB_LAYERED_CONFIG_ETC` set, a missing user or group, root or root's group as the run
> user, an executable the user cannot run or under a home directory, a drop-in with other content,
> a unit file it did not write, a masked unit, or one already running another profile) or the
> configuration self-check refused. `--print` works anywhere, as anyone who can read the
> configuration.

**More than one site on one host** each gets its own `--profile` (the configuration's profile,
see `CONFIG.md`) and its own `--unit-name` (default `soundtouch-watchdog.service`): the state
directory follows the unit name's stem (`/var/lib/<unit name without .service>`), never the
profile, so two sites on one unit name would share a state directory too, and the second site
would start from the first site's speakers. So `install-service` refuses (exit 78) a unit it
already wrote for a different `--profile` than the one just run, naming both and asking for a
`--unit-name` for the new site or for the old unit to be removed first; the same profile
re-installs as before. Removing the old unit means its state directory too: systemd keeps
`/var/lib/<unit name without .service>` after `systemctl disable --now` and after the unit file is
deleted, and the new site's `serve` would start from the old site's speakers in it, so remove it or
move it aside (the refusal names the exact path).

```bash
sudo soundtouch-watchdog --profile haus1 install-service --unit-name sw-haus1.service
sudo soundtouch-watchdog --profile haus2 install-service --unit-name sw-haus2.service
```

**"Installed, not yet run"** is the common first-install outcome (exit 0, not a failure): the
unit is written, enabled and (re)started, but `self-check` (run as the run user, right after the
start) cannot yet report a pass since the start, since the `serve` just started has not run one
(a pass of an earlier `serve` verifies nothing about what was just installed). The command's own
text says so plainly (`installed, not yet run (first pass pending)`); re-run `self-check` as the
run user a few minutes later, or install with `--wait SECONDS`: in the help's words, "--wait
SECONDS keeps checking, self-check and systemd, until self-check reports nothing", so it ends
only once every finding is gone but those that stood before the install (below), and exits 1,
naming what is still pending, if the wait runs out first.

What clears earlier history on a **re-install**, verbatim from `install-service --help` (joined from
its wrapped lines): "Before the start, what it reports about earlier passes (stale, failing passes,
a failing notifier, an unreported corrupt state) is shown but does not stop the install, since serve
clears it once it runs: its first completed pass ends staleness and a failing streak, its start
reports a corrupt state where corrupt_state is not never (with never everywhere the corrupt notice
is settled and logged as a warning), and a notifier's failing streak ends with the first message
delivered through it (a notifier carrying only rare parts ends it only when such a part is
delivered, and one with every message at never has its streak dropped) - the start message (sent to
each notifier whose [watchdog.messages.<notifier>] start is always, or on_error after an outage, a
corrupt state to each whose corrupt_state is not never; serve exits 75 when none it was sent to took
it) or any message a pass sends; with no start message due, as after a short stop by default, and
nothing for a pass to send, a notifier fixed since still reports failing after the first pass." So
with `start = "never"`, or at the default "on_error" after a stop shorter than `start_outage_s`, a
pass with nothing to report sends nothing and the notifier's failing streak outlives the first pass.

Two problems the check before the start reports, and the check after a pass since the start reports
again, **stood before the install**: a notifier that keeps failing (the same notifier), and a
corrupt state file no message has reported yet (the same file). The output lists them on a `stood
before:` line (`data.verification.stood_before` under `--json`) and the install does not fail on
them, so an updater that installs each release and rolls back a failing one does not roll back a
sound release while such a condition lasts. The cost: a release that breaks a notifier already
failing before the install is verified too, since both versions fail to deliver through it. Where a
start message goes to a failing notifier and no notifier delivers, `serve` cannot run at all (its
start message reaches no notifier, so it exits 75 and systemd restarts it), so `install-service`
still fails there, on every release. Where no start message is due (`start` at "never", or at
"on_error" after a short stop), `serve` runs, so a lone notifier, or every notifier, failing before
the install and still failing stands before too: the install is verified (exit 0) though no notifier
delivers.

One problem never fails an install, before or after the start: a damaged Wi-Fi sample database
that `serve`'s start moved aside and whose notice no message has delivered yet
(`db-corrupt-not-reported`). It is shown on its own `never blocks:` line
(`data.verification.never_blocking` under `--json`), once, from the last check made (the one after
the start when the unit was started), and the install is judged as if it were not there: an
updater that rolls a failing install back cannot repair the database by doing so.

Every other problem fails the install
(exit 1): a notifier failing since the start, another corrupt file, a streak of failing passes, a
stale last pass, a `self-check` too old to name the notifier, and anything on a first install.

#### 6. Run `test-alert` and `self-check` as the run user

Once `self-check` (run through `install-service --wait`, or by hand) reports clean, confirm the
notifiers actually deliver, and that the service account can read its configuration and its own
state, as that account and never as `root`: a command that uses the state, such as `self-check` or
`accept`, exits 78 as `root` and changes nothing, and a `serve` started by hand as `root` leaves
root-owned files in the state directory that the service can no longer use:

```bash
sudo -u soundtouch-watchdog soundtouch-watchdog test-alert
sudo -u soundtouch-watchdog soundtouch-watchdog self-check
```

`test-alert` sends one clearly labelled test message through each configured notifier and tries
every one even after one fails (exit 0 only when all of them, and the heartbeat with
`--heartbeat`, took it); it changes no state, so it is safe to run any time, as any user who can
read the configuration. `self-check --help`, verbatim:

> Exit codes: 0 all good, 1 problems found (each listed), 2 the state file is corrupt or the
> command itself failed, 75 the resolver could not answer for `repair.speaker_service_url`'s
> name now and nothing it checks before its report is wrong (try again later; a corrupt state
> file is reported only once the name resolves), 78 configuration (including no state file, a
> state file another user owns or this user may not read, and a state directory this user may
> not reach). Under `--json` each problem has a kind: no state file is
> `state-missing`, any other refused state file `state-refused`, a failing notifier
> `notifier-failing` (naming it in `notifier`), and in a refusal's `error.problems` an unanswered
> lookup is `lookup-unanswered`; and `data.stop_latency` is the
> longest stop of serve under this configuration, sized for the speakers the state knows or
> `--speakers`, whichever is more (install-service sizes the unit's stop timeout from it).

#### 7. Optional: the clock repair

The clock repair (off by default) sets a speaker's clock over ssh when a power cut reset it; how
to switch it on, step by step, is in CONFIG.md, "Repair: the speaker clock". On this route it
needs an ssh client and `ip` on the host, on the `PATH` systemd gives the service (`/usr/bin` is
on it; on Debian and Ubuntu, the `openssh-client` and `iproute2` packages put them there):

```bash
sudo apt-get install openssh-client iproute2
```

Then `self-check`, run as the run user as in step 6, reports an `ssh-missing` problem (exit 1)
while the clock repair is live and that user finds no ssh. The speakers' host keys are kept in
`known_hosts` in the state directory, `/var/lib/soundtouch-watchdog/known_hosts`. Switching the
repair on raises `intervals.pass_deadline_s` (CONFIG.md, "Repair: the speaker clock", step 2):
run `install-service` again after that change, as after any other that makes a stop take longer. It
sizes the unit's `TimeoutStopSec` from the deadline, and a unit sized for the old one cuts short
a stop that comes during a pass.

**A host that runs the old per-site clock keeper** (a `soundtouch-clock.service` that sets the
speakers' clocks on its own): leave it running while the watchdog's clock repair runs as a dry run
(`enabled = true`, `dry_run = true`) in the live `serve` for a week, and read its reports. They
show which clocks the watchdog would set, but a dry run never runs ssh, so that week says nothing
about whether ssh works from the service (its run user, its `PATH`, its sandbox); `self-check`
only looks ssh up. Then set `dry_run = false`, and for this step also `repairs = "always"` in
`[watchdog.messages.<notifier>]` for one notifier: by default a repair that held sends no report. The
level can go back afterwards. Restart the service, and keep the keeper running until one live report
from the service itself says `held`: power-cycle one speaker and read the report of the next site
pass. If the keeper set that clock first, the watchdog finds it right and makes no attempt, so no
report comes; power-cycle it again, or stop the keeper until that report comes (the next site pass
after the speaker is back, up to `intervals.site_pass_s`, 10 minutes by default). Retire
`soundtouch-clock.service` only after that `held` report. Until then the keeper and the watchdog
may both set a clock, which is harmless: both set it to the right time.

#### 8. Optional: let another program ask for the status

`serve` answers questions about the speakers, the open alerts and the Wi-Fi links on the socket
`/run/soundtouch-watchdog/api.sock` (what to ask and how is in
[docs/protocol.md](docs/protocol.md)). The unit makes that directory: a unit file without a
`RuntimeDirectory=` line gives no socket until `install-service` has run again. Root and
the service's own user may ask. For a program that runs as another user, here `webpage`, make a
group that holds both:

```bash
sudo groupadd --system watchdog-readers
sudo usermod --append --groups watchdog-readers soundtouch-watchdog
sudo usermod --append --groups watchdog-readers webpage
```

name it in the configuration file of step 3:

```toml
[watchdog.api]
group = "watchdog-readers"
```

and restart both programs, since a running one keeps the groups it started with
(`sudo systemctl restart soundtouch-watchdog.service` for this one). A group that does not exist, or
one the service's user is not in, is a warning in the log and no socket; the watching goes on.
`serve` tries again after every pass, but it needs a restart to be in a group its user joined later.
A `socket_path` of your own belongs in `/run/soundtouch-watchdog`: below `/tmp` or `/var/tmp` the
service writes into a directory only it sees, so nobody finds the socket.
`self-check` prints a `status socket` line; it tells what is configured, not whether the socket is
open. To switch the socket off, set `enabled = false` in the same table.

Whoever may ask may also change the level of each message, their language, the muted alert kinds and
the time of the Wi-Fi report. To let them only look, set `change_settings = false` there. `settings list` shows what
was changed (CONFIG.md, "Changing settings without a file").

#### 9. Update, go back to an earlier release, uninstall

To update, install the newest release over the old one and run `install-service` again with the
options of the first install. It rewrites the unit for the new release, checks it and restarts the
service; the configuration and the state stay:

```bash
sudo env UV_TOOL_BIN_DIR=/usr/local/bin UV_TOOL_DIR=/opt/uv-tools \
  UV_PYTHON_INSTALL_DIR=/opt/uv-python UV_MANAGED_PYTHON=1 \
  "$(command -v uv)" tool install --python 3.15 soundtouch-watchdog@latest
sudo soundtouch-watchdog install-service
sudo -u soundtouch-watchdog soundtouch-watchdog self-check
```

To go back, run the same lines with `soundtouch-watchdog==<version>` in place of
`soundtouch-watchdog@latest`. A script and a timer that update every day, and go back when
`install-service` fails, are in the
[skill's install page](skills/soundtouch-watchdog/references/install.md#update).

To uninstall, with the configuration, the state and the run user (leave out the last two lines to
keep them):

```bash
sudo systemctl disable --now soundtouch-watchdog.service
sudo rm /etc/systemd/system/soundtouch-watchdog.service
sudo systemctl daemon-reload
sudo env UV_TOOL_BIN_DIR=/usr/local/bin UV_TOOL_DIR=/opt/uv-tools \
  UV_PYTHON_INSTALL_DIR=/opt/uv-python UV_MANAGED_PYTHON=1 \
  "$(command -v uv)" tool uninstall soundtouch-watchdog
sudo rm -r /etc/xdg/soundtouch-watchdog /var/lib/soundtouch-watchdog
sudo userdel soundtouch-watchdog
```

### Route B: Docker Compose

Needs Docker Compose v2.23.1 or newer (check with `docker compose version`): before that
release, `compose.yaml`'s `configs:` block (inline `content:`) was not accepted, and the
documented first step below, `docker compose config -q`, exits 15 with
`configs.uv_resolution Additional property content is not allowed` instead of naming the
version it needs.

`docs/examples/compose.yaml` is the full, commented file (image, volumes, the state directory
setting, the pinned package version, the stop grace period and the restart policy are all
explained inline there), `docs/examples/soundtouch-watchdog.env.example` the secrets template,
and `docs/examples/compose.prerelease.yaml` the optional override that runs a wheel built from an
unreleased checkout. Compose resolves `./soundtouch-watchdog.env` and `./config` against the
directory of the compose file, so the files go into a **deployment directory outside the
checkout** (here `/opt/soundtouch-watchdog`), and every `docker compose` command runs there.
The filled-in env file holds secrets: it lives only there, readable by root only (`.gitignore`
also lists `soundtouch-watchdog.env`, a second guard should a copy land in a checkout).

From the checkout:

```bash
sudo install -d -m 0755 /opt/soundtouch-watchdog /opt/soundtouch-watchdog/config
sudo install -m 0644 docs/examples/compose.yaml /opt/soundtouch-watchdog/
sudo install -m 0600 docs/examples/soundtouch-watchdog.env.example /opt/soundtouch-watchdog/soundtouch-watchdog.env
# an unreleased checkout only: the override and the wheel built above
sudo install -m 0644 docs/examples/compose.prerelease.yaml /opt/soundtouch-watchdog/
sudo install -d -m 0755 /opt/soundtouch-watchdog/wheels
sudo install -m 0644 dist/soundtouch_watchdog-0.13.0-py3-none-any.whl /opt/soundtouch-watchdog/wheels/
```

Then, in `/opt/soundtouch-watchdog`: fill in the secrets you use in `soundtouch-watchdog.env`
and delete the lines you do not (an empty line still sets an empty variable, which overrides
the same setting from `config/`), and write `config/config.toml` with the settings, no secrets
(it is mounted read-only and must be readable by the container's UID 10001, so mode `0644`):

```bash
cd /opt/soundtouch-watchdog
sudoedit soundtouch-watchdog.env
sudo install -m 0644 /dev/null config/config.toml
sudoedit config/config.toml
```

A minimal `config/config.toml` (the secrets come from the env file instead):

```toml
[watchdog]
service_url = "http://192.0.2.10:8000"

[watchdog.ntfy]
topic = "replace-with-your-topic"

[email]
smtp_hosts = ["smtp.example.com:587"]
from_address = "watchdog@example.com"
recipients = ["you@example.com"]
smtp_username = "watchdog@example.com"
```

Create the two named volumes and give them to the container's UID (`compose.yaml` declares them
`external`, so `up` refuses with "external volume ... not found" until this is done):

```bash
sudo docker volume create soundtouch-watchdog-state
sudo docker volume create soundtouch-watchdog-uv-cache
sudo docker run --rm --user 0 \
  -v soundtouch-watchdog-state:/state -v soundtouch-watchdog-uv-cache:/cache \
  ghcr.io/astral-sh/uv:0.13.15-python3.15-trixie-slim@sha256:13f26d88c3acd9b155db42e52d4d6e5620d94f5f6617dee5461dfdf550fb4df6 \
  chown -R 10001:10001 /state /cache
```

`compose.yaml` alone installs the pinned version from PyPI (the image only has `uv`/`uvx` on
`PATH`, not a standalone `soundtouch-watchdog`, so `self-check` and `test-alert` run through
`uvx` the same way the service does):

```bash
sudo docker compose config -q   # validates, starts nothing
# refill every preset first, then repeat this until it exits 0
sudo docker compose run --rm soundtouch-watchdog uvx soundtouch-watchdog==0.13.0 check
sudo docker compose up -d --force-recreate
sudo docker compose exec soundtouch-watchdog uvx soundtouch-watchdog==0.13.0 self-check
```

To run an unreleased checkout instead, name both compose files on every command:

```bash
sudo docker compose -f compose.yaml -f compose.prerelease.yaml config -q   # validates, starts nothing
sudo docker compose -f compose.yaml -f compose.prerelease.yaml up -d --force-recreate
sudo docker compose -f compose.yaml -f compose.prerelease.yaml exec soundtouch-watchdog \
  uvx --from /wheels/soundtouch_watchdog-0.13.0-py3-none-any.whl soundtouch-watchdog self-check
```

After rebuilding the wheel at the same version, copy it into `wheels/` again and start from a
fresh uv cache, so `uvx` cannot reuse the previous build:

```bash
sudo docker compose -f compose.yaml -f compose.prerelease.yaml down
sudo docker volume rm soundtouch-watchdog-uv-cache
# then the volume create and chown commands above for soundtouch-watchdog-uv-cache, and
# up -d --force-recreate
```

To go back to the release on PyPI, delete `compose.prerelease.yaml` and `wheels/` and drop the
`-f` options from every command.

A container that restart-loops with `uv`'s own error in `docker compose logs`, either `` `<pkg>`
was filtered by `exclude-newer` `` or `only <pkg><=<version> is available`, means the
`exclude-newer` instant in `compose.yaml`'s `uv_resolution` config (top-level `configs:`) is older
than a package upload uv now needs: a dependency floor in `pyproject.toml` moved past it (a `bmk`
gate run raises floors to the newest PyPI release on its own). Raise `exclude-newer` to at or
after that upload (check the package's PyPI release history for the date), redeploy
`compose.yaml`, and recreate the container on the edited file:

```bash
sudo docker compose up -d --force-recreate
```

With the override for an unreleased checkout:

```bash
sudo docker compose -f compose.yaml -f compose.prerelease.yaml up -d --force-recreate
```

Compose does not hash the `configs:` block's inline content, so a plain `up -d` keeps the container
(and the old `exclude-newer`) and the restart loop continues; only `--force-recreate` applies the
edit. `<pkg>` here is ordinarily a dependency, since soundtouch-watchdog's own pin is exempt from
this instant (the same config's `exclude-newer-package` table); if `<pkg>` names
soundtouch-watchdog itself, check first whether that exemption entry was edited or removed, since
that is the only way its own pin would be filtered.

Compose has no equivalent of systemd's `ProtectHome=`/run-user account dance: the container's
non-root `user:` and the named volumes it owns do that job instead, as the compose file's
comments explain.

The clock repair is supported on the systemd route in this release: the image has no ssh client
and no `ip`, and its UID 10001 has no passwd entry, without which ssh refuses to run. Wi-Fi sampling
(`[watchdog.wifi] enabled`) runs ssh too, so in this image every check of it fails. A live clock
repair or Wi-Fi sampling under Compose reports `ssh-missing` in `self-check` because the image has
no ssh; `self-check` only looks the program up, so an image that adds ssh but no passwd entry passes
it, and every attempt then ends with ssh's exit 255 ("No user exists for uid 10001"), which Wi-Fi
sampling counts as a failed check, not as a dropout of the speaker. `compose.yaml`'s header carries a recipe for a derived
image that adds all three.

There is no status socket in the container until `[watchdog.api] socket_path` names a place UID
10001 can write to and another program can reach. The state volume is one: put

```toml
[watchdog.api]
socket_path = "/var/lib/soundtouch-watchdog/api.sock"
```

into `config/config.toml` and mount the volume `soundtouch-watchdog-state` into the container that
asks. That program runs as root or as UID 10001, and it can then also read and change the
watchdog's state, so give the volume only to a program you trust with it.

#### Docker Desktop for Windows

Route B runs in Docker Desktop for Windows with its default WSL 2 engine (tried on Windows 11). The
catch is when it runs: Docker Desktop is a program of the signed-in user. **Signing out stops the
watchdog, and by default nothing starts it again after a restart of Windows.** For a watchdog that
has to run all the time, use a small Linux box or a Linux Docker host. If a Windows computer is what
you have:

* Turn on Docker Desktop's setting that starts it when you sign in. It is off after the
  installation. With it on, the container comes back a few minutes after you sign in.
* Stay signed in; locking the screen is not signing out. While the computer sleeps, nothing is
  watched.
* Set up the heartbeat (`[watchdog.heartbeat]`): its service tells you when the watchdog has gone
  quiet, which the watchdog itself cannot do.

The files go into a folder in your user profile. In PowerShell, from the checkout:

```powershell
$dir = "$HOME\soundtouch-watchdog"
New-Item -ItemType Directory -Force "$dir\config"
Copy-Item docs\examples\compose.yaml $dir
Copy-Item docs\examples\soundtouch-watchdog.env.example "$dir\soundtouch-watchdog.env"
notepad "$dir\soundtouch-watchdog.env"
notepad "$dir\config\config.toml"
cd $dir
```

Then run the `docker` commands above without `sudo`, the `docker run ... chown` one on a single line
(PowerShell does not continue a line at `\`). Windows line endings in the three files do no harm. The
file modes above do not apply: the container sees every mounted file as readable, and what keeps the
env file from other users of the computer is the folder it is in.
