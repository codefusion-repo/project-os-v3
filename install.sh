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
import os
import re
import stat
import subprocess
import sys
import urllib.request

def official_policy(revision):
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None
    url = ("https://raw.githubusercontent.com/codefusion-repo/project-os-v3/" + revision
           + "/local-bridge/src/project_os_bridge/distribution.py")
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with client.open(url, timeout=25) as response:
        data = response.read(131073)
        if response.status != 200 or response.geturl() != url or len(data) > 131072:
            raise ValueError()
        return data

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
except (OSError, ValueError, subprocess.SubprocessError, http.client.HTTPException):
    raise SystemExit("No se pudo acreditar el verificador del clon oficial.") from None
scope = {"__name__": "distribution", "__file__": str(verifier)}
exec(compile(policy, str(verifier), "exec"), scope)
scope["main"](source=source)
' "$0"
