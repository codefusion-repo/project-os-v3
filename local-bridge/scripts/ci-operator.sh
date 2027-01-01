#!/usr/bin/env bash
# Dedicated, disposable GitHub Actions VM only. No login, deployment or host network changes.
set -euo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin GIT_ALLOW_PROTOCOL=file

[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]
[[ ${RUNNER_OS:-} == Linux && ${RUNNER_ARCH:-} == X64 && ${ImageOS:-} == ubuntu24 ]]
[[ ${GITHUB_REPOSITORY:-} == codefusion-repo/project-os-v3 && ${GITHUB_WORKSPACE:-} == "$PWD" ]]
[[ ${GITHUB_SHA:-} =~ ^[0-9a-f]{40}$ && ${GITHUB_SHA} == "$(git rev-parse HEAD)" ]]
[[ -z ${GH_TOKEN:-} && -z ${GITHUB_TOKEN:-} && -z ${ACTIONS_ID_TOKEN_REQUEST_TOKEN:-} ]]
[[ $EUID != 0 && $(id -un) == runner && $HOME == /home/runner && ! -L $HOME ]]
[[ $(< /proc/1/comm) == systemd && -f /sys/fs/cgroup/cgroup.controllers ]]
grep -qx 'ID=ubuntu' /etc/os-release
grep -qx 'VERSION_ID="24.04"' /etc/os-release
case "$(git config --local --get remote.origin.url)" in
  https://github.com/codefusion-repo/project-os-v3|https://github.com/codefusion-repo/project-os-v3.git) ;;
  *) exit 1 ;;
esac
git diff --quiet "$GITHUB_SHA" --
[[ -z $(git status --porcelain --untracked-files=normal) ]]
command -v setfacl >/dev/null

program=/usr/local/libexec/luchtar-operator.py
source_file=local-bridge/src/project_os_bridge/isolation.py
[[ ! -e $program && ! -L $program && ! -L /usr/local/libexec ]]
[[ ! -e /var/lib/luchtar-operators && ! -L /var/lib/luchtar-operators ]]
if compgen -G '/etc/systemd/system/luchtar-op-*' >/dev/null || compgen -G '/run/luchtar-op-*' >/dev/null; then
    exit 1
fi
git cat-file blob "$GITHUB_SHA:$source_file" | cmp -s - "$source_file"
python="${RUNNER_TEMP:?}/operator/bin/python"
[[ -x $python ]]
export PYTHONPATH=local-bridge/src:local-bridge/tests
actors=$("$python" -P -B -c 'from test_multi_queue import accounts; print(*accounts(), sep="\n")')
mapfile -t users <<< "$actors"
[[ ${#users[@]} == 2 && ${users[0]} != "${users[1]}" ]]
sudo -n /usr/bin/install -D -o root -g root -m 0644 -- "$source_file" "$program"
git cat-file blob "$GITHUB_SHA:$source_file" | cmp -s - "$program"
names=()
for user in "${users[@]}"; do
    [[ $user =~ ^lu_[0-9a-f]{20}$ ]]
    project=$HOME/luchtar-isolation-test-${user:3:16}
    for database in passwd group; do
        rc=0
        getent "$database" "$user" >/dev/null || rc=$?
        [[ $rc == 2 ]]
    done

    # Only the lab root gets an ACL. Never grant traversal of the runner's HOME.
    mkdir -m 0700 -- "$project"
    mkdir -m 0700 -- "$project/.git"
    printf '%s\n' "$user" > "$project/.git/luchtar-isolation-lab"
    created=$(sudo -n /usr/bin/env -i PATH="$PATH" /usr/bin/python3 -I -B "$program" prepare \
                "$user" "$project" --bridge-user runner)
    mapfile -t files <<< "$created"
    [[ ${#files[@]} == 2 && ${files[0]} =~ ^(luchtar-op-[0-9a-f]{32})@\.service$ ]]
    name=${BASH_REMATCH[1]}
    [[ ${files[1]} == "$name.socket" ]]
    setfacl -m "u:$user:rwx" -- "$project"
    systemd-analyze verify --man=no "/etc/systemd/system/$name@.service" "/etc/systemd/system/$name.socket"
    names+=("$name")
done

# The runner discards both accounts and the private test data after this job.
stop_fixture() {
    local rc=$?
    for name in "${names[@]}"; do
        if (( rc != 0 )); then
            sudo -n /usr/bin/journalctl --sync
            sudo -n /usr/bin/journalctl --no-pager -b -u "$name@*.service" -o cat -n 25 |
                grep -Ei 'ISOLATION_STOP|fail|mount|denied|namespace|error|status=|not permitted|directory' |
                cut -c 1-240 || true
        fi
        systemctl show --no-pager -p Id,ActiveState,SubState,Result,NAccepted,NConnections,ExecMainStatus \
            "$name.socket" "$name@*.service" || true
        sudo -n /usr/bin/systemctl stop "$name.socket" || rc=1
    done
    exit "$rc"
}
sudo -n /usr/bin/systemctl daemon-reload
trap stop_fixture EXIT
for name in "${names[@]}"; do
    sudo -n /usr/bin/systemctl start "$name.socket"
    systemctl is-active --quiet "$name.socket"
done
env -i PATH="$PATH" HOME="$HOME" PYTHONPATH="$PYTHONPATH" LUCHTAR_TEST_PAIR=1 \
    LUCHTAR_TEST_USER="$user" LUCHTAR_TEST_PROJECT="$project" "$python" -P -s -B - <<'PY'
import sys
import unittest
from test_multi_isolation import LiveOperator
from test_multi_queue import LiveQueue

suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(case)
                           for case in (LiveOperator, LiveQueue))
result = unittest.TextTestRunner(verbosity=2).run(suite)
sys.exit(not result.wasSuccessful() or bool(result.skipped) or result.testsRun != 3)
PY
