"""Follow-up from PR 289 and a separate series frozen before implementing opt-in expansion."""

from retrieval_cases import SUITES


# None means that any returned note counts as a false positive.
FOLLOW_UP = {
    "original": [
        ("¿Tener un dispositivo de confianza obliga a confirmar de nuevo en la interfaz?", 2),
        ("¿Cuál fue el p95 del simulador que recibía vídeo por lotes?", 4),
        ("¿A qué velocidad del reloj acertó el chat todas las teclas?", 5),
        ("¿Qué escenarios de recuperación quedan pendientes al cambiar de puerto?", 15),
        ("¿Qué datos no bastan para identificar el dispositivo conectado?", 22),
        ("¿Dónde se almacenan los cupones del carrito?", None),
        ("¿Se midió el consumo de batería del teléfono?", None),
        ("¿Cuánto pesa el instalador de Windows?", None),
    ],
    "cinema": [
        ("¿Qué evita que la disponibilidad por función se vuelva negativa?", 1),
        ("¿Qué información se muestra mientras elijo butacas?", 3),
        ("¿Qué pasa al pedir el ticket de otra cuenta?", 8),
        ("¿Cómo se puede sacar una copia en papel de mi reserva?", 7),
        ("¿Qué hace la cesta con los productos que dejaron de estar activos?", 9),
        ("¿Hay un cupo reservado para sillas de ruedas?", None),
        ("¿Cómo se recupera la contraseña perdida?", None),
        ("¿Qué navegador se eligió para publicar la landing?", None),
    ],
    "site": [
        ("¿Qué versión de Node pide el sitio?", 1),
        ("¿Con qué licencia se distribuyen las fuentes?", 3),
        ("¿Quién dio el visto bueno visual cuando no arrancó el navegador?", 6),
        ("¿Qué versión de TLS quedó validada al cierre?", 8),
        ("¿Cuántos ficheros coincidieron con la compilación aprobada?", 10),
        ("¿Qué se decidió sobre la captura de vídeo en Android?", None),
        ("¿Qué precio tiene el plan mensual de Netlify?", None),
        ("¿Hay soporte para leer la web en alemán?", None),
    ],
    "commandary": [
        ("¿Se puede manejar la biblioteca por consola sin abrir la interfaz gráfica?", 3),
        ("¿Qué viene inmediatamente después de aprobar el producto mínimo?", 4),
        ("¿Qué material se preparó para la prueba manual de escritorio?", 7),
        ("¿Cuántas aperturas se usan para medir el foco?", 5),
        ("¿Con qué licencia se liberó el repositorio?", 10),
        ("¿Cuál es el formato de exportación de las recetas?", None),
        ("¿Qué pasos requiere el piloto en macOS?", None),
        ("¿Cómo imprimo la confirmación de mi reserva?", None),
    ],
}

