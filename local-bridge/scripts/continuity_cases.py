"""Unseen Spanish follow-ups, including close distractors on the same subject."""
from retrieval_cases import SUITES


# Current source first. The second source, if present, is required to resume the work.
CASES = {
    "original": [
        ("¿Todavía estamos limitados a emuladores si el dueño dio de alta su equipo?", (2,)),
        ("¿Qué prueba acredita el toque tras el rechazo de Android y cuál fue el bloqueo?", (9, 8)),
        ("¿Qué se conserva y qué permiso se pierde al finalizar el turno de acceso exclusivo?", (11,)),
        ("¿El éxito al volver a enchufar por USB cubre también quitar el cable a mitad del uso?", (15, 14)),
        ("¿Cuántos fotogramas respaldan la prueba física y podemos asegurar captura aislada?", (16,)),
        ("¿Qué retardo experimentó el cliente y a qué sesión real corresponde?", (17, 16)),
        ("¿Quién define las reglas de cada caso si el transporte es compartido?", (18,)),
        ("¿Hay que volver a acreditar el equipo si figura con el mismo número de bus?", (22,)),
        ("¿Qué fabricante produjo el teléfono de la prueba?", ()),
        ("¿Qué duración en minutos tenía el permiso de escritura?", ()),
        ("¿Cuánto cuesta tener el emulador activo todo el mes?", ()),
        ("¿Qué versión de Android se exigió para publicar la app?", ()),
    ],
    "cinema": [
        ("¿Por qué un asiento anulado puede volver a venderse?", (1,)),
        ("¿Cuál fue el resultado de reabrir la revisión y qué regla de cupos quedó?", (2, 1)),
        ("¿Qué verificó el navegador al pulsar de nuevo una plaza ocupada?", (4,)),
        ("¿Sigue por hacer el regreso al listado de películas después de un error?", (6,)),
        ("¿Desde qué pantalla se manda el comprobante a la impresora?", (7,)),
        ("¿Qué pasa al intentar ver la entrada de otro comprador?", (8,)),
        ("¿Se respeta el importe viejo si cambia el precio de una golosina?", (9,)),
        ("¿Qué se excluyó de la cesta y qué sí guarda la sesión?", (10, 9)),
        ("¿Cuánto tarda en abonarse una devolución al cancelar la reserva?", ()),
        ("¿Qué tipografía se usa en el ticket impreso?", ()),
        ("¿Dónde se elige la moneda del carrito?", ()),
        ("¿Hay un descuento de estudiante para las butacas del fondo?", ()),
    ],
    "site": [
        ("¿Se necesita lógica de servidor para servir el sitio?", (1,)),
        ("¿También hay que traducir los metadatos de cada página?", (2,)),
        ("¿Se compraron las fuentes del diseño o tienen licencia libre?", (3,)),
        ("¿Cómo se comprobó la capacidad del plan antes de compartir la demo?", (4,)),
        ("¿Quién dio el visto bueno estético y por qué no pudo hacerse la prueba en navegador?", (6, 5)),
        ("¿Se corrigió el problema que impedía servir ambos idiomas por conexión segura?", (8,)),
        ("¿La versión pública salió del borrador? Incluye la prueba previa.", (9, 4)),
        ("¿Cómo sabemos que el despliegue no alteró los ficheros aprobados?", (10, 9)),
        ("¿Cuántos días le quedaban al certificado antes de renovarlo?", ()),
        ("¿Qué presupuesto se pagó por el diseño?", ()),
        ("¿Quién tradujo al inglés el formulario de contacto?", ()),
        ("¿Qué cuota mensual de visitas permite el plan?", ()),
    ],
    "commandary": [
        ("¿Qué superficies de uso incluye la primera entrega?", (1,)),
        ("¿Se reutilizan los argumentos de la última invocación con el atajo?", (2,)),
        ("¿Puedo invocar la utilidad corta con la aplicación gráfica cerrada?", (3,)),
        ("¿El servidor del siguiente hito puede lanzar recetas y qué trae el producto inicial?", (4, 1)),
        ("¿Cuánto debería tardar en quedar lista la búsqueda con el programa residente?", (5,)),
        ("¿Se dio por aprobado el ensayo de cinco usuarios al arrancar la fase siguiente?", (6,)),
        ("¿Qué prueba queda en manos del PM y qué tiempos debe medir?", (7, 5)),
        ("¿Dónde debemos seguir los cambios tras la orden de mudarnos a otro repo?", (9, 8)),
        ("¿Cuánto pesaba el instalador de Windows?", ()),
        ("¿Qué porcentaje de las pruebas mide cobertura de líneas?", ()),
        ("¿En qué lenguaje está escrito el servidor local?", ()),
        ("¿Qué combinación de teclas se usa de fábrica para el atajo global?", ()),
    ],
}


def continuity_suites():
    for name, rows in CASES.items():
        repo, notes, *_ = SUITES[name]
        yield (f"continuity-{name}", (repo, notes, [(query, ids) for query, ids in rows if ids],
                                     [query for query, ids in rows if not ids]))
