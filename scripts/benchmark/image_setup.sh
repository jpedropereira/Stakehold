#!/usr/bin/env bash
# Runs as root in the image build VM, the only one with a network. image.py starts it.
set -euxo pipefail
build=/root/build
. "$build/settings"
export DEBIAN_FRONTEND=noninteractive

# No default database cluster: the workers use the three made below.
mkdir -p /etc/postgresql-common
echo 'create_main_cluster = false' >/etc/postgresql-common/createcluster.conf
apt-get update -q
apt-get install -qy --no-install-recommends curl ca-certificates git postgresql-17 procps

curl -fsSL -o /tmp/uv.tar.gz "$UV_URL"
echo "$UV_SHA256  /tmp/uv.tar.gz" | sha256sum -c -
tar -xzf /tmp/uv.tar.gz -C /usr/local/bin --strip-components=1

useradd --create-home --uid 1500 --shell /bin/bash candidate
export UV_PYTHON_INSTALL_DIR=/opt/python PLAYWRIGHT_BROWSERS_PATH=/opt/playwright
uv python install 3.14
chmod -R a+rX /opt/python

as_candidate() {
    runuser -u candidate -- env HOME=/home/candidate PATH=/usr/local/bin:/usr/bin:/bin \
        UV_PYTHON_INSTALL_DIR=/opt/python UV_PROJECT_ENVIRONMENT=/home/candidate/venv "$@"
}
cp -r "$build/locks" /home/candidate/locks
cp -r "$build/locks" /home/candidate/again
chown -R candidate: /home/candidate/locks /home/candidate/again
cd /home/candidate
for project in /home/candidate/locks/*; do
    as_candidate uv sync --project "$project" --frozen --all-extras --dev
done
/home/candidate/venv/bin/playwright install --with-deps chromium
chmod -R a+rX /opt/playwright
# Each lock has to install again with no network, and from another folder, as it will in a worker.
for project in /home/candidate/again/*; do
    rm -rf /home/candidate/venv
    as_candidate env UV_OFFLINE=1 uv run --project "$project" --frozen --all-extras \
        python -c 'import pytest, psycopg, playwright'
done
for package in $WORKSPACE_PACKAGES; do
    as_candidate uv cache clean "$package"
done
cd /
rm -rf /home/candidate/venv /home/candidate/locks /home/candidate/again

bin=/usr/lib/postgresql/17/bin
install -d -o postgres -g postgres /opt/bench/postgres
while read -r name user database password; do
    data="/opt/bench/postgres/$name"
    printf '%s' "$password" >/tmp/pw
    chmod 0644 /tmp/pw
    runuser -u postgres -- "$bin/initdb" -D "$data" -U "$user" -E UTF8 --locale=C.UTF-8 \
        -A scram-sha-256 --pwfile=/tmp/pw >/dev/null
    echo "CREATE DATABASE $database" |
        runuser -u postgres -- "$bin/postgres" --single -D "$data" postgres >/dev/null
done <"$build/databases"

install -m 0644 "$build/bootstrap.py" /opt/bench/bootstrap.py
install -m 0644 "$build/bench-agent.service" /etc/systemd/system/bench-agent.service
systemctl enable bench-agent.service
systemctl mask ssh.service ssh.socket cron.service unattended-upgrades.service \
    apt-daily.timer apt-daily-upgrade.timer e2scrub_reap.service \
    systemd-networkd.service systemd-networkd.socket systemd-networkd-wait-online.service \
    postgresql.service systemd-timesyncd.service
touch /etc/cloud/cloud-init.disabled
sed -i 's/^GRUB_TIMEOUT=.*/GRUB_TIMEOUT=0/' /etc/default/grub
update-grub

python="$(uv python find 3.14)"
{
    echo "debian=$(cat /etc/debian_version)"
    echo "uv=$(uv --version | cut -d' ' -f2)"
    echo "python=$("$python" -c 'import platform; print(platform.python_version())')"
    echo "postgres=$("$bin/postgres" --version | cut -d' ' -f3)"
    echo "git=$(git --version | cut -d' ' -f3)"
    echo "$(basename /opt/playwright/chromium-*)" | sed 's/-/=/'
} >/root/versions

apt-get clean
rm -rf /var/lib/apt/lists/* /tmp/* /var/log/journal "$build"
: >/etc/machine-id
fstrim -av
