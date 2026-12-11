#!/bin/sh
# The official clone's entry pins the only local Python material it executes.
set -eu
if [ "$#" -ne 0 ]; then
    echo 'Uso: ./install.sh sin argumentos.' >&2
    exit 1
fi
exec /usr/bin/python3 -I -B -c '
from hashlib import sha256
from pathlib import Path
import os
import stat
import sys

try:
    source = Path(sys.argv.pop(1)).resolve(strict=True).parent
    verifier = source / "local-bridge/src/project_os_bridge/distribution.py"
    with os.fdopen(os.open(verifier, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise OSError()
        policy = stream.read(128 * 1024)
except OSError:
    raise SystemExit("No se pudo leer el verificador del clon oficial.") from None
if sha256(policy).hexdigest() != "6848eb8ceb31a33c8f18fcce7af054f8159db8aa487bdf5df1f79faadc3c12f2":
    raise SystemExit("El verificador no coincide con el acreditado por install.sh.")
scope = {"__name__": "distribution", "__file__": str(verifier)}
exec(compile(policy, str(verifier), "exec"), scope)
scope["main"](source=source)
' "$0"
