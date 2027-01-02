# Install, update and uninstall soundtouch-watchdog

Part of the `soundtouch-watchdog` skill: the route choice, the three rules and the first run are in
[SKILL.md](../SKILL.md). Mail and ntfy settings are in [messages.md](messages.md).

## What has to be on the host

| Needed                               | For                                               | Where it comes from                                                                         |
|--------------------------------------|---------------------------------------------------|---------------------------------------------------------------------------------------------|
| uv                                   | installing and updating                           | `curl -LsSf https://astral.sh/uv/install.sh \| sh`                                          |
| Python 3.15 and all Python libraries | running it                                        | uv downloads them into directories of their own; install none by hand, with pip or with apt |
| systemd 242 or newer                 | route A                                           | the Linux distribution                                                                      |
| Docker Compose v2.23.1 or newer      | route B                                           | Docker                                                                                      |
| `openssh-client`                     | the clock repair and Wi-Fi sampling, nothing else | `sudo apt-get install openssh-client`                                                       |
| `iproute2` (the program `ip`)        | the clock repair                                  | `sudo apt-get install iproute2`, usually there already                                      |
| a mail server or an ntfy topic       | the alerts                                        | your mail provider; no mail program is needed on this host                                  |
| an ssh login on the speakers         | the clock repair and Wi-Fi sampling               | the `soundtouch-decloud` skill enables it                                                   |

Wi-Fi sampling needs only `openssh-client`. The package names are those of Debian and Ubuntu; a bare
system may need `sudo apt-get install curl` first. Open a new terminal after installing
uv, or run the `source` line its installer prints, so that `uv --version` answers. Update uv with
`uv self update`, or with the package manager it came from.

**To try it without a service,** as your own user:

```bash
uvx --managed-python --python 3.15 soundtouch-watchdog --help            # installs nothing
uv tool install --managed-python --python 3.15 soundtouch-watchdog       # a command of your own
uv tool upgrade soundtouch-watchdog
uv tool uninstall soundtouch-watchdog
```

When the command is not found after that, run `uv tool update-shell` and open a new terminal. This
install lies in your home directory, so `install-service` refuses it: a service needs route A.
INSTALL.md shows the same lines with a seven-day wait for fresh releases of the libraries.

