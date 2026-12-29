"""Reproduce retrieval over the reviewed #17 snapshot. Never opens the operator's database."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import shutil
import statistics
import tempfile
import time

from project_os_bridge import memory
from project_os_bridge.core import Jobs
from project_os_bridge.github_context import read_context
from project_os_bridge.memory_embeddings import MODEL

REPO = "codefusion-repo/project-os-v3"
SNAPSHOT = "031f7be19b7394d1ea54512389118242e3de00dda4576e782acf93fd9e4d2ec5"

# Ordered, manually summarized evidence. None refers to the current issue body.
# (source comment, topic, kind, summary, declared antecedents by version)
NOTES = [
    (7240108924, "destino", "blocker", "El diagnóstico original dejó pendiente el emulador Windows. "
     "El alcance inicial excluía teléfonos personales.", []),
    (8085282685, "destino", "decision", "Se admite un móvil físico de confianza tras un alta explícita revocable. "
     "El encargo en el chat autoriza la sesión sin repetir la aprobación en la TUI.", [1]),
    (8086045671, "lotes", "validation", "Dos partidas sintéticas por lotes de vídeo FLV con seis gestos correctos "
     "y seis confirmaciones. Se recibieron los 304 cuadros íntegros.", []),
    (8086045671, "demora-lotes", "validation", "En el simulador por lotes el p95 desde enviar el gesto hasta "
     "recibir imágenes fue 12,58 s. Se rechazaron las cuatro señales de interrupción.", [3]),
    (8086446711, "reloj", "validation", "El turno directo de cuatro segundos expiró. El chat acertó las seis "
     "teclas con el reloj a un sexto de velocidad.", [4]),
    (8086446711, "control-local", "validation", "El controlador local resolvió 24 saltos y rechazó 24 "
     "repeticiones. El p95 local de entrada a imagen fue 42 ms, sin incluir al agente.", [5]),
    (8087115922, "canal", "validation", "El productor cooperativo del Job entregó cinco ráfagas de laboratorio "
     "con cuatro decisiones visuales correctas. Las referencias de gesto son de un solo uso.", [3]),
    (8087115922, "tacto", "blocker", "En el teléfono Android rechazó el gesto con INJECT_EVENTS. "
     "Quedó sin confirmar la primera interacción.", [7]),
    (8087999599, "tacto", "resolved", "Tras el ajuste adicional de depuración de seguridad y el reinicio, "
     "dos imágenes confirmaron el efecto de un toque de inicio. El deslizamiento fue inconcluso.", [8]),
    (8088831505, "instalado", "validation", "El canal instalado pasó siete pruebas. En una escena sintética "
     "se comprobaron nueve cuadros y dos deslizamientos por pasos.", [7]),
    (8089082692, "reserva", "validation", "En el attach asistido se rechazó una segunda reserva simultánea. "
     "Al expirar, el operador perdió escritura y se conservó el registro.", []),
    (8089082692, "reconexion", "blocker", "Un mensaje informativo de usbipd causó NativeCommandError "
     "en Windows PowerShell durante la reconexión automática.", [11]),
    (8089868152, "migracion", "validation", "El propietario renovó el comando Windows y migró la tarea de "
     "supervisión tras el PR 276. Quedó por comprobar la visibilidad de la consola.", [12]),
    (8090016467, "reconexion", "resolved", "La recuperación USB/IP fue automática al reconectar en el mismo "
     "puerto antes de la reserva. Dos Jobs consecutivos verificaron el arranque y ADB.", [13]),
    (8090016467, "cobertura-usb", "handoff", "Faltan el corte dentro de una reserva viva, otro puerto, "
     "reiniciar WSL y la convivencia con emulador.", [14]),
    (8090216752, "vision", "validation", "En el juego físico hubo 22 intercambios, 36 cuadros y 16 toques. "
     "Se vieron dos impactos. No acredita vídeo continuo ni aislamiento de captura por aplicación.", [9, 10]),
    (8090216752, "latencia", "validation", "En el teléfono la captura local tuvo p95 de 2,47 s. "
     "Desde el toque hasta la respuesta completa del cliente el p95 fue 15,06 s.", [16]),
    (8091604649, "arquitectura", "decision", "El contrato común concentra sesión y transporte en el issue 17. "
     "Cada adaptador declara sus capacidades y cada escenario conserva sus propias reglas.", []),
    (8091604649, "integraciones", "decision", "Unity corresponde a 237 y Flame a 238. Flame reutiliza la "
     "preparación de Flutter de 278. Expo y React Native corresponden a 279.", [18]),
    (8091604649, "produccion", "decision", "Cada tecnología debe probar la presencia en QA, la exclusión "
     "en producción y el rechazo de contaminación o evidencia incompleta para el artefacto exacto.", [18]),
    (None, "acciones", "decision", "Desarmar una acción sincronizada al vencer el plazo, perder el foco o "
     "la observación, cancelar, revocar o cambiar de destino. Reconciliar efectos inciertos.", [18]),
    (None, "identidad", "decision", "BUSID, modelo, nodo o identificador de transporte por sí solos no "
     "prueban la identidad del dispositivo. Verificarla en cada enumeración.", [2]),
]

# Questions and expected evidence are never indexed. The first version is the primary answer.
CASES = [
    ("¿Debo volver a aprobar cada sesión en la TUI?", (2,)),
    ("¿Se permiten celulares particulares registrados?", (2,)),
    ("¿Cuántas imágenes llegaron íntegras en las dos partidas FLV?", (3,)),
    ("¿Qué demora tuvo la respuesta a los gestos por lotes en el simulador?", (4,)),
    ("¿Qué pasó al ralentizar el reloj para las teclas del chat?", (5,)),
    ("¿Qué tan rápido reaccionaba el controlador de saltos sin el agente?", (6,)),
    ("¿Se podía reutilizar una referencia de gesto del productor?", (7,)),
    ("¿Cómo se confirmó que funcionaba el tacto después de cambiar la depuración?", (9,)),
    ("¿Qué se comprobó con los deslizamientos del canal instalado?", (10,)),
    ("¿Aceptó dos reservas simultáneas el mismo dispositivo?", (11,)),
    ("¿Quién migró la tarea de Windows tras el cambio 276?", (13,)),
    ("¿Se recuperó el USB al reconectar en el mismo puerto?", (14,)),
    ("¿Qué queda sin probar al desconectar el cable con la reserva abierta?", (15, 14)),
    ("¿La prueba en el juego del móvil acredita vídeo en vivo continuo?", (16,)),
    ("¿Qué latencia p95 se midió entre toque y respuesta del cliente en el teléfono?", (17, 16)),
    ("¿Quién gestiona el transporte común y las reglas del escenario?", (18,)),
    ("¿Qué preparación comparte Flame con Flutter?", (19, 18)),
    ("¿Qué pruebas de exclusión y contaminación exige producción?", (20, 18)),
    ("¿Cuándo hay que desarmar la acción sincronizada?", (21,)),
    ("¿Basta el BUSID para identificar un equipo?", (22,)),
]

# Additional paraphrases held back from the first pass.
HOLDOUT = [
    ("¿Cómo se solucionó el fallo INJECT_EVENTS?", (9,)),
    ("¿Sigue bloqueando NativeCommandError la recuperación al mismo conector?", (14,)),
    ("¿Podemos usar un smartphone de confianza sin entrar al menú cada vez?", (2,)),
    ("¿Cuáles eran los límites pendientes del ensayo de desconexión USB?", (15, 14)),
    ("¿Qué tecnología usa el trabajo previo del framework de apps Flutter?", (19, 18)),
    ("¿El envío del dedo a pantalla respondía en milisegundos o segundos en el móvil?", (17, 16)),
    ("¿Qué quedó demostrado al vencer el alquiler temporal del aparato?", (11,)),
    ("¿Qué pasa si la aplicación deja de estar en primer plano?", (21,)),
]

NEGATIVES = ("¿Qué dominio usa el servidor de correo?", "¿Dónde se aloja la tienda de bicicletas?")


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def checked_source(unit, expected):
    if not unit["complete"] or unit["content_filtered"]:
        raise ValueError("Incomplete issue or filtered comments")
    issue = unit["issue"]["data"]
    comments = [[c["id"], c["body"]] for c in unit["comments"]]
    source = compact([issue["title"], issue["body"], *comments])
    if hashlib.sha256(source.encode()).hexdigest() != expected:
        raise ValueError("Source changed. Recheck the labels before comparing history.")
    return source


def history():
    unit = read_context(REPO, [17])["issues"][17]
    source = checked_source(unit, SNAPSHOT)
    if {comment["id"] for comment in unit["comments"]} != {note[0] for note in NOTES if note[0]}:
        raise ValueError("Unrepresented comment")
    return source


def fixture_scope(jobs, repository, *, create=False):
    # Compare historical wheels with the same synthetic operator and labels.
    if hasattr(getattr(memory, "Scope", None), "resolve"):
        from project_os_bridge import memory_scope
        with jobs.transaction(write=create) as conn:
            if create:
                memory_scope.configure_project(conn, "fixture", repository, [repository])
            return (memory.Scope.resolve(conn, "fixture", repository=repository),)
    return (memory.Scope("fixture", repository),) if hasattr(memory, "Scope") else ("fixture", repository)


def seed(jobs, repository, notes):
    access = fixture_scope(jobs, repository, create=True)
    for index, (issue, comment, topic, kind, summary, related) in enumerate(notes):
        entry = memory.Entry(request_key=f"sample-{index}", expected_version=index, topic=topic,
                             kind=kind, summary=summary, issue=issue, comment_id=comment, related=related)
        memory.record(jobs, *access, entry, surface="cli")


def copy_model(jobs, model):
    directory = jobs.root / "memory-model"
    directory.mkdir(mode=0o700)
    for name in ("model.safetensors", "vocab.txt"):
        shutil.copyfile(model / name, directory / name)
        (directory / name).chmod(0o600)


def measure(jobs, codec, cases, *, recent=False, limit=3, depth=0):
    def read(question):
        search = None if recent else memory.Search(query=question, depth=depth)
        return memory.context(jobs, *fixture_scope(jobs, REPO), search=search, limit=limit)

    start = time.perf_counter()
    first = read(cases[0][0])
    cold_ms = 1000 * (time.perf_counter() - start)
    durations, tokens, misses = [], [], []
    first_hits = top3 = decisions = validations = linked = 0
    for question, expected in cases:
        for _ in range(3):
            start = time.perf_counter()
            result = read(question)
            durations.append(1000 * (time.perf_counter() - start))
        tokens.append(len(codec.encode_ordinary(compact(result))))
        versions = [note["version"] for note in result["entries"]]
        top3 += expected[0] in versions[:3]
        if versions[:1] == [expected[0]]:
            first_hits += 1
        else:
            misses.append([expected[0], versions[:3]])
        kind = NOTES[expected[0] - 1][2]
        if kind == "decision":
            decisions += expected[0] in versions[:3]
        if kind in ("validation", "resolved"):
            validations += expected[0] in versions[:3]
        if len(expected) > 1:
            linked += set(expected).issubset(versions[:3])
    return dict(model=first.get("search", {}).get("model"), top1=first_hits, top3=top3,
                decisions=decisions, validations=validations, linked=linked, misses=misses,
                abstentions=sum(not read(question)["entries"] for question in NEGATIVES),
                avg_tokens=round(statistics.mean(tokens), 1), first_ms=round(cold_ms, 2),
                median_ms=round(statistics.median(durations), 2),
                p95_ms=round(sorted(durations)[math.ceil(len(durations) * .95) - 1], 2))


def main():
    import tiktoken

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path, help="Directory containing the two pinned Potion files")
    parser.add_argument("--history", action="store_true", help="Check public issue and comments via native gh")
    parser.add_argument("--holdout", action="store_true", help="Use the separate paraphrase set")
    args = parser.parse_args()
    codec = tiktoken.get_encoding("o200k_base")
    if args.history:
        print("history_tokens", len(codec.encode_ordinary(history())))
    cases = HOLDOUT if args.holdout else CASES
    print("queries", len(cases), "negatives", len(NEGATIVES))
    print("decisions", sum(NOTES[e[0] - 1][2] == "decision" for _, e in cases),
          "validations", sum(NOTES[e[0] - 1][2] in ("validation", "resolved") for _, e in cases),
          "linked", sum(len(e) > 1 for _, e in cases))
    with tempfile.TemporaryDirectory() as folder:
        jobs = Jobs(Path(folder).resolve())
        seed(jobs, REPO, [(17, *note) for note in NOTES])
        print("recent10", compact(measure(jobs, codec, cases, recent=True, limit=10)))
        print("recent3", compact(measure(jobs, codec, cases, recent=True)))
        print("lexical", compact(measure(jobs, codec, cases)))
        copy_model(jobs, args.model)
        for depth in (0, 1, 2):
            metrics = measure(jobs, codec, cases, depth=depth)
            if metrics["model"] != MODEL:
                raise ValueError("Verified model required for hybrid evaluation")
            print("hybrid", depth, compact(metrics))


if __name__ == "__main__":
    main()
