#!/bin/sh
# Standalone entry from an official clone. WSL uses the same policy from its verified stage.
set -eu
if [ "$#" -ne 0 ]; then
    echo 'Uso: ./install.sh sin argumentos.' >&2
    exit 1
fi
exec /usr/bin/python3 -I -B -c '
from pathlib import Path
import http.client
import json
import os
import re
import stat
import subprocess
import sys
import urllib.request

def official_get(url, limit):
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    request = urllib.request.Request(url, headers={"User-Agent": "luchtar"})
    with client.open(request, timeout=25) as response:
        data = response.read(limit + 1)
        if response.status != 200 or response.geturl() != url or len(data) > limit:
            raise ValueError()
        return data


def official_policy(revision):
    # An official blob alone may belong to an unreviewed branch or fork.
    # Before executing it, require a successful integrated push of its SHA.
    repo = "codefusion-repo/project-os-v3"
    url = ("https://api.github.com/repos/" + repo + "/actions/runs?head_sha=" + revision
           + "&event=push&branch=main&per_page=100")
    result = json.loads(official_get(url, 1024 * 1024))
    runs = result["workflow_runs"]
    if result["total_count"] != len(runs):
        raise ValueError()
    matching = [run for run in runs if (
        run["path"].split("@", 1)[0] == ".github/workflows/selector-ci.yml"
        and run["event"] == "push" and run["head_branch"] == "main"
        and run["head_sha"] == revision and run["repository"]["full_name"] == repo
        and run["head_repository"]["full_name"] == repo)]
    run = max(matching, key=lambda row: row["id"])
    if run["status"] != "completed" or run["conclusion"] != "success":
        raise ValueError()
    url = ("https://raw.githubusercontent.com/" + repo + "/" + revision
           + "/local-bridge/src/project_os_bridge/distribution.py")
    return official_get(url, 131072)

try:
    source = Path(sys.argv.pop(1)).resolve(strict=True).parent
    verifier = source / "local-bridge/src/project_os_bridge/distribution.py"
    revision = subprocess.check_output(
        ["/usr/bin/git", "-C", str(source), "rev-parse", "--verify", "HEAD^{commit}"],
        env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "LC_ALL": "C",
             "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
             "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1"}, timeout=10,
        stderr=subprocess.DEVNULL, text=True).strip()
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError()
    with os.fdopen(os.open(verifier, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise OSError()
        policy = stream.read(131073)
    if len(policy) > 131072 or policy != official_policy(revision):
        raise SystemExit("El verificador no coincide con el acreditado por el clon oficial.")
except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError, http.client.HTTPException):
    raise SystemExit("No se pudo acreditar el verificador del clon oficial.") from None
scope = {"__name__": "distribution", "__file__": str(verifier)}
exec(compile(policy, str(verifier), "exec"), scope)
scope["main"](source=source)
' "$0"