**As a library** in a program of your own: `uv add soundtouch-watchdog` in a project on Python 3.15.
What it offers is in
[docs/library.md](https://github.com/bitranox/soundtouch-watchdog/blob/main/docs/library.md).

## Route A (systemd), in order

The full walk-through is INSTALL.md, "Route A".

1. Install as root with every directory outside any home directory: the unit has
   `ProtectHome=tmpfs`, and `install-service` refuses (exit 78) an executable or Python under
   `/home` or `/root`.

   ```bash
   sudo env UV_TOOL_BIN_DIR=/usr/local/bin UV_TOOL_DIR=/opt/uv-tools \
     UV_PYTHON_INSTALL_DIR=/opt/uv-python UV_MANAGED_PYTHON=1 \
     "$(command -v uv)" tool install --python 3.15 soundtouch-watchdog
   ```

2. Create the run user and group (`install-service` prints these lines and never runs them):

   ```bash
   sudo groupadd --system soundtouch-watchdog
   sudo useradd --system --no-create-home --shell /usr/sbin/nologin --gid soundtouch-watchdog soundtouch-watchdog
   ```

3. Write `/etc/xdg/soundtouch-watchdog/config.toml` (the app layer), secrets included, owned
   `root:soundtouch-watchdog`, mode `0640`. The unit reads no environment file.

   ```bash
   sudo install -d -m 0755 /etc/xdg/soundtouch-watchdog
   sudo install -m 0640 -o root -g soundtouch-watchdog /dev/null /etc/xdg/soundtouch-watchdog/config.toml
   sudoedit /etc/xdg/soundtouch-watchdog/config.toml
   ```

4. Refill every preset, then run `sudo -u soundtouch-watchdog soundtouch-watchdog check` until it
   exits 0 (why: SKILL.md, "Make the first run a good one").
5. `sudo soundtouch-watchdog install-service --print` previews the unit and changes nothing.
6. `sudo soundtouch-watchdog install-service` (add `--wait 900` to wait for the first pass).
   "installed, not yet run (first pass pending)" is exit 0, not a failure: run `self-check` as
   the run user a few minutes later.
7. As the run user: `test-alert`, then `self-check` (both must exit 0).

## Running it (route A)

`serve` reads its configuration only when it starts, so after an edit run
`self-check` as the run user (it judges the files as they are now together with the changes
made without a file, not what the running `serve` loaded), then
`sudo systemctl restart soundtouch-watchdog.service`. Run `install-service` again instead (it
restarts the unit) when the edit changes how long a stop may take: `pass_deadline_s`, a timeout
or `max_parallel` in `[watchdog.timeouts]` (`email_budget_s`, which bounds a whole mail
delivery, included), ntfy's or the heartbeat's `timeout_s`, `[watchdog.service_manager]`,
`[watchdog.wifi] enabled` (on, a stop may take 30 s longer), or more speakers or streams
(`--speakers`, `--streams`). `[email] timeout` bounds one SMTP step inside that
budget, so it needs only the restart. Give `install-service` the options of the first install:
`systemctl cat soundtouch-watchdog.service` shows the run user, the global options such as
`--profile` and the site size it was made for. What `serve` printed, a
refusal included, is in `sudo journalctl -u soundtouch-watchdog.service -n 50`. After exit 78
systemd does not start it again: fix the cause, then restart it. After any other failure it comes
back within about a minute.

## A second site

A second site on the same host needs its own `--profile` and `--unit-name`. A global option such as
`--profile` goes before the command, the command's own options after it:

```bash
sudo soundtouch-watchdog --profile site2 install-service \
  --user soundtouch-watchdog --group soundtouch-watchdog \
  --unit-name soundtouch-site2.service --speakers 12
```

## Route B (Compose)

Copy `docs/examples/compose.yaml` and
`docs/examples/soundtouch-watchdog.env.example` into a deployment directory outside the checkout
(INSTALL.md uses `/opt/soundtouch-watchdog`). Secrets go in `soundtouch-watchdog.env` (mode
`0600`), settings without secrets in `config/config.toml` (mode `0644`, the container runs as
UID 10001). Create the two external volumes `soundtouch-watchdog-state` and
`soundtouch-watchdog-uv-cache` and `chown` them to `10001:10001`, as INSTALL.md shows. Then,
in this order:

1. `sudo docker compose config -q` validates the files.
2. Refill every preset, then run
   `sudo docker compose run --rm soundtouch-watchdog uvx soundtouch-watchdog==<version> check`
   until it exits 0, before `serve` starts.
3. `sudo docker compose up -d --force-recreate` (`compose.yaml` sets the restart policy, so the
   container comes back by itself).

Run commands through `uvx` inside the container:
`sudo docker compose exec soundtouch-watchdog uvx soundtouch-watchdog==<version> self-check`,
where `<version>` is the one `compose.yaml` pins. Every other command (`test-alert`, `accept`,
`repair-reset`) runs the same way with its name in place of `self-check`. `service_url` must be an
address the container can reach. After an edit of either file, run the same
`up -d --force-recreate`; `serve`'s output is in `sudo docker compose logs`.

## Update

**Route A:** install the newest release over the old one, then run `install-service` again. It
rewrites the unit for the new release, checks it and restarts the service. Configuration, last-known-good
and changed settings stay.

```bash
sudo env UV_TOOL_BIN_DIR=/usr/local/bin UV_TOOL_DIR=/opt/uv-tools \
  UV_PYTHON_INSTALL_DIR=/opt/uv-python UV_MANAGED_PYTHON=1 \
  "$(command -v uv)" tool install --python 3.15 soundtouch-watchdog@latest
sudo soundtouch-watchdog install-service        # with the options of the first install
soundtouch-watchdog --version
sudo -u soundtouch-watchdog soundtouch-watchdog self-check
```

Until the second command has run, the old release goes on running. When `self-check` lists a problem
that was not there before, go back as shown next.

**Going back:** the same four commands with the version you had, `soundtouch-watchdog==<version>`, in
place of `soundtouch-watchdog@latest`. Read `soundtouch-watchdog --version` before an update, so you
know it. Read CHANGELOG.md too when `self-check` refuses a file afterwards (exit 78): an older
release refuses a key that it does not know.

With the daily update below switched on, stop that first, or it installs the newest release again the
next morning: `sudo systemctl disable --now soundtouch-watchdog-update.timer`.

**Every day by itself:** the watchdog has no updater of its own. A script run by a systemd timer does
it. It goes back to the old release when `install-service` fails:

```bash
sudo tee /usr/local/sbin/soundtouch-watchdog-update >/dev/null <<'EOF'
#!/bin/bash
# Update soundtouch-watchdog; go back when the new release does not install as a service.
set -uo pipefail
export UV_TOOL_BIN_DIR=/usr/local/bin UV_TOOL_DIR=/opt/uv-tools
export UV_PYTHON_INSTALL_DIR=/opt/uv-python UV_MANAGED_PYTHON=1
watchdog=/usr/local/bin/soundtouch-watchdog
version() { "$watchdog" --version | awk '{print $NF}'; }
get() { /usr/local/bin/uv tool install --python 3.15 "$1"; }
service() { "$watchdog" install-service; }   # add the options of the first install
old=$(version) || exit 1
[ -n "$old" ] || exit 1
if get soundtouch-watchdog@latest; then
  [ "$(version)" = "$old" ] && exit 0
  service && exit 0
elif [ "$(version)" = "$old" ]; then
  exit 1   # no network, say: the old release is still there and still runs
fi
echo "update failed, going back to $old" >&2
get "soundtouch-watchdog==$old" && service
exit 1
EOF
sudo chmod 0755 /usr/local/sbin/soundtouch-watchdog-update
[ -x /usr/local/bin/uv ] || sudo install -m 0755 "$(command -v uv)" /usr/local/bin/uv

sudo tee /etc/systemd/system/soundtouch-watchdog-update.service >/dev/null <<'EOF'
[Unit]
Description=Update soundtouch-watchdog
Wants=network-online.target
After=network-online.target
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/soundtouch-watchdog-update
EOF
sudo tee /etc/systemd/system/soundtouch-watchdog-update.timer >/dev/null <<'EOF'
[Unit]
Description=Update soundtouch-watchdog every day
[Timer]
OnCalendar=*-*-* 06:15
Persistent=true
[Install]
WantedBy=timers.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now soundtouch-watchdog-update.timer
sudo systemctl start soundtouch-watchdog-update.service      # one run now, to see that it works
sudo journalctl -u soundtouch-watchdog-update.service -n 20
```

A failed update ends with exit 1, so `systemctl status soundtouch-watchdog-update.service` shows it, and
the journal shows why. When the watchdog itself stays down after it, the heartbeat tells you. The
script uses the uv in `/usr/local/bin`. When that is the copy made here, update it with
`sudo install -m 0755 "$(command -v uv)" /usr/local/bin/uv` after an update of your own uv. The
script sends no mail. One that does can ask whether the owner wants it:
`soundtouch-watchdog settings list --json`, entry `messages.updates`, as the run user.

**Route B:** change the version in `compose.yaml` and run `sudo docker compose up -d --force-recreate`.
Going back is the same with the old number.

## Uninstall

Route A, with configuration, state and the run user (its group goes with it). Leave out the `rm -r`
and `userdel` lines to keep them for a later install:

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

With a daily update, first:

```bash
sudo systemctl disable --now soundtouch-watchdog-update.timer
sudo rm /etc/systemd/system/soundtouch-watchdog-update.{service,timer} /usr/local/sbin/soundtouch-watchdog-update
sudo systemctl daemon-reload
```

uv and its Python stay, since other programs may use them. When nothing else was installed there,
`/opt/uv-tools`, `/opt/uv-python` and `/usr/local/bin/uv` can go too. Route B: `sudo docker compose down`, then delete the deployment
directory and, with `sudo docker volume rm`, the two volumes. Nothing on the speakers or in AfterTouch
has to be undone. When a heartbeat is set up, pause or delete its check too, or it reports the
watchdog as dead.
