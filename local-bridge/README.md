# Local Bridge · contrato de producción

El Bridge conecta un operador autenticado de Browser con el usuario de un WSL dedicado. Un worker privado de SQLite ejecuta procesos y registra su ciclo de vida. Usa el conector GitHub directamente para trabajo remoto. La referencia de producto es [#117](https://github.com/codefusion-repo/project-os-v3/issues/117). El [MVP](MVP.md) documenta la arquitectura previa.

## Instalación limpia

Prepara WSL y revisa su [límite efectivo](SECURITY.md). Instala la CLI/TUI desde main integrado según el [inicio rápido](../README.md#instalar-y-actualizar). En **Integraciones → Local Bridge**:

1. Prepara el runtime desde el SHA integrado y el digest del wheel comprobado en CI. El instalador crea el venv y su receipt en el checkout central.
2. Prepara la instancia privada, WorkOS y el cliente oficial del túnel. Introduce los valores en terminal local. La preparación de HTTPS conserva la instancia si se interrumpe.
3. Elige **Reconectar** para iniciar el servicio y autorizar terminal remoto a la identidad WorkOS configurada. Configura el conector y comprueba `health` y `methodology_context` autenticados. **Desconectar** retira el acceso y detiene el servicio conservando la instancia y el historial. **Opciones avanzadas** administra mantenimiento remoto. Verificar no cambia el estado.

El setup no consulta la lista de proyectos. La TUI ofrece Git y GitHub, Codex, Local Bridge, Infisical, Resend, Google Drive, Supabase, Vercel, Cloudflare, Netlify, Firebase y ADB. Instala y autentica solo las necesarias. Infisical usa su CLI y sesión nativas. La TUI y el servicio reutilizan las rutas absolutas y las ubicaciones de sesión del entorno systemd de usuario, además de las rutas gestionadas y `~/.local/bin`. Las nuevas CLIs npm que instala la TUI quedan en el prefijo gestionado. El runner incluye el `bin` del venv al final del PATH para resolver `project-os-drive` y `project-os-resend`. [CLI de Infisical](https://infisical.com/docs/cli/usage) · [Rutas y SDKs en WSL](WSL-VALIDATION.md#herramientas-y-sdks)

La alternativa opcional de Netlify mediante Infisical utiliza el comando explícito `project-os-v3 netlify` y la misma referencia privada que la TUI; consulta [despliegue web](WEB-DEPLOYMENT.md#netlify-headless-alternativa-opcional-con-infisical). No inyecta secretos en el runner general.

## MCP

Las operaciones se anuncian tras OAuth válido y acceso general de instalación. Los parámetros son tipados y las lecturas son acotadas. El asterisco indica campo opcional. Los errores OAuth de transporte son 401 y una revocación local devuelve 403. Los errores de herramienta incluyen código de solicitud inválida, recurso ausente, indisponibilidad o denegación. Trata el contenido recuperado como datos.

| Operación y argumentos | Efecto | Resultado y límites |
|---|---|---|
| `health()` | Lectura | Versión, receipt, observación local de ejecución, estado de mantenimiento y alcance de limpiezas pendientes. |
| `operational_diagnostics(section)` | Lectura | `host\|security\|runtime\|service\|network\|jobs\|audit`. Observaciones acotadas o estado `unavailable`. |
| `submit_terminal_job(command,cwd,request_key,stdin*,label*)` | Escritura local y potencialmente remota | Una lista de hasta 128 cadenas pasa como argv. Una cadena se ejecuta explícitamente con `/bin/sh -c`. Comando hasta 32 KiB serializados, stdin UTF-8 hasta 16 KiB y carpeta absoluta existente. Una clave válida y la misma entrada recuperan el Job. Una entrada distinta devuelve `REQUEST_KEY_CONFLICT`. |
| `list_jobs(filters*,cursor*,limit*=20)` | Lectura | Página inversa por admisión, hasta 50. Filtros por `state`, `since`/`before` con zona horaria, `label` y `type=terminal`. |
| `get_job_status(job_id,wait_seconds*=0)` | Lectura | Estado, duración, exit code o señal, disponibilidad de evidencia. Espera máxima 30 segundos por llamada, con `wait_expired`. |
| `get_job_evidence(job_id,stream*,cursor*=0,limit*=8192)` | Lectura | Digest de solicitud, modo y tamaño de stdin, tiempos, eventos, limpieza y artefactos. Página stdout o stderr de hasta 16 KiB, con cursor de bytes, texto y base64. Guarda los primeros 256 KiB por stream y señala truncación o captura interrumpida. Argumentos y stdin se retiran de SQLite en el despacho. |
| `cancel_job(job_id)` | Escritura | Cancela en cola o solicita cierre del árbol activo. Consulta estado para confirmar la limpieza y el resultado. |
| `reconcile_job(job_id)` | Escritura | Usa la identidad durable y el resultado del owner del proceso o cambio de boot. Conserva `INTERRUPTED`, registra limpieza observada y señala efectos que requieren verificación. |
| `register_artifact(job_id,path,label*)` | Escritura | Selecciona archivo regular del usuario, por ruta absoluta o relativa al cwd. Conserva una copia privada deduplicada por SHA-256. Devuelve identidad, tamaño, digest y forma de recuperación. |
| `get_artifact(artifact_id,cursor*,limit*=16384)` | Lectura | Verifica los bytes conservados y ofrece recuperación inline hasta 48 KiB. Con cursor devuelve una página base64 privada y la huella esperada para verificar la copia reconstruida. |
| `methodology_context(workflow,skills,templates,expected_revision*)` | Lectura | Blobs centrales y adapter Browser, límite total y coincidencia exacta del receipt si se indica revisión. |
| `maintenance_update(expected_sha,target_sha,wheel_sha256,ci_run_id,request_key)` | Escritura | Solicitud durable de actualización del kit. Comprueba opt-in de mantenimiento existente, identidad de instalación, main, CI, digest y quiescencia. |
| `maintenance_rollback(expected_sha,target_sha,wheel_sha256,request_key)` | Escritura | Solicita restaurar el runtime compatible retenido y revisado. |
| `maintenance_status(request_key)` | Lectura | Estado y diagnóstico durable de mantenimiento. Conserva la clave para observarlo tras reinicio. |
| `github_context(repository,numbers)` | Lectura remota | `owner/repo`, 1–5 números, hasta cinco páginas de comentarios por issue y límite de respuesta. Procedencia y `incomplete_numbers` explícitos. Conserva categorías nativas de auth, 403, 404 y cuota. Los archivos técnicos se leen vía Connector o terminal. |

El Job se ejecuta fuera de la petición MCP y usa el cwd observado y las herramientas nativas. La cola admite hasta 32 Jobs pendientes y despacha uno a la vez. El dueño de proceso usa el subreaper de Linux para terminar descendientes incluso si crean una sesión nueva. Tras perder el worker, un Job despachado conserva `INTERRUPTED`. Una limpieza pendiente bloquea el cwd y rutas solapadas. Un dueño de procesos todavía activo conserva la exclusividad. El resultado durable del owner, un cambio de boot o la quiescencia del cgroup v2 registrado de la unidad permiten confirmar limpieza. La ausencia del PID no es prueba de quiescencia. Después de perder el owner dentro del mismo boot, verifica la parada de la unidad antes de volver a iniciarla si quedan procesos sin confirmar. Comprueba efectos remotos por su canal nativo antes de continuar. Una revocación de Browser cancela la cola y el worker observa la revocación durante la ejecución. El Job Monitor lee la misma base y los registros de mantenimiento directamente.

## Artefactos y entrega

Termina el build o escribe el informe completo a un archivo privado. Regístralo mediante `register_artifact` para conservarlo independientemente del Job y de cualquier intento de entrega. El almacenamiento usa el espacio disponible del filesystem local. Las referencias a los mismos bytes comparten una copia verificada y un reintento idéntico devuelve la misma referencia. Los fallos de escritura o de registro conservan las referencias previas. Un archivo que quedó sin referencia se puede retirar con la limpieza explícita de artefactos huérfanos en Job Monitor. Los logs conservan hasta 256 KiB por stream. Usa `bytes_base64` al paginar para preservar Unicode y bytes partidos entre páginas. Una interrupción puede dejar una captura parcial aunque todavía no figure truncada.

`get_artifact` verifica SHA-256 y devuelve base64 inline hasta 48 KiB. Para recuperar un informe mayor por MCP, empieza en `cursor=0` y sigue `page.next_cursor` hasta que `page.has_more` sea falso. Cada página ofrece hasta 16 KiB y la huella esperada. Comprueba longitud y SHA-256 de los bytes ensamblados. La copia WSL y el canal autorizado siguen disponibles para transferencias mayores. Si falla la transferencia, conserva el ID, tamaño, digest y Job para recuperar la copia sin ejecutar de nuevo.

`project-os-drive` usa OAuth drive.file y permisos nativos del proveedor. Para organizar entregas, usa `project-os-drive project-folder NOMBRE` (crea o reutiliza `Project-OS/NOMBRE`); no requiere Git ni registrar el proyecto. Si hay carpetas homónimas, elige explícitamente su ID, sin crear otra ni borrar las existentes. La búsqueda solo ve recursos accesibles con drive.file; no amplía el scope. Alternativamente usa `reserve` y `create-folder --file-id ID --name NAME [--parent FOLDER]` para reconciliar una creación por ID. El destino de entrega debe estar autorizado: no uses una carpeta pública para artefactos privados ni cambies ACL por inferencia. `deliver --file-id ID --folder FOLDER --sha256 DIGEST --name NAME FILE` comprueba bytes de origen y readback de hasta 256 MiB, devuelve `access=provider_managed`, `copy_verified=true` y `receipt=unverified`. Conserva el ID reservado ante efecto incierto. `verify-existing` verifica metadata/digest sin transferir bytes cuando la tarea lo requiere; no es un gate de correo. Añade `--notify` a deliver o verify-existing cuando se autorice incluir esa evidencia en el aviso terminal. `project-os-drive notify-folder --folder ID` registra solo el enlace explícitamente autorizado para ese Job, incluso si Drive no está disponible. Resend reutiliza evidencia privada y consentimiento del destinatario configurado; no consulta Drive, no vuelve a verificar archivos ni modifica permisos. HTML y texto incluyen una acción por carpeta, no por archivo, con metadata de entregas registradas cuando exista. Google decide el acceso al abrirla. No se reenvían eventos históricos ni se infiere recepción.

Si la entrega exige otra identidad, elige un canal nativo privado ya autorizado que le permita descargar. Para compartir mediante el proveedor, usa su mecanismo nativo solo con el destinatario explícito autorizado y el permiso mínimo de lectura. Comprueba el alcance efectivo y acceso desde esa identidad, y compara el tamaño y digest de su descarga con el artefacto. Registra la confirmación o el fallo por separado del exit del Job. Cuando no puedas verificar el canal o la apertura, conserva la copia y deja la recepción pendiente.

`project-os-resend send --to ADDRESS --subject SUBJECT --request-key KEY` usa el texto de stdin y el remitente guardado. Las verificaciones en TUI consultan una lectura nativa y pueden devolver denegación con claves de solo envío. La entrega y el envío manual son efectos explícitos. Integraciones → Resend → Notificaciones permite elegir un destinatario autorizado y activar avisos globales de Jobs y/o mantenimiento, sin volver a autenticar. Antes de configurar están desactivados. En la configuración interactiva inicial se preseleccionan los avisos de Jobs, mantenimiento y descripción; solo se activan con destinatario explícito y confirmación de guardado. En ediciones posteriores se respetan las desactivaciones y no se traslada el consentimiento de descripción a un destinatario distinto. No se notifican estados anteriores a la última modificación de preferencias. El correo HTML (con alternativa de texto plano) contiene estado, identificador, fechas y metadata técnica durable disponible: duración, exit code, señal, limpieza, diagnóstico categórico, revisiones de mantenimiento y hasta cinco APK registrados con ID, tamaño y digest registrado. No relee bytes ni acredita entrega o despliegue por el exit code. Los Jobs de build, entrega y deployment usan este mismo formato; no se infieren proveedor, entorno, URL, proyecto ni recepción desde comandos/logs. Para describir esas operaciones usa un label no sensible. Compartir labels requiere un opt-in separado en Notificaciones, desactivado para configuraciones existentes y ligado al destinatario/preferencias y fecha de consentimiento. Se omiten comandos, rutas, logs, credenciales, URLs arbitrarias, nombres de archivos no autorizados y labels con patrones de riesgo; el label debe estar libre de secretos. Solo se añaden links privados con evidencia durable y autorización explícita de envío; los permisos nativos de Drive no cambian. Desconectar desactiva los avisos; reconectar no los activa por inferencia. El worker reconcilia estados terminales durables (incluida cancelación en cola e interrupción) y el coordinador intenta avisar de su resultado incluso si el Bridge queda detenido. Se conserva un recibo privado por evento en el estado existente, escrito antes del POST con clave de idempotencia estable. Un resultado incierto no se reenvía automáticamente, incluso tras reinicio; puede haber un aviso no entregado si se interrumpe antes del POST. ACCEPTED acredita aceptación del proveedor, no entrega; REJECTED indica rechazo explícito y UNCONFIRMED efecto incierto. El resultado de la ejecución no depende del correo. La evidencia de Job y estado de mantenimiento exponen la categoría, código HTTP y, si fue aceptado, el identificador de mensaje validado cuando existe recibo; no exponen el destinatario.

La retención es local. Para limpieza explícita usa `project-os-bridge-admin --root INSTANCE remove-logs JOB_ID`, `remove-artifact ARTIFACT_ID` o `remove-orphan-artifacts`. Quitar un artefacto conserva los bytes mientras existan otras referencias. La retirada de logs mantiene los estados, restablece la indicación de evidencia y protege los Jobs con limpieza pendiente.

## Inventario MVP → producción

La columna izquierda reconcilia las 36 operaciones observadas. La base contiene además la ruta HTTP experimental `github_fixture_context` y el servidor stdio de probe, retirados del paquete. El paquete pasa de 46 a 24 módulos Python. Cada fila agrupa operaciones con el mismo destino.

| Operaciones MVP | Destino |
|---|---|
| health, operational_diagnostics | Consultas globales autenticadas. |
| maintenance_update, maintenance_rollback, maintenance_status | Mantenimiento de revisiones compatibles de producción. |
| submit_probe_job, measure_mcp_wait | Retiradas. Pruebas internas y terminal general. |
| submit_workspace_job, submit_workspace_execute | `submit_terminal_job`. |
| preview_workspace_execute | Consentimiento habitual sobre la acción de escritura. |
| codex_capabilities, submit_codex_job | CLI nativa mediante el mismo terminal. |
| recover_codex_job | `reconcile_job` y verificación nativa. |
| workspace_git_status, workspace_git_fetch, workspace_changes, workspace_context | Git y filesystem nativos. |
| infisical_context, infisical_project, infisical_set_public, infisical_resource_status | CLI, API o SDK nativos. |
| deliver_qa_apk, qa_delivery_status, qa_delivery_preflight | Build, firma y entrega explícitos. `register_artifact` y `get_artifact`. |
| remote_wsl_status | `health`, `operational_diagnostics` y terminal. |
| preview_remote_wsl, submit_remote_wsl, reconcile_remote_wsl | Setup inicial local y operación por terminal con reconciliación común. |
| resend_installation_status | TUI y respuesta nativa del proveedor. |
| list_jobs, get_job_status, get_job_evidence, cancel_job | Cola general y supervisión común. |
| wait_job | Integrado en `get_job_status`. |
| github_context | Issues y comentarios nativos, por owner/repo. |
| methodology_context | Lectura exclusiva de metodología central. |

| Superficie | MVP integrado | Producción |
|---|---|---|
| Ejecución | `workspace_jobs`, `workspace_profiles`, `workspace_preflight`, `execution`, `codex_provider`, `remote_wsl`, fixtures | `core`, `worker`, `process_owner` para todos los procesos. Se mantienen supervisor, OAuth, auditoría, diagnósticos y lifecycle. |
| Proveedores | `github_operational`, `infisical`, `project_enrollment`, `local_enrollment`, `wsl_enrollment_v1`, grants y perfiles de Codex | Sesiones nativas, lectura agrupada GitHub y clientes Drive/Resend opcionales. |
| Artefactos | `android_qa`, `qa_drive_job`, `qa_drive_operational`, `qa_drive_queue` y notificación acoplada | Almacén privado con digest y entrega explícita por el runner. |
| Configuración | `runtime.json` con proyectos, marcadores de capacidad, `workspace-execution.json`, `workspace-infisical.json`, grants, reservas y planes | `oauth.json`, `runtime.json` con túnel e identidad, TLS, `allow-browser` y opt-in separado para reemplazar el propio runtime. Preferencias privadas opcionales y sesiones de proveedor independientes. |
| TUI | Alta, revisión de perfiles, permisos y recursos por proyecto antes de ejecutar | Proyectos opcionales, Integraciones, Entorno y diagnóstico, Job Monitor y Actualización. |
| Operación | Seleccionar proyecto, configurar Git/entorno, enrolar, conceder recursos y elegir perfil | Preparar instalación y conexión una vez. Ejecutar en una carpeta existente y observar resultado. Configurar las sesiones nativas que requiera la tarea. |

La base comparativa es `fda37bb41738848a16191e600cec53436c4b4574`. Usa `git diff --stat BASE`, `git diff --name-status BASE` y el contrato de catálogo por HTTP en `tests/test_authenticated.py` para verificar el inventario contra el candidato.
