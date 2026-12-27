"""Manually labelled retrieval cases. Only the notes are indexed, never the queries."""

from benchmark_memory import CASES, HOLDOUT, NEGATIVES, NOTES, REPO, SNAPSHOT


# (issue, comment or body, topic, kind, summary, declared antecedents).
# Questions contain the expected current version, then optional supporting evidence.
CINEMA = [
    (24, 4402572809, "aforo", "decision",
     "La disponibilidad aproximada por horario resta las butacas de reservas pendientes y confirmadas. "
     "Las canceladas no ocupan capacidad y el mínimo es cero.", []),
    (24, 4409396680, "revision-aforo", "validation",
     "La reapertura de disponibilidad se revisó en main sin regresiones ni cambios de código. "
     "Se conservó el PR 66.", [1]),
    (25, 4402561058, "seleccion", "decision",
     "El resumen de selección actualiza las entradas, la lista de butacas, las faltantes, el total, "
     "el botón de reserva y la advertencia de selección incompleta.", []),
    (25, 4409463479, "prueba-seleccion", "validation",
     "Chromium comprobó la actualización en vivo, deseleccionar, alternar el botón y el rechazo del "
     "servidor al intentar reservar dos veces una butaca ocupada.", [3]),
    (26, 4366177569, "volver", "blocker",
     "Se propuso absorber el botón de vuelta a cartelera entre confirmación y errores.", []),
    (26, 4409504218, "volver", "resolved",
     "El issue 21 cubrió las acciones de confirmación y el 22 la navegación reutilizable de error 404. "
     "Se revisó el PR 65 integrado.", [5]),
    (27, 4402720060, "ticket", "decision",
     "El ticket de una reserva propia se imprime desde el navegador con window.print y estilos de "
     "impresión. Se accede desde Mis reservas o la confirmación.", []),
    (27, 4409565729, "prueba-ticket", "validation",
     "Se verificó que tanto una reserva ajena como una inexistente devolvieran 404. "
     "La vista móvil del ticket y su impresión no desbordaron horizontalmente.", [7]),
    (37, 4411003434, "carrito", "decision",
     "El carrito de confitería solo guarda identificadores y cantidades en sesión. Recalcula precios "
     "y subtotales desde productos activos y depura los inactivos.", []),
    (37, 4411003434, "alcance", "decision",
     "Quedaron fuera del carrito el pago, el checkout, los cupones, el stock y la persistencia en base de datos.", [9]),
]
CINEMA_CASES = [
    ("¿Descuentan cupos las reservas canceladas?", (1,)),
    ("¿Qué se concluyó tras reabrir el issue 24?", (2, 1)),
    ("¿Qué muestra el resumen cuando todavía me faltan asientos?", (3,)),
    ("¿Cómo se probó el rechazo de una butaca ya ocupada?", (4,)),
    ("¿Dónde acabó la navegación para volver a cartelera?", (6,)),
    ("¿Cómo puedo imprimir mi ticket desde Mis reservas?", (7,)),
    ("¿Qué devolvió la prueba con un ticket de otra persona?", (8, 7)),
    ("¿En qué lugar se guardan las cantidades del carrito?", (9,)),
    ("¿De dónde salen los precios de los productos del carrito?", (9,)),
    ("¿Se incluyó el pago con cupones en confitería?", (10,)),
]
CINEMA_NEGATIVE = [
    "¿Cómo cancelo la reserva de un vuelo?", "¿Cuántas ruedas tiene el carrito de supermercado?",
    "¿Qué formato exige la factura electrónica?", "¿Cuándo se estrena la próxima película de terror?",
]


