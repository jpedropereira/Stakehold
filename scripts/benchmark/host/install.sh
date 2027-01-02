#!/usr/bin/env bash
# Install the benchmark worker service. Run once, and again after the files beside this change:
#
#     sudo ./scripts/benchmark/host/install.sh
#
# --dry-run shows what would be installed. --uninstall removes everything, images included.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
units=/etc/systemd/system
library=/usr/local/lib/stakehold-bench
state=/var/lib/stakehold-bench
user="${SUDO_USER:-}"
action=install
dry_run=false

while (($#)); do
    case "$1" in
        --dry-run) dry_run=true ;;
        --uninstall) action=uninstall ;;
        --user) user="${2-}"; shift ;;
        *) echo "Unknown option: $1" >&2; exit 2 ;;
    esac
    shift
done

if ! $dry_run && ((EUID != 0)); then
    echo "Run this with sudo." >&2
    exit 1
fi

if [[ $action == uninstall ]]; then
    echo "Removing the socket, the service, $library and $state"
    $dry_run && exit 0
    systemctl disable --now stakehold-bench.socket 2>/dev/null || true
    systemctl stop 'stakehold-bench@*.service' 2>/dev/null || true
    rm -f "$units/stakehold-bench.socket" "$units/stakehold-bench@.service"
    rm -rf "$library" "$state"
    systemctl daemon-reload
    echo "Removed."
    exit 0
fi

# The user who may start workers. Their name goes into a root-owned file, so check it.
if [[ ! $user =~ ^[a-z_][a-z0-9_-]*$ || $user == root ]]; then
    echo "Run this with sudo from the account that will start workers." >&2
    exit 1
fi
socket_unit="$(sed "s/@USER@/$user/" "$here/stakehold-bench.socket")"

echo "Installing for $user:"
echo "  $units/stakehold-bench.socket"
echo "  $units/stakehold-bench@.service"
echo "  $library/launcher.py"
echo "  $state/images (owned by $user, readable by workers)"
if $dry_run; then
    printf '\n%s\n\n' "$socket_unit"
    cat "$here/stakehold-bench@.service"
    exit 0
fi

id -u "$user" >/dev/null
install -d -m 0755 -o root -g root "$library" "$state"
install -d -m 0755 -o "$user" -g root "$state/images"
install -m 0644 -o root -g root "$here/launcher.py" "$library/launcher.py"
install -m 0644 -o root -g root "$here/stakehold-bench@.service" "$units/stakehold-bench@.service"
# Through a file: some versions of install can't replace a file from standard input.
rendered="$(mktemp)"
trap 'rm -f "$rendered"' EXIT
printf '%s\n' "$socket_unit" >"$rendered"
install -m 0644 -o root -g root "$rendered" "$units/stakehold-bench.socket"
systemctl daemon-reload
systemctl enable stakehold-bench.socket
systemctl restart stakehold-bench.socket
echo "Installed. Only $user can start workers, through /run/stakehold-bench.sock."
