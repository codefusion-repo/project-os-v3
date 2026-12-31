"""Opt-in native CLI check for a terminal Job. Never run paid inference in CI."""
import argparse
import json
import os
import random
import re
import subprocess
import tempfile
from pathlib import Path


PROMPT = ("Read only sample.txt in this directory using the native file reader. "
          "Return the integer sum of A and B as digits only. "
          "No commands, websites, edits, plans, external tools or other files.")


class ProbeError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise ProbeError(message)


def run(argv, cwd, timeout=30):
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, cwd=cwd, timeout=timeout)


def check_session(agent, cwd):
    status = ["claude", "auth", "status"] if agent == "claude" else ["agy", "--no-server", "login", "--status"]
    require(run(status, cwd).returncode == 0, "Sesión no verificada. Revisa el login nativo.")


def agy_command(model, effort, cwd):
    # Restrict this diagnostic to a Gemini variant with a visible, positive allowance.
    require(model.startswith("gemini-") and model.endswith("-" + effort), "Variante incompatible.")
    usage = run(["agy", "--no-server", "usage", "--json"], cwd)
    require(usage.returncode == 0, "Cuota no disponible.")
    capacity = json.loads(usage.stdout)
    require(capacity["status"] == "SUCCESS", "Cuota no confirmada.")
    groups = capacity["command"]["data"]["groups"]
    buckets = next((g["buckets"] for g in groups if g["name"] == "Gemini Models"), [])
    require(buckets and all(b["remaining_fraction"] > 0 for b in buckets), "Sin cuota Gemini verificable.")
    deny = [action + "(*)" for action in ("command", "write_file", "read_url", "download_url", "execute_url", "mcp")]
    settings = {"agentMode": "", "toolPermission": "request-review",
                "allowNonWorkspaceAccess": False, "permissions": {"deny": deny}}
    options = ["--model", model, "--effort", effort, "--settings", json.dumps(settings)]
    probe = run(["agy", "--no-server", "-p", "/effort", *options, "--output-format", "json"], cwd)
    require(probe.returncode == 0, "No se pudo verificar el esfuerzo previo.")
    value = json.loads(probe.stdout)
    require(value["status"] == "SUCCESS" and value["num_turns"] == 0
            and value["command"]["data"]["current"] == effort, "Esfuerzo previo incompatible.")
    return ["agy", "--no-server", "-p", PROMPT, *options, "--disable-slash-commands",
            "--print-timeout", "90s", "--output-format", "stream-json"]


def claude_command(model, effort):
    return ["claude", "-p", PROMPT, "--model", model, "--effort", effort, "--restricted",
            "--tools", "Read", "--disallowedTools", "mcp__*", "--permission-mode", "dontAsk",
            "--permission-prompts", "none", "--no-session-persistence", "--strict-mcp-config",
            "--output-format", "stream-json", "--verbose"]


def sample_path(value, cwd):
    return value in ("sample.txt", "./sample.txt", str(cwd / "sample.txt"))


def check_agy_events(events, model, cwd):
    require(events[0]["event"] == "init" and events[-1]["event"] == "result", "Flujo incompleto.")
    init = events[0]["init"]
    require(init["model"] == model and init["cwd"] == str(cwd)
            and init["permission_mode"] == "request-review", "Inicio de agy incompatible.")
    found = False
    for event in events[1:-1]:
        require(event["event"] == "step_update", "Evento agy inesperado.")
        step = event["step_update"]
        require(not step.get("subagent_info") and step.get("state") not in ("ERROR", "FAILED"),
                "Paso fallido o subagente inesperado.")
        if not (step.get("tool_name") or step.get("tool_info")):
            continue
        tool = step.get("tool_info", {})
        require((step.get("tool_name") or tool.get("name")) in ("read_file", "view_file")
                and not tool.get("error"), "Herramienta inesperada o fallida.")
        if step["state"] == "DONE":
            require(any(sample_path(v, cwd) for v in tool["parameters"].values()), "Lectura inesperada.")
            found = True
    result = events[-1]["result"]
    require(found and result["status"] == "SUCCESS" and not result.get("error"), "Lectura agy no verificada.")
    return result["response"]


def check_claude_events(events, model, cwd):
    init, result = events[0], events[-1]
    require(init["type"] == "system" and init["subtype"] == "init" and init["model"] == model
            and init["cwd"] == str(cwd) and init["permissionMode"] == "dontAsk", "Inicio de Claude incompatible.")
    # A failed login can still emit subtype=success with is_error=true.
    require(result["type"] == "result" and result["subtype"] == "success" and result["is_error"] is False
            and not result.get("permission_denials"), "Claude devolvió un error o denegación.")
    reads, completed = set(), set()
    for event in events[1:-1]:
        require(event["type"] != "result" and event.get("subtype") not in ("permission_denied", "init"),
                "Evento inesperado.")
        if event["type"] == "user":
            for block in event["message"]["content"]:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    require(not block.get("is_error") and block["tool_use_id"] in reads, "Falló la lectura.")
                    completed.add(block["tool_use_id"])
        if event["type"] != "assistant":
            continue
        message = event["message"]
        require(message["model"] == model, "Cambio de modelo.")
        for block in message["content"]:
            if block["type"] == "tool_use":
                require(block["name"] == "Read" and sample_path(block["input"]["file_path"], cwd),
                        "Lectura inesperada.")
                reads.add(block["id"])
    require(reads and completed == reads, "Claude no confirmó la lectura.")
    return result["result"]


def smoke(agent, model, effort, cwd):
    require(agent in ("agy", "claude"), "Agente incompatible.")
    check_session(agent, cwd)
    if agent == "agy":
        argv, check = agy_command(model, effort, cwd), check_agy_events
    else:
        argv, check = claude_command(model, effort), check_claude_events
    a, b = random.sample(range(100, 999), 2)
    sample = cwd / "sample.txt"
    original = f"A={a}\nB={b}\n".encode()
    sample.write_bytes(original)
    proc = run(argv, cwd, timeout=120)
    require(proc.returncode == 0, f"Proceso terminado con código {proc.returncode}.")
    # agy may return 0 after denying a tool and report it only on stderr.
    require(not proc.stderr.strip(), "Diagnóstico en stderr. Revisar antes de acreditar el resultado.")
    events = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    answer = check(events, model, cwd)
    require(answer.strip() == str(a + b), "Suma incorrecta.")
    require(list(cwd.iterdir()) == [sample] and not sample.is_symlink() and sample.read_bytes() == original,
            "La carpeta de prueba cambió.")
    print(f"Lectura verificada con {agent}, modelo observado {model}. {a} + {b} = {a + b}.")
    print(f"Esfuerzo solicitado {effort}. Sin comprobación independiente durante el turno.")


def main():
    parser = argparse.ArgumentParser(description="Prueba real de lectura. Puede consumir cuota.")
    parser.add_argument("agent", choices=("agy", "claude"))
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", choices=("low", "medium", "high", "xhigh", "max"), required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z][a-z0-9.-]{1,99}", args.model):
        parser.error("Usa el identificador completo de un modelo nativo.")
    parent = os.environ.get("PROJECT_OS_JOB_EVIDENCE")
    if not parent or not Path(parent).is_absolute():
        parser.error("Ejecuta la prueba como Job de Local Bridge.")
    try:
        with tempfile.TemporaryDirectory(dir=parent) as folder:
            smoke(args.agent, args.model, args.effort, Path(folder))
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, IndexError,
            AttributeError, ValueError):
        raise SystemExit("CLI no disponible, tiempo agotado o formato inesperado. Revisa el Job.") from None
    except ProbeError as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
