#!/bin/bash
# Installs or updates the archive bot. Run as root from the downloaded Archivecord folder.
# It touches only its own user, folder, settings file and service. It opens no port and does not start the bot.
set -euo pipefail
cd "$(dirname "$0")/.."
app=/opt/discord-archiver settings=/etc/discord-archiver.env

if ! python3 -c 'import ensurepip' 2>/dev/null; then
    # NEEDRESTART_SUSPEND stops Ubuntu restarting other services on this machine.
    apt-get update -q
    NEEDRESTART_SUSPEND=1 DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends python3-venv
fi
id discord-archiver >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin discord-archiver

install -d -m 755 "$app"
rm -rf "$app/archiver"
cp -r archiver requirements.txt "$app/"
[ -x "$app/venv/bin/python" ] || python3 -m venv "$app/venv"
nice -n 10 "$app/venv/bin/pip" install -q --no-cache-dir --only-binary :all: -r "$app/requirements.txt"

if [ ! -e "$settings" ]; then
    (umask 077; sed "s|^SETTINGS_KEY=.*|SETTINGS_KEY=$(cd "$app" && venv/bin/python -m archiver.newkey)|" deploy/settings.example > "$settings")
    echo "Made $settings. Fill in its empty lines before starting the bot."
fi
install -m 644 deploy/discord-archiver.service /etc/systemd/system/discord-archiver.service
systemctl daemon-reload
echo "Installed. Start it with: systemctl enable --now discord-archiver"
echo "Read its messages with: journalctl -u discord-archiver -n 50 --no-pager"
