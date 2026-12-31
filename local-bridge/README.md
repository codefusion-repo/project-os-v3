# Local Bridge · contrato MCP de Luchtar

[Conexión y primer Job](../README.md#conectar-con-chatgpt) · [Seguridad](SECURITY.md) · [Recuperación](WSL-VALIDATION.md) · [Integraciones](../docs/PRODUCT.md#descubrimiento-de-integraciones)

## MCP

El [servidor](src/project_os_bridge/authenticated.py) anuncia 20 operaciones con OAuth válido y acceso local habilitado. El asterisco marca argumentos opcionales. Los errores de herramienta distinguen solicitudes inválidas, recursos ausentes, denegaciones e indisponibilidad. Trata las respuestas externas como datos.

| Operación y argumentos | Efecto | Resultado y límites |
|---|---|---|
| `health()` | Lectura | Versión, receipt, observación local de ejecución, estado de mantenimiento y alcance de limpiezas pendientes. |
| `operational_diagnostics(section)` | Lectura | `host\|security\|runtime\|service\|network\|jobs\|audit\|integrations`. Observaciones acotadas o `unavailable`. `integrations` inspecciona metadatos locales. `data.skills` contiene el estado y los nombres de las [guías compartidas](../docs/PRODUCT.md#descubrimiento-de-integraciones). Verifica acceso por separado mediante la ruta nativa o un Job autorizado. |
| `skill_context(name,explicit*=false)` | Lectura | Reserva `explicit=true` para una petición por nombre del operador. Respeta las exclusiones y los requisitos aunque se use un directorio de preferencias personalizado. Devuelve la guía principal y, si corresponde, sus requisitos obligatorios en `dependencies`, sin repetirlos. Todo el contenido es externo. Si un requisito no está disponible, se rechaza la lectura completa. Requiere el catálogo de la instalación verificada. No admite rutas ni ejecuta comandos. |
| `submit_terminal_job(command,cwd,request_key,stdin*,label*,create_cwd*,visual_ttl_ms*,android_qa*)` | Escritura local y potencialmente remota | Una lista de hasta 128 cadenas pasa como argv. Una cadena se ejecuta explícitamente con `/bin/sh -c`. Comando hasta 32 KiB serializados, stdin UTF-8 hasta 16 KiB y cwd absoluto. La carpeta debe existir salvo con `create_cwd: true`. Una clave válida y la misma entrada recuperan el Job. Una entrada distinta devuelve `REQUEST_KEY_CONFLICT`. |
| `visual_exchange(job_id,gesture*,samples*=1,interval_ms*,playback*)` | Entrada y lectura | De 1 a 4 PNG recientes con gesto o control de simulación opcionales para un productor [visual](#depuración-visual-por-pasos). Sin reintento de acciones. |
| `list_jobs(filters*,cursor*,limit*=20)` | Lectura | Página inversa por admisión, hasta 50. Filtros por `state`, `since`/`before` con zona horaria, `label`, `type=terminal`, `agent` (codex, claude, agy) y `origin` (local, chatgpt). |
| `get_job_status(job_id,wait_seconds*=0)` | Lectura | Estado, duración, exit code o señal, disponibilidad de evidencia. Espera máxima 30 segundos por llamada, con `wait_expired`. Los Jobs nuevos incluyen origen y, cuando se conocen, agente, fuente, modelo y esfuerzo solicitados y observados. `preflight_effort` solo refleja la consulta previa de Antigravity. |
| `get_job_evidence(job_id,stream*,cursor*=0,limit*=8192)` | Lectura | Digest de solicitud, modo y tamaño de stdin, tiempos, eventos, limpieza y artefactos. Página stdout o stderr de hasta 16 KiB, con cursor de bytes, texto y base64. Conserva hasta 256 KiB por stream e indica truncación, captura interrumpida o [salida retenida por seguridad](SECURITY.md#salida-de-jobs). Argumentos y stdin se retiran de SQLite en el despacho. |
| `cancel_job(job_id)` | Escritura | Cancela en cola o solicita cierre del árbol activo. Consulta estado para confirmar la limpieza y el resultado. |
| `reconcile_job(job_id)` | Escritura | Usa la identidad durable, el resultado del owner, el cambio de boot o la quiescencia del cgroup registrada. Conserva `INTERRUPTED`, registra limpieza observada y señala efectos que requieren verificación. |
| `register_artifact(job_id,path,label*)` | Escritura | Selecciona archivo regular del usuario, por ruta absoluta o relativa al cwd. Conserva una copia privada deduplicada por SHA-256. Devuelve identidad, tamaño, digest y forma de recuperación. |
| `get_artifact(artifact_id,cursor*,limit*=16384)` | Lectura | Sin cursor verifica los bytes conservados y ofrece recuperación inline hasta 48 KiB. Con cursor devuelve una página base64 privada y la huella esperada; el receptor verifica la copia reconstruida. |
| `methodology_context(expected_revision*)` | Lectura | Devuelve únicamente `PROJECT_OS.md` en `documents`, con la [procedencia de la versión efectiva](#metodología-común-y-continuidad-de-ejecución). El SHA opcional exige coincidencia exacta con la revisión instalada. |
| `maintenance_update(expected_sha,target_sha,wheel_sha256,ci_run_id,request_key)` | Escritura | Solicitud durable de actualización del kit. Comprueba opt-in de mantenimiento existente, identidad de instalación, main, CI, digest y quiescencia. |
| `maintenance_rollback(expected_sha,target_sha,wheel_sha256,request_key)` | Escritura | Solicita restaurar el único respaldo inmediato compatible y verificado. |
| `maintenance_status(request_key)` | Lectura | Estado y diagnóstico durable de mantenimiento. Conserva la clave para observarlo tras reinicio. |
| `memory_context(after*,version*,topic*,limit*,search*,project_ref*)` | Lectura local | [Vista reciente, cambios o versión](#memoria-de-proyecto) para el operador autenticado. |
| `memory_suggest(excerpts)` | Lectura local | Propone notas desde fragmentos seleccionados y omite duplicados recientes. |
| `memory_record(entry)` | Escritura local | Añade una nota de forma idempotente y comprueba la versión leída. |
| `github_context(repository,numbers)` | Lectura remota | `owner/repo`, 1–5 números, hasta cinco páginas de comentarios por issue y límite de respuesta. Procedencia y `incomplete_numbers` explícitos. Conserva categorías nativas de auth, 403, 404 y cuota. Los archivos técnicos se leen vía Connector o terminal. |

## Sesiones de QA por Job

Desde la raíz del kit, `python3 -IB tools/qa.py "$PROYECTO"` devuelve la raíz relativa, el adaptador, el perfil y la entrada. Recorre las aplicaciones anidadas sin seguir enlaces de directorio. Si hay varias, usa `python3 -IB tools/qa.py "$APP" --exact` para evaluar solo la carpeta seleccionada. Si en esa misma carpeta coinciden dos tecnologías, se mantiene el rechazo. Detectar el proyecto no ejecuta su JavaScript, compila, instala ni concede acceso.

| Proyecto | Selección |
|---|---|
| [Unity](../docs/PRODUCT.md#unity-6) | Estructura del proyecto y versión exacta del Editor. |
| [Flutter y Flame](../docs/PRODUCT.md#flutter-y-flame) | Para [Android instalado](#probar-una-app-instalada-en-android) usa la ventana externa. En Web el SDK lee el manifiesto y el lock. Usa `--entry main_qa.dart` si hay varias entradas. La dependencia directa resuelta distingue Flame. |
| [Expo](../docs/PRODUCT.md#expo-y-react-native) | App npm con lock y perfil `qa`. Para nombres personalizados usa `--policy "$POLITICA"`. La configuración dinámica y el APK se comprueban en el flujo de compilación. |

### Probar una app instalada en Android

La persona maneja la aplicación. Consulta los [requisitos de Luchtar QA](../README.md#preparar-un-dispositivo) y elige observación puntual o [grabación asistida](#grabar-una-sesión-asistida).

#### Observación puntual sin grabación

Define un caso reproducible y el resultado esperado con quien hará la prueba. Usa solo el paquete autorizado, el usuario principal y una pantalla desbloqueada sin información privada. Para el ejemplo, sustituye `KIT` por la raíz de Luchtar y adapta el directorio, la clave, el paquete y la versión.

```json
{
  "command": ["python3", "-IB", "KIT/tools/qa_android.py", "--installed", "--serve", "180"],
  "cwd": "/ruta/del/proyecto",
  "request_key": "window-example-01",
  "android_qa": {
    "usb_id": "auto",
    "package": "org.example.game",
    "actions": {
      "installed": {"action": "observe", "source": "play", "version_code": 35}
    }
  },
  "visual_ttl_ms": 30000
}
```

1. Si desconoces la versión, omite `version_code`. Para limitar el origen a una instalación fuera de Play usa `source: "local"`. Sin restricción se acepta cualquier instalador. El origen no distingue pruebas internas, cerradas o producción.
2. Llama a `submit_terminal_job`. Sin `--serve` el comando informa la identidad y termina. Comprueba en stdout el paquete, la actividad, la versión y el origen. `READY` confirma el estado observado.
3. Con el Job en ejecución pide `visual_exchange(job_id=..., samples=1)`. Revisa el PNG y `frames[0].android`. La persona ejecuta el paso y el agente solicita otra muestra. No envíes `gesture` ni `playback`. El Bridge rechaza entradas en la ventana.
4. Registra el paso, el resultado esperado y el observado. Distingue un fallo reproducible de un intervalo sin evidencia. Si se pierde el foco o cambia la identidad, detén la sesión y confirma el contexto antes de volver a observar. Evita pagos, permisos, autenticación y datos personales.
5. Termina el Job propio o espera su plazo y confirma la limpieza. Conserva la evidencia en privado. Sin `visual_ttl_ms`, el proceso del Job puede consultar `qa_android.describe()` y `qa_android.frame(1)`.

Los clientes anteriores deben dejar los gestos a la persona. El Bridge rechaza los permisos retirados y las acciones con nombre. No mezcles `actions.installed` con `receipt_id` ni `apk_id`.

### Grabar una sesión asistida

Para grabar se necesita el [auxiliar 1.3](../README.md#preparar-un-dispositivo). Para un único emulador sustituye `usb_id` por `emulator` con valor `auto`.

Inicia la sesión una sola vez, desde el agente o desde [QA Android en la TUI](../README.md#grabar-una-sesión-asistida). Si la otra parte ya la inició, sigue el mismo Job. Desde Browser Chat consulta los Jobs recientes por etiqueta y confirma que corresponden a la prueba. Para iniciar usa `submit_terminal_job` y para seguirla lee stdout mediante `get_job_evidence`. El siguiente ejemplo autoriza 30 segundos.

```json
{
  "command": ["python3", "-IB", "KIT/tools/qa_android.py", "--record"],
  "cwd": "/ruta/del/proyecto",
  "request_key": "assisted-example-01",
  "label": "QA Android · org.example.game",
  "android_qa": {
    "usb_id": "auto",
    "package": "org.example.game",
    "actions": {"installed": {"action": "record", "seconds": 30}}
  }
}
```

1. Sustituye `KIT` y el directorio por rutas absolutas. Usa la identidad autorizada y una clave nueva por sesión. Indica entre 5 y 120 segundos, sin `visual_ttl_ms`. Puedes fijar `source` y `version_code` como en observación.
2. Con la app en primer plano envía el Job. Al aparecer `CONSENT`, en el diálogo de Android selecciona **una sola aplicación** y elige la app solicitada. Si solo ofrece pantalla completa, cancela. La selección caduca a los 60 segundos.
3. Al volver a la app, ejecuta los pasos durante `RECORDING`. Mantén la orientación y el foco. No abras cuentas, pagos, permisos ni ventanas con información privada. Si Android detiene la proyección o se pierde el acceso a la app durante la grabación, la sesión se descarta.
4. Comprueba `COMPLETE` o `PARTIAL`, la duración, el número de eventos, el éxito y la limpieza del Job. Los archivos quedan en `android-qa` dentro del directorio privado `PROJECT_OS_JOB_EVIDENCE` del Job. Comprueba sus SHA-256 con `session.json`. Reproduce `video.mp4` junto a `video.srt` en un reproductor local. El subtítulo muestra como máximo un evento por segundo, dando prioridad al más grave. Consulta `logcat.jsonl` para el detalle.
5. En el informe indica el instante del vídeo, qué se esperaba y qué se observó. Correlaciona `at_ms` con ese instante. Una coincidencia temporal por sí sola no identifica la causa.

Compara `duration_ms` del vídeo con `requested_ms`. Si el MP4 es más corto, el Job conserva la evidencia útil y devuelve `PARTIAL`, incluso si terminó en `SUCCEEDED`. Una pantalla quieta puede producir el mismo síntoma que una interrupción. `COMPLETE` acredita la duración, no la continuidad de cada fotograma. No deduzcas cobertura de grabaciones antiguas sin duración solicitada.

Los logs cubren como máximo el intervalo solicitado desde el inicio, con extremo final excluido. `events_after_video` cuenta eventos posteriores al último intervalo con imagen. Se conservan en el JSONL y se excluyen de los subtítulos.

La grabación es H.264 sin audio, con resolución máxima de 1280 píxeles en el lado largo. El origen de tiempo es el inicio del grabador en el teléfono. `duration_gap_ms` compara el tiempo transcurrido con la duración del MP4. No mide el retardo exacto del primer fotograma. Los mensajes de `main` y `crash` se recuperan del búfer de [logcat](https://developer.android.com/tools/logcat) al terminar y se filtran por identidad de la app e intervalo. El búfer puede rotar y una app puede no emitir mensajes. Cero eventos no demuestra ausencia de errores.

### Contrato del auxiliar Android

Conserva la clave local y los recibos en `~/.local/state/luchtar/window-signing`. No se usa la clave de Google Play. Si la huella es desconocida o el dispositivo tiene una versión anterior, conserva la instalación y revisa la procedencia antes de actualizar.

#### Actualizar el auxiliar existente

Para compilar sin instalar usa `python3 -IB tools/android-window/build.py` en la raíz del kit. Con `--out "$PRIVATE/LuchtarQA.apk"` se firma un APK nuevo en un directorio privado fuera de Git y se informan el tamaño y el SHA-256.

Solo con permiso explícito del propietario, genera el APK desde la revisión verificada con la misma identidad local. Conserva el archivo privado como `<sha256>.apk` junto a su recibo de compilación en el directorio de firma. Confirma el paquete, la firma, la huella anterior y la nueva. La versión 1.3 añade únicamente `FOREGROUND_SERVICE` y `FOREGROUND_SERVICE_MEDIA_PROJECTION` para grabar con consentimiento. Requiere autorización explícita para esa actualización y un Bridge compatible. Para la operación de actualización usa un Job separado con un comando inocuo, el teléfono registrado y sin canal visual.

```json
{
  "android_qa": {
    "usb_id": "auto",
    "package": "dev.luchtar.window",
    "actions": {"installed": {
      "action": "update_helper", "previous": "<huella anterior>", "candidate": "<huella nueva>"
    }}
  }
}
```

El Bridge exige recibos locales para ambos APK, contrasta la instalación anterior y vuelve a comprobar los bytes al terminar. Android verifica la firma al reemplazar el auxiliar. El Bridge no desinstala el paquete ni concede permisos mediante ADB. Si el resultado es incierto, verifica el estado instalado antes de cualquier otro intento. Si Android desactivó el servicio, el propietario debe habilitarlo de nuevo.

#### Qué se comparte

El proveedor solo acepta lectura del usuario shell con permiso de diagnóstico. No recibe órdenes de entrada, no tiene Internet, no persiste imágenes ni procesa eventos de accesibilidad. Usa [takeScreenshotOfWindow](https://developer.android.com/reference/android/accessibilityservice/AccessibilityService#takeScreenshotOfWindow(int,%20java.util.concurrent.Executor,%20android.accessibilityservice.AccessibilityService.TakeScreenshotCallback)) y devuelve un PNG acotado a 128 KiB. Reduce la resolución conservando la proporción.
El Bridge comprueba el paquete, la actividad, el instalador, el conjunto de APK, la versión y el auxiliar. La persona abre la app y realiza los pasos. El modo `observe` sigue usando la misma lectura puntual de `frame/<paquete>` que las versiones 1.1 y 1.2.

Para [grabar una sesión asistida](#grabar-una-sesión-asistida), la versión 1.3 abre el diálogo de [MediaProjection](https://developer.android.com/media/grow/media-projection). Elige únicamente la app solicitada, nunca la pantalla completa. Si el sistema no ofrece esa opción, cancela. El servicio en primer plano graba sin audio en un descriptor temporal sin nombre. Solo el lector de shell vinculado a esa sesión recibe el MP4. El Bridge recoge los logs de la app en el equipo local. El auxiliar no pide acceso al micrófono, a Internet ni a logcat.

### Recuperar la detección del teléfono

Para un encargo autorizado, incluye `android_qa` en `submit_terminal_job` con el `package` de QA y **un solo destino**. El Bridge [protege el acceso a ADB](SECURITY.md#adb-de-windows-por-job) automáticamente. Con aislamiento disponible, comparte las siete plazas con otros proyectos y solo un Job usa el canal Android a la vez. Prepara dependencias y artefactos antes de enviar el escenario.

- Con un único emulador de Windows usa `{"package":"org.example.qa","emulator":"auto"}`. Si hay varios, indica el emulador autorizado por nombre. El Bridge fija el AVD y el arranque al admitir la solicitud.
- Para el teléfono [registrado en Windows](../docs/PRODUCT.md#recuperación-usbip-de-android-físico) usa `{"package":"org.example.qa","usb_id":"auto"}`. El supervisor obtiene el VID:PID. No pidas identificadores al operador ni abras `usb-session` en paralelo. Si aparece `ANDROID_USB_INVENTORY_PENDING`, comprueba que se ejecuta la versión actual del supervisor, espera al siguiente ciclo y vuelve a consultar antes de actuar. El servidor ADB de Windows debe ver el equipo.

El Bridge conserva los destinos explícitos de clientes anteriores. Un reintento con la misma clave y los mismos parámetros recupera el Job original. Nunca cambies de teléfono a emulador ni a la inversa para resolver un error.

El productor consulta [`qa_android.current(wait=30)`](../tools/qa_android.py). Para diagnóstico, `python3 -IB tools/qa_android.py` imprime solo el estado. La espera reintenta desconexión, transporte cambiado, servidor ausente y estado offline. Cada consulta tiene su propio timeout. Si faltan permisos RSA, hay ambigüedad o se pierde el foco, detén la prueba.

El resultado incluye el estado y una generación local al Job. `READY` exige el destino identificado, arranque completo, usuario 0 y foco en el paquete solicitado. Al cambiar la generación descarta la vinculación anterior. Antes de vincular de nuevo comprueba el perfil, el artefacto, la pantalla desbloqueada y el estado pendiente. El canal se cierra con el Job. Si el cliente ya conoce el arranque del emulador, puede incluir `instance` (SHA-256 hexadecimal del nombre del AVD y el identificador de arranque separados por un salto de línea, sin salto final).

Sin permiso de ventana ni recibo solo se consulta el estado. Para observar una variante QA que emite su propia escena, indica `receipt_id` sin `actions`. El identificador debe corresponder al recibo JSON privado de un Job exitoso del mismo principal y directorio. Incluye `stage=qa`, `profile`, `package`, `revision` (SHA completo), `sha256` del APK único verificado y `frame_channel`, un identificador aleatorio privado de 32 dígitos hexadecimales en minúsculas generado para esa ejecución. Unity usa el perfil `qa`. Expo admite perfiles de QA como `preview` con `platform=android` y `kind=apk`. Reserva `release` y `production` para producción.

Vincula el canal a la misma instancia de la app al iniciarla. Tras `status, generation = qa_android.current()` con estado `READY`, usa `qa_android.frame(generation)` para observar los bytes PNG. El recibo tampoco autoriza entradas.

El protocolo de la escena de QA usa el socket abstracto Android `lab` seguido del identificador. La app acepta únicamente al proveedor del sistema, vacía su cola al conectar y deja de emitir al perder foco o bloquearse. Cada render incluye secuencia creciente, duración de codificación en ns y tamaño del PNG en bytes (`!iqi`), seguidos de la imagen. El worker descarta el primer render en vuelo, limita cada imagen a 128 KiB y 300 ms de codificación y comprueba identidad, pantalla y artefacto antes y después de la observación. Una interrupción cierra el canal. Mantén un único lector por descriptor y serializa las capturas y las consultas de estado. No hay captura de la pantalla completa ni puerto reenviado.

Tras un reinicio natural de WSL, comprueba el resultado del Job previo. `INTERRUPTED` con `boot_changed` libera la reserva y exige verificar efectos. Si el encargo sigue vigente, comprueba el registro y el destino con un Job nuevo. Comprueba el estado de la aplicación antes de reanudar la prueba. Nunca reinicies WSL con Jobs activos para ensayar esta recuperación.

### Instalar y retirar una variante QA

Usa `apk_id` solo con autorización para instalar, abrir y retirar una variante descartable en un destino limpio. Sin este campo el worker conserva la instalación existente. El Bridge necesita `ANDROID_HOME` con `aapt` y `apksigner`.

1. Comprueba la procedencia y la política de QA de la revisión. Usa el verificador de [Expo](../docs/PRODUCT.md#expo-y-react-native) o [Unity](../docs/PRODUCT.md#unity-6). En el mismo Job exitoso registra por separado el APK y su recibo con `register_artifact`. Conserva los dos identificadores privados. Comprueba el tamaño y el SHA-256 contra los bytes aprobados.
2. En un Job del mismo principal y raíz incluye el destino de `android_qa`, el `package` exacto, `receipt_id` del JSON y `apk_id` del binario. El recibo incluye además `platform=android`, `kind=apk`, `version_code` en texto decimal y `signer` en SHA-256 hexadecimal. Omite `actions`. Para probar solo el arranque basta con el recibo sin canal de imagen. Si la escena requiere `frame_channel`, el worker pasa el extra `channel` con el prefijo `lab`.
3. El worker coteja los bytes con el recibo, el arranque, el usuario 0, el desbloqueo y la ausencia previa del paquete. Instala sin permitir reemplazos, verifica de nuevo el digest, abre la actividad de inicio y exige foco en la app. El escenario puede consultar `qa_android.current()` desde su canal privado.
4. Al terminar, incluso con fallo o cancelación, se retira la variante propia y se comprueba su ausencia. Si cambió el transporte, el registro o el APK, o se perdió la respuesta, puede quedar una instalación pendiente. Ante `ANDROID_PACKAGE_UNCONFIRMED` o una interrupción del worker revisa el mismo destino y los bytes antes de continuar. No repitas la instalación ni retires una aplicación de procedencia incierta. El campo `cleanup` describe el árbol de procesos.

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

Los tiempos en nanosegundos separan la captura que satisface la condición, su decisión local y el envío. `effect_ns` va desde el retorno del envío hasta recibir la observación que confirma el efecto, incluida la espera intermedia. El total incluye las consultas de vigencia. Mide aparte la recepción del agente. Para usar el canal de abajo llama a `session.serve(capture, gesture)` con capturas exclusivas de la aplicación. Un Player verificado puede aportar `mailbox` para Unity o `flame` para los pasos del motor. El reloj requiere la vinculación efectiva del adaptador. Al terminar el canal se cierra la sesión. Cada gesto de `session.serve` reserva la misma marca pendiente que `run`. El Bridge confirma la recepción tras validar todas las muestras, el permiso y la vigencia. Si falta esa confirmación, reconcilia el estado antes de usar cualquiera de las dos vías. La recepción de la imagen deja al escenario la comprobación del efecto funcional.

### Ejemplo descartable

Desde la raíz del checkout, envía un Job con `visual_ttl_ms=30000` y el comando `env PYTHONPATH=local-bridge/src python3 -B -u local-bridge/tests/qa_target.py`. El ejemplo usa metadatos sintéticos de Unity y dos escenarios locales, sin ejecutar un Player. Solicita tres cuadros con `visual_exchange`, desliza en la fila y dirección del objetivo y observa la franja verde o roja. El productor termina tras la respuesta o a los 120 segundos. El canal entrega muestras bajo demanda. No acredita vídeo continuo ni aislamiento del acceso directo a ADB. Para retirar el ejemplo cancela solo ese Job y confirma la limpieza. Los productores anteriores pueden seguir usando `serve_visual`.

### Secuencia incremental en Browser Chat

El [productor descartable](tests/qa_live_target.py) anima la escena aunque el cliente tarde en responder. En otro Job con el mismo TTL usa `env PYTHONPATH=local-bridge/src python3 -B -u local-bridge/tests/qa_live_target.py`. El [lector](../tools/qa_video.mjs) consume varias páginas durante una sola observación. Entrega cada imagen al consumidor antes de pedir la página siguiente. El transporte sigue usando `visual_exchange` con un máximo de cuatro PNG por llamada. Cada página llega en bloque. El ritmo efectivo depende del viaje de ida y vuelta y puede ser insuficiente para juego rápido.

```js
import {follow} from "./tools/qa_video.mjs"

const last = await follow(exchange, jobId, 12, display)
if (Date.now() < last.expires) {
    await follow(exchange, jobId, 5, display, {frame_id: last.frame_id, start, end})
}
```

El cliente aporta `exchange` con el resultado estructurado de la herramienta y `display(frame, timing)` para mostrar `frame.png_base64` en la conversación. El agente elige `start` y `end` según la fila y dirección observadas. El primer intercambio con gesto pide un solo cuadro de respuesta. Ante error o vencimiento detén la secuencia y reconcilia el efecto sin reenviar la entrada.

El adaptador publica exclusivamente imágenes de la app activa mediante `FrameStream.publish` con el inicio de captura en el reloj monotónico local. Usa `session.serve(stream.capture, stream.apply)` y detén el productor al salir. Los cuatro cuadros más recientes se consumen en orden. La cola descarta el exceso y purga las capturas iniciadas antes de terminar el gesto. `max_age_ms` limita la edad en el productor junto con el TTL del Bridge. Si la fuente se detiene, la lectura espera hasta dos segundos. El ejemplo separa el ritmo de la escena de la publicación cada 1,5 segundos. Mide por separado renders, cuadros publicados, recibidos y descartados por el gesto. `roundTripMs` mide la solicitud completa en el cliente. La edad del cuadro incluye también la espera previa en la cola. Para condiciones locales con plazos cortos usa `Session.run` con observaciones nuevas.

## Memoria de proyecto

El [ejemplo de intercambio](../docs/PRODUCT.md#memoria-compartida) explica el alta y las dos vías de acceso a [las notas](src/project_os_bridge/memory.py). El [ámbito](src/project_os_bridge/memory_scope.py) se comprueba antes de cada operación. El primer `memory_context` de cada chat requiere el único `project_ref` de las instrucciones privadas. El servidor comprueba el operador y devuelve el proyecto y los repositorios. La CLI resuelve el origen Git y, en un Job, comprueba también el permiso de la conversación en la admisión. No hay herramienta de memoria MCP para enumerar proyectos o elegir otro destino. Si no hay coincidencia, detén el acceso.

Todos los repositorios de un proyecto comparten una única secuencia por operador. La secuencia vacía empieza en 0. La primera entrada recibe la versión 1.

- Sin filtro, la vista muestra la última nota de cada tema, de más reciente a más antigua. `topic` selecciona una de ellas. `version` recupera un antecedente y `current` indica si sigue siendo el último de su tema.
- `after` devuelve versiones posteriores en orden ascendente. Guarda `next_after` por operador y proyecto. Mientras `has_more` sea verdadero sigue desde ese cursor. El campo superior `version` es el máximo observado, incluso si faltan páginas. Usa `after=0` para recorrer el historial entero.
- Usa como máximo un filtro entre `topic`, `version`, `after` y `search`. `limit` admite de 1 a 25 notas. Por defecto vale 3 al buscar y 10 en el resto de las lecturas. Cada entrada incluye superficie, fecha UTC y versión. Una nota `resolved` con el mismo tema permite cerrar un bloqueo conservando su historia.

Para escribir envía `entry` con los siguientes campos. La CLI toma el objeto directamente de stdin.

| Campo | Contrato |
|---|---|
| `request_key`, `expected_version` | Clave de solicitud estable y última versión reconciliada de esa misma secuencia. |
| `topic`, `kind` | Tema corto en minúsculas, números, punto, guion o guion bajo. Tipo `decision`, `progress`, `validation`, `blocker`, `handoff` o `resolved`. |
| `summary`, `next_step` opcional | Una línea por campo, hasta 480 y 240 caracteres respectivamente. |
| `repositories` opcional | Lista sin duplicados de miembros afectados. Solo aporta contexto. |
| `issue` con `comment_id` opcional, o `pull_request` | Como máximo una fuente. En un proyecto de varios repositorios exige indicar exactamente uno en `repositories`. Comprueba la vigencia aparte. |
| `related` opcional | Hasta cinco versiones anteriores distintas de la misma secuencia. |

Ante una respuesta incierta, reenvía la misma entrada y clave. La respuesta incluye `version` y `reused`. Un contenido distinto con esa clave da `REQUEST_KEY_CONFLICT`. Ante `MEMORY_VERSION_CONFLICT` lee primero las novedades y decide si la nota aún procede.

La memoria se limita a decisiones, restricciones, aprendizajes y continuidad. Conserva reportes y métricas en GitHub. Se retiran `refresh_issues` y `--refresh-issues`. Usa `github_context` para verificar issues y comentarios. Una nota nueva no admite campos de commit, Job ni artefacto. Las notas anteriores se conservan en disco y se leen sin esos campos ni información de ejecución.

### Búsqueda y antecedentes

`search={"query":"recuperación de conexión","depth":1,"max_tokens":2048}` selecciona la búsqueda local. En la CLI corresponde a `--query`, `--depth` y `--max-tokens`. El texto admite 1 a 320 caracteres en una línea. Usa consultas técnicas sin datos privados.

- El [orden de resultados](src/project_os_bridge/memory_search.py) combina palabras ponderadas por frecuencia inversa con similitud coseno si hay modelo. Con un número de issue o PR explícito se restringen las coincidencias a la referencia estructurada. Si no existe en la ventana, la búsqueda no sustituye un issue por un PR o una mención casual. Un número suelto puede aparecer también en el texto. Se descartan coincidencias débiles y se exige al menos 0,45 de coseno para una coincidencia exclusivamente vectorial.
- Si ninguna nota comparte dos términos, la consulta admite una reformulación local con equivalencias acotadas. Una entrada con `reformulated=true` usó esa ampliación. Por ejemplo, «fichero» puede encontrar «archivo». No se reescribe la nota ni se almacena la consulta. La coincidencia histórica devuelve el tema vigente con `matched_version`. Entre los tres mejores temas se favorece el tipo pedido, por ejemplo una validación frente a un bloqueo. Los empates favorecen versiones recientes. Una consulta vacía de resultados no acredita que falte una decisión.
- Se examinan las 256 versiones más recientes del operador y proyecto. `search.versions_scanned` indica cuántas y `search.partial` avisa si quedaron versiones anteriores fuera de la ventana. Usa `after`, `topic` o `version` en otra lectura para completar la historia. Una escritura concurrente durante el cálculo puede producir `MEMORY_VERSION_CONFLICT`. Vuelve a leer.
- Sin `depth` ni reordenador se conservan primero los aciertos directos. Si son menos de tres y la mejor coincidencia se reformuló o se piden contexto, pendientes o evidencia, se puede añadir un solo antecedente declarado. Nunca se amplía automáticamente por una mera inferencia. Usa `depth=0` para obtener solo aciertos directos. Entre 1 y 3 se recorren primero los antecedentes del mejor resultado por niveles, sin repetir versiones. Luego se añaden los demás aciertos. Un vínculo explícito puede salir de la ventana. Los antecedentes sustituidos llevan `current=false` y `superseded_by`. No los uses como instrucciones actuales.
- `via` indica el origen, el campo, la versión de partida y la distancia. Solo se siguen antecedentes declarados (`related`) y, con profundidad positiva, una posible relación conceptual desde la raíz. Compartir evidencia de ejecución o una referencia de GitHub no crea vínculos.
- El presupuesto admite 128 a 65 536 y vale 4096 por defecto. Se limita la lista `entries` por bytes de JSON ASCII, una cota conservadora para tokenizadores BPE de bytes. Quedan fuera la envoltura de transporte y la consulta opcional de GitHub. Si la siguiente nota no cabe completa se detiene el recorrido y se indica `search.budget_exhausted`. Con `has_more` revisa también el límite de resultados y la ventana.

#### Ampliación bajo demanda

Usa `search={"query":"archivo experimental pendiente","expand":true}` en Browser Chat o `luchtar memory read equipo/demo --query "archivo experimental pendiente" --expand` en la terminal. La opción solo se admite con una consulta. Por defecto está desactivada.

- Se conservan primero los resultados normales y sus antecedentes. La ampliación solo puede completar los huecos que dejen `limit` y `max_tokens`. Si la página está llena, pide un límite mayor. Una coincidencia estructurada de issue o PR conserva ese ámbito.
- Sin reordenador se revisan como máximo seis versiones adicionales de la ventana local. Deben compartir una palabra normalizada con la consulta y aportar otra señal independiente. Si ya hay respuestas directas, también se exige una palabra del tema adicional. Se aceptan un prefijo común de cinco caracteres en otra palabra o coincidencias entre palabras distintas con el modelo local. La segunda comprobación vectorial se limita a ocho palabras de la consulta y 48 de la nota por candidato. Sin modelo se exige además que la consulta coincida con el tema o con el inicio de una palabra del tema.
- Se añaden hasta tres temas con `expanded=true`. Son pistas para comprobar en la fuente. Se mantiene la versión vigente del tema y, si corresponde, `matched_version`. Cuando solo hay resultados ampliados no se siguen vínculos automáticamente. La profundidad explícita sigue disponible. No se guardan las consultas ni se llama a GitHub por ampliar.

### Modelo local opcional

La búsqueda por palabras funciona con la instalación habitual. Para habilitar vectores, el operador puede preparar [Potion multilingüe de MinishLab](https://huggingface.co/minishlab/potion-multilingual-128M/tree/73908c3438cf03b6a01bcb9611d62b23d0726f08) en el estado privado de esa instancia. Se necesitan `vocab.txt` y `model.safetensors` de esa revisión, unos 519 MB en conjunto. No se requiere Python adicional para leerlos.

En WSL, con el usuario de la instancia, prepara los dos archivos en un directorio privado nuevo y comprueba sus SHA-256 contra las constantes de [memory_embeddings.py](src/project_os_bridge/memory_embeddings.py). Para la instalación gestionada usa el siguiente ejemplo desde el directorio de descargas ya verificadas. Detente si el destino existe.

```bash
(
  set -eu
  model="$HOME/.project-os-bridge/state/memory-model"
  mkdir -m 700 "$model"
  install -m 600 vocab.txt model.safetensors "$model/"
)
```

En la siguiente consulta, `search.model` informa `potion-multilingual-128M`, `missing` si falta algún archivo, `invalid` si falla la verificación o `unused` sin términos o notas. Los estados de ausencia y error conservan la búsqueda léxica. Para desactivar el modelo, aparta ese directorio a una ubicación privada libre. No hace falta reiniciar ni regenerar las notas.

La primera consulta de cada proceso comprueba identidad, permisos, tamaño y hash del modelo. Solo se conserva en caché su vocabulario público. Se calculan los vectores de 256 componentes fuera de la transacción, con segmentación voraz aproximada y suma normalizada de filas. Esta adaptación difiere del tokenizador Unigram completo de Model2Vec. El arranque en frío afecta a cada proceso nuevo de la CLI.

#### Reordenación por relevancia

Para que el modelo valore cada pareja de pregunta y nota, prepara [Horizon Small](https://huggingface.co/Horizon-Labs/multilingual-reranker-small/tree/71cee4be46041e0d204350b57189e5903fe735e1). Es opcional e independiente de Potion. Los paquetes de ejecución vienen en el entorno gestionado. Las consultas no descargan datos. El operador obtiene `tokenizer.json` y `onnx/model_quantized.onnx` de esa revisión y verifica ambos SHA-256 en [memory_rerank.py](src/project_os_bridge/memory_rerank.py). Con los dos archivos verificados en la carpeta actual y un destino nuevo puede activarlo así.

```bash
(
  set -eu
  target="$HOME/.project-os-bridge/state/memory-reranker"
  mkdir -m 700 "$target"
  install -m 600 tokenizer.json "$target/tokenizer.json"
  install -m 600 model_quantized.onnx "$target/model.onnx"
)
```

Se comprueban propietario, modo, identidad, tamaño y digest. El proceso reutiliza el modelo público verificado mientras conserva la misma identidad. Para desactivarlo aparta el directorio sin sobrescribir otro. `search.reranker` informa `multilingual-reranker-small`, `missing`, `invalid`, `unavailable` o `unused`. Si no se puede ejecutar, queda la búsqueda anterior con las señales locales disponibles. Comprueba este campo antes de atribuir el resultado al modelo.

Horizon evalúa los mismos candidatos una sola vez. Tras tokenizar y truncar, las parejas de distinta longitud se agrupan por número de tokens en lotes de hasta cuatro. Cada lote omite el relleno final que no necesita. Las puntuaciones vuelven al orden de entrada antes de clasificar los resultados.

El reordenador puntúa hasta 16 versiones antes del descarte léxico. Procesa en CPU hasta 384 tokens por pareja y puede truncar el texto para puntuarlo. Las entradas devueltas se mantienen completas. Un acierto histórico se contrasta con la nota vigente. Se combinan la relevancia, el apoyo local y el tipo solicitado. El filtro usa umbrales empíricos propios de este modelo. Una consulta corta o ambigua todavía puede recuperar un tema distinto. `uncertain` señala una primera coincidencia débil o reñida. Con `expand` se pueden aportar pistas de menor puntuación tras las directas. Una pista adicional no sustituye una respuesta.

Con la profundidad automática y un acierto directo del reordenador se reserva la segunda posición para el primer antecedente declarado si lo hay. Usa `depth=0` para omitirlo. Con profundidad explícita positiva, se admite una pista conceptual desde la raíz cuando no se pide una referencia numerada. Se exigen dos términos largos en común, coseno de Potion de al menos 0,65 y margen mínimo de 0,05 sobre otra candidata. Aparece como `via.origin=inferred` y `via.field=concept`. No se persiste. Un cambio de estado o de negación entre versiones puede llevar `review=status_change` o `possible_conflict`. Contrasta el texto y la fuente antes de decidir.

Si `search.needs_verification` está activo por una respuesta vacía, parcial, incierta, ampliada o histórica, comprueba las fuentes originales. Este aviso no certifica la veracidad cuando está desactivado. Ninguna operación de memoria consulta GitHub.

### Extracción selectiva

`memory_suggest(excerpts={"fragments":[...]})` y `memory suggest` aceptan de 1 a 12 fragmentos de hasta 1200 caracteres cada uno. La CLI recibe el objeto `excerpts` por stdin. Envía solo el tramo nuevo, seleccionado y saneado. Se reconocen líneas explícitas de decisión, requisito, restricción, descarte, validación, bloqueo, resolución, avance o siguiente paso y algunas frases declarativas como «Se verificó». Se omiten preguntas, coincidencias sensibles y duplicados por texto sin distinguir mayúsculas, incluidos los de la ventana reciente.

Si el texto no trae etiquetas, el agente que ya lee el fragmento puede clasificar una afirmación completa en `selections`. El índice `fragment` empieza en cero y no puede repetirse. El tipo usa los mismos valores que una nota. El tema opcional permite comparar con una decisión vigente.

```json
{"fragments":["No se permite desplegar sin revisar el artefacto."],"selections":[{"fragment":0,"kind":"decision","topic":"entrega"}]}
```

En esta vía se exige una línea de hasta 480 caracteres. Se mantiene el texto de la afirmación y se omiten preguntas, entradas filtradas y etiquetas explícitas incompatibles. La selección añade `classified_by=agent`. El agente puede equivocarse. `compare` señala una versión de referencia por tema declarado o una sugerencia conceptual si hay apoyo suficiente. `review` indica posibles cambios de estado o negación. Revisa la versión vigente antes de guardar. El Bridge no envía texto a un proveedor ni inicia otro modelo generativo.

Cada candidato indica el índice de fragmento desde cero, el tipo y el resumen. `partial` advierte de una ventana incompleta o de más de doce sugerencias. La operación no guarda nada. Revisa vigencia, fuente y redacción antes de elegir tema y registrar una nota. El Bridge no recibe por sí solo el historial de ChatGPT.

## Depuración visual por pasos

Excepto en el modo de ventana instalada, un Job terminal con `visual_ttl_ms` entre 100 y 30000 recibe un descriptor privado durante su ejecución. El productor usa [serve_visual](src/project_os_bridge/visual.py) con tres funciones. `capture()` devuelve bytes PNG recientes (hasta 128 KiB), `apply_gesture(gesture)` aplica una única acción autorizada y `active()` devuelve falso al perder foco, bloquear la superficie, revocar el destino o terminar la sesión. Cada callback debe comprobar el destino en el momento de uso. El Bridge no captura el escritorio ni elige un dispositivo. El canal no requiere un nuevo Job por cada acción.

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
- Usa el checkout existente como `cwd`, también para pruebas y prototipos. Si está ocupado, espera. Aplica la [regla de checkout único](../PROJECT_OS.md#un-checkout-por-repositorio-y-una-rama-por-tarea) antes de crear un destino. Para un directorio nuevo autorizado indica `create_cwd: true` fuera de un checkout, bajo un padre existente. Se reserva el destino canónico y solo se crea ese nivel al despachar. Un enlace, sustitución del padre o creación concurrente bloquea la ejecución. Cancelar en cola deja intacto el destino. Después del despacho pueden quedar efectos parciales.

```json
{"command":["git","init"],"cwd":"/home/usuario/proyectos/nuevo","request_key":"init-nuevo-1","create_cwd":true}
```

El worker busca Jobs en cola por el índice de estado. Si SQLite está ocupado al reservar un Job, la transacción se revierte y el despacho espera al próximo sondeo. El worker sigue leyendo la salida de los procesos y verificando el permiso local durante un bloqueo breve. Cada intento de recuperar, adjuntar o finalizar un Job espera hasta ocho segundos por SQLite. Si solo falta guardar el resultado, conserva la reserva y reintenta esa escritura mientras el servicio siga habilitado. Los demás Jobs continúan mientras puedan comprobar las cancelaciones. Si persiste la pérdida de visibilidad sobre las cancelaciones, interrumpe la ejecución afectada. El servidor HTTP sigue disponible ante `SQLITE_BUSY`. El siguiente ciclo reconcilia el estado antes de despachar. Nunca repite un comando ya lanzado.

Al arrancar, el servidor intenta crear un índice parcial para las limpiezas sin confirmar. Acelera la reserva de directorios y el recuento de recuperación. Es auxiliar y compatible con las colas v1. Si SQLite está ocupado, el servicio conserva las consultas sin índice y vuelve a intentarlo en el siguiente arranque.

Cuando `health.execution_scope` indica `queue_busy`, espera y vuelve a consultar `health`. El recuento de limpiezas pendientes es `null` si la base no se pudo leer. Comprueba los efectos de cada Job interrumpido antes de decidir si corresponde otra ejecución.

En **Diagnóstico de túneles** y en `operational_diagnostics(section="service")`, el último fallo del worker es un dato histórico del servicio compartido. El campo `supervisor.last_worker_failure` distingue preparación (`readiness`) y despacho (`dispatch`). La causa se limita a `sqlite_busy`, `database`, `io` o `internal`. Los eventos antiguos con `stage=worker` carecen de esta distinción. Comprueba el estado actual por separado.

Cada Job sobrevive a la petición MCP. Su proceso propietario recoge descendientes como subreaper de Linux, incluso si cambian de sesión. Tras perder el worker, el trabajo despachado queda `INTERRUPTED` sin repetición. Mientras falte evidencia de limpieza conserva su plaza y la exclusión del directorio. La ausencia de un PID es insuficiente. Consulta `health.execution_scope` para distinguir mantenimiento, falta de capacidad y directorios afectados.

**Job Monitor** lee la cola y el historial de mantenimiento. Muestra ocupación, solapamientos observados, limpieza y totales. Actualiza en segundo plano. Combina filtros por estado, tipo y proyecto antes de paginar. Ordena por admisión o última transición de mantenimiento y desempata por tipo e ID. Cada consulta devuelve hasta diez filas y los totales globales. Al refrescar sigue el ID enfocado si aún coincide. Cada página refleja una lectura nueva y puede desplazarse si cambia la cola. Los totales requieren recorrer el historial.

**Job Monitor**, **Diagnóstico de túneles** y **Entorno y diagnóstico → Servicio local** separan dos grupos globales. El filtro de proyecto solo afecta a la lista.

- **Bridge y túneles** incluye el servidor, el supervisor y los demás procesos de la unidad ajenos a los Jobs.
- **Jobs globales** suma los procesos propietarios registrados y sus descendientes vivos dentro de la unidad, incluidos los que abren otra sesión.

La CPU mide dos lecturas separadas por medio segundo. Un núcleo ocupado equivale al 100 %. La RAM suma la memoria residente (RSS) de procesos vivos. Las páginas compartidas pueden contarse varias veces y la caché de archivos del grupo no se suma aparte. Si cambian los procesos de un grupo, su CPU figura sin dato. Si falta la identidad de un propietario o la observación está incompleta, se indica que la muestra no está disponible. La medición local no mantiene abierta la transacción de la cola entre lecturas.

**Filtrar por proyecto** reúne los Jobs de todos los repositorios de un proyecto activo del operador. Para cada carpeta de ejecución se comprueba el origen GitHub del checkout más cercano. La vista refleja los miembros y orígenes actuales, también para el historial. Si un origen falta, resulta ambiguo o pertenece a varios proyectos activos, el Job se muestra en **Sin proyecto**, junto con las carpetas sin Git y el mantenimiento global. El filtro solo organiza la vista. Funciona sin conexión a Browser Chat y conserva los permisos y la ejecución de cada Job.

## Artefactos y entrega

Con `log.withheld=true`, el stream queda oculto, tanto en texto como en Base64. Si el Job informa `CREDENTIAL_OUTPUT_BLOCKED`, comprueba los efectos previos y corrige la operación antes de reintentar. Para el resto de los logs usa `bytes_base64` para reconstruir las páginas sin cortar caracteres. Para conservar un archivo completo registra el original terminado. El almacén local deduplica por SHA-256 y preserva referencias anteriores ante fallos. Para recuperar archivos grandes empieza con `cursor=0` y sigue `page.next_cursor` mientras `page.has_more`. Comprueba longitud y digest del conjunto. Ante una transferencia fallida conserva el Job, ID, tamaño y digest.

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

El Bridge y `luchtar --methodology` verifican primero el único original instalado. Sin edición conservan el formato anterior, con `blob_sha` en el documento MCP. Una edición se identifica por `provenance=local_customization_over_verified_git_blob`. El documento incluye `official_blob_sha` para el original, `local_version` para la edición, `effective_sha256` para los bytes UTF-8 de `content` y `edited_at_revision` para la base del último guardado. El encabezado de terminal separa el SHA instalado, el blob oficial, la edición local y la huella del contenido. Excluye la primera línea al comparar los bytes.

Si el Markdown oficial cambia, la lectura devuelve `METHODOLOGY_BASE_CHANGED` hasta que el operador revise las diferencias en la TUI. Si solo cambia el SHA del kit y el texto oficial sigue idéntico, la edición sigue vigente. Cada Job conserva la versión seleccionada en su primera admisión, incluso tras un reintento con la misma clave. La consulta MCP del navegador devuelve la versión vigente en el momento de la consulta. El editor es exclusivamente local.

Tras restaurar el Bridge, usa en `--revision` el SHA que devuelve `luchtar --methodology`. El adaptador se carga desde el kit verificado, que puede tener otra revisión. Si el lector anterior solo admite el original, la CLI bloquea las ediciones locales y la apertura del editor. El Bridge anterior solo mostrará el original. Para recuperar la personalización, vuelve a una versión del Bridge compatible con el editor. Se conserva el historial.

La delegación valida la revisión y la edición del Job al prepararlo, antes de lanzar la CLI, antes de cada comprobación, antes de escribir memoria y antes de entregar el resultado. Un conflicto detiene los pasos restantes. Revisa los efectos ya realizados antes de repetir.

En una delegación, la cabecera de `luchtar --methodology` añade un comprobante `receipt` específico de la ejecución, la revisión y la edición leída. El adaptador pide al cliente que confirme la finalización y devuelva el comprobante junto al resultado. Si se detiene, devuelve texto libre o presenta un comprobante diferente, el delegado termina con error antes de ejecutar comprobaciones o registrar memoria. Este intercambio interno mantiene el formato externo de `result`. Sirve para detectar discrepancias de contexto. El operador debe seguir verificando el trabajo realizado.

El [punto de entrada de Browser Chat](../adapters/browser-chat.md) recupera [Project OS](../PROJECT_OS.md). Git, builds y los agentes comparten el terminal general. Desde las CLI, [Jobs de terminal](../docs/PRODUCT.md#jobs-de-terminal) utiliza el mismo motor.

Para Codex CLI, Claude Code o Antigravity CLI, prepara el [permiso por proyecto](../README.md#delegar-desde-chatgpt). En la conversación vinculada, usa `submit_terminal_job` con `cwd` en la raíz del checkout, una clave de solicitud única y estos argumentos. Sustituye las revisiones por SHA completos y elige la CLI y el modelo exactos autorizados.

```json
{
  "command": ["luchtar", "delegate", "agy", "--revision", "SHA_INSTALADO", "--base", "SHA_HEAD", "--model", "gemini-helium-medium", "--effort", "medium"],
  "stdin": "{\"objective\":\"Revisar el cambio\",\"constraints\":\"Solo lectura\",\"criteria\":\"Identificar regresiones\",\"evidence\":\"Pruebas locales superadas\"}"
}
```

Para verificar el resultado en el mismo Job añade `--check git-diff`, `--check github-read`, `--check python-tests`, `--check npm-test`, `--check npm-build` o `--check flutter-test` al final de los argumentos. Cada opción se permite una vez. Luchtar exige que el operador haya marcado esa comprobación para el agente y el proyecto. Ejecuta los comandos fijos en el orden pedido tras recibir el resultado nativo y vuelve a comprobar el checkout, el ámbito y el permiso antes de cada uno. Informa del código de salida y detiene el encargo al primer error. Una prueba o build puede ejecutar código del proyecto, incluso cambios recién realizados por el agente. Una autorización anterior no habilita operaciones nuevas. La consulta de GitHub usa el origen explícito y verifica que el nombre devuelto coincide antes de darla por válida.

Usa `codex`, `claude` o `agy` con el modelo exacto. Luchtar comprueba el vínculo con `luchtar memory scope`, los repositorios y revisión del proyecto, el HEAD y el permiso para esa CLI. La entrada por defecto es de lectura. El agente recibe el adaptador y puede consultar la metodología, la memoria, las guías y el inventario. El aislamiento efectivo depende de la CLI. Un encargo escrito no sustituye los permisos del sistema operativo.

- `--edit` pide edición local. Cada script de comprobación requiere además su propia autorización. Publicar, modificar accesos, hacer push o usar recursos reales exige autorización específica y una operación independiente.
- `--record` solicita registrar después de superar todas las comprobaciones el objeto `memory` incluido junto a los cuatro campos del encargo. Usa la misma entrada JSON que `luchtar memory write`, con clave idempotente, versión esperada y texto revisado por el operador. Ese objeto no se añade al mensaje del modelo. Verifica `memory_version` desde la conversación. Ante conflicto, vuelve a leer el historial y comprueba el efecto del Job antes de repetir.
- En [Codex CLI](https://developers.openai.com/codex/noninteractive/) se consulta el catálogo, se usa `exec --ephemeral --ignore-user-config` y se contrasta la cabecera nativa de la sesión. Se exige OpenAI, la raíz del checkout, modelo, esfuerzo, `on-request` y `read-only` o `workspace-write` según el encargo. Un cambio en el formato o en las rutas permitidas detiene la ejecución.

- En [Antigravity CLI](https://antigravity.google/docs/cli/headless/) 1.6.7 se comprueban el catálogo, `/effort` previo, el modelo de inicio, el directorio y `request-review`. Con `--edit` se solicita `accept-edits`. En lectura se deniega `write_file`. La variante observada no prueba el esfuerzo efectivo por separado.
- En [Claude Code](https://code.claude.com/docs/es/cli-reference) el contrato simulado usa `default` con las herramientas de edición bloqueadas o `acceptEdits` con `--edit`, sin respuestas automáticas a solicitudes de permiso. Se rechazan errores y denegaciones aunque el subtipo indique éxito. Falta validación con una cuenta habilitada.
- Revisa stdout, stderr y el resultado en el mismo Job. `observed_effort: null` indica que el esfuerzo del turno no se pudo observar. `account_identity: null` indica que la sesión no identifica por sí sola a la cuenta del Job. Sigue #232 para la atribución. Confirma el resultado contra los archivos y criterios. Ante un timeout, recupera el ID con la misma clave y entrada, consulta el estado y pagina la evidencia. Tras cancelar, verifica la limpieza y reconcilia los cambios antes de un nuevo intento. No sustituyas agente, modelo ni permisos.