SITE = [
    (1, None, "tecnologia", "decision",
     "Landing estática en Astro, TypeScript y CSS nativo sobre Node 24. Sin backend.", []),
    (1, None, "idiomas", "decision",
     "Inglés y español deben tener rutas, enlaces y metadatos equivalentes, sitemap y página 404.", []),
    (1, 7459749365, "identidad", "validation",
     "La implementación compartió el diseño y los contenidos. Incluyó tres SVG originales de identidad V6 "
     "y tipografías con licencia OFL.", []),
    (1, 7459749365, "preview", "validation",
     "Se comprobó la cuota de la cuenta Free y se validó la preview en Netlify tras integrar el PR 2.", []),
    (1, 7459749365, "visual", "blocker",
     "La prueba visual automatizada no arrancó por ausencia de libnspr4.so en Chromium.", []),
    (1, 7460035660, "visual", "resolved",
     "El PM aceptó la vista previa visualmente. Se reutilizaron las pruebas aprobadas, sin afirmar "
     "una comprobación automática de navegador.", [5]),
    (1, 7460095010, "tls", "blocker",
     "La falta de certificado TLS impedía publicar en Netlify.", []),
    (1, 7460512040, "tls", "resolved",
     "Certificado emitido y nombre de host validado con TLS 1.3. Ambas versiones respondieron 200 por HTTPS.", [7]),
    (1, 7460512040, "publicacion", "progress",
     "El PM publicó desde main mediante Quick Launch y vinculó GitHub. El draft aprobado quedó como preview.", [4]),
    (1, 7460512040, "integridad", "validation",
     "Los 26 archivos de producción coincidieron byte por byte con la salida aprobada. Pasó la prueba "
     "de la página 404 personalizada.", [9]),
]
SITE_CASES = [
    ("¿Qué stack se eligió para construir la landing sin backend?", (1,)),
    ("¿Qué requisitos comparten las rutas de los dos idiomas?", (2,)),
    ("¿Cuántos SVG originales de identidad se usaron?", (3,)),
    ("¿Qué se verificó sobre la cuota antes de generar la preview?", (4,)),
    ("¿Sigue pendiente la aceptación visual tras el fallo de Chromium?", (6,)),
    ("¿Quién revisó el aspecto de la vista previa?", (6,)),
    ("¿Cómo se resolvió la falta de certificado?", (8,)),
    ("¿Se llegó a publicar el draft o se usó otra vía?", (9, 4)),
    ("¿Cómo se verificó la igualdad del contenido de producción?", (10, 9)),
    ("¿Qué estado HTTP se observó con HTTPS en ambos idiomas?", (8,)),
]
SITE_NEGATIVE = [
    "¿Qué certificado exige el registro civil?", "¿Qué rutas de autobús operan por la noche?",
    "¿Dónde se paga la factura del hosting?", "¿Qué proveedor de correo transaccional está configurado?",
]


COMMANDARY = [
    (171, None, "mvp", "decision",
     "El primer producto reúne Desktop, Quick Launcher y CLI autónoma en una biblioteca local.", []),
    (171, None, "launcher", "decision",
     "El atajo global es configurable. Si el proyecto es ambiguo hay que pedir una elección. "
     "Los parámetros temporales del Launcher no persisten.", []),
    (171, None, "consola", "decision",
     "Conservar los nombres commandary y cmdry en la CLI. Debe poder funcionar sin Desktop.", []),
    (171, None, "mcp", "decision",
     "El primer hito después del MVP es un servidor MCP local de solo lectura. No puede ejecutar ni "
     "copiar al portapapeles.", [1]),
    (171, None, "rendimiento", "decision",
     "Para 30 aperturas residentes se fijaron metas p95 de 300 ms para el foco y 100 ms para la búsqueda.", []),
    (171, 7821827079, "piloto-html", "decision",
     "Se habilitó el desarrollo P1 sin esperar el piloto HTML de cinco personas. P0 se archivó sin darlo por superado.", []),
    (171, 7824687996, "piloto-windows", "handoff",
     "Quedó pendiente la prueba manual del PM en Windows x64. Se prepararon el instalador, mil recetas "
     "ficticias, una guía y una planilla de medición.", [5]),
    (171, 7940189870, "origen", "progress",
     "Se indicó continuar en el repositorio nuevo.", []),
    (171, 7940674112, "origen", "resolved",
     "El repositorio original volvió a ser la referencia de desarrollo y el roadmap vigente es el issue 171.", [8]),
    (171, 7942491173, "apertura", "validation",
     "La publicación bajo Apache-2.0 conservó 113 commits y 16 merges. Pasaron 618 pruebas y se "
     "comprobó el acceso público.", [9]),
]
COMMANDARY_CASES = [
    ("¿Qué interfaces forman parte del MVP?", (1,)),
    ("¿Cómo se elige proyecto si el atajo global es ambiguo?", (2,)),
    ("¿Se guardan los parámetros temporales del Launcher?", (2,)),
    ("¿Funciona cmdry sin tener abierto Desktop?", (3,)),
    ("¿Podrá ejecutar comandos el servidor MCP posterior al MVP?", (4, 1)),
    ("¿Cuáles son los límites p95 de foco y búsqueda?", (5,)),
    ("¿Hay que esperar al piloto HTML para desarrollar P1?", (6,)),
    ("¿Qué comprobación de Windows queda pendiente?", (7, 5)),
    ("¿Sigue vigente la indicación de continuar en el repositorio nuevo?", (9,)),
    ("¿Cuántas pruebas pasaron al abrir el código con licencia Apache?", (10, 9)),
]
COMMANDARY_NEGATIVE = [
    "¿Qué atajo de teclado cierra una pestaña de Chrome?", "¿Quién ganó el campeonato de pilotos?",
    "¿Cómo se instala Windows en una máquina virtual?", "¿Cuál es el horario de la biblioteca municipal?",
]

