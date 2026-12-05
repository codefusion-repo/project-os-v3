"""Small native Resend client for the installation's sender and explicit recipients."""
import argparse
import getpass
import http.client
import json
import os
from pathlib import Path
import re
import sys
import warnings

from .maintenance import read_json, save, private_dir

EMAIL = re.compile(r"[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+")
API_KEY = re.compile(r"re_[A-Za-z0-9_-]{8,256}")
IDEMPOTENCY = re.compile(r"[\x21-\x7e]{1,256}")


def config(path):
    data = read_json(path, 4096)
    if (set(data) != {"api_key", "sender"} or not API_KEY.fullmatch(data["api_key"])
            or not EMAIL.fullmatch(data["sender"])):
        raise ValueError("RESEND_CONFIG_INVALID")
    return data


def request(key, method, endpoint, *, payload=None, idempotency=None):
    conn = http.client.HTTPSConnection("api.resend.com", timeout=12)
    try:
        headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json",
                   "User-Agent": "project-os-bridge"}
        if idempotency:
            headers["Idempotency-Key"] = idempotency
        conn.request(method, endpoint, json.dumps(payload).encode() if payload is not None else None, headers)
        response = conn.getresponse()
        raw = response.read(16_385)
        result = {"status": response.status, "accepted": 200 <= response.status < 300}
        if method == "POST" and result["accepted"] and len(raw) <= 16_384:
            received = json.loads(raw)
            result["message_id"] = received.get("id") if isinstance(received, dict) else None
        elif method == "GET" and endpoint == "/domains" and not result["accepted"] and len(raw) <= 16_384:
            try:
                received = json.loads(raw)
            except (ValueError, UnicodeError):
                received = None
            if isinstance(received, dict):
                name = received.get("name")
                if name in ("restricted_api_key", "invalid_api_key", "missing_api_key"):
                    result["error"] = name
        return result
    finally:
        conn.close()


def verify(key):
    """Read-only probe; a sending-only key need not grant domain administration."""
    result = request(key, "GET", "/domains")
    if result["accepted"]:
        state = "query_allowed"
    elif result.get("error") == "restricted_api_key" and result["status"] in (401, 403):
        state = "query_restricted"
    elif result.get("error") in ("invalid_api_key", "missing_api_key"):
        state = "credentials_rejected"
    else:
        state = "unconfirmed"
    return {**result, "configured": True, "verification": state, "send_verified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("status", "configure", "verify", "disconnect"):
        commands.add_parser(action)
    send = commands.add_parser("send")
    send.add_argument("--to", required=True)
    send.add_argument("--subject", required=True)
    send.add_argument("--request-key", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    path = Path.home() / ".config/project-os/resend/session.json"
    try:
        if args.action == "status":
            if path.exists():
                config(path)
            result = {"configured": path.is_file()}
        elif args.action == "verify":
            # Report native scope limitations of sending-only keys. Never send a
            # message to test credentials.
            result = verify(config(path)["api_key"])
        elif args.action == "send":
            data = config(path)
            message = sys.stdin.read(16385)
            if (not EMAIL.fullmatch(args.to) or len(args.subject) > 256 or not message
                    or len(message) > 16384 or not IDEMPOTENCY.fullmatch(args.request_key)):
                raise ValueError("INVALID_MESSAGE")
            result = request(data["api_key"], "POST", "/emails", idempotency=args.request_key,
                             payload={"from": data["sender"], "to": [args.to],
                                      "subject": args.subject, "text": message})
        else:
            if not sys.stdin.isatty() or os.getuid() == 0 or any(
                    os.path.lexists(parent / ".git") for parent in path.parents):
                raise PermissionError("RESEND_LOCAL_INTERACTIVE_OWNER_REQUIRED")
            if args.action == "disconnect":
                if path.exists():
                    private_dir(path.parent)
                    config(path)
                    path.unlink()
                result = {"configured": False}
            else:
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                private_dir(path.parent)
                if os.path.lexists(path):
                    config(path)
                sender = input("Remitente verificado en Resend: ").strip()
                with warnings.catch_warnings():
                    warnings.simplefilter("error", getpass.GetPassWarning)
                    key = getpass.getpass("Clave API de Resend (oculta): ").strip()
                if not EMAIL.fullmatch(sender) or not API_KEY.fullmatch(key):
                    raise ValueError("RESEND_CONFIG_INVALID")
                save(path, {"api_key": key, "sender": sender})
                result = {"configured": True}
        print(json.dumps(result))
        if result.get("accepted") is False and result.get("verification") != "query_restricted":
            raise SystemExit(1)
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException, Warning, KeyboardInterrupt):
        parser.exit(1, "RESEND_UNAVAILABLE: reconcile provider state before retrying a send.\n")


if __name__ == "__main__":
    main()
