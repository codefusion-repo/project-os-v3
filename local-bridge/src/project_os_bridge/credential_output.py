"""Reject recognizable credentials before Job output reaches disk or a reader."""
import re


# Match short, high-confidence indicators, never the unbounded body of a secret.
# Each alternative fits in the overlap below and ends at or before a line break.
_INDICATOR = re.compile(rb"""
    (?<![a-z0-9_])(?:
        ya29\.[a-z0-9._~-]{6} | eyJ[a-z0-9_-]{8,64}\.eyJ
        | (?:gh[pousr]_|github_pat_)[a-z0-9_]{16}
        | authorization[\\"']{0,2}[ \t]{0,8}[:=][ \t]{0,8}[\\"']{0,2}
          (?:bearer|basic)[ \t]{1,8}(?P<header>[a-z0-9._~+/-]{6})
        | bearer[ \t]{1,8}(?:\{|[a-z0-9._~+/-]{24})
        | (?:access[_-]?token|refresh[_-]?token|id[_-]?token|client[_-]?secret|infisical_token)
          [\\"']{0,2}(?:
              (?:[ \t]{0,8}[:=][ \t]{0,8}[\\"']{1,2}|=)(?P<field>[a-z0-9._~+/-]{6})
              | [ \t]{0,8}[:=][ \t]{0,8}\r?\n
              | :[ \t]{0,8}[a-z0-9._~+/-]{12}
          )
    )
""", re.IGNORECASE | re.VERBOSE)
_OVERLAP = 128
_MASK = b"redacted"


def contains_credential(data, *, final=True):
    for match in _INDICATOR.finditer(data):
        if not match.lastgroup:
            return True
        start = match.start(match.lastgroup)
        value = data[start:start + len(_MASK) + 1].lower()
        # The suffix stays in memory until the next read disambiguates a partial mask.
        if not final and _MASK.startswith(value):
            continue
        if value == _MASK or (value[:-1] == _MASK and value[-1] in b" \t\r\n\"',}"):
            continue
        return True
    return False


class OutputGuard:
    """Keep a bounded unfinished suffix per pipe. An empty read means EOF."""

    def __init__(self):
        self._pending = b""
        self.blocked = False

    def feed(self, chunk):
        if self.blocked:
            return b""
        data = self._pending + chunk
        if contains_credential(data, final=not chunk):
            self.blocked = True
            self._pending = b""
            return b""
        end = max(data.rfind(b"\n") + 1, len(data) - _OVERLAP) if chunk else len(data)
        self._pending = data[end:]
        return data[:end]