# Additional challenge published on PR 288. Never pool it into the original 28.
CHALLENGE = [
    ("¿Admiten un celular propio si ya lo registré?", (2,)),
    ("¿Debo confirmar otra vez el uso de mi teléfono en la interfaz?", (2,)),
    ("¿Puedo mantener dos reservas abiertas a la vez?", (11,)),
    ("¿Qué pierde el operador cuando caduca la reserva?", (11,)),
    ("¿Qué hacemos si el juego pasa al fondo mientras hay una acción programada?", (21,)),
    ("¿Se cancela la acción al cambiar de aplicación?", (21,)),
    ("¿Qué evidencia hay de que el toque inicial sí funcionó?", (9,)),
    ("¿Está comprobado el corte de conexión durante una prueba activa?", (15,)),
    ("¿El identificador del transporte basta para reconocer el dispositivo?", (22,)),
    ("¿Qué comparten los adaptadores de los juegos?", (18,)),
]
CHALLENGE_NEGATIVE = [
    "¿Qué hotel tiene mejor reserva para el viernes?",
    "¿Cuánto cuesta un celular en la tienda?",
    "¿Dónde se arregla el foco del pasillo?",
    "¿En qué año se estrenó la película Primer Plano?",
    "¿A qué hora termina el alquiler del coche?",
]

SOURCES = {
    REPO: {17: SNAPSHOT},
    "codefusion-repo/reserva_salas_cine": {
        24: "f34e0b4c7599b11d16da0ff59972d05f27f4704f32df21ca16d248df94b25cf4",
        25: "1054d6771f7e1609a791ad037ec2043c870dc088da6cbbc3275c15abc54c9dfa",
        26: "00b89fe64b9a81d4a4fb7859b507bbe688e8aef5dee14015f1f9e3dfb53db64d",
        27: "395b94f97a945965429c0f9c3897897751e96f09a95fa33aa3d04e858ba4bdfd",
        37: "3e6b33928f5e4b4b5b9328e84f643f5a3756960e6cd0062c6c037d220809d470",
    },
    "codefusion-repo/luchtar-site": {1: "ce9ff2c3579c3d6a55d0fe80cadc51fd9ab9933b8bfc9fee77c43799deeca10a"},
    "codefusion-repo/commandary": {171: "e4b95c92a13c69ab89968f5c5ed946bc3e0b32b4d90932763921c3a530325c83"},
}

PROJECT = [(17, *note) for note in NOTES]
SUITES = {
    "original": (REPO, PROJECT, CASES + HOLDOUT, NEGATIVES),
    "challenge": (REPO, PROJECT, CHALLENGE, CHALLENGE_NEGATIVE),
    "cinema": ("codefusion-repo/reserva_salas_cine", CINEMA, CINEMA_CASES, CINEMA_NEGATIVE),
    "site": ("codefusion-repo/luchtar-site", SITE, SITE_CASES, SITE_NEGATIVE),
    "commandary": ("codefusion-repo/commandary", COMMANDARY, COMMANDARY_CASES, COMMANDARY_NEGATIVE),
}