FRESH = {
    "original": [
        ("¿Se puede dar de baja un teléfono personal que ya se autorizó?", 2),
        ("¿Qué se midió entre la orden de salto y la imagen en el controlador local?", 6),
        ("¿Estaba permitido repetir una referencia después de enviar el primer gesto?", 7),
        ("¿Sigue sin responder el toque desde que se reinició el equipo?", 9),
        ("¿Se retuvo el historial al agotarse el tiempo de la reserva?", 11),
        ("¿Qué pasó al volver a conectar el cable en el puerto anterior?", 14),
        ("¿Cuántas pulsaciones se hicieron durante la partida real?", 16),
        ("¿Quién define las reglas que cambian según el escenario del juego?", 18),
        ("¿Cómo se consulta la temperatura de la batería de un móvil?", None),
        ("¿Acepta el emulador llamadas de voz?", None),
        ("¿Qué canales de audio trae la captura de pantalla?", None),
        ("¿En qué horario se reserva el estacionamiento?", None),
        ("¿Hay una política de devolución de equipos?", None),
    ],
    "cinema": [
        ("¿Una reserva cancelada sigue quitando cupos del horario?", 1),
        ("¿Se tuvo que programar algo al revisar otra vez el cálculo de disponibilidad?", 2),
        ("¿Cómo se indica que todavía no he elegido todos los lugares?", 3),
        ("¿Se probó que no se pueda reservar dos veces el mismo asiento?", 4),
        ("¿En qué se dividió la tarea de regresar a la cartelera?", 6),
        ("¿Tengo que instalar algo para imprimir el comprobante o sirve el navegador?", 7),
        ("¿Qué importes se vuelven a calcular al modificar el carrito?", 9),
        ("¿El carro de dulces escribe en la base de datos?", 10),
        ("¿Cuánto dura la publicidad previa a cada función?", None),
        ("¿Se puede imprimir la factura del proveedor?", None),
        ("¿Qué promociones hay para jubilados?", None),
        ("¿Qué cartelera se ofrece en otras ciudades?", None),
        ("¿En qué moneda cobra la pasarela de pago?", None),
    ],
    "site": [
        ("¿Se necesita un servicio de backend para servir la página?", 1),
        ("¿Qué hay que igualar en los metadatos de las dos versiones?", 2),
        ("¿Cuántos recursos vectoriales formaban parte de la identidad visual?", 3),
        ("¿Se revisaron los límites del plan gratuito antes de la vista previa?", 4),
        ("¿Se consiguió automatizar la revisión de aspecto con el navegador?", 6),
        ("¿Se pudo comprobar el nombre del servidor cuando llegó el certificado?", 8),
        ("¿Qué se hizo con el borrador después de publicar desde la rama principal?", 9),
        ("¿Se validó que la pantalla para una dirección inexistente fuera la personalizada?", 10),
        ("¿Cómo recupero las facturas de la cuenta Free?", None),
        ("¿Cuál es la política de reembolso del servidor?", None),
        ("¿Qué proveedor se usa para la traducción automática?", None),
        ("¿A qué hora se puede visitar la oficina del sitio?", None),
        ("¿Cuánto cuesta renovar la licencia de conducir?", None),
    ],
    "commandary": [
        ("¿Qué herramientas componen la primera versión para usuarios?", 1),
        ("¿Qué pasa si al abrir el acceso rápido hay más de un proyecto posible?", 2),
        ("¿Qué nombres de comando siguen siendo compatibles en la terminal?", 3),
        ("¿Hasta dónde llega el permiso del adaptador MCP local?", 4),
        ("¿Qué objetivo de velocidad tenía la búsqueda con la aplicación ya abierta?", 5),
        ("¿Se consideró aprobada la fase del prototipo web?", 6),
        ("¿Con qué volumen de recetas se iba a hacer el ensayo manual?", 7),
        ("¿Cuál de los dos repositorios quedó como referencia para seguir trabajando?", 9),
        ("¿Cómo se ajusta la velocidad del ratón en Windows?", None),
        ("¿Qué atajo captura la pantalla del teléfono?", None),
        ("¿Cómo se compra una licencia para Office?", None),
        ("¿Cuántas recetas vegetarianas hay en la biblioteca?", None),
        ("¿Qué versiones de Linux soporta el instalador?", None),
    ],
}


# Written once the search logic was fixed. Report separately from the initial fresh series.
CONFIRMATION = {
    "original": [
        ("¿Pudieron comprobar la interacción táctil después de ajustar la depuración?", 9),
        ("¿Qué duración tuvo el recorrido completo desde tocar hasta recibir la respuesta?", 17),
        ("¿Cuáles son los requisitos para llevar una tecnología a producción?", 20),
        ("¿Se interrumpe una acción cuando se pierde la observación?", 21),
        ("¿Cuántas cuentas de prueba permite la aplicación?", None),
        ("¿El teléfono se conecta a la red por datos móviles?", None),
        ("¿Quién coordina el transporte del personal?", None),
    ],
    "cinema": [
        ("¿Dónde veo cuántas butacas me quedan por seleccionar?", 3),
        ("¿Cómo volvía el usuario a la cartelera tras un error?", 6),
        ("¿Qué opciones de impresión se aceptaron para las reservas propias?", 7),
        ("¿Persiste la compra de confitería al finalizar la sesión?", 9),
        ("¿Cuántas salas tienen proyección en tres dimensiones?", None),
        ("¿El ticket da derecho a aparcamiento gratuito?", None),
        ("¿Se puede cancelar por correo electrónico?", None),
    ],
    "site": [
        ("¿Se decidió usar CSS sin frameworks?", 1),
        ("¿En qué idiomas se publica el sitio?", 2),
        ("¿Cómo se dio por revisado el diseño al fallar la automatización?", 6),
        ("¿Qué pasó con la preview al hacer el lanzamiento?", 9),
        ("¿Cuántos usuarios visitan la página al mes?", None),
        ("¿Dónde se aloja la copia de seguridad del sitio?", None),
        ("¿Se aprobó un presupuesto para publicidad?", None),
    ],
    "commandary": [
        ("¿Los cambios hechos desde el Launcher se conservan para la próxima sesión?", 2),
        ("¿Cómo se llama la versión abreviada de la CLI?", 3),
        ("¿Se permite al cliente MCP alterar el portapapeles?", 4),
        ("¿Qué se comprobó al hacer público el código?", 10),
        ("¿Se admiten comandos de voz en el buscador?", None),
        ("¿Qué versión del instalador hay para el teléfono?", None),
        ("¿La prueba incluye personas con discapacidad visual?", None),
    ],
}


def evaluation_suites():
    yield from SUITES.items()
    for series, groups in (("followup", FOLLOW_UP), ("fresh", FRESH), ("confirmation", CONFIRMATION)):
        for name, rows in groups.items():
            repo, notes, *_ = SUITES[name]
            questions = [(query, (target,)) for query, target in rows if target is not None]
            negatives = [query for query, target in rows if target is None]
            yield f"{series}-{name}", (repo, notes, questions, negatives)
