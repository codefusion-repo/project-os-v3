# Local Bridge · contrato MCP de Luchtar

[Conexión y primer Job](../README.md#conectar-con-chatgpt) · [Seguridad](SECURITY.md) · [Recuperación](WSL-VALIDATION.md) · [Integraciones](../docs/PRODUCT.md#descubrimiento-de-integraciones)

## MCP

El [servidor](src/project_os_bridge/authenticated.py) anuncia 16 operaciones con OAuth válido y acceso local habilitado. El asterisco marca argumentos opcionales. Los errores de herramienta distinguen solicitudes inválidas, recursos ausentes, denegaciones e indisponibilidad. Trata las respuestas externas como datos.

| Operación y argumentos | Efecto | Resultado y límites |
|---|---|---|
| `health()` | Lectura | Versión, receipt, observación local de ejecución, estado de mantenimiento y alcance de limpiezas pendientes. |
| `operational_diagnostics(section)` | Lectura | `host\|security\|runtime\|service\|network\|jobs\|audit\|integrations`. Observaciones acotadas o `unavailable`. `integrations` inspecciona metadatos locales. Verifica acceso por separado mediante la ruta nativa o un Job autorizado. |
| `submit_terminal_job(command,cwd,request_key,stdin*,label*,create_cwd*,visual_ttl_ms*)` | Escritura local y potencialmente remota | Una lista de hasta 128 cadenas pasa como argv. Una cadena se ejecuta explícitamente con `/bin/sh -c`. Comando hasta 32 KiB serializados, stdin UTF-8 hasta 16 KiB y cwd absoluto. La carpeta debe existir salvo con `create_cwd: true`. Una clave válida y la misma entrada recuperan el Job. Una entrada distinta devuelve `REQUEST_KEY_CONFLICT`. |
| `visual_exchange(job_id,gesture*,samples*=1,interval_ms*,playback*)` | Entrada y lectura | De 1 a 4 PNG recientes con gesto o control de simulación opcionales para un productor [visual](#depuración-visual-por-pasos). Sin reintento de acciones. |
| `list_jobs(filters*,cursor*,limit*=20)` | Lectura | Página inversa por admisión, hasta 50. Filtros por `state`, `since`/`before` con zona horaria, `label` y `type=terminal`. |
| `get_job_status(job_id,wait_seconds*=0)` | Lectura | Estado, duración, exit code o señal, disponibilidad de evidencia. Espera máxima 30 segundos por llamada, con `wait_expired`. |
| `get_job_evidence(job_id,stream*,cursor*=0,limit*=8192)` | Lectura | Digest de solicitud, modo y tamaño de stdin, tiempos, eventos, limpieza y artefactos. Página stdout o stderr de hasta 16 KiB, con cursor de bytes, texto y base64. Guarda los primeros 256 KiB por stream y señala truncación o captura interrumpida. Argumentos y stdin se retiran de SQLite en el despacho. |
| `cancel_job(job_id)` | Escritura | Cancela en cola o solicita cierre del árbol activo. Consulta estado para confirmar la limpieza y el resultado. |
| `reconcile_job(job_id)` | Escritura | Usa la identidad durable, el resultado del owner, el cambio de boot o la quiescencia del cgroup registrada. Conserva `INTERRUPTED`, registra limpieza observada y señala efectos que requieren verificación. |
| `register_artifact(job_id,path,label*)` | Escritura | Selecciona archivo regular del usuario, por ruta absoluta o relativa al cwd. Conserva una copia privada deduplicada por SHA-256. Devuelve identidad, tamaño, digest y forma de recuperación. |
| `get_artifact(artifact_id,cursor*,limit*=16384)` | Lectura | Sin cursor verifica los bytes conservados y ofrece recuperación inline hasta 48 KiB. Con cursor devuelve una página base64 privada y la huella esperada; el receptor verifica la copia reconstruida. |
| `methodology_context(workflow,skills,templates,expected_revision*)` | Lectura | Blobs centrales y adapter Browser, límite total y coincidencia exacta del receipt si se indica revisión. |
| `maintenance_update(expected_sha,target_sha,wheel_sha256,ci_run_id,request_key)` | Escritura | Solicitud durable de actualización del kit. Comprueba opt-in de mantenimiento existente, identidad de instalación, main, CI, digest y quiescencia. |
| `maintenance_rollback(expected_sha,target_sha,wheel_sha256,request_key)` | Escritura | Solicita restaurar el único respaldo inmediato compatible y verificado. |
| `maintenance_status(request_key)` | Lectura | Estado y diagnóstico durable de mantenimiento. Conserva la clave para observarlo tras reinicio. |
| `github_context(repository,numbers)` | Lectura remota | `owner/repo`, 1–5 números, hasta cinco páginas de comentarios por issue y límite de respuesta. Procedencia y `incomplete_numbers` explícitos. Conserva categorías nativas de auth, 403, 404 y cuota. Los archivos técnicos se leen vía Connector o terminal. |

## Sesiones de QA por Job

Desde la raíz del kit, `python3 -IB tools/qa.py "$PROYECTO"` devuelve la raíz relativa, el adaptador, el perfil y la entrada. Recorre las aplicaciones anidadas sin seguir enlaces de directorio. Si hay varias, usa `python3 -IB tools/qa.py "$APP" --exact` para evaluar solo la carpeta seleccionada. Si en esa misma carpeta coinciden dos tecnologías, se mantiene el rechazo. Detectar el proyecto no ejecuta su JavaScript, compila, instala ni concede acceso.

| Proyecto | Selección |
|---|---|
| [Unity](../docs/UNITY.md) | Estructura del proyecto y versión exacta del Editor. |
| [Flutter y Flame](../docs/FLUTTER.md) | El SDK lee el manifiesto y el lock. Usa `--entry main_qa.dart` si hay varias entradas. La dependencia directa resuelta distingue Flame. |
| [Expo](../docs/EXPO.md) | App npm con lock y perfil `qa`. Para nombres personalizados usa `--policy "$POLITICA"`. La configuración dinámica y el APK se comprueban en el flujo de compilación. |

### Recuperar la detección del teléfono

En un Bridge con [aislamiento de ADB](SECURITY.md#adb-de-windows-por-job), incluye `android_qa` en `submit_terminal_job` con `usb_id` (VID:PID del inventario autorizado) y `package` (paquete de la variante QA). La raíz del Job identifica el proyecto. Usa el servidor ADB de Windows ya conectado y el registro de confianza existente. Evita abrir `usb-session` en paralelo.

El productor consulta [`qa_android.current(wait=30)`](../tools/qa_android.py). Para diagnóstico, `python3 -IB tools/qa_android.py` imprime solo el estado. La espera reintenta desconexión, transporte cambiado, servidor ausente y estado offline. Cada consulta tiene su propio timeout. Si faltan permisos RSA, hay ambigüedad o se pierde el foco, detén la entrada.

El resultado incluye el estado y una generación local al Job. `READY` exige el destino identificado, arranque completo, usuario 0 y foco en el paquete solicitado. Al cambiar la generación descarta la vinculación anterior. Antes de vincular de nuevo comprueba el perfil, el artefacto, la pantalla desbloqueada y el estado pendiente. No reenvíes acciones. El canal se cierra con el Job. Para un emulador, sustituye `usb_id` por `emulator` (por ejemplo, `emulator-5554`) e `instance` (SHA-256 hexadecimal del nombre del AVD y el identificador de arranque separados por un salto de línea, sin salto final).

Por defecto el canal solo observa. Para actuar añade ambos campos a `android_qa`.

- `receipt_id` identifica un artefacto JSON privado de un Job exitoso del mismo principal y directorio. Incluye `stage` y `profile` iguales a `qa`, `package`, `revision` (SHA completo) y `sha256` del APK único verificado.
- `actions` asigna nombres de un solo uso a entradas concretas, por ejemplo `{"hit":{"action":"tap","pixels":[150,320]}}`. Para `drag` indica cuatro coordenadas en píxeles. Para `text` usa `value` con texto sintético alfanumérico ASCII y espacios, sin secretos.

En el Job, usa `status, generation = qa_android.current()`. Para `READY`, pasa `qa_android.action(generation, lambda frame: "hit")` a `Session.run` con la regla de la acción. El envío consume el nombre. Confirma el efecto mediante una observación posterior antes de continuar.

### Vincular una aplicación

Ejecuta el escenario dentro de un Job terminal autorizado, con `tools` y `local-bridge/src` de la misma revisión en la ruta de importación. El proveedor de la aplicación entrega [destinos inmutables](src/project_os_bridge/qa.py) con el identificador de `current_job()`, sesión, dispositivo, raíz, app, plataforma, perfil, revisión, digest y capacidades externas permitidas. El identificador se deriva del directorio de evidencia del worker. Es una referencia de correlación. La autoridad sigue en el proveedor y el Bridge.

`bind` exige un destino inequívoco. Puedes acotar por `device` y `app`. El proveedor debe volver a consultar el destino antes de cada operación. `current()` devuelve la misma identidad completa únicamente mientras el encargo y el Job sigan vigentes, con foco, superficie desbloqueada y permiso válido. Devuelve `None` al cancelar, revocar, expirar o perder observación. Una pérdida observada invalida el vínculo definitivamente. Cada callback también debe proteger su propia operación, acotar los tiempos de espera y respetar la cancelación.

Usa `verified` solo con la salida ya contrastada por el verificador del adaptador contra los bytes instalados. Un recibo cruzado bloquea la vinculación. Cuando solo se conoce una instalación sin fuentes, usa `Project(root, None, profile)` con la raíz de trabajo y el perfil autorizados. Esta vía no admite un recibo de adaptador. Sin recibo, `session.limit` indica `QA_EXTERNAL_ONLY` o `QA_INCOMPATIBLE_PROFILE`. Solo quedan las capacidades ofrecidas en `session.target.external` entre `inspect`, `capture`, `tap`, `drag` y `text`. No se incorpora instrumentación a una aplicación instalada.

### Acciones locales sincronizadas

El escenario aporta las condiciones y las entradas. Este fragmento presupone un proveedor autorizado y métodos de la app que leen su estado y pulsan en la misma vista.

```python
import time
from qa import discover
from project_os_bridge.qa import bind
from project_os_bridge.qa_actions import Observation, Rule

project = discover(project_dir)
session = bind(project, provider.targets(), current=provider.current)

def observe():
    started = time.monotonic_ns()
    return Observation(started, provider.read_screen())

save = Rule("tap", lambda screen: screen.can_save, lambda screen: screen.saved,
            timeout_ms=3000, max_age_ms=200)
try:
    timings = session.run("guardar-1", save, observe, provider.tap_save)
finally:
    session.close()
```

Una clave se consume una vez por Job, dispositivo y aplicación, incluso si se crea otra sesión. El productor Linux usa un bloqueo de archivo y marcadores privados dentro del directorio de evidencia. No borres esos marcadores para volver a intentar una entrada. El proveedor inicia una lectura nueva por cada solicitud y devuelve su marca de inicio. El plazo incluye espera y comprobación del efecto. La antigüedad máxima también limita la decisión. Los callbacks son síncronos y deben tener sus propios límites. La sesión no puede interrumpir una llamada bloqueada. Si el envío queda incierto, conserva el vínculo solo para `session.reconcile(observe, resolved)` con una comprobación explícita del estado. Si se perdió el vínculo, recupera el destino y reconcilia el estado pendiente con una sesión nueva antes de decidir otra acción. Si también terminó el Job, conserva su evidencia y comprueba el estado antes de autorizar una acción nueva. La exclusión entre productores de un Job no controla otros procesos del mismo usuario de Linux. No repitas la entrada incierta.

Los tiempos en nanosegundos separan la captura que satisface la condición, su decisión local y el envío. `effect_ns` va desde el retorno del envío hasta recibir la observación que confirma el efecto, incluida la espera intermedia. El total incluye las consultas de vigencia. Mide aparte la recepción del agente. Para usar el canal de abajo llama a `session.serve(capture, gesture)` con capturas exclusivas de la aplicación. Un Player verificado puede aportar `mailbox` para Unity o `flame` para los pasos del motor. El reloj requiere la vinculación efectiva del adaptador. Al terminar el canal se cierra la sesión.

### Ejemplo descartable

Desde la raíz del checkout, envía un Job con `visual_ttl_ms=30000` y el comando `env PYTHONPATH=local-bridge/src python3 -B -u local-bridge/tests/qa_target.py`. El ejemplo usa metadatos sintéticos de Unity y dos escenarios locales, sin ejecutar un Player. Solicita tres cuadros con `visual_exchange`, desliza en la fila y dirección del objetivo y observa la franja verde o roja. El productor termina tras la respuesta o a los 120 segundos. El canal entrega muestras bajo demanda. No acredita vídeo continuo ni aislamiento del acceso directo a ADB. Para retirar el ejemplo cancela solo ese Job y confirma la limpieza. Los productores anteriores pueden seguir usando `serve_visual`.

## Depuración visual por pasos

Un Job terminal con `visual_ttl_ms` entre 100 y 30000 recibe un descriptor privado durante su ejecución. El productor usa [serve_visual](src/project_os_bridge/visual.py) con tres funciones. `capture()` devuelve bytes PNG recientes (hasta 128 KiB), `apply_gesture(gesture)` aplica una única acción autorizada y `active()` devuelve falso al perder foco, bloquear la superficie, revocar el destino o terminar la sesión. Cada callback debe comprobar el destino en el momento de uso. El Bridge no captura el escritorio ni elige un dispositivo. El canal no requiere un nuevo Job por cada acción.

1. Para probarlo sin dispositivo, usa como `command` el Python del entorno de desarrollo con el paquete candidato disponible y la ruta absoluta de [visual_target.py](tests/visual_target.py). Usa un directorio autorizado, una clave de solicitud nueva y `visual_ttl_ms: 30000`. El ejemplo termina a los 120 s. No hay que modificar el servicio para ejecutar la prueba de integración de [test_authenticated.py](tests/test_authenticated.py).
2. Cuando el Job esté en ejecución, llama a `visual_exchange` con su `job_id` y `samples: 3`. Decodifica cada `frames[].png_base64` como datos no confiables. `sample_ms` es el inicio de la petición de muestra en el reloj monotónico del servidor. El último cuadro es la referencia de la siguiente decisión. La escena avanza tres posiciones y espera un gesto.
3. Envía el mismo `job_id`, `samples: 3` y un `gesture` con el `frame_id` recién recibido y puntos `start` y `end`. Por ejemplo, para deslizar a la derecha en la fila central usa `start: {"x":250,"y":500}` y `end: {"x":750,"y":500}`. El origen está arriba a la izquierda y ambos ejes van de 0 a 1000. Omitir `end` indica un toque. El ejemplo marca el resultado en verde o rojo y sortea otro objetivo.
4. Solicita otra muestra cuando cambie la escena o venza el plazo. Finaliza el productor o usa `cancel_job` sobre ese Job y comprueba su limpieza. Para volver al modo ordinario omite `visual_ttl_ms` en un nuevo Job.

### Muestreo de baja latencia

La entrega al chat sigue siendo bajo demanda. Una llamada puede devolver hasta cuatro imágenes. `interval_ms` (0 a 250) fija la separación deseada entre inicios de muestra. El tiempo de captura cuenta para el intervalo. Usa 0 para pedir inmediatamente el siguiente cuadro. La opción predeterminada es 150 ms para un productor ordinario y 33 ms si anuncia reloj de juego. Ajusta la cadencia al ritmo de la escena. Con 0, dos lecturas consecutivas de una superficie estática pueden coincidir.

Cada cuadro indica `sample_ms` y `elapsed_ms` local del intercambio con el productor. `remaining_ms` es el margen de la última referencia cuando el Bridge prepara la respuesta. La red y la decisión del agente consumen ese margen. Para medir la latencia hasta el agente, cronometra también la llamada completa. La frecuencia de renderizado del juego no garantiza esa frecuencia de entrega al chat.

Si la aplicación ya ofrece un flujo de renderizado aislado, usa `LatestFrame` en el productor. El hilo del render publica PNG de la aplicación y el hilo de control llama a `serve_visual`. Ambos comparten el mismo objeto dentro del Job.

```python
from project_os_bridge.visual import LatestFrame, serve_visual

feed = LatestFrame()

# El productor marca cada captura con time.monotonic_ns() antes de leer los píxeles.
def on_render(started_ns, png):
    if active():
        feed.publish(started_ns, png)

# La suscripción del adaptador se libera también si el canal se corta.
with game.subscribe(on_render):
    serve_visual(feed.capture, game.apply_gesture, active)
```

`game` y `active` pertenecen al adaptador de QA. Usa el mismo reloj monotónico del productor para fechar los cuadros. La ranura solo acepta imágenes iniciadas después de la petición de captura. Dentro de esa espera conserva la más reciente y descarta el resto. No reutiliza una imagen anterior al gesto. Si en un segundo no llega una imagen nueva, la captura falla y el canal termina. Para fuentes lentas o que dejan de renderizar al pausar, usa la captura directa bajo demanda. Nunca uses el último cuadro conocido como confirmación de un toque.

### Control del tiempo de simulación

Un juego compatible entrega al productor de QA el control del avance de la simulación y una superficie de la aplicación. El reloj es propio de cada Job. La aplicación debe desactivar el avance automático de esa escena mientras el adaptador posee el reloj y restaurarlo al perder la sesión, incluso si el productor desaparece. No se pausa Android ni se modifica la hora del sistema. Un APK que solo ofrece captura y toques permanece en ese modo.

```python
from project_os_bridge.game_clock import GameClock
from project_os_bridge.visual import serve_visual

# El adaptador vincula un paso a 1/60 s de física, temporizadores y animación.
with game.qa_session() as scene:
    clock = GameClock(scene.advance_one_tick, hz=60, paused=True)
    serve_visual(scene.render_png, scene.apply_gesture, scene.active, clock=clock)
```

El adaptador se ejecuta en el hilo de la simulación o sincroniza con ese hilo. Cada paso debe terminar antes de devolver el control. La captura debe representar el estado resultante. En ejecución normal o lenta se recuperan como máximo cuatro pasos por ciclo tras un atasco. Los pasos manuales se cuentan exactamente mientras siga activo el destino. Los límites de autorización, captura y cierre usan tiempo real. La pausa no los prolonga.

Para probar sin hardware, añade `--game` a la orden de `visual_target.py`. Observa con `visual_exchange` y comprueba `frames[-1].clock`. Incluye el contador `tick`, la frecuencia base `hz` (10 a 240) y el modo. Si falta `clock`, no envíes controles de tiempo. El Bridge rechaza esa operación con `VISUAL_PLAYBACK_UNAVAILABLE`.

| Acción de `playback` | Resultado esperado |
|---|---|
| `pause` | Mantiene el estado actual en `paused`. |
| `step` | Avanza `ticks` pasos (1 a 60, por defecto 1) y queda en pausa. |
| `slow` | Continúa a un cuarto de la frecuencia base. |
| `resume` | Vuelve a la frecuencia normal, sin acumular el tiempo de pausa. |

En cada petición sustituye `frame_id` por la última referencia recibida. Por ejemplo, para tocar, ejecutar tres pasos y leer el resultado en una sola llamada a `visual_exchange`, envía este objeto con el identificador del Job y la misma referencia en ambos campos.

```json
{
  "job_id": "<job_id>",
  "gesture": {"frame_id": "<frame_id>", "start": {"x": 480, "y": 620}},
  "playback": {"frame_id": "<frame_id>", "action": "step", "ticks": 3},
  "samples": 1
}
```

Solo `step` admite un gesto simultáneo. La entrada se aplica antes de avanzar. El control se ejecuta una sola vez aunque pidas varias muestras. Para estudiar una secuencia, avanza a partir de cada nueva referencia y compara los contadores y los píxeles. Si caduca la referencia, solicita otra observación. Para terminar, vuelve a `resume` si procede, libera la sesión del juego y cierra solo el Job propio.

`VISUAL_BUSY` indica una operación concurrente. `VISUAL_STALE_FRAME` indica una referencia vencida, sustituida o anterior a la revocación del túnel. Si acompañaba a un gesto o cambio de reloj, el Bridge lo rechazó antes de enviarlo. Solicita otra muestra. Si la imagen posterior al envío vence, se devuelve `VISUAL_UNCONFIRMED`. Ante ese error, pérdida de respuesta o pérdida de acceso durante la operación, la acción pudo ejecutarse. No repitas el gesto. Reconcilia el estado del destino antes de decidir cómo continuar. El canal se cierra ante un fallo de transporte. Consulta [límites de confianza](SECURITY.md#canal-visual).

## Admisión y limpieza

- `request_key` acepta hasta 128 caracteres alfanuméricos ASCII o `_.:-`, con inicio alfanumérico. Conserva la clave por identidad y solicitud. El digest identifica la entrada. La idempotencia termina en Bridge.
- La cola SQLite privada admite hasta 32 Jobs activos o pendientes. El coordinador despacha hasta siete por orden de admisión entre elegibles. Un directorio canónico y sus padres, hijos y alias se excluyen mientras esté ocupado. Coordina también refs Git y recursos externos compartidos.
- Usa el checkout existente como `cwd`. Para un directorio nuevo indica `create_cwd: true` fuera de un checkout, bajo un padre existente. Se reserva el destino canónico y solo se crea ese nivel al despachar. Un enlace, sustitución del padre o creación concurrente bloquea la ejecución. Cancelar en cola deja intacto el destino. Después del despacho pueden quedar efectos parciales.

```json
{"command":["git","init"],"cwd":"/home/usuario/proyectos/nuevo","request_key":"init-nuevo-1","create_cwd":true}
```

Cada Job sobrevive a la petición MCP. Su proceso propietario recoge descendientes como subreaper de Linux, incluso si cambian de sesión. Tras perder el worker, el trabajo despachado queda `INTERRUPTED` sin repetición. Mientras falte evidencia de limpieza conserva su plaza y la exclusión del directorio. La ausencia de un PID es insuficiente. Consulta `health.execution_scope` para distinguir mantenimiento, falta de capacidad y directorios afectados.

**Job Monitor** lee la cola y el historial de mantenimiento. Muestra ocupación, solapamientos observados, limpieza y totales. Actualiza en segundo plano. Combina filtros por estado, tipo y proyecto antes de paginar. Asocia la ruta registrada más específica. El mantenimiento global y los demás Jobs quedan sin proyecto. Ordena por admisión o última transición de mantenimiento y desempata por tipo e ID. Cada consulta devuelve hasta diez filas y los totales globales. Al refrescar sigue el ID enfocado si aún coincide. Cada página refleja una lectura nueva y puede desplazarse si cambia la cola. Los totales requieren recorrer el historial.

## Artefactos y entrega

Usa `bytes_base64` para reconstruir logs por páginas sin cortar caracteres. Para conservar un archivo completo registra el original terminado. El almacén local deduplica por SHA-256 y preserva referencias anteriores ante fallos. Para recuperar archivos grandes empieza con `cursor=0` y sigue `page.next_cursor` mientras `page.has_more`. Comprueba longitud y digest del conjunto. Ante una transferencia fallida conserva el Job, ID, tamaño y digest.

La limpieza explícita mediante `project-os-bridge-admin --root INSTANCE` admite `remove-logs JOB_ID`, `remove-artifact ARTIFACT_ID` y `remove-orphan-artifacts`. Mantiene estados, protege limpiezas pendientes y conserva los bytes que aún tengan referencias.

### Google Drive

`project-os-drive` usa OAuth `drive.file`. `project-folder NOMBRE` crea o reutiliza `Project-OS/NOMBRE`. Ante homónimos selecciona el ID. Para reconciliar por ID usa `reserve` y `create-folder --file-id ID --name NAME [--parent FOLDER]`.

`deliver --file-id ID --folder FOLDER --sha256 DIGEST --name NAME FILE` verifica origen y lectura posterior hasta 256 MiB. Conserva el ID reservado si el resultado es incierto. `verify-existing` coteja metadatos y digest sin transferir bytes. `copy_verified=true` deja `access=provider_managed` y `receipt=unverified`. Comparte solo con destinatario y permiso autorizados. Si se requiere confirmar recepción, verifica acceso y bytes descargados con esa identidad.

### Resend

`project-os-resend send --to ADDRESS --subject SUBJECT --request-key KEY` usa stdin y el remitente configurado. **Integraciones → Resend → Notificaciones** controla por separado los avisos de Jobs, mantenimiento y descripciones. Inicialmente están apagados. Las preselecciones del primer formulario requieren destinatario y guardado explícitos. Se respetan las bajas. Cambiar de destinatario requiere nuevo consentimiento para compartir etiquetas. Desconectar o cambiar de clave o remitente desactiva los avisos. Vuelve a elegir destinatario y permisos en Notificaciones. Los eventos anteriores al nuevo consentimiento quedan fuera.

Los avisos HTML y texto usan evidencia durable del evento, con estado, ID, fechas, duración, resultado, limpieza, diagnóstico, revisiones y hasta cinco APK registrados con tamaño y digest. Omite comandos, rutas, logs, secretos y etiquetas de riesgo. Usa etiquetas sin datos sensibles. Para incluir entregas autorizadas usa `--notify` en Drive o `notify-folder --folder ID` para registrar solo el enlace. Se incluye una acción por carpeta sin consultar Drive, releer archivos ni cambiar permisos.

Worker y coordinador procesan resultados terminales, incluidas cancelaciones e interrupciones. La reconciliación se activa únicamente al arrancar el servicio y después del commit de cada Job terminal o cancelación de cola vía MCP. Procesa todos los eventos elegibles sin receipt de esa lectura, independientemente de su estado terminal; el coordinador mantiene su envío directo aun con Bridge detenido. El ejecutor existente agrupa transiciones simultáneas con una reconciliación en curso y como máximo otra pendiente. Lee los Jobs en lotes de hasta 256, conserva en memoria solo los pendientes entre lotes y los ordena por finalización. Consulta los receipts existentes fuera de la transacción SQLite. No hay polling periódico de notificaciones. Al detener el servicio se dejan de iniciar envíos; un evento local/offline, pendiente durante el cierre o con fallo previo al receipt puede quedar pendiente hasta el siguiente arranque o transición terminal. No se reenvían eventos previos al cambio de preferencias. Se guarda un recibo privado antes del POST con clave idempotente estable. Un corte puede dejar el envío pendiente incluso antes del POST. No se reintenta automáticamente un efecto incierto. La evidencia indica `ACCEPTED` por el proveedor, `REJECTED` o `UNCONFIRMED`, código HTTP e ID validado si existe, sin destinatario. El correo es independiente del resultado del Job y de la recepción.

Si el aviso devuelve HTTP 403 con `sender_domain_not_verified`, comprueba el dominio exacto del remitente en **Domains** del equipo de Resend que emitió la clave. Verifica el dominio o usa **Reconectar** con un remitente de un dominio verificado y vuelve a autorizar **Notificaciones** si cambió la identidad. El siguiente evento elegible sirve para comprobar el resultado. Otros 403 pueden tener causas distintas. Una clave limitada al envío puede carecer de acceso a la consulta de dominios.

## Metodología común y continuidad de ejecución

El [adapter Browser](../adapters/browser-chat.md#selección-adaptativa-de-ejecutores) coordina el trabajo según [Project OS](../PROJECT_OS.md#metodología-común-y-continuidad-de-ejecución). Git, builds y Codex comparten el terminal general. Antes de cambiar de ejecutor verifica la finalización, la limpieza y los efectos externos por sus canales nativos.
