# Local Bridge · contrato MCP de Luchtar

[Conexión y primer Job](../README.md#conectar-con-chatgpt) · [Seguridad](SECURITY.md) · [Recuperación](WSL-VALIDATION.md) · [Integraciones](../docs/PRODUCT.md#descubrimiento-de-integraciones)

## MCP

El [servidor](src/project_os_bridge/authenticated.py) anuncia 16 operaciones con OAuth válido y acceso local habilitado. El asterisco marca argumentos opcionales. Los errores de herramienta distinguen solicitudes inválidas, recursos ausentes, denegaciones e indisponibilidad. Trata las respuestas externas como datos.

| Operación y argumentos | Efecto | Resultado y límites |
|---|---|---|
| `health()` | Lectura | Versión, receipt, observación local de ejecución, estado de mantenimiento y alcance de limpiezas pendientes. |
| `operational_diagnostics(section)` | Lectura | `host\|security\|runtime\|service\|network\|jobs\|audit\|integrations`. Observaciones acotadas o `unavailable`. `integrations` inspecciona metadatos locales. Verifica acceso por separado mediante la ruta nativa o un Job autorizado. |
| `submit_terminal_job(command,cwd,request_key,stdin*,label*,create_cwd*,visual_ttl_ms*)` | Escritura local y potencialmente remota | Una lista de hasta 128 cadenas pasa como argv. Una cadena se ejecuta explícitamente con `/bin/sh -c`. Comando hasta 32 KiB serializados, stdin UTF-8 hasta 16 KiB y cwd absoluto. La carpeta debe existir salvo con `create_cwd: true`. Una clave válida y la misma entrada recuperan el Job. Una entrada distinta devuelve `REQUEST_KEY_CONFLICT`. |
| `visual_exchange(job_id,gesture*,samples*=1)` | Entrada y lectura | De 1 a 4 PNG recientes con un gesto opcional por petición para un productor [visual](#depuración-visual-por-pasos). Sin reintento de acciones. |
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

## Depuración visual por pasos

Un Job terminal con `visual_ttl_ms` entre 100 y 30000 recibe un descriptor privado durante su ejecución. El productor usa [serve_visual](src/project_os_bridge/visual.py) con tres funciones. `capture()` devuelve bytes PNG recientes (hasta 128 KiB), `apply_gesture(gesture)` aplica una única acción autorizada y `active()` devuelve falso al perder foco, bloquear la superficie, revocar el destino o terminar la sesión. Cada callback debe comprobar el destino en el momento de uso. El Bridge no captura el escritorio ni elige un dispositivo. El canal no requiere un nuevo Job por cada acción.

1. Para probarlo sin dispositivo, usa como `command` el Python del entorno de desarrollo con el paquete candidato disponible y la ruta absoluta de [visual_target.py](tests/visual_target.py). Usa un directorio autorizado, una clave de solicitud nueva y `visual_ttl_ms: 30000`. El ejemplo termina a los 120 s. No hay que modificar el servicio para ejecutar la prueba de integración de [test_authenticated.py](tests/test_authenticated.py).
2. Cuando el Job esté en ejecución, llama a `visual_exchange` con su `job_id` y `samples: 3`. Decodifica cada `frames[].png_base64` como datos no confiables. `sample_ms` es el inicio de la petición de muestra en el reloj monotónico del servidor. El último cuadro es la referencia de la siguiente decisión. La escena avanza tres posiciones y espera un gesto.
3. Envía el mismo `job_id`, `samples: 3` y un `gesture` con el `frame_id` recién recibido y puntos `start` y `end`. Por ejemplo, para deslizar a la derecha en la fila central usa `start: {"x":250,"y":500}` y `end: {"x":750,"y":500}`. El origen está arriba a la izquierda y ambos ejes van de 0 a 1000. Omitir `end` indica un toque. El ejemplo marca el resultado en verde o rojo y sortea otro objetivo.
4. Solicita otra muestra cuando cambie la escena o venza el plazo. Finaliza el productor o usa `cancel_job` sobre ese Job y comprueba su limpieza. Para volver al modo ordinario omite `visual_ttl_ms` en un nuevo Job.

El muestreo es bajo demanda. Entre peticiones de una ráfaga hay 150 ms más el tiempo del productor. No hay entrega continua ni garantía de FPS. `remaining_ms` es el margen local al preparar la respuesta. El contador corre desde el inicio de la última muestra. Ajusta el plazo a la estabilidad de la escena y pausa desde la app de prueba cuando lo permita. La red y la decisión del agente consumen ese margen.

`VISUAL_BUSY` indica una operación concurrente. `VISUAL_STALE_FRAME` indica una referencia vencida, sustituida o anterior a la revocación del túnel. Si acompañaba a un gesto, el Bridge lo rechazó antes de enviarlo. Solicita otra muestra. Si la imagen posterior al envío vence, se devuelve `VISUAL_UNCONFIRMED`. Ante ese error, pérdida de respuesta o pérdida de acceso durante la operación, la acción pudo ejecutarse. No repitas el gesto. Reconcilia el estado del destino antes de decidir cómo continuar. El canal se cierra ante un fallo de transporte. Consulta [límites de confianza](SECURITY.md#canal-visual).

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
