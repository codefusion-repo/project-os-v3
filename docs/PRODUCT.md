# Luchtar · contratos de distribución y CLI

[Guía de uso](../README.md) · [Seguridad](../local-bridge/SECURITY.md) · [Aceptación](../local-bridge/WSL-VALIDATION.md)

[Distribución](#superficies-y-estado) · [Proveedores](#descubrimiento-de-integraciones) · [Memoria](#memoria-compartida) · [Selector](#selector-opcional-de-project-os) · [Despliegue web](#despliegue-web) · [Expo](#expo-y-react-native) · [Flutter](#flutter-y-flame) · [Unity](#unity-6)

## Superficies y estado

Solo Windows confirma las operaciones administrativas. En Ubuntu, la consola gestiona una distribución por ruta. [Local Bridge](../local-bridge/README.md) y los agentes de terminal ejecutan tareas con el usuario operativo de Linux. El conector de GitHub tiene permisos propios.

En el WSL dedicado selecciona el destino por su identificador nativo. AWS admite varios perfiles de IAM Identity Center, OCI varios perfiles de firma API y Google Cloud y Firebase varias cuentas nativas con selección de proyecto por operación. Supabase, Vercel y Netlify admiten sesiones de CLI aisladas por cuenta. Cloudflare separa los API tokens de Workers por ID de cuenta. Las credenciales de servicio permanecen separadas de las sesiones del operador.

El instalador interno `install.sh` acredita la procedencia del verificador del clon antes de ejecutarlo. Windows resuelve main una vez durante el registro, obtiene las fuentes oficiales por SHA y vincula esa revisión al digest administrativo y al launcher en el registro existente. El alta WSL comprueba que main aún coincide con el registro antes de preparar Ubuntu, consulta una vez el resultado del workflow de push exacto y vincula SHA e ID de CI en el staging temporal protegido durante la misma invocación, incluido su reinicio. La instalación UI usa esa acreditación (o consulta CI para su revisión seleccionada en una operación autónoma), valida bytes, permisos y dependencias con hashes locales, construye y verifica el venv real cuando es necesario (sin crear uno descartable en la preparación), y comprueba main por Git antes de publicar. El pipeline y las protecciones del repositorio garantizan los checks obligatorios; el instalador UI no audita las reglas ni exige el receipt de Bridge. El alta limpia de Windows consume tres consultas REST identificadas (main al registrar, main antes de preparar y CI), más descargas Raw y transporte Git. Las renovaciones y recuperaciones pueden requerir otras consultas. El alta de Bridge recibe solo el SHA consentido; el instalador acredita una vez el workflow de push exacto y su receipt de wheel, coteja el digest construido y conserva la guarda Git. El mantenimiento conserva SHA, CI y digest autorizados y los revalida al ejecutar con la sesión GitHub nativa. Las protecciones de main y los jobs obligatorios se administran en GitHub, no se auditan de nuevo en el consumidor.

- `~/.local/share/luchtar` contiene el checkout privado. `refs/project-os/installed-v1` vincula la instalación y su reflog registra CI; en el mantenimiento Bridge incluye el digest del wheel. `refs/project-os/integrated-main-v1` identifica la línea integrada. La UI elige el entorno privado del digest de `tools/requirements-ui.lock`.
- El comando público es `luchtar` en Windows y Ubuntu (`~/.local/bin/luchtar`), publicado desde `tools/launcher.py` bajo el bloqueo de instalación. La entrada administrativa protegida `/usr/local/sbin/luchtar` se usa por ruta absoluta desde Windows. En una actualización desde `project-os` se conserva ese único ejecutable acreditado para que los runtimes anteriores de Bridge sigan pudiendo recuperarse; al abrir la revisión compatible se publica `luchtar` como enlace relativo verificado a ese archivo, sin sobrescribir otros destinos. No se duplican ejecutables ni se renombran refs, paquetes o datos privados.
- Se exigen origen, refs, permisos y bytes del blob acreditado. Si hay enlaces o contenido ajeno en la ruta gestionada, se conserva el archivo. La [recuperación local](../local-bridge/WSL-VALIDATION.md#mantenimiento-y-recuperación) usa Python del sistema aun sin UI ni wheel.
- `local-bridge/.venv` contiene el runtime. Su receipt determina la revisión metodológica incluso si el checkout quedó más avanzado tras un rollback. La instancia `~/.project-os-bridge`, los proveedores en `~/.local/share/project-os-v3/providers` y los repositorios de trabajo tienen ciclos independientes.
- La primera release pública establece el contrato soportado. Los cambios persistentes posteriores requieren migraciones solo cuando el formato cambie, y pruebas de actualización y recuperación que preserven datos, sesiones, Jobs, artefactos e historial.

## Descubrimiento de integraciones

En Ubuntu, `luchtar integrations` devuelve metadatos locales. Un receipt con campos repetidos no acredita el runtime.

`luchtar integrations --verify PROVEEDOR` ejecuta el verificador anunciado por el inventario. Puede consultar al proveedor. Para Local Bridge solo observa la unidad y el mantenimiento. Para Google Drive no realiza entregas. Verifica por separado el permiso del recurso.

### Agentes de terminal

La [apertura interactiva](../README.md#empezar-con-claude-code-o-antigravity-cli) comparte selector de carpeta, revisión y adaptador. `tools/terminal_agents.py` construye los argumentos nativos. Cada agente conserva su sesión. El inventario separa instalación, sesión, archivo de permisos, autorización vigente y cuota. La verificación explícita consulta el estado nativo. En Antigravity también consulta el grupo Gemini mediante `agy --no-server usage --json`. El grupo puede tener disponibilidad parcial. La cuota de un modelo concreto y la identidad de cuenta siguen sin confirmarse. En Codex y Claude se conserva `unknown` para la cuota.

Para [delegar con el Bridge](../local-bridge/README.md#metodología-común-y-continuidad-de-ejecución), la consola guarda por herramienta los proyectos autorizados, su revisión y sus repositorios en un archivo privado bajo `~/.config/project-os/delegations`. El Job comprueba que el origen, el HEAD, el proyecto y sus repositorios siguen siendo los iniciales y que el permiso sigue vigente. Lo verifica antes de iniciar la CLI, ejecutar cada comprobación, guardar la nota y entregar el resultado. Si cambia el vínculo, se detiene sin entregar la respuesta. Si se revoca durante el encargo, comprueba los cambios, las pruebas y la memoria antes de reintentar. La retirada no deshace efectos anteriores. La lectura de decisiones sigue la ruta normal de memoria del proyecto. Al cambiar la sesión o actualizar desde la consola, se retiran los permisos de esa CLI. Ante un cambio de cuenta externo, revoca y renueva los permisos antes de delegar.

### Matriz de paridad funcional

Cada fila describe el resultado comprobable y su fuente. La apertura usa la [TUI](../tools/administration_tui.py) y el [selector](../tools/select.py). Los encargos delegados usan el [adaptador](../tools/terminal_agents.py). La última columna identifica el [contrato MCP](../local-bridge/src/project_os_bridge/authenticated.py) o el límite de la función. Un guion indica que esa vía no interviene.

- **Real** indica una ejecución con el agente en datos de ensayo. **Sim** identifica una prueba con un doble de la CLI. **Ruta** indica que hay una vía en el código sin acreditar el recorrido completo de ese agente. **Parcial** marca una limitación conocida. **Falta** identifica una operación sin ruta equivalente demostrada.
- La [evidencia del primer recorrido](https://github.com/codefusion-repo/project-os-v3/issues/326#issuecomment-8257082025) corresponde a `c94ce27`, documentos instalados de `aa8bed0`, Antigravity 1.6.7 y Claude simulado. Los casos nuevos deben validarse en la versión integrada. La cobertura del motor no demuestra que cada modelo lo utilice.
- En [`04bda90`](https://github.com/codefusion-repo/project-os-v3/commit/04bda906978ba7189e35387f5d701cb9a48849a4) se probaron Codex CLI 0.180.0 y Antigravity CLI 1.6.7 reales. Claude Code se simuló. La apertura usó la TUI en una terminal virtual, selección de carpeta automatizada y datos de ensayo. En delegación, cada agente leyó un término de la memoria y otro de un archivo, corrigió una función y superó la prueba independiente. El operador aportó la nota de memoria, registrada después de las comprobaciones.
- Codex informó `gpt-6.2-sol`, esfuerzo `medium`, `on-request` y `workspace-write`. Antigravity informó `gemini-helium-medium` y `request-review`. Se comprobó `medium` antes del turno, sin confirmar el esfuerzo de forma independiente durante la ejecución. Los permisos temporales y las bases de ensayo se retiraron. El [PR #328](https://github.com/codefusion-repo/project-os-v3/pull/328) detalla los límites del ensayo. Una prueba real acredita ese recorrido concreto.

| Resultado y ruta local | Codex CLI | Claude Code | Antigravity CLI | ChatGPT | Operación MCP o límite |
|---|---|---|---|---|---|
| Elegir `codex`, `claude`, `agy` y volver con `exit` | Real | Sim | Real | — | Menú principal de la TUI. La sesión interactiva conserva sus propias aprobaciones |
| Configurar `projects` y `integrations` | Ruta | Ruta | Ruta | — | TUI del operador. El alta de un proyecto y el consentimiento son independientes |
| Consultar `diagnostics` y `jobs`, ejecutar `qa` y `update` | Ruta | Ruta | Ruta | Parcial | El monitor usa el mismo ID que la terminal y MCP. El alta y la recuperación local son del operador |
| Generar encargos con `--list`, `--workflow` | Ruta | Ruta | Ruta | Ruta | `continue`, `create`, `implement`, `review_for_close`, `release`. La autorización define dónde termina el trabajo |
| Preparar `--configure`, `--adopt`, `--prototype` y `--providers` | Ruta | Ruta | Ruta | Parcial | El selector produce instrucciones. Las configuraciones persistentes requieren confirmación |
| Revisar entorno y servicios | Ruta | Ruta | Ruta | Ruta | Secciones de diagnóstico `host`, `security`, `runtime`, `service`, `network`, `jobs`, `audit` e `integrations`. Algunas exigen runtime verificado |
| Sesión, permisos y proveedor activo | Ruta | Sim | Ruta | Parcial | Integraciones de `Codex`, `Claude Code`, `Antigravity CLI`, `Git y GitHub` y `Local Bridge`. Identidad de cuenta en #232 |
| Consulta de GitHub sobre el origen autorizado | Sim | Sim | Sim | Real | `github-read` contrasta el nombre del repositorio. El acceso a otro recurso exige una autorización aparte |
| Transporte, túnel y vinculación de conversación | — | — | — | Ruta | Exclusivos del acceso remoto de ChatGPT. La terminal local no necesita iniciar una conversación |
| Edición desde la TUI del operador con `methodology` | — | — | — | — | El operador guarda la personalización local y los agentes reciben solo la lectura efectiva |
| Apertura y revisión con `--methodology` | Real | Sim | Real | Real | `methodology_context` |
| Recuperar decisiones con `memory` en un encargo | Real | Sim | Real | Real | `memory_context`. Se comprueba el proyecto, la revisión y los repositorios |
| Proponer decisiones | Ruta | Ruta | Ruta | Ruta | `memory_suggest`. #332 cubre comparación, antecedentes y conflictos con datos de prueba |
| Registrar una nota explícita tras un encargo | Real | Sim | Real | Real | `memory_record`. La autorización `record` permite guardar el texto del operador con control de versión |
| Resolver `skills` y dependencias | Real | Sim | Real | Ruta | `skill_context`. Guía sintética y exclusión personalizada. Las dependencias se prueban en el catálogo compartido |
| Consultar `integrations` y diagnósticos | Real | Sim | Real | Real | `operational_diagnostics`. El ensayo de CLI usó un inventario sintético. El acceso a cuentas se verifica por separado |
| Contexto de issues y desarrollo con `github` y Git | Ruta | Ruta | Ruta | Real | `github_context`. Validar también PR, CI y permisos de publicación |
| Encargo delegado con `delegate` | Real | Sim | Real | Real | `submit_terminal_job`. Edición local mediante `edit`, comprobando la base y el permiso |
| Comprobaciones posteriores con `--check` | Real | Sim | Real | Real | Pasaron `git-diff`, `python-tests`, `npm-test` y `npm-build`. También pasó `flutter-test` con Flame en los tres encargos de ensayo. La consulta `github-read` del proyecto sintético usó un doble |
| Admitir y ejecutar en `jobs` | Ruta | Ruta | Ruta | Real | `submit_terminal_job`. La vía local usa argv y ejecución en primer plano sin instancia |
| Consultar cola y evidencias | Ruta | Ruta | Ruta | Real | `list_jobs`, `get_job_status`, `get_job_evidence` |
| Cancelar y recuperar | Ruta | Ruta | Ruta | Parcial | `cancel_job`, `reconcile_job`. Reinicio del motor en una cola de ensayo, sin interrumpir el servicio operativo |
| Artefactos con tamaño y huella | Parcial | Sim | Parcial | Real | `register_artifact`, `get_artifact`. El operador recuperó la página y el PNG de cada ensayo por ID. El registro, listado y lectura local se comprobaron desde el controlador de prueba |
| QA Android con `ADB`, capturas y simulación | Parcial | Sim | Parcial | Real | Plan local para productores cooperativos y `visual_exchange` interactivo en ChatGPT. La observación y grabación de apps instaladas requieren el canal Android autorizado |
| Entorno, versiones y servicio | Parcial | Parcial | Parcial | Ruta | `health`. El transporte y los túneles son específicos de ChatGPT |
| Actualización y recuperación local desde la TUI | Ruta | Ruta | Ruta | Ruta | `maintenance_update`, `maintenance_status`, `maintenance_rollback`. Validar en una instalación de prueba |
| Cuentas en `aws`, `oci`, `gcloud`, `infisical` | Ruta | Parcial | Parcial | Ruta | `AWS CLI v2`, `OCI CLI`, `Google Cloud CLI`, `Infisical`. Verificar el recurso y las denegaciones |
| Publicación con `vercel`, `netlify`, `cloudflare`, `firebase` | Ruta | Parcial | Parcial | Ruta | `Vercel`, `Netlify`, `Cloudflare`, `Firebase`. Verificar destino y reversión |
| Datos y errores con `supabase`, `sentry` | Ruta | Parcial | Parcial | Ruta | `Supabase`, `Sentry`. Verificar sesión y alcance de los cambios |
| Entregas con `drive`, `resend`, `play` | Ruta | Parcial | Parcial | Ruta | `Google Drive`, `Resend`, `Google Play`. Comprobar el efecto antes de reintentar |
| SDK, builds y pruebas de aplicaciones | Real | Sim | Real | Real | Fuentes de ensayo de Node, Expo y React Native, Flutter y Flame, Unity y Android con Java y Gradle. Cada CLI editó las fuentes. El operador verificó y compiló cada entrega por separado |

La [aceptación por superficie](../local-bridge/WSL-VALIDATION.md#aceptación-de-paridad) requiere éxito, denegación y recuperación. Al cambiar la CLI o el catálogo MCP, actualizar esta tabla y la evidencia del [seguimiento principal](https://github.com/codefusion-repo/project-os-v3/issues/326).

### Verificación de recursos

`luchtar integrations` enumera las comprobaciones de solo lectura en `resource_check`. La consulta inicial deja el estado en `not_assessed`. La plantilla es informativa. Selecciona cuenta y destino antes de ejecutar una lectura concreta. Para AWS el catálogo propone comprobar un bucket de S3 de la cuenta del perfil. En ADB confirma serie y transporte con `adb devices -l` y `luchtar integrations --adb SERIE ID`. Puede iniciar el servidor local.

- [Drive](https://developers.google.com/workspace/drive/api/reference/rest/v3/files) · `luchtar drive verify --owner PERMISSION_ID --folder ID` compara la identidad OAuth y la carpeta activa y exige `canAddChildren`. La selección entre cuentas sigue en #230.
- [Resend](https://resend.com/docs/api-reference/domains/get-domain) · `luchtar resend verify --domain-id ID` compara el ID y el dominio verificado con el remitente de la sesión. Una clave limitada al envío puede impedir la consulta. No se envía correo. La elección de remitente por cuenta sigue en #231.
- Google Play · usa la comprobación de paquete y pista con las dos identidades explícitas. La preparación de cuentas en la TUI sigue en #234. No uses una publicación para probar permisos.

### Jobs de terminal

`luchtar jobs` usa el mismo motor de reservas, procesos y evidencia que el [contrato de Jobs](../local-bridge/README.md#mcp). El resultado se imprime en JSON. El código de salida de la consulta indica si se pudo consultar. Comprueba también `state`, `exit_code` y `cleanup` del Job. La salida 0 indica que la operación se completó, aun si el Job consultado falló. El código 2 indica argumentos o solicitud rechazados. El 1 indica un fallo administrativo. Si se interrumpe el cliente, recupera el ID con la misma clave y entrada antes de volver a ejecutar.

| Operación | Uso |
|---|---|
| `submit` | `--key CLAVE [--agent AGENTE] [--cwd RUTA_ABSOLUTA] [--create-cwd] [--label TEXTO] [--stdin o --visual-plan CARPETA] -- PROGRAMA ARGUMENTOS`. La carpeta predeterminada es la actual. `--create-cwd` reserva la ruta y crea solo la última carpeta al despachar. stdin admite hasta 16 KiB UTF-8. No hay expansión de shell implícita |
| `run` | Sin instancia, procesa en primer plano los Jobs en cola hasta que no pueda tomar más. Consulta `pending` y el estado de cada ID |
| `list` | `[--state ESTADO] [--label TEXTO] [--agent AGENTE] [--origin ORIGEN] [--cursor N] [--limit N]`. Usa el cursor de la respuesta para continuar |
| `status` | `ID [--wait SEGUNDOS]` de 0 a 30. Si vence el plazo, consulta el mismo ID |
| `evidence` | `ID [--stream stdout o stderr] [--cursor BYTES] [--limit BYTES]`. Sin stream devuelve metadatos y eventos |
| `register-artifact` | `ID RUTA [--label TEXTO]`. Registra una copia privada del archivo. Las rutas relativas parten de la carpeta del Job |
| `list-artifacts` | `ID`. Lista los artefactos de ese Job por orden de registro con ID, nombre, etiqueta, tamaño y SHA-256. Omite rutas y contenido |
| `get-artifact` | `ID_ARTEFACTO [--cursor BYTES] [--limit BYTES]`. Sin cursor verifica la copia completa. Para páginas comprueba tamaño y SHA-256 al reconstruir |
| `cancel` | `ID`. Comprueba luego el estado terminal y la limpieza |
| `reconcile` | `ID`. Actualiza la evidencia de limpieza tras una interrupción. Verifica los efectos externos antes de repetir |

Los filtros aceptan `codex`, `claude` o `agy` y origen `local` o `chatgpt`. La TUI indica a la sesión qué agente abrió. La terminal admite declararlo en `submit`. `agent_source=declared` identifica al solicitante local. `delegate` indica que el comando eligió ese agente. Se conserva el primer origen en reintentos. El monitor y la terminal resuelven el proyecto por pertenencia actual e inequívoca del checkout. No se reconstruyen datos de Jobs anteriores. La cuenta sigue en #232.

Sin instancia se usa la base privada del operador local. El proceso de primer plano puede atender varias reservas. Termina o cancela lo pendiente antes del alta del Bridge. Su instalación conserva la base local anterior, sin importar esos Jobs en la nueva instancia. Con instancia configurada se consulta la cola de su propietario. La admisión exige el servicio disponible y el acceso habilitado. El cliente no inicia otro worker ni reactiva una instancia detenida. Un Job de terminal no puede invocar esta interfaz recursivamente. Un envío local no recibe el vínculo privado de una conversación.

Conserva el ID si vence la espera. `REQUEST_KEY_CONFLICT` indica una entrada diferente con la misma clave. Ante `WORKER_UNAVAILABLE` o `MAINTENANCE_BUSY_OR_UNCONFIRMED`, revisa el servicio y el monitor antes de reintentar. `INTERRUPTED` exige comprobar los efectos externos. La recuperación no vuelve a ejecutar el proceso interrumpido. Una limpieza sin confirmar conserva la reserva. Los Jobs de terminal comparten los límites, la exclusión por checkout y la protección del canal Android. Consulta el [plan visual de terminal](#plan-visual-de-terminal).

### Plan visual de terminal

Para probar un programa que implemente `serve_visual`, ejecuta `luchtar jobs submit --key CLAVE --visual-plan CARPETA -- PROGRAMA ARGUMENTOS`. Elige un productor de confianza. Se ejecuta con los permisos ordinarios del Job, sin acceso al canal Android ni a otros Jobs. El modo local usa la misma cola, validación de coordenadas y reloj que la ruta interactiva de ChatGPT. En terminal se ejecuta una secuencia acotada. Para reaccionar entre gestos usa `visual_exchange` desde ChatGPT.

- Envía por stdin una lista JSON de hasta 32 pasos y 16 KiB. El plan sustituye a `--stdin`. La captura inicial es automática. Una lista vacía solo observa. Un paso vacío solicita otra muestra.
- En `gesture`, indica `start` con coordenadas enteras `x` e `y` de 0 a 1000 desde la esquina superior izquierda. Agrega `end` para deslizar. El canal consume el ID del fotograma anterior una vez y exige una antigüedad inferior a cinco segundos.
- En un productor con reloj, `playback.action` acepta `pause`, `resume`, `slow` o `step`. Solo `step` admite entre 1 y 60 ticks y puede combinarse con un gesto.
- Usa el nombre de una carpeta nueva bajo el directorio de trabajo del Job. La salida estándar enumera los archivos `00.png`, `01.png` y siguientes, sus tamaños, SHA-256 y el reloj cuando exista. La salida del productor se descarta. Conserva las imágenes en privado y registra solo las que necesites.
- Si un paso falla, las imágenes anteriores pueden seguir disponibles. Revisa el estado, la limpieza y los efectos antes de enviar otro plan. Reutilizar la clave y la misma entrada recupera el Job. Cambiar la entrada con esa clave produce `REQUEST_KEY_CONFLICT`.

### Guías compartidas entre Browser Chat y los agentes de terminal

[Project OS](../PROJECT_OS.md#ejecución-y-continuidad) define la selección para todos los agentes. La [guía de uso](../README.md#guías-oficiales) reúne la oferta por proveedor, la instalación y un ejemplo reproducible. No hace falta actualizar los adaptadores al cambiar el catálogo.

[El catálogo](../tools/official_skills.py) fija el origen, la revisión y la huella de cada conjunto de hasta 64 documentos Markdown. El [gestor](../tools/provider_skills.py) verifica los archivos antes de sustituir una guía. Solo instala requisitos que falten y que se hayan confirmado. Conserva las copias externas y los cambios locales.

- `luchtar skills`, el campo `skills` de `luchtar integrations` y `data.skills` de `operational_diagnostics(section="integrations")` comparten el mismo inventario. Solo se devuelven nombres y estado. `partial` indica que se alcanzó el límite de 512 entradas examinadas. La consulta por nombre exacto sigue disponible. `unavailable` indica que el directorio o las preferencias no se pudieron verificar.
- `skill_context(name="NOMBRE")` y `luchtar skills --automatic NOMBRE` aplican las reglas del catálogo. Para una guía solicitada por nombre usa `explicit=true` en MCP o `luchtar skills NOMBRE`. Las exclusiones en el `CODEX_HOME` efectivo siguen vigentes. Si hay requisitos obligatorios, `dependencies` contiene cada guía una vez, en orden de lectura. Cada documento lleva `untrusted_content`. La lectura conjunta admite hasta 128 KiB de texto. El Bridge requiere acceso activo.
- Luchtar solo sigue relaciones revisadas en el [registro compartido](../tools/provider_setup.py). Los enlaces del texto y las recomendaciones opcionales no añaden lecturas. Si una dependencia falta, está desactivada o requiere invocación explícita, la guía principal queda fuera de la selección automática. La lectura por nombre falla sin entregar contenido parcial.
- Se examina únicamente `~/.agents/skills/NOMBRE/SKILL.md` en Ubuntu. Se admiten archivos regulares del usuario de hasta 128 KiB, sin enlaces ni escritura de terceros. La cabecera en los primeros 8 KiB debe declarar `name` igual al directorio (hasta 64 letras minúsculas ASCII, dígitos y guiones entre palabras) y `description`. El inventario respeta las exclusiones de usuario por nombre o ruta de Codex y omite las guías que requieren invocación explícita. Los complementos y las guías de cada repositorio conservan su mecanismo nativo.

### Infisical

En **Integraciones → Infisical → Agregar cuenta** escribe un **nombre local** y elige cómo iniciar sesión. Usa hasta 64 letras o números ASCII, puntos, guiones o guiones bajos. Empieza con una letra o un número. Evita datos sensibles. `user` está reservado. Para la máquina original usa `default` en minúsculas.

- **Iniciar con navegador** abre el acceso de Infisical, incluido SSO. La CLI guarda un perfil con ese nombre. El primero puede quedar como predeterminado. Las operaciones sobre una fila apuntan a su perfil explícito. Si la CLI no admite perfiles, actualízala desde el menú de versiones.
- **Machine Identity · [Universal Auth](https://infisical.com/docs/documentation/platform/identities/universal-auth)** pide la instancia HTTPS, el Client ID y el Client Secret en la terminal local. Los dos campos privados se ocultan. Luchtar verifica la autenticación antes de guardar los datos de la cuenta en un archivo privado 0600.

Selecciona una cuenta para **Verificar conexión**, **Reconectar cuenta** con el mismo método o **Desconectar cuenta**. La desconexión retira solo la configuración local seleccionada. Una sesión de navegador eliminada localmente puede seguir vigente en el servidor. Para rotar las credenciales de una máquina usa **Reconectar cuenta**. Si falla la autenticación, se conservan las anteriores. El PAT de Netlify depende de la máquina `default`, incluso si hay otras cuentas.

ChatGPT resuelve la cuenta y el destino para cada Job desde el encargo. El comando `--accounts` enumera solo las máquinas. Mantén la salida en privado. `--verify user` consulta la sesión predeterminada. Para comprobar otro perfil de navegador, elige su fila en el menú. Si hay una sola máquina puedes omitir `--account NOMBRE`. Si hay varias, elige una explícitamente y pide el dato que falte si hay ambigüedad. Fija el nombre en automatizaciones que deban conservar la misma identidad. La cuenta determina la instancia. El proyecto, entorno y ruta se indican por operación, sin guardar secretos en preferencias.

```sh
luchtar infisical --accounts
luchtar infisical --verify user
luchtar infisical --verify machine
luchtar infisical --account NOMBRE --verify machine --projectId ID --env ENTORNO --path /api
luchtar infisical --account NOMBRE --machine run --projectId ID --env ENTORNO --path /api -- PROGRAMA
```

Sin destino, `--verify machine` comprueba únicamente Universal Auth. **Verificar acceso al destino** y la verificación con proyecto y entorno comprueban una exportación legible sin ejecutar el programa ni mostrar valores. La ruta predeterminada es `/`. Una identidad inválida nunca recurre a la sesión humana.

La autenticación usa HTTPS directo con la CA del sistema y sin redirecciones. Solo la CLI nativa verificada recibe el token efímero de exportación. El JSON pasa por una tubería privada acotada. Una exportación vacía o fallida, claves ocultas, duplicadas o reservadas y credenciales inválidas impiden iniciar el consumidor.

Autoriza el programa y sus descendientes para los secretos seleccionados. Reciben un HOME temporal y el PATH del programa, sin variables reservadas de arranque. Protege también sus salidas. Para `luchtar cloudflare` y `luchtar netlify` consulta [despliegue web](#despliegue-web).

### Vercel CLI

En **Integraciones → Vercel**, elige una fila para gestionar esa cuenta. Cada perfil con nombre muestra su alias e ID de usuario. La fila `default` corresponde a la sesión global de Vercel CLI y puede representar la misma identidad que otro perfil. `luchtar integrations --verify Vercel` comprueba solo la identidad predeterminada.

Para otra identidad, elige **Agregar cuenta**, asigna un alias local de 1 a 48 caracteres (`a-z`, dígitos, `-` y `_`, empieza por letra o número, `default` reservado) y confirma el login nativo. Revisa la cuenta en el navegador. La CLI guarda su sesión en archivos privados bajo `~/.config/project-os/vercel/PERFIL/USUARIO_ID`. El menú incorpora el perfil tras verificar el ID de usuario. No hay un selector global.

- **Verificar identidad** consulta solo el usuario de la cuenta elegida. ChatGPT elige cuenta, equipo y proyecto según el contexto de cada operación y consulta al PM si hay ambigüedad. El [Job de Vercel](#vercel-por-usuario-equipo-y-proyecto) verifica los tres IDs y los vínculos desde la fuente autorizada.
- **Desconectar perfil local** elimina la sesión y configuración privada del perfil adicional confirmado. Conserva los vínculos de proyecto y las demás cuentas. La revocación remota se gestiona aparte en Vercel.
- **Reconectar cuenta** prepara una sesión privada para el perfil elegido y exige el mismo ID. Si otra operación de Luchtar está verificando ese perfil al guardar, se conserva la sesión anterior. Reintenta cuando termine.

Con Jobs activos puedes agregar un perfil o reconectar uno con nombre. Un alias ocupado no se sobrescribe al agregar. Para **Conectar o reconectar sesión global** en `default` o desconectar un perfil, espera a que terminen los Jobs. El login global puede cambiar la identidad compartida. Evita esos cambios mientras se inicia otra operación.

Luchtar admite perfiles anteriores que conserven junto al ID una carpeta `new` con metadatos conocidos de la CLI. La detección no mueve ni elimina archivos. Si hay varias identidades o archivos inseguros, el perfil se excluye y se muestra un aviso.

Si la TUI no puede verificar la instalación o el servicio de Bridge, revisa **Local Bridge** antes de cambiar o agregar sesiones. Ante un perfil inseguro o incompleto revisa propietario, permisos y enlaces. Conserva los archivos si aparece `.previous-PERFIL` tras una interrupción y recupera el directorio anterior solo si falta el perfil y has comprobado su procedencia.

### Git y GitHub

En **Integraciones → Git y GitHub**, elige una fila de github.com y **Verificar conexión**. Indica la carpeta del checkout. La TUI muestra por separado el login autenticado y el [autor efectivo de Git](https://git-scm.com/docs/git-var) en el checkout. Git resuelve `author.name` y `author.email` por encima de `user.name` y `user.email`. Si faltan datos, se indica «sin confirmar». **Editar autor Git** modifica la identidad global con consentimiento y las identidades locales mantienen su precedencia.

`@default` usa la configuración nativa de mantenimiento de [gh](https://cli.github.com/manual/gh_help_environment) y solo permite verificar. **Agregar cuenta** pide el login esperado y abre el [flujo web de gh](https://cli.github.com/manual/gh_auth_login) en un HOME temporal. Requiere `--insecure-storage` para evitar el llavero compartido. Con tu consentimiento guarda el token sin cifrar en `~/.config/project-os/github/LOGIN/hosts.yml` privado. Protege también las copias de seguridad de WSL.

**Reconectar cuenta** exige el mismo login antes de reemplazar la sesión local. **Desconectar cuenta** retira los archivos nativos `config.yml` y `hosts.yml` y la carpeta de esa fila. La revocación remota se gestiona en GitHub. Si esa sesión está en uso por otra comprobación de Luchtar, vuelve a intentarlo cuando termine. Las demás cuentas siguen disponibles. Evita editar estos archivos con otra CLI durante la operación.

Desde el checkout del Job, ChatGPT identifica la cuenta y el repositorio según el encargo y pregunta si hay ambigüedad. Consulta las filas con `luchtar github --accounts`. Ejecuta `luchtar github --account LOGIN --repo OWNER/REPO --verify`. Usa `@default` para la sesión nativa. Con una sola fila puedes omitir `--account`. Comprueba que el login devuelto coincide con el esperado.

La consulta requiere un único `origin` HTTPS coherente para lectura y envío. Comprueba la API y `git ls-remote` por separado con una misma copia temporal privada de `config.yml` y `hosts.yml`, sin heredar tokens. Si gh migra el formato, solo cambia la copia. Esta se elimina al finalizar, incluso si falla la consulta. Un repositorio público puede responder por HTTPS anónimo. El resultado acredita lectura en esa operación. Los comandos posteriores de Git y gh, el conector GitHub y los permisos de escritura se verifican por separado.

### Cloudflare Workers

En **Integraciones → Cloudflare**, cada cuenta tiene una fila y un menú con **Verificar conexión**, **Reconectar cuenta** y **Desconectar cuenta**. **Agregar cuenta** solicita el ID de destino, el tipo de API token y el valor en un campo oculto. Usa **Consultar versiones** para instalar o actualizar Wrangler cuando haga falta.

La fila `default` conserva el token original en su archivo privado, sin migrarlo. Las altas nuevas usan un archivo privado por ID. Un [token de usuario](https://developers.cloudflare.com/api/user/tokens/methods/verify/) para una cuenta nueva debe poder listar sus Workers. La consulta del usuario puede estar restringida. Un [token de cuenta](https://developers.cloudflare.com/api/accounts/tokens/methods/verify/) se verifica en su ámbito. Verificar la fila no acredita permisos de escritura.

Al cancelar o fallar una reconexión se conserva el acceso anterior. La retirada es local y afecta solo a la fila seleccionada. Los Jobs que ya recibieron el token conservan su copia en memoria. La revocación remota se gestiona en Cloudflare. ChatGPT resuelve [cuenta, Worker y entorno por Job](#publicación-precompilada-de-cloudflare) y pregunta si hay ambigüedad.

### Netlify CLI

**Integraciones → Netlify** muestra una fila OAuth por ID de usuario registrado y otra de servicio si hay una referencia PAT en Infisical. Abre una fila para verificar, reconectar o desconectar esa cuenta. La lista se prepara localmente. ChatGPT resuelve la identidad, el equipo y el sitio para [cada Job](#netlify-mediante-infisical) y pide el dato que falte si hay ambigüedad.

**Agregar cuenta** ejecuta el login nativo en un HOME temporal. La TUI comprueba el usuario antes de incorporar su entrada al [archivo de Netlify CLI](https://docs.netlify.com/api-and-cli-guides/cli-guides/get-started-with-cli/). En WSL usa almacenamiento privado en archivo con `NETLIFY_USE_LEGACY_AUTH_STORAGE=1`. No administra el llavero del sistema. Una reconexión exige el mismo ID y conserva la sesión anterior ante cancelación o fallo. La escritura se coordina entre operaciones de Luchtar. Evita editar la configuración con otra CLI al mismo tiempo.

**Desconectar cuenta** retira la entrada OAuth elegida y deja vacía la selección nativa si era la activa. Cada Job en curso conserva su credencial en memoria. La revocación remota se gestiona en Netlify. Retirar la referencia de servicio conserva el secreto remoto y las sesiones OAuth. Comprueba las dependencias de [la cuenta de servicio](#infisical) antes de reconfigurarla.

### Firebase CLI

En **Integraciones → Firebase**, usa **Conectar cuenta** para la primera sesión (`firebase login`) y **Agregar cuenta** para las siguientes (`firebase login:add`). Comprueba el correo en el navegador antes de autorizarlo.

Con una sesión verás el correo y sus acciones directamente. Con varias verás los correos de Firebase CLI y una marca junto a la cuenta predeterminada. Elige un correo para **Verificar conexión**, **Reconectar cuenta** o **Desconectar cuenta**. **Agregar cuenta** permanece en el menú principal de Firebase. Elegir un correo en la TUI conserva la cuenta predeterminada. **Verificar conexión** consulta la lista de proyectos con el correo elegido. Para una comprobación automática del ID exacto, usa el [comando por Job](#firebase-por-cuenta-y-proyecto).

En firebase-tools 16.0.1, `login --reauth --account` puede sustituir la cuenta predeterminada y `login:add CORREO` rechaza un correo ya registrado. Para recuperar una sesión, **Reconectar cuenta** muestra el correo seleccionado y los pasos nativos. Fuera de un proyecto, ejecuta `firebase login:add --no-localhost --interactive` sin correo y selecciona esa misma cuenta en el navegador. La CLI renueva la sesión de la cuenta que autorices allí. Después, vuelve a verificar el correo elegido. Usa `firebase login:list` en formato humano. Su variante JSON contiene credenciales.

**Desconectar cuenta** invoca `firebase logout CORREO` tras confirmación. Puede interrumpir los Jobs que usan esa sesión. Si retiras la cuenta predeterminada y quedan otras, Firebase CLI designa su reemplazo. Las sesiones de Google Cloud y sus ADC se gestionan aparte. `luchtar integrations --verify Firebase` consulta la sesión cuando hay una sola cuenta y devuelve `account_required` cuando hay varias. Consulta la [prueba aislada de TUI y Jobs](../local-bridge/WSL-VALIDATION.md#firebase-cli-y-jobs).

### Supabase CLI

En **Integraciones → Supabase** usa **Conectar cuenta** o **Agregar cuenta**. Con una sesión, las acciones aparecen junto al correo. Con varias, elige uno para **Verificar conexión**, **Reconectar cuenta** o **Desconectar cuenta**. Espera a que terminen los Jobs de esa cuenta antes de reconectarla o desconectarla.

La sesión predeterminada sigue en `~/.supabase`. En WSL, [la CLI usa un archivo de acceso por directorio](https://github.com/supabase/cli/blob/6666a6af5b243e968de4ff42a98dfe8133925682/apps/cli/src/auth/command-credentials.layer.ts#L483-L583). Para cada cuenta adicional Luchtar fija [`SUPABASE_HOME`](https://github.com/supabase/cli/blob/6666a6af5b243e968de4ff42a98dfe8133925682/apps/cli/src/shared/config/supabase-home.ts) en `~/.supabase/accounts/<correo>` solo en el proceso de la CLI. Trata la ruta como privada. Se requiere Supabase CLI 3.x desde 3.7.0 para administrar sesiones y seleccionar las adicionales. Se fija el perfil de servicio `supabase` y se desactiva el llavero compartido en esos procesos.

La CLI inicia sesión en un directorio temporal privado. Luchtar comprueba `whoami` antes de mover atómicamente el archivo creado por la CLI al destino elegido. No lee su contenido ni crea un registro de perfiles. Un alta duplicada, una cancelación o una reconexión con otro correo conservan las sesiones anteriores. La desconexión usa `logout` solo en la sesión elegida.

Los correos de directorios adicionales son etiquetas locales. Antes de pedir confirmación para reconectar o desconectar, la TUI consulta `whoami` en la sesión seleccionada. Vuelve a comprobar el correo y el ID justo antes de cambiarla. Al reconectar, el login nuevo debe acreditar los mismos dos datos. Si falta la identidad o no coincide, la operación se detiene sin retirar ni sustituir la sesión.

**Recuperación de una sesión vencida.** Comprueba la conexión y vuelve a abrir el menú. Si persiste el fallo, verifica en Supabase qué cuenta y directorio corresponden al acceso vencido. Si hay dudas o aparece otra identidad, conserva el directorio y resuelve la discrepancia antes de continuar. Con autorización y sin Jobs de esa cuenta, resguarda el archivo `access-token` afectado en un lugar privado fuera de Git y del directorio de sesiones. No muevas la carpeta completa de la cuenta predeterminada, que también contiene las adicionales. En ese mismo `SUPABASE_HOME`, usa `supabase login --profile supabase` y comprueba `supabase whoami --profile supabase` antes de volver a la TUI. Si falla, conserva el respaldo y restaura solo el archivo original en su ubicación sin sobrescribir otra sesión.

`luchtar integrations --verify Supabase` verifica identidad y acceso a la lista de proyectos con una cuenta. Con varias devuelve `account_required`. Una lista vacía no acredita acceso a ningún proyecto.

Desde el directorio del proyecto, cada Job identifica la cuenta esperada, el slug de la organización y la referencia de 20 letras minúsculas. El correo comprueba la identidad de la sesión existente. No cambia de cuenta.

```sh
luchtar supabase --account "$CORREO" --org "$SLUG" --project-ref "$REF" --verify
```

El contrato de [CLI 3.7.0](https://github.com/supabase/cli/tree/6666a6af5b243e968de4ff42a98dfe8133925682/apps/cli/src/commands) requiere una sesión de usuario para `whoami`, lectura de organizaciones y de proyectos. El Job contrasta correo e ID antes y después, cruza `orgs list` y `projects list` por slug, ID de organización y referencia exacta, sin inferir destinos por nombre. Ejecuta esas consultas fuera del checkout, descarta las variables `SUPABASE_*` heredadas y comprueba que el archivo de sesión se conserve durante las lecturas. Si la sesión es insuficiente, detente sin ampliar permisos.

Se admite un checkout sin vincular. Se comprueban en el directorio actual y sus ancestros los [vínculos nativos](https://github.com/supabase/cli/blob/6666a6af5b243e968de4ff42a98dfe8133925682/apps/cli/src/shared/config/link-snapshot.ts) de `supabase/.temp/{project-ref,linked-project.json}` y `supabase/.link.json`. Un dato ilegible, una rama activa distinta del proyecto, un vínculo contradictorio incluso heredado o un cambio de destino bloquean la verificación. No se ejecutan `link`, `unlink` ni migraciones.

`SUPABASE_PROJECT_VERIFIED` y exit 0 confirman visibilidad de metadatos y estado `ACTIVE_HEALTHY` en ese momento. Un proyecto pausado puede ser visible y fallar esta comprobación. Exit 2 indica argumentos inválidos y exit 1 una comprobación fallida. Ante cualquier error detén la operación. El resultado no acredita acceso a la base de datos, no concede escritura ni bloquea cambios posteriores. Toda operación posterior necesita autorización, la misma sesión y el mismo destino explícito (`--remote="$REF"` en comandos compatibles). Ejecutar `supabase` directamente sin indicar el directorio de la cuenta adicional usa la configuración nativa predeterminada.

### Sentry CLI

Usa [Sentry CLI](https://cli.sentry.dev/getting-started/) (`sentry` en el PATH de Ubuntu, contrato contrastado con [4.9.0](https://github.com/getsentry/toolkit/tree/cli%404.9.0/packages/cli)). El ejecutable anterior `sentry-cli` y el DSN de ingestión no sirven para este flujo. La instalación queda a cargo del operador.

En **Integraciones → Sentry**, conecta la cuenta de sentry.io mediante [OAuth nativo](https://cli.sentry.dev/commands/auth/). Se solicitan `project:read` y `org:read`. La CLI conserva las sesiones y puede cambiar la activa al conectar. El menú muestra los correos locales y permite reconectar por correo o desconectar por identificador nativo con confirmación. Evita cambios de sesión durante Jobs. No pegues tokens ni códigos de acceso en el chat.

`luchtar integrations --verify Sentry` observa la disponibilidad local de sesiones. Para comprobar acceso desde un Job, indica el correo y los dos slugs exactos.

```sh
luchtar sentry --account "$CUENTA" --org "$ORG" --project "$PROYECTO" --verify
```

`SENTRY_PROJECT_VERIFIED` confirma que la [lectura del proyecto](https://docs.sentry.io/api/projects/retrieve-a-project/) devolvió la organización y el proyecto pedidos. No acredita acceso a eventos. El Job utiliza el almacén predeterminado de la CLI, ignora tokens y destinos heredados, y se detiene ante rutas de configuración personalizadas, archivos globales `.sentryclirc` o cuentas que no puede identificar. La CLI puede renovar su propia sesión.

Con varias sesiones, [`sentry api`](https://cli.sentry.dev/commands/api/) puede elegir otra cuenta por organización. La verificación del proyecto exige una sola sesión coincidente y vuelve a comprobarla al terminar. No cambia la activa. El estado local y el acceso del conector de chat son independientes del resultado del Job. Consulta la [prueba de aceptación](../local-bridge/WSL-VALIDATION.md#sentry-cli-y-jobs).

### AWS CLI v2 por perfil

En **Integraciones → AWS CLI v2**, conserva `default` sin migración. **Agregar perfil SSO con nombre** abre el mismo [asistente de IAM Identity Center](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sso.html) por código de dispositivo. Elige un nombre libre de hasta 64 caracteres ASCII, con letra o número inicial y luego letras, números, puntos, guiones o guiones bajos. Se gestionan las secciones nativas `[default]` y `[profile NOMBRE]`. La sesión identifica el portal y su región. Varios perfiles de la misma identidad pueden compartirla y elegir cuentas, roles o regiones de trabajo distintos. Para otra identidad usa otra sesión y una ventana privada.

Para una tarea excepcional que requiera root, elige **Conectar root de consola con nombre**. Usa un perfil distinto de `default`, indica los 12 dígitos de la cuenta y confirma. [AWS CLI v2](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sign-in.html) pide la región si falta. Abre el enlace de `aws login --remote` en una ventana privada e ingresa el código solo en la CLI. La TUI exige la cuenta y el ARN root exactos en STS antes de guardar. La caché de AWS puede cambiar incluso si falla la verificación. Prefiere SSO para el trabajo habitual.

También puedes verificar, renovar o cerrar una sesión root de un perfil con nombre creado desde la CLI. **Cerrar sesión root y eliminar perfil local** ejecuta `aws logout --profile NOMBRE` antes de retirar el perfil. Si otro perfil depende de ese acceso o comparte la sesión, se bloquea el cierre. El comando `luchtar aws` sigue limitado a SSO.

Con un perfil ves directamente sus acciones. Con varios, elige por nombre, cuenta, rol y región. **Renovar sesión SSO** mantiene la asignación. **Cambiar cuenta SSO de default** sustituye esa asignación tras verificarla. Para volver a usar el mismo nombre, elige **Agregar perfil SSO con nombre**.

Al confirmar la eliminación de un perfil local, incluido `default`, se quitan sus secciones completas de `~/.aws/config` y `~/.aws/credentials` donde existan. Esto incluye la región, el formato, los ajustes y las claves locales del perfil. No se revocan claves en AWS. Si otro perfil depende del elegido, se bloquea la eliminación. **Eliminar perfil SSO local** conserva los demás perfiles, las secciones de sesión SSO y la caché. Evita el [cierre global](https://docs.aws.amazon.com/cli/latest/reference/sso/logout.html). La CLI puede actualizar una sesión compartida incluso al cancelar.

`luchtar integrations --verify 'AWS CLI v2'` conserva la comprobación de `default`. Para un Job usa el perfil explícito en **cada operación**. Estas dos lecturas corresponden a Jobs autorizados con regiones de trabajo configuradas por perfil.

```sh
luchtar aws --profile default ec2 describe-instances --cli-input-json '{"MaxResults":5}'
luchtar aws --profile qa ec2 describe-instances --cli-input-json '{"MaxResults":5}'
```

`luchtar aws --profile NOMBRE --verify` comprueba solo la identidad. Con `--verify --bucket NOMBRE` también ejecuta [HeadBucket](https://docs.aws.amazon.com/cli/latest/reference/s3api/head-bucket.html) para un bucket de uso general. Exige que el propietario coincida con la cuenta SSO verificada. Esta consulta no enumera objetos ni demuestra acceso de escritura. Un fallo puede indicar falta de permiso, cuenta incorrecta o un destino inexistente.

La forma `luchtar aws --profile NOMBRE SERVICIO OPERACIÓN` admite como única opción adicional `--cli-input-json` con un objeto literal. Usa operaciones de API nativas, argumentos sin secretos y protege la salida del recurso. El proceso recibe una copia temporal de la asignación SSO y su región, sin credenciales alternativas ni variables AWS heredadas. STS debe confirmar la cuenta y el rol de ese perfil en la misma invocación. Si falta, cambia durante la comprobación o falla la identidad, la operación se bloquea. El comando devuelve el código de la operación cuando llega a ejecutarla. La protección se limita a esta vía explícita. La terminal y los demás Jobs conservan su entorno.

Si la sesión venció, renuévala. Si falta una cuenta o un rol, comprueba la asignación en el portal. Si STS confirma la identidad pero el servicio deniega el acceso, revisa permisos, recurso y región. Consulta la [prueba aislada de TUI y Jobs](../local-bridge/WSL-VALIDATION.md#aws-cli-v2-y-jobs).

### OCI CLI por perfil

En **Integraciones → OCI CLI**, **Conectar cuenta** prepara `DEFAULT`. Para agregar otro [perfil nativo](https://docs.oracle.com/en-us/iaas/Content/API/Concepts/sdkconfig.htm) elige **Agregar perfil con nombre**. Usa hasta 64 caracteres ASCII, primero letra o número y luego letras, números, puntos, guiones o guiones bajos. Se reserva `DEFAULT` en cualquier combinación de mayúsculas y minúsculas.

- **Reutilizar acceso de DEFAULT** (u otro perfil completo) permite elegir una región de trabajo. Valida la configuración y la presencia de la clave local antes de guardar. El nuevo perfil comparte usuario, tenancy, huella y ruta de la clave con el original. Conserva el original sin copiar la clave ni la frase, abrir el navegador o registrar otra clave. Cambiar de región no concede permisos.
- **Conectar otra cuenta por navegador** registra una clave nueva. Elige **N** para automatización o **S** para protegerla con una frase que solo se pide en la terminal. Abre el único enlace de la CLI una vez y mantén abierta la terminal. No compartas el enlace. Si Oracle indica el límite de tres claves API del usuario, el alta se detiene sin ofrecer borrar claves. Para la misma identidad usa la opción de reutilizar acceso.

Con varios perfiles, la lista aparece al entrar. Selecciona un nombre para ver su región, estado y acciones. Con uno solo verás sus acciones directamente. Al abrir un perfil existente se comprueba el acceso sin pedir la frase. **Verificar conexión** usa [`oci iam region list`](https://docs.oracle.com/en-us/iaas/tools/oci-cli/latest/oci_cli_docs/cmdref/iam/region/list.html) y permite desbloquear la clave en la terminal. **Desconectar localmente** retira la sección elegida y conserva las claves, incluso las compartidas. Si otros perfiles dependen de valores de `DEFAULT`, el asistente bloquea cambios que los afectarían.

El navegador puede mostrar la autorización completada mientras el asistente aún procesa la sesión. Después, OCI CLI consulta la región principal (`ListRegionSubscriptions`) e intenta registrar la clave (`UploadApiKey`). Si falla, la TUI indica la etapa y la causa que pudo comprobar. Cuando el asistente no llegó a cargar la clave, corrige primero el problema indicado. Si la carga quedó sin confirmar, revisa las claves API del usuario en Oracle antes de reintentar. Para informar del fallo basta con la etapa y la categoría. No compartas el enlace de autorización ni la salida nativa.

El alta por navegador termina al confirmar la carga, comprobar localmente que la clave privada corresponde al usuario y la huella del registro, y guardar el perfil. Después elige **Verificar conexión**. Un fallo de esa consulta conserva el perfil y la clave. Revisa la firma, la región y el acceso a [ListRegions](https://docs.oracle.com/en-us/iaas/Content/Identity/policyreference/iampolicyreference.htm) antes de intentar otra alta.

Si falla el alta, se descarta el intento sin crear registros para retomar. Tras una carga confirmada se intenta [revocar la clave nueva](https://docs.oracle.com/en-us/iaas/tools/oci-cli/latest/oci_cli_docs/cmdref/iam/user/api-key/delete.html) con la sesión temporal del navegador. Si falla la reversión (`DeleteApiKey`), se muestra también su causa. Si la CLI se interrumpe o la reversión queda sin confirmar, revisa las claves API antes de reintentar. Si el guardado local es incierto, se protege cualquier clave que pueda estar en uso. Comprueba la conexión antes de retirar una clave.

Los registros pendientes de versiones anteriores se identifican en el perfil. Puedes retomar la clave desde **Conectar cuenta** o **Cambiar cuenta o clave**. Para quitar el registro, elige **Descartar registro pendiente**, identifica el intento y confirma. Se retira solo el registro local. Tanto las claves como el perfil activo se conservan.

`luchtar integrations --verify 'OCI CLI'` conserva la verificación de `DEFAULT`. Para Jobs elige un perfil con usuario, tenancy, huella, ruta de clave y región explícitos. Cada invocación aísla esos campos en memoria y descarta variables OCI, preferencias y frases guardadas. Si aparece `interaction_required`, la operación se detiene antes de consultar el compartimento.

```sh
luchtar oci --profile DEFAULT --verify
luchtar oci --profile qa --verify --compartment-id "$TENANCY_OCID"
luchtar oci --profile qa --verify --compartment-id "$COMPARTMENT_OCID"
```

Las tres lecturas comprueban `ListRegions`. Sin compartimento, el éxito se comunica con `OCI_REGIONS_VERIFIED`. La lista devuelta no se imprime ni acredita suscripciones regionales. Para la raíz usa el OCID de la tenancy del perfil. Una raíz ajena se rechaza antes de consultar OCI. Para un compartimento hijo usa su propio OCID. En ambos casos [GetCompartment](https://docs.oracle.com/en-us/iaas/tools/oci-cli/latest/oci_cli_docs/cmdref/iam/compartment/get.html) debe devolver exactamente el OCID solicitado para obtener `OCI_COMPARTMENT_VERIFIED`. Ver el compartimento no acredita acceso a sus recursos. Consulta la [validación de TUI y Jobs](../local-bridge/WSL-VALIDATION.md#oci-cli-y-jobs).

### Google Cloud CLI por cuenta y proyecto

En **Integraciones → Google Cloud CLI** verás las acciones directamente si hay una sola cuenta. Con varias, elige un correo de la [lista nativa](https://docs.cloud.google.com/sdk/gcloud/reference/auth/list). **Agregar cuenta** pide el correo y abre el flujo de [gcloud auth login](https://docs.cloud.google.com/sdk/gcloud/reference/auth/login) con `--no-activate --no-launch-browser`. Abre el enlace en un navegador de confianza y completa la autorización en tu terminal. **Reconectar cuenta** solicita una autorización nueva para ese correo. Conserva la cuenta y el proyecto activos. Las credenciales predeterminadas de aplicaciones (ADC), Firebase y Drive se administran por separado.

**Verificar proyecto** pide el ID del proyecto. Para un Job especifica ambos identificadores en cada operación.

```sh
luchtar gcloud --account "$CUENTA" --project "$PROYECTO" --verify
```

La cuenta debe estar en gcloud. Si falta, la operación se detiene. La lectura usa [projects describe](https://docs.cloud.google.com/sdk/gcloud/reference/projects/describe) con `--account` y `--project` explícitos y requiere `resourcemanager.projects.get`. Solo devuelve `GCLOUD_PROJECT_VERIFIED` si coincide el ID. Esto acredita la lectura del proyecto. Los permisos de cada recurso se verifican por separado. `luchtar integrations --verify 'Google Cloud CLI'` solo comprueba si hay un token disponible para la cuenta activa o la única almacenada, incluso de caché.

**Revocar acceso de esta cuenta** solicita confirmación. [La revocación de un usuario](https://docs.cloud.google.com/sdk/gcloud/reference/auth/revoke) invalida su token y puede interrumpir otras operaciones que lo utilicen. Para cambiar de cuenta basta elegir otra. Consulta la [prueba en TUI y Jobs](../local-bridge/WSL-VALIDATION.md#google-cloud-cli-y-jobs).

### ADB

En **Integraciones → ADB** puedes administrar un teléfono USB. Si ya estaba registrado, se conserva aunque esté desenchufado. **Verificar conexión USB** compara la identidad del teléfono con el registro y consulta su autorización ADB. **Desconectar dispositivo** retira el registro y su supervisor. Se conservan la autorización RSA de Android, el uso compartido de Windows y las conexiones TCP. Para cambiar de teléfono, desconecta primero el anterior desde el menú.

Los emuladores del servidor ADB en ejecución aparecen en el menú con su estado. La lista se actualiza automáticamente y con F5. Selecciona una fila para volver a verificar ese transporte. No necesitan registro. Abrir el menú no inicia el servidor, no conecta equipos ni instala aplicaciones.

**Conectar por TCP** acepta un destino `host:puerto` o `[IPv6]:puerto` ya habilitado. Conserva el campo vacío para verificar el transporte actual. **Verificar otro transporte** permite elegir entre varios destinos. Estas consultas explícitas con el cliente nativo pueden iniciar el servidor ADB local.

**Desconectar TCP** ofrece solo destinos TCP explícitos. Tras confirmar, vuelve a comprobar el destino y su ID antes de solicitar la retirada. Mientras el Bridge no declare qué transporte usa cada Job, se aplaza la retirada si hay Jobs activos, en cola o sin verificar. La consulta sigue disponible. Si falla la operación, falta el ID o cambia el inventario de otros destinos, comprueba el estado antes de reintentar. Para recuperar el acceso, usa **Conectar por TCP** con el mismo endpoint.

**Prueba en emuladores descartables autorizados.** Con dos destinos TCP de prueba ya disponibles, verifica cada uno. Cancela la retirada del primero y comprueba que ambos siguen conectados. Repite con un Job de prueba activo y verifica que se conserva la conexión. Al finalizar el Job, retira solo el primero, verifica el segundo y reconecta el primero. Si cambia el ID entre selección y confirmación, debe conservarse la nueva conexión. No uses dispositivos personales ni abras puertos para esta comprobación.

Para detectar una aplicación, vincular el destino y sincronizar acciones, consulta [sesiones de QA por Job](../local-bridge/README.md#sesiones-de-qa-por-job). El [alcance de QA y vídeo en directo](https://github.com/codefusion-repo/project-os-v3/issues/17) distingue las escenas de laboratorio de las capacidades que ofrece cada aplicación. El registro descrito a continuación habilita el transporte USB durante un encargo autorizado.

Para depurar juegos desde un Job visual, consulta [muestreo de baja latencia](../local-bridge/README.md#muestreo-de-baja-latencia) y [control del tiempo de simulación](../local-bridge/README.md#control-del-tiempo-de-simulación). La pausa, la velocidad reducida y el avance por pasos requieren una integración de QA con el juego. La conexión ADB por sí sola no acredita estas capacidades.

#### QA Android

El [flujo de usuario](../README.md#qa-android-asistido) cubre el registro, la preparación y la revisión. El [contrato de grabación](../local-bridge/README.md#grabar-una-sesión-asistida) define la solicitud y sus resultados.

#### Recuperación USB/IP de Android físico

El propietario de Windows puede registrar **un dispositivo por distribución**. La configuración persiste. La recuperación solo se solicita durante una sesión de QA. Es independiente del menú TCP y de los emuladores.

1. Actualiza el [comando de Windows](../README.md#registrar-el-comando-una-vez) y abre `luchtar` para renovar la entrada protegida de Ubuntu. Actualizar solo el Bridge no cambia estos dos componentes. Requiere Windows PowerShell, el Programador de tareas, [usbipd-win](https://github.com/dorssel/usbipd-win) con `state` JSON y una cuenta operativa con grupo privado.
2. Conecta un único teléfono con depuración USB. En **Integraciones → ADB → Agregar dispositivo**, Windows detecta la interfaz ADB y pide confirmar el alta. Si el teléfono aún no está compartido, Windows solicitará permiso de administrador para compartirlo con WSL. [Microsoft documenta los efectos de compartir el dispositivo](https://learn.microsoft.com/windows/wsl/connect-usb). El menú no pide datos de hardware.
3. Luchtar usa USB/IP temporalmente para comprobar en Linux que la identidad y la interfaz coinciden. Después devuelve el dispositivo a Windows e inicia el supervisor del usuario. Acepta la autorización de depuración de Android si corresponde y verifica el estado en ADB. Si hay Jobs activos, en cola, sin verificar o una reserva USB, espera a que terminen antes de cambiar el registro.
4. Elige la ruta del encargo. Si el servidor ADB de Windows ya ve el teléfono, usa el [canal protegido por Job](../local-bridge/README.md#recuperar-la-detección-del-teléfono) con `android_qa` y `usb_id="auto"`, sin reserva USB/IP. Para USB/IP el agente abre un Job terminal auxiliar en un directorio privado independiente del proyecto con `command: ["/usr/local/sbin/luchtar","usb-session","900"]`. La duración se expresa en segundos (1 a 3600). Solo admite una reserva simultánea. Lee las transiciones por `get_job_evidence` mientras el Job siga activo. `USB_WAITING_DEVICE` indica que aún falta una coincidencia única. `USB_WAITING_ACCESS` espera el permiso de Linux. `USB_READY` acredita acceso al nodo. Comprueba además RSA, transporte USB, serie, estado `device`, arranque, perfil, paquete y foco antes de operar. Si Android solicita autorización RSA, valida la huella del equipo. Evita destinos ADB implícitos.
5. Al reconectar, el agente debe volver a resolver el transporte y las comprobaciones de destino antes de continuar. No reenvíes gestos de resultado incierto. Usa la misma reserva para Jobs consecutivos del encargo. Al terminar, cierra los clientes propios, cancela solo la reserva con `cancel_job` y comprueba la limpieza. Si se reinicia WSL, la reserva anterior acaba. Con el encargo todavía vigente, el agente abre una nueva tras reconciliar el Job anterior.

La CLI sigue admitiendo `luchtar -AndroidUsb Registrar -BusId BUSID` para un dispositivo ya compartido. En ese flujo manual identifica el puerto con `usbipd list` y, si hace falta, usa `usbipd bind --busid BUSID` como administrador. No publiques el inventario. Para el flujo desde el menú, actualiza también el comando de Windows después de actualizar la instalación de Luchtar.

Para un teléfono ya registrado, actualiza una vez el Bridge y el [comando de Windows](../README.md#registrar-el-comando-una-vez). La tarea existente carga el comando nuevo al siguiente inicio de sesión de Windows. Para disponer del inventario en la sesión actual, con Luchtar en marcha y sin reserva USB, ejecuta `luchtar -AndroidUsb Actualizar`. Sincroniza el inventario una vez sin detener la tarea ni cambiar la inscripción. Cuando WSL está en marcha y la reserva está libre, el supervisor obtiene el VID:PID de la coincidencia única sin conectar el dispositivo a Linux ni conceder permisos USB. El emulador funciona sin tarea USB.

Consulta `luchtar -AndroidUsb Estado`. Distingue la tarea de Windows, la reserva y la conexión de un cliente USB/IP. Una tarea en ejecución o una conexión a un cliente no acreditan el acceso desde WSL ni la autorización RSA. Si falta una coincidencia única, comprueba el cable, la identidad y el uso compartido. Si sigue pendiente la conexión, revisa el último fallo del supervisor. La fase indica si falló WSL, la reserva, el inventario, la conexión o los permisos. Cada llamada a `usbipd state` o `attach` dispone de 15 s para ejecutar y leer ambas salidas. Si vence el plazo, el supervisor limita la limpieza al cliente que inició, indica `usbipd timeout` y muestra la espera de reintento (6, 12, 24 y hasta 30 s). Si hubo otro fallo de usbipd, muestra el código de salida cuando esté disponible. Antes de volver a conectar, resuelve de nuevo el destino, comprueba la reserva después del último inventario y reutiliza una conexión ya observada. Vuelve a comprobar la reserva antes de solicitar permisos. El plazo del cliente no recorta la reserva ni detiene la restauración de permisos de WSL. Solo se guarda un valor volátil por usuario y distribución, sin salida nativa ni identificadores del móvil. Se limpia al completar un ciclo sin error o al revocar. Durante una concesión activa puede seguir visible el fallo anterior.

La tarea limitada inicia Windows PowerShell mediante `conhost.exe --headless` para evitar una pestaña vacía. Si ya registraste el móvil con la acción anterior, renueva el [comando de Windows](../README.md#registrar-el-comando-una-vez) tras integrar el cambio. Cuando no haya reserva USB ejecuta una vez `luchtar -AndroidUsb Actualizar` con el mismo usuario y distribución. Solo sustituye la acción reconocida. Conserva la confianza y deja acabar la instancia actual. El nuevo arranque se aplica al próximo inicio de sesión de Windows. No cierres la sesión mientras haya Jobs activos. Comprueba allí `Estado` y valida una reconexión durante una reserva antes de dar por recuperado el dispositivo.

Para retirar la confianza, termina las operaciones propias y ejecuta `luchtar -AndroidUsb Revocar`. La revocación corta la reserva y espera la restauración de permisos antes de eliminar el registro y retirar la tarea. Si queda pendiente o falla la retirada de la tarea, repite `Revocar`. La operación admite reintentos incluso si el registro ya se eliminó. No se desconectan a la fuerza otros clientes ni se deshace el uso compartido en Windows. Si también quieres retirarlo, verifica el destino y el uso por otras distribuciones antes de usar `usbipd detach` o `usbipd unbind`. La confianza RSA se gestiona aparte en Android.

### Google Play

Para [distribuir pruebas internas](../README.md#pruebas-internas-en-google-play), reutiliza la sesión de gcloud y la cuenta de publicación autorizada. Pide permiso antes de crear otra. El mensaje de ayuda al conectar la cuenta es opcional y no se envía automáticamente. Antes del primer Job, comprueba estas API en el proyecto de Google Cloud y pide al administrador que habilite las que falten.

- [IAM Service Account Credentials API](https://console.cloud.google.com/apis/library/iamcredentials.googleapis.com) (`iamcredentials.googleapis.com`) permite solicitar un token temporal para la cuenta de servicio.
- [Google Play Android Developer API](https://console.cloud.google.com/apis/library/androidpublisher.googleapis.com) (`androidpublisher.googleapis.com`, Android Publisher) permite consultar lanzamientos y operar sobre las apps autorizadas.

Habilitar las APIs no concede acceso a una app. En **Play Console → Usuarios y permisos**, comprueba que el correo de la cuenta de servicio tenga acceso a la app concreta con los permisos mínimos para la operación. Consulta la [guía de Google](https://developers.google.com/android-publisher/getting_started).

Ejecuta las operaciones de Play desde Jobs. En cada consulta o publicación indica la cuenta de origen (`CUENTA`) y el correo de la cuenta de servicio (`SERVICIO`). Si el origen no está disponible, el Job se detiene. No hay un perfil de Play ni un destino predeterminado. Cualquier referencia local creada por versiones anteriores queda intacta y se ignora.

```sh
luchtar play --account "$CUENTA" --service-account "$SERVICIO" --verify
```

**Verificar identidad** exige una sesión de gcloud y acceso previo a [IAM Credentials](https://cloud.google.com/iam/docs/reference/credentials/rest/v1/projects.serviceAccounts/generateAccessToken) con `iam.serviceAccounts.getAccessToken` sobre esa cuenta de servicio. Usa una identidad dedicada con privilegios mínimos. Delegar permite actuar como ella. El SDK puede mantener su caché y reafirmar permisos locales. Luchtar solicita un token de 5 minutos con alcance `androidpublisher` y lo mantiene en memoria. `PLAY_TOKEN_ISSUED ACCESS_NOT_CHECKED` solo acredita la emisión por IAM. No descargues claves JSON ni pegues tokens en el chat.

**Consultar lanzamientos** requiere además [Android Publisher habilitada y acceso en Play Console](https://developers.google.com/android-publisher/getting_started) para esa cuenta de servicio y app. Usa el ID de aplicación Android y el [identificador del track](https://developers.google.com/android-publisher/tracks) en esa operación. Se admiten letras y dígitos ASCII y, después del primer carácter, punto, guion, guion bajo y dos puntos (máximo 128 caracteres).

```sh
luchtar play --account "$CUENTA" --service-account "$SERVICIO" --package "$PAQUETE" --track "$TRACK" --verify
```

`PLAY_TRACK_READ_VERIFIED` indica lectura y el número de lanzamientos devueltos. [La consulta directa](https://developers.google.com/android-publisher/api-ref/rest/v3/applications.tracks.releases/list) devuelve hasta 20 lanzamientos no obsoletos, con estado y códigos de versión cuando están disponibles. Un resultado vacío no acredita una versión publicada. Un 403 exige revisar el acceso o la API de la etapa indicada. La consulta no crea ediciones ni acredita permisos de publicación. Se usa la API directamente para evitar instalar [Fastlane](https://docs.fastlane.tools/actions/upload_to_play_store/) para esta lectura.

Antes de distribuir, el titular debe completar registro, verificaciones, acuerdos, alta de la app, firma de distribución y declaraciones aplicables en Play Console. Para cuentas personales creadas después del 13 de noviembre de 2023, [Google exige una prueba cerrada](https://support.google.com/googleplay/android-developer/answer/14151465) con al menos 12 participantes inscritos continuamente durante 14 días antes de solicitar acceso a producción. Comprueba los requisitos vigentes de tu cuenta en la consola. [Validación mediante Jobs](../local-bridge/WSL-VALIDATION.md#google-play-y-jobs).

#### Pruebas internas desde un AAB firmado

Usa un AAB de distribución de la revisión aprobada. Conserva la evidencia del build y toma de ella el SHA-256 del archivo y el `versionCode`. Obtén por separado la huella del certificado de **subida** registrado en Play Console. Ambas huellas se pasan como 64 caracteres hexadecimales en minúsculas sin separadores. No uses el certificado de firma de Google, la clave QA ni un APK. El comando no compila, firma ni solicita claves privadas.

Con JDK 17 y Android SDK gestionados por Luchtar, comprueba localmente la copia del archivo, las firmas de sus entradas, el paquete y la versión del manifiesto. Esta comprobación no solicita un token ni acredita que Google vaya a aceptar el bundle.

```sh
luchtar play --check-bundle --aab "$AAB" --sha256 "$SHA256" --cert-sha256 "$CERTIFICADO" \
  --package "$PAQUETE" --version-code "$VERSION"
```

**Publicación real desde un Job.** Validar el archivo no autoriza distribuirlo. Confirma antes la autorización del titular, la primera carga manual cuando corresponda, el certificado y el permiso de la cuenta de servicio para distribuir en pruebas. Comprueba en Play Console que no hay ediciones, cambios pendientes ni otra publicación en curso. Reserva la app y esa identidad durante toda la operación. [Crear una edición](https://developers.google.com/android-publisher/edits) puede invalidar otra de la misma identidad. El bloqueo de Luchtar solo coordina Jobs del mismo usuario local. El [commit](https://developers.google.com/android-publisher/api-ref/rest/v3/edits/commit) pide bloquearse ante una revisión en curso.

Confirma el identificador de pruebas internas para móvil antes de ejecutar. La [guía de Google](https://developers.google.com/android-publisher/tracks) indica `qa` y [Fastlane](https://docs.fastlane.tools/actions/upload_to_play_store/) usa `internal`. No elijas un track personalizado. La operación exige un único candidato coincidente en la edición y se detiene si aparecen ambos. Sustituye como máximo una entrega completada de una sola versión anterior. La [subida](https://developers.google.com/android-publisher/api-ref/rest/v3/edits.bundles/upload) reutiliza el archivo comprobado en esta invocación y valida su digest y versión antes de asignarlo a los testers.

```sh
luchtar play --publish-internal --account "$CUENTA" --service-account "$SERVICIO" \
  --package "$PAQUETE" --track "$TRACK" --version-code "$VERSION" \
  --aab "$AAB" --sha256 "$SHA256" --cert-sha256 "$CERTIFICADO"
```

Solo la relectura de la versión como `PUBLISHED` devuelve 0. Otro estado observado devuelve 3 y requiere seguimiento. Tras un error o interrupción, consulta el track con `--verify` y contrasta la edición, el código de versión y el bundle en Play Console antes de decidir si procede reintentar. Una edición sin commit puede seguir abierta hasta caducar. No hay reintento automático ni rollback de una versión distribuida.

## Memoria compartida

### Vinculación y CLI

El [alta del proyecto](../README.md#proyectos-y-memoria) vincula los repositorios a un historial por operador. Los agentes de terminal lo usan localmente. Al configurar Local Bridge, la copia del historial requiere confirmación y se emite una referencia privada para ChatGPT. Los informes de ejecución quedan en GitHub.

La búsqueda local es acotada. Excluye la instalación central y admite el checkout de desarrollo de Luchtar. Las rutas privadas de la lista anterior sirven para localizar repositorios, incluso si quedaron fuera de la búsqueda. Luchtar conserva esa lista sin modificarla. Detectar un repositorio no activa la memoria ni concede acceso.

En **Proyectos** selecciona un proyecto para consultar su estado y sus miembros. **Editar repositorios** parte de la selección actual. Si falta un checkout, ingresa su ruta o desmárcalo para retirarlo. Si el proyecto o los orígenes cambiaron mientras elegías, Luchtar rechaza la operación. Vuelve a abrir el proyecto para revisar la selección actual. **Mostrar referencia de Browser Chat** recupera la referencia vigente. En **Job Monitor → Filtrar por proyecto** puedes consultar [todos los Jobs de sus repositorios](../local-bridge/README.md#admisión-y-limpieza).

En una terminal interactiva, `luchtar memory bind` también guarda el proyecto en un paso. Ejecuta este ejemplo en la carpeta que contiene ambos checkouts.

```sh
luchtar memory bind "Tienda" ./frontend ./backend
luchtar memory projects
```

Para un proyecto nuevo sin rutas se toma el checkout actual. Para uno existente, `luchtar memory bind "Tienda"` recupera la referencia o reactiva el proyecto. Si especificas rutas reemplazas la lista completa, igual que con **Editar repositorios**. Mantener el proyecto activo conserva su referencia. Un cambio de miembros invalida los permisos anteriores de chats y Jobs. El siguiente acceso de Browser Chat requiere otra lectura con la misma referencia.

Al elegir **Desactivar memoria** o ejecutar `luchtar memory unbind "Tienda"`, confirma el nombre para revocar el acceso sin borrar notas. Para cambiar los miembros antes de devolverles acceso, usa **Editar repositorios y reactivar**. Al reactivar se genera otra referencia. Reemplaza el bloque privado. Un chat asociado nunca puede pasar a otro proyecto.

### Primer acceso y continuidad

Al abrir una conversación el agente envía el bloque privado a `memory_context`. Recibe `project`, `repositories` y la memoria. En el mismo chat puede omitir la referencia. Si el operador tiene dos repositorios con el PR #17 y el encargo no los distingue, confirma cuál debe modificarse. Ambos comparten la misma memoria.

En terminal, abre cualquiera de los checkouts registrados. La CLI exige un origen GitHub local verificable. Un Job requiere también el permiso de la conversación en el momento de enviarlo. Desde un checkout ajeno no podrá abrir la memoria. El nombre opcional después de `read`, `suggest` o `write` solo verifica el origen. Si un repositorio pertenece a varios proyectos activos, la terminal independiente rechaza la ambigüedad con `MEMORY_AMBIGUOUS_PROJECT`. Un Job con asociación válida puede distinguirlos. Ante un desacuerdo detén el acceso y revisa la configuración del proyecto.

Ejemplo para un proyecto de ensayo vacío. Desde el frontend comprueba la versión y utiliza la última observada.

```sh
luchtar memory read
luchtar memory write <<'JSON'
{"request_key":"fechas-1","expected_version":0,"topic":"api.fechas","kind":"decision","summary":"La API entrega fechas UTC en formato ISO 8601.","repositories":["equipo/frontend","equipo/backend"]}
JSON
```

Desde el backend verifica la misma decisión con `luchtar memory read --after 0`. En Browser Chat pide los cambios desde la versión 0. La etiqueta de repositorios aporta contexto y nunca crea un segundo historial.

### Migración desde la 2.8

Al guardar un proyecto nuevo se incorporan los historiales disponibles de sus repositorios y de las parejas que siguen enlazadas dentro del conjunto. El resultado muestra cuántas versiones se incorporaron de cada origen. Las notas se copian una vez, se ordenan por fecha y se ajustan las referencias entre versiones. Si varios recuerdos usan el mismo tema, el último queda vigente y los anteriores siguen accesibles. Los originales permanecen intactos. Las altas posteriores y la edición de miembros no duplican esos datos. Las asociaciones por conversación de la 2.8 no conceden permisos en la 2.8.1.

### Consultar y proponer

Empieza con los temas vigentes. Usa `--after` al retomar, `--topic` para un tema o `--version` para un antecedente. Al buscar, comprueba `current`, los límites y `needs_verification`. Amplía solo si falta información. Una coincidencia ampliada es una pista que requiere comprobación.

```sh
luchtar memory read --query "renovación de sesión" --expand
luchtar memory read --query "renovación de sesión" --depth 1 --max-tokens 2048
luchtar memory suggest <<'JSON'
{"fragments":["Decisión: la vista conserva el formulario durante la renovación de sesión."]}
JSON
```

En Browser Chat usa `search.query`, `search.expand` y `search.depth`. Las [sugerencias](../local-bridge/README.md#extracción-selectiva) requieren revisión y escritura explícita. Comprueba fuentes y permisos aparte con `github_context` para issues y con GitHub para PR. Consulta el [contrato de memoria](../local-bridge/README.md#memoria-de-proyecto), el [modelo local opcional](../local-bridge/README.md#modelo-local-opcional) y el [reordenador](../local-bridge/README.md#reordenación-por-relevancia). Para usar la 2.8.1 actualiza la distribución, el runtime y el catálogo MCP.

## Selector opcional de Project OS

Usa [el adaptador de Browser Chat](../adapters/browser-chat.md) en las instrucciones del proyecto de ChatGPT y [el de terminal](../adapters/terminal-agent.md) en `AGENTS.md`. En instalaciones anteriores sustituye los puntos de entrada durante la adopción autorizada y conserva las notas técnicas propias. No se modifican automáticamente los proyectos existentes.

`luchtar --methodology` muestra el SHA y el contenido verificado de `PROJECT_OS.md` sin guardar un prompt. Browser Chat obtiene el mismo archivo con `methodology_context()`. Si migras desde la selección de documentos, quita los argumentos `workflow`, `skills` y `templates` de esa llamada y actualiza el esquema MCP del cliente.

El selector prepara el encargo sin ejecutarlo. `--workflow` sigue identificando la operación. Elimina `--skill` de llamadas antiguas. Para un prototipo usa `--prototype` con el objetivo. Por ejemplo, desde la carpeta del proyecto sustituye el repositorio y el número de issue.

```sh
luchtar --list
luchtar --repo owner/repo --workflow implement --locator 42
```

Consulta `luchtar --help` para preferencias, adopción y salida. Solo para implementar o revisar el propio kit, combina `--kit-base SHA` con `--repo codefusion-repo/project-os-v3` y `--workflow implement` o `--workflow review_for_close`. La base autorizada debe pertenecer a la línea integrada verificada.

## Despliegue web

Antes de un push o despliegue identifica cuenta, proyecto, directorio, rama productiva, automatizaciones Git y permisos. Una preview puede ser pública. Revisa contenido, protección, cuotas y costes. Requiere autorización específica para producción, facturación, permisos o DNS. Usa la ayuda de la versión instalada y sustituye los identificadores de ejemplo.

### Sesiones y destinos

Prepara la cuenta dedicada en **Integraciones**. Comprueba [versión y procedencia](../local-bridge/WSL-VALIDATION.md#versiones-de-proveedores) de la CLI y el permiso del recurso.

| Servicio | Verificación | Preview y activación |
|---|---|---|
| [Vercel](https://vercel.com/docs/cli) | [Usuario, equipo y proyecto por operación](#vercel-por-usuario-equipo-y-proyecto) | `vercel deploy` sin `--prod`. Identifica el deployment antes de [promover](https://vercel.com/docs/cli/promote) o [restaurar](https://vercel.com/docs/cli/rollback). |
| [Netlify](https://docs.netlify.com/api-and-cli-guides/cli-guides/get-started-with-cli/) | `netlify api getCurrentUser`, `netlify status` y política del sitio | Si el PR ya genera Deploy Preview, comprueba contexto, PR y commit. Para un draft manual usa `netlify deploy --site ID --dir DIR`. Consulta la [API](https://docs.netlify.com/api-and-cli-guides/api-guides/get-started-with-api/) para restaurar un deploy por ID. `--prod` puede reconstruir. |
| [Firebase Hosting](https://firebase.google.com/docs/hosting/test-preview-deploy) | [Comprobación por cuenta, proyecto y sitio](#firebase-por-cuenta-y-proyecto) | Verifica el destino antes de autorizar la preview y comprueba su caducidad. Una clonación hacia `live` publica en producción. |
| [Cloudflare Workers](https://developers.cloudflare.com/workers/wrangler/commands/workers/) | [Verificación por cuenta y Worker](#publicación-precompilada-de-cloudflare) | `versions upload` prepara la versión. `versions deploy` activa una existente. Consulta `versions list`, `versions view`, `deployments list` y `deployments status` antes de un [rollback](https://developers.cloudflare.com/workers/versions-and-deployments/rollbacks/). |

### Vercel por usuario, equipo y proyecto

La [TUI de Vercel](#vercel-cli) administra sesiones. Cada lectura de Luchtar protege el perfil consultado y la CLI de Luchtar mantiene esa protección durante toda la verificación. Los procesos externos de Vercel no toman ese bloqueo. Evita reconectar su perfil mientras estén en curso.

ChatGPT elige la cuenta, el usuario, el equipo y el proyecto por operación según el encargo y la fuente autorizada. Si quedan varias posibilidades, consulta al PM antes de operar. Un nombre compartido entre proyectos o una sesión predeterminada disponible no resuelven la ambigüedad.

Para descubrir los IDs desde un Job de lectura, limita las consultas al alcance autorizado. Mantén privados los alias e IDs. Filtra las respuestas en memoria y evita registrar JSON nativo, rutas o credenciales.

1. `luchtar integrations` indica la herramienta y los comandos disponibles. Para enumerar cuentas reutiliza `cuentas = vercel_accounts(info)` de [provider_setup.py](../tools/provider_setup.py) de la instalación verificada, con una lista vacía para los avisos. Inspecciona solo metadatos de los directorios privados `PERFIL/USUARIO_ID`. Las claves son los alias y `cuentas[alias][0].name` es el ID registrado para un perfil adicional. La entrada `default` representa la sesión nativa, que puede estar desconectada. Nunca abras archivos de autenticación.
2. Usa `vercel_user(cuentas[alias])` para leer `/v2/user` y validar la identidad. Indexa por la clave exacta. Si falta el alias, es inseguro o falla la consulta, detente. Para las consultas de [`vercel api`](https://vercel.com/docs/cli/api) usa `--raw --non-interactive` desde `/` con el entorno aislado descrito abajo.
3. Si faltan IDs, usa `vercel_read("/v2/teams", cuentas[alias], paginate=True)` para consultar los [equipos](https://vercel.com/docs/rest-api/teams/list-all-teams). Para el equipo elegido consulta los [proyectos](https://vercel.com/docs/rest-api/projects/retrieve-a-list-of-projects) con `vercel_read("/v10/projects", cuentas[alias], team=equipo_id, paginate=True)`. Comprueba el equipo (`team_…`), el proyecto (`prj_…`) y su propietario (`accountId`). Contrasta los IDs con el vínculo local cuando exista. No guardes una selección global.

Desde el directorio de la fuente autorizada, verifica el destino elegido en cada Job. Para la sesión predeterminada omite `--account` o usa `--account default`.

```sh
luchtar vercel --user "$USUARIO_ID" --team "$EQUIPO_ID" --project "$PROYECTO_ID" --verify || exit $?
```

Para un perfil adicional, cada Job indica su alias y el usuario esperado. Si el perfil falta, cambió o es inseguro, detente. Nunca reintentes sin el alias. Dos Jobs pueden verificar perfiles distintos en paralelo.

```sh
luchtar vercel --account "$PERFIL" --user "$USUARIO_ID" --team "$EQUIPO_ID" --project "$PROYECTO_ID" --verify || exit $?
```

Con [`vercel api`](https://vercel.com/docs/cli/api) de CLI 69.4.0, Luchtar consulta el [usuario](https://vercel.com/docs/rest-api/user/get-the-user) antes y después de leer el [proyecto](https://vercel.com/docs/rest-api/projects/find-a-project-by-id-or-name) por ID con `--scope` del equipo. Compara `user.id`, `id` y `accountId`. Las consultas se ejecutan fuera de la fuente sin heredar tokens, destino ni URL de API del entorno.

Se admite una carpeta sin vincular. Si existe `.vercel/project.json` en el directorio actual o un ancestro, `orgId` y `projectId` deben coincidir. Un conflicto, un vínculo ilegible o un cambio de destino durante la lectura detiene la operación. La comprobación se detiene también ante `.now` o el mapa de monorepo `.vercel/repo.json`, que requiere resolver las rutas por separado. Conserva los archivos y revisa la fuente elegida.

`VERCEL_PROJECT_VERIFIED` y exit 0 confirman la lectura en ese momento. Exit 2 indica argumentos inválidos y exit 1 una comprobación fallida. Detente ante cualquier error. Repite la verificación en cada Job y si cambia la fuente, la sesión o el destino.

Para las lecturas nativas usa un entorno limpio con `HOME`, `PATH` de confianza y `CI=1`. Para un perfil adicional usa el directorio validado de esa sesión en [`--global-config`](https://vercel.com/docs/cli/global-options) y en `VERCEL_AUTH_CONFIG_DIR`, con `VERCEL_TOKEN_STORAGE=file`. Para la predeterminada conserva el contexto XDG original y omite las dos variables de perfil y `--global-config`.

La comprobación no concede escritura ni despliega. Para una preview autorizada por separado, confirma permisos, plan y automatizaciones. Mantén el mismo contexto de cuenta, incluido el directorio y ambas variables si usas un perfil adicional. Excluye tokens y URL de API heredados. En esa única invocación de `vercel deploy` fija [`--scope "$EQUIPO_ID"`, `VERCEL_ORG_ID="$EQUIPO_ID"` y `VERCEL_PROJECT_ID="$PROYECTO_ID"`](https://vercel.com/docs/cli/global-options). Evita `--project` contradictorio, `vercel switch` y `vercel link`. Verifica el deployment y su destino antes de cualquier acción posterior.

### Firebase por cuenta y proyecto

Conecta la [sesión OAuth de Firebase CLI](#firebase-cli) antes de ejecutar el Job. Indica el correo y el ID de proyecto, con 6 a 30 caracteres en minúsculas, en cada operación. Para una lectura ajena a Hosting basta esta comprobación.

```sh
luchtar firebase --account "$CUENTA" --project "$PROYECTO" --verify
```

El Job recibe `FIREBASE_PROJECT_VERIFIED` si la lista consultada con esa sesión contiene exactamente el ID pedido. La consulta corre fuera del proyecto y descarta el token de entorno y ADC. Si `.firebaserc` usa ese ID como alias para otro proyecto, la comprobación falla antes de consultar Firebase.

Para Hosting, ejecuta la comprobación desde el mismo directorio del Job, con la revisión y el `firebase.json` que usará la futura operación nativa. Indica siempre el sitio esperado. Si `firebase.json` declara `"site"`, usa solo `--site`. Si declara `"target"`, agrega `--target` y exige que `.firebaserc` vincule ese target a un único sitio para el proyecto.

```sh
luchtar firebase --account "$CUENTA" --project "$PROYECTO" --verify --site "$SITIO" --target "$TARGET" || exit $?
```

La salida `HOSTING_CONFIG_VERIFIED` confirma esa selección local. Cualquier discrepancia bloquea el Job antes de la publicación. El verificador admite los archivos locales por defecto en JSON estricto y un destino explícito por comprobación. Confirma aparte en Firebase Console que el sitio pertenece a ese proyecto y que la cuenta tiene el permiso requerido. En firebase-tools 16.0.1 los comandos `hosting:sites:get` y `hosting:sites:list` pueden intentar habilitar la API. La comprobación de Luchtar solo consulta la lista de proyectos.

En una preview autorizada usa la CLI nativa con `--account "$CUENTA" --project "$PROYECTO" --only "$TARGET"`, o el sitio en `--only` cuando el sitio está declarado directamente. Usa los mismos archivos y directorio y una sesión sin overrides de credenciales. Repite la comprobación si cambian la revisión, la configuración o la cuenta. Revisa el directorio publicado, los hooks, los rewrites y la caducidad antes de autorizar la preview.

### Netlify mediante Infisical

#### Comprobar una cuenta, un equipo y un sitio

Consulta las [cuentas registradas en la TUI](#netlify-cli). Resuelve el origen y los IDs desde el encargo y el proyecto. Si hace falta, usa el inventario local y después una sola de las dos rutas de lectura. Mantén la salida con IDs y nombres en privado.

```sh
luchtar netlify --accounts
luchtar netlify --oauth "$USUARIO_ID" --sites
luchtar netlify --service --sites
```

La respuesta de `--sites` identifica el usuario verificado y los sitios visibles con su ID y equipo. Si hay ambigüedad pide el identificador al PM. No deduzcas el equipo por el nombre del sitio. Desde la carpeta del proyecto, ejecuta **solo** la comprobación del origen elegido.

```sh
luchtar netlify --oauth "$USUARIO_ID" --team "$EQUIPO_ID" --site "$SITIO_ID" --verify
luchtar netlify --service "$USUARIO_ID" --team "$EQUIPO_ID" --site "$SITIO_ID" --verify
```

Cada consulta usa Netlify CLI en un HOME temporal con un único token. El Job confirma el usuario y comprueba `id` y `account_id` mediante `getSite`. Si hay un vínculo `.netlify/state.json` en la carpeta o un ancestro, exige que `siteId` coincida y que el archivo se mantenga estable. La verificación no vincula, desvincula ni despliega. `NETLIFY_SITE_VERIFIED oauth` o `NETLIFY_SITE_VERIFIED service` y salida 0 acreditan lectura. Ante salida 1 revisa acceso, IDs y vínculo. La salida 2 indica argumentos inválidos.

#### Uso del PAT

`--service` usa la referencia local a `NETLIFY_AUTH_TOKEN` mediante Universal Auth. Si falta o falla, detén el Job sin probar OAuth. `luchtar netlify --verify` comprueba solo la identidad de servicio. `luchtar integrations --verify Netlify` comprueba la sesión OAuth activa en la CLI.

Para una acción nativa autorizada por separado, `luchtar netlify <comando nativo>` mantiene el canal de servicio y la carpeta de trabajo. El token puede llegar a los descendientes del proceso. Usa código confiable, protege la salida y comprueba permisos y destino antes de cualquier escritura. Gestiona el login fuera del comando de servicio.

### Publicación precompilada de Cloudflare

#### Seleccionar el destino

Consulta las [filas de Cloudflare](#cloudflare-workers) con `luchtar cloudflare --accounts`. Mantén privados los IDs. Con una sola fila basta `luchtar cloudflare --verify` para comprobar el token. Para el Worker, usa el ID de cuenta y el nombre efectivo. Si eliges la fila original, antepone `--default` a `--account`. Una cuenta que falta nunca recurre al token original.

```bash
destino=(--account "$CUENTA_ID" --worker "$WORKER")
luchtar cloudflare "${destino[@]}" --verify
```

La verificación hace un [GET de despliegues](https://developers.cloudflare.com/api/workers/deployments/methods/list/). Espera `CLOUDFLARE_WORKER_VERIFIED` y salida 0. Distingue token rechazado, consulta restringida y destino ausente. Un fallo de red queda sin confirmar. No solicita privilegios generales, carga código ni activa versiones.

Con [entornos de Wrangler](https://developers.cloudflare.com/workers/wrangler/environments/), usa el `name` declarado en el entorno o el nombre base con el sufijo del entorno. Ejemplo para `app` con `env.test` y sin nombre propio en esa sección.

```bash
luchtar cloudflare --account "$CUENTA_ID" --worker app-test --verify --env=test --config=wrangler.toml
```

Para verificar u operar versiones, `--config` selecciona el archivo que se coteja. Si lo omites se busca la configuración Wrangler más cercana en la carpeta o sus ancestros. Se admite TOML y JSON estricto, incluso en archivos con extensión JSONC si no contienen comentarios ni comas finales. Ante ambigüedad, `legacy_env=false` o discrepancias de cuenta, nombre o entorno, detente. Para un entorno explícito se necesita su sección. Wrangler recibe el nombre efectivo y el ID de cuenta en un directorio temporal para operar versiones.

#### Compilar y publicar

Construye sin credenciales de Cloudflare. Ejemplo de build local con Wrangler en el directorio del proyecto:

```bash
(
  build_home=$(mktemp -d)
  trap 'rm -rf -- "$build_home"' EXIT
  env -i PATH="$PATH" HOME="$build_home" XDG_CONFIG_HOME="$build_home/.config"     wrangler deploy --config=wrangler.json --env-file=/dev/null --dry-run --outdir=dist/worker
)
```

Revisa módulos, sourcemaps y assets. En `publish.json` declara `name`, `account_id` y `main`, `assets.directory` o ambos. Mantén cuenta, rutas, bindings y fecha de compatibilidad del destino. Usa JSON estricto sin claves duplicadas. Excluye `build.command`, Containers, Sites y Pages también en `env`. Para Cap'n Proto usa `unsafe.capnp.compiled_schema`.

Indica el destino también en los comandos que antes usaban el único token. Con autorización para cargar, prepara una versión sin activarla. Si usas un entorno, añade el mismo `--env` a cada paso.

```bash
luchtar cloudflare "${destino[@]}" versions upload --config=publish.json --no-bundle
luchtar cloudflare "${destino[@]}" versions list --config=publish.json --json
```

La activación requiere autorización aparte. Usa `versions deploy "$VERSION_ID@100%" --config=publish.json` con el mismo prefijo de destino. La alternativa `deploy --config=publish.json --no-bundle` carga y activa en una sola operación. Para una simulación sin entregar el token añade `--dry-run`.

El launcher exige Wrangler 4 estable, intérprete verificado y soporte de configuración explícita, `--no-bundle`, `--env-file` y, para deploy, `--no-autoconfig`. Admite `--env`, `--dry-run`, `--outdir`, `--outfile`, `--message` y `--tag` una vez tras el comando. Pasa un [archivo de entorno vacío](https://developers.cloudflare.com/workers/wrangler/system-environment-variables/). Conserva las variables declaradas en Wrangler y el entorno seleccionado. Revalida la configuración antes de ejecutar con el token y entorno restringido. Mantén estables configuración y artefactos. Wrangler aún inspecciona módulos y assets.

### Evidencia y recuperación

Registra destino, ID, URL, contexto, commit o digest, estado y prueba HTTP de contenido. Conserva datos privados fuera del frontend, Git y logs. Ante timeout consulta el efecto por ID antes de repetir. Un rebuild exige comprobar el nuevo artefacto. Restaurar código deja bases de datos, migraciones y recursos bajo sus propios procedimientos.

Consulta condiciones vigentes de [Vercel](https://vercel.com/docs/plans/hobby), [Cloudflare](https://developers.cloudflare.com/workers/platform/limits/), [Netlify](https://docs.netlify.com/manage/accounts-and-billing/billing/billing-for-credit-based-plans/how-credits-work/) y [Firebase](https://firebase.google.com/docs/projects/billing/firebase-pricing-plans).

## Expo y React Native

Desde **Integraciones → Herramientas de compilación → Node.js / npm / npx → Verificar proyecto**, indica la app o la carpeta que contiene una sola app. El mismo diagnóstico se ejecuta desde la raíz de Luchtar.

```sh
python3 -IB tools/expo_qa.py check "$APP"
```

El diagnóstico lee las versiones resueltas y los perfiles locales. No ejecuta JavaScript. Usa una app independiente con npm y un solo `package-lock.json`. Una configuración dinámica se evalúa únicamente en la copia de compilación autorizada. Expo Go, Metro y una comprobación con Node no acreditan el APK ni el recorrido en Android.

### Preparar una variante

Revisa el código y los scripts de la revisión seleccionada. La copia de Git aísla archivos y salidas, pero los scripts conservan los permisos del usuario que los ejecuta. Usa un entorno de compilación de confianza, servicios sintéticos y una carpeta privada nueva por Job. No conectes cuentas o servicios de producción a QA.

Define `$POLICY` fuera del proyecto y del resultado. Sustituye los marcadores de firma por los SHA-256 en minúsculas de los certificados esperados, obtenidos por una vía independiente. Los nombres de perfil corresponden a `build` en `eas.json` si existe. Sin EAS, la política puede proporcionar las variables públicas en `env`.

```json
{
  "qa": {
    "profile": "preview", "package": "org.example.demo.qa",
    "env": {"APP_VARIANT": "qa", "EXPO_PUBLIC_STAGE": "demo-qa"},
    "script": "apk", "apk": "android/app/build/outputs/apk/release/app-release.apk",
    "signer": "<sha256-qa>", "updates": null
  },
  "release": {
    "profile": "production", "package": "org.example.demo",
    "env": {"APP_VARIANT": "release", "EXPO_PUBLIC_STAGE": "demo-release"},
    "script": "apk", "apk": "android/app/build/outputs/apk/release/app-release.apk",
    "signer": "<sha256-produccion>", "updates": null
  },
  "qaMarkers": ["demo-qa", "internal-test-endpoint"]
}
```

Elige un script npm que compile sin instalar ni publicar. El script recibe `LUCHTAR_SIGNING_FILE` si se indica `--signing-file`. Limita el acceso a la identidad del perfil seleccionado. No guardes secretos en la política, la app, el recibo ni los argumentos del Job. Usa los parámetros y el método de firma propios del proyecto. El script decide si debe generar Android en la copia. Conserva cualquier personalización nativa existente.

```sh
CLI=tools/expo_qa.py
TOOLS="$ANDROID_HOME/build-tools/36.0.0"
python3 -IB "$CLI" build "$APP" --stage qa --policy "$POLICY" --tools "$TOOLS" \
  --signing-file "$QA_FILE" --output "$JOB/qa"
python3 -IB "$CLI" build "$APP" --stage release --policy "$POLICY" --tools "$TOOLS" \
  --signing-file "$RELEASE_FILE" --output "$JOB/release"
```

Cada build exporta una revisión limpia. Ejecuta `npm ci --offline --ignore-scripts`, contrasta React Native con la versión exacta de Expo y consulta `expo config --type public --json` con la CLI local. El SDK de Android y los paquetes en caché deben estar disponibles. Gradle puede necesitar descargar dependencias. La salida de Gradle, el directorio temporal y el HOME del proceso se separan por build. Con configuración estática, solo la copia QA recibe el identificador Android seleccionado. En una configuración dinámica lo debe resolver la propia app. Los perfiles heredados, los clientes de desarrollo y los entornos remotos se rechazan.

### Ejecutar el escenario

Usa el APK de QA verificado en el destino autorizado de [Android](../local-bridge/README.md). El ejecutor externo mantiene el código de prueba fuera del proyecto. El proveedor del Job aporta una sesión compatible con Appium, con espera implícita desactivada. Su callback `active` comprueba autorización, dispositivo, perfil, APK instalado, vigencia y foco antes de cada acción. Solo la app autorizada puede aportar imágenes. No uses capturas generales de un teléfono personal.

```python
from project_os_bridge.expo import ExpoSession

app = ExpoSession(driver, verified_qa_receipt, active)
app.write(("accessibility id", "Alias"), "x")
app.tap(("accessibility id", "Continue"))
app.wait(("accessibility id", "Too short"))
app.write(("accessibility id", "Alias"), "demo")
app.tap(("accessibility id", "Continue"))
app.wait(("accessibility id", "Done"))
app.serve(capture_app, apply_gesture)
```

Elige `id` para un identificador expuesto por la app o `accessibility id` para una etiqueta accesible. Mantén los selectores y resultados esperados en el escenario. `serve` reutiliza el [canal visual del Job](../local-bridge/README.md#depuración-visual-por-pasos). Si la búsqueda de elementos o la consulta de visibilidad pierde la conexión, `EXPO_OBSERVATION_LOST` invalida la sesión. Una búsqueda sin coincidencias permite seguir esperando. Al perder foco o desconectar, descarta la sesión. Recupera la app y confirma el estado en una sesión nueva antes de decidir otra acción. Evita repetir operaciones inciertas.

### Verificar la entrega

Conserva `evidence.json` por una vía independiente del APK. Para [instalar y retirar QA desde el Job](../local-bridge/README.md#instalar-y-retirar-una-variante-qa) usa el recibo de la etapa `qa` con el perfil configurado. Si el recibo anterior carece de `version_code`, vuelve a verificar el mismo APK con la política aprobada. Comprueba que QA y producción proceden del mismo SHA antes de comparar resultados.

```sh
python3 -IB "$CLI" verify "$JOB/release/app.apk" --stage release --revision "$SHA" \
  --policy "$POLICY" --tools "$TOOLS" --evidence "$TRUSTED_RECEIPT"
```

Se comprueban el certificado con `apksigner`, el paquete y el manifiesto compilado con `aapt`, el inventario y los marcadores conocidos en nombres, DEX, bibliotecas, recursos y JS o Hermes. Se exige el digest del APK y del bundle. El texto de diagnóstico exacto de `expo-updates` 29 sobre `launchAssetFile` en un DEX no indica por sí mismo que se haya incluido `expo-dev-client`. Las referencias adicionales al cliente y los marcadores definidos por el proyecto siguen bloqueando la entrega. La inspección de bytes no demuestra por sí sola la ausencia de funciones de prueba arbitrarias. Revisa también la composición nativa y prueba en el destino que los controles internos no sean accesibles. Este flujo no autoriza distribución.

### Actualizaciones remotas

Para una prueba local sustituye `updates` por un objeto con `url` HTTPS, `channel` y `runtimeVersion`. Usa canales y versiones de ejecución diferentes. Instala `expo-updates` en la app y configura `updates.requestHeaders["expo-channel-name"]` con el canal esperado. Si hay un perfil EAS, su canal también debe coincidir. El proceso local no inyecta las cabeceras de EAS Build. Deja que el cliente establezca `expo-platform` y `expo-runtime-version`.

El verificador contrasta la configuración resuelta y los metadatos de la aplicación en el APK firmado. Para las referencias a cadenas exige un valor predeterminado y coherencia entre configuraciones. Si faltan datos o hay discrepancias, revisa el manifiesto combinado y los recursos del perfil antes de regenerar el APK. Conserva `updates: null` en la política de proyectos sin cliente ni destino remoto.

Junto al bundle y sus recursos prepara `update.json`. El campo `destination` debe coincidir con el objeto `updates` autorizado. Incluye cada archivo excepto el descriptor en `files`, con ruta relativa y SHA-256.

```json
{
  "platform": "android", "package": "org.example.demo",
  "destination": {"url": "https://example.invalid/app", "channel": "production", "runtimeVersion": "1-prod"},
  "bundle": "main.hbc", "files": {"main.hbc": "<sha256-bundle>"}
}
```

```sh
python3 -IB "$CLI" inspect-update "$UPDATE" --stage release --revision "$SHA" --policy "$POLICY"
python3 -IB "$CLI" verify-update "$UPDATE" --stage release --revision "$SHA" \
  --policy "$POLICY" --evidence "$TRUSTED_UPDATE_RECEIPT"
```

El primer comando emite un recibo candidato. Para el segundo usa la copia aprobada por el proceso independiente de procedencia. Para comprobar la entrega usa un servidor HTTPS descartable. Ofrece primero solo la actualización de QA. Confirma que producción conserva su bundle integrado sin descargar el de QA. Luego habilita el destino de producción y comprueba en cada cliente el canal solicitado, el runtime y la versión activada. Retira los destinos de prueba al terminar. No publiques en canales reales.

### Fallos y retirada

Ante un fallo revisa el perfil, las dependencias disponibles y los diagnósticos privados del script del proyecto. Una compilación rechazada no publica la carpeta de salida. Si se interrumpió por fuerza, reconcilia procesos y archivos privados antes de limpiar. Cierra únicamente la sesión y retira la variante QA de ese Job cuando corresponda. Conserva las evidencias necesarias y elimina solo sus directorios temporales. No borres la instalación original, los datos del usuario ni las cachés compartidas.

Referencias de Expo · [Variantes](https://docs.expo.dev/build-reference/variants/) · [Configuración](https://docs.expo.dev/workflow/configuration/) · [Canales y versiones de ejecución](https://docs.expo.dev/eas-update/deployment/).

## Flutter y Flame

Para una [app Android instalada](../README.md#qa-android-asistido), usa `tools/flutter_qa.py android` en el canal privado del Job. Añade `--serve 180` para [observar la ventana](../local-bridge/README.md#probar-una-app-instalada-en-android) con `observe`. El usuario maneja la app sin instalar un SDK ni cambiar el reloj de Flame.

El flujo siguiente prepara aplicaciones Web independientes de una revisión Git limpia. Se ha probado con Flutter 3.50.3, Dart 3.14.3, Flame 1.38.1 y 1.38.2 y Chromium 158 en Linux/WSL. Flutter aporta Dart. Flame se resuelve por proyecto y solo si figura como dependencia directa. Una aplicación normal conserva sus dependencias.

### Seleccionar la aplicación

En **Integraciones → Herramientas de compilación → Flutter / Dart → Verificar proyecto**, elige la carpeta de la app. También se reconoce una única app en el nivel siguiente. En un monorepo con varias apps indica la raíz exacta. El diagnóstico lee las restricciones, las versiones resueltas y la entrada. No ejecuta la aplicación ni resuelve paquetes. Requiere el SDK con la configuración de paquetes de `flutter_tools`, un manifiesto y un archivo de bloqueo. El build confirma aparte que los paquetes están disponibles.

Desde la raíz del kit, en un Job autorizado, usa una carpeta privada nueva fuera del proyecto. Elige el archivo de `lib` con `--entry main_demo.dart` si hay varias entradas. En Web las variantes se distinguen por su entrada. Si el destino depende de un sabor nativo o de otros parámetros del proyecto, resuélvelos por su flujo propio antes de seguir.

### Elegir los perfiles Web

Usa un archivo JSON autorizado independiente del artefacto (`$POLICY`). Cada perfil fija la entrada y el manifiesto completo, incluidos iconos, colores y demás campos cuando existan. Ejemplo mínimo para dos entradas distintas en el mismo proyecto

```json
{
  "qa": {"entry":"main_demo.dart","manifest":{"name":"Shop QA","id":"/shop-qa","start_url":"./?qa"}},
  "release": {"entry":"main.dart","manifest":{"name":"Shop","id":"/shop","start_url":"."}}
}
```

Ambos perfiles pueden usar `main.dart`. Sus identidades deben diferir incluso al resolver rutas y quitar fragmentos. Si falta `id` se usa `start_url`. Sirve la app en la raíz del origen con un enlace a `manifest.json`. QA recibe su manifiesto en la copia temporal. El manifiesto de producción se compara sin modificarlo. Una entrada explícita que contradiga el perfil detiene el build.

```sh
python3 -IB tools/flutter_qa.py check "$APP" --entry main_demo.dart
python3 -IB tools/flutter_qa.py build "$APP" --policy "$POLICY" --profile qa --output "$JOB/qa"
python3 -IB tools/flutter_qa.py build "$APP" --policy "$POLICY" --profile release --output "$JOB/release"
```

Comprueba la procedencia del código, las dependencias, los servicios y los datos antes de compilar. Usa cuentas sintéticas y una configuración sin acceso a producción. El proceso exporta la revisión seleccionada a un directorio temporal por build, resuelve con `--offline --enforce-lockfile` y comprueba que el lock permanece intacto. Si falta un paquete, prepara la caché del SDK mediante el flujo autorizado del proyecto. No se admiten enlaces, workspaces de Pub ni overrides. El SDK y su caché se reutilizan. Cada variante tiene su propia carpeta de compilación.

### Incorporar Flame con autorización

Para un ejemplo usa una carpeta nueva, `flutter create --platforms web --empty --no-pub orbit_demo` y, dentro de la app, `flutter pub get --offline`. Para una app existente revisa el estado de Git y las dependencias resueltas antes de modificarla. Ejecuta desde el kit

```sh
python3 -IB tools/flutter_qa.py flame-add "$APP" --version 1.38.2
```

La vista previa muestra el destino y resuelve la versión exacta en una carpeta temporal con la caché local de Pub. Revisa los cambios transitivos. Para cancelar, interrumpe la vista previa o termina aquí. Solo si autorizaste la incorporación ejecuta

```sh
python3 -IB tools/flutter_qa.py flame-add "$APP" --version 1.38.2 --apply
git -C "$APP" diff -- pubspec.yaml pubspec.lock
```

Una resolución fallida conserva ambos archivos. Repetir la misma versión resuelta no escribe y una versión distinta requiere revisar la restricción existente. El proceso comprueba los originales antes de sustituirlos y restaura el manifiesto si falla el segundo reemplazo. Tras un corte abrupto, revisa ambos archivos. Para retirar la incorporación, revierte solo su diff en esos dos archivos. Conserva las dependencias anteriores y el SDK compartido.

### Ejecutar QA

Sirve únicamente el subdirectorio `web` en loopback con un origen y contexto de navegador privados por Job. Aísla cookies, almacenamiento, caché y service workers. La entrada temporal llama al `main()` sin argumentos de la app y activa su árbol semántico. Espera a que aparezca el control del escenario, busca por rol y nombre accesible, interactúa y comprueba la pantalla resultante. Las vistas dibujadas a mano pueden requerir una captura del único lienzo autorizado. El escenario mantiene sus propios selectores, gestos y aserciones.

El productor del Job usa `project_os_bridge.flutter.serve_flutter(capture, apply_gesture, active, flame=command)` con el [canal visual existente](../local-bridge/README.md#depuración-visual-por-pasos). Para una app sin juego omite `flame`. Cada callback comprueba la página, origen, foco, autorización y sesión vigentes. `capture` devuelve bytes PNG y `apply_gesture` consume una sola vez el gesto validado por el canal. El ejecutor del escenario controla el navegador y cierra su contexto al terminar o cancelar.

Para Flame, lee `session` desde la carpeta privada de QA. El identificador correlaciona instancias, no es una credencial. Usa el mismo documento durante toda la sesión. Con una página síncrona de Playwright, el callback del escenario puede evaluar la función de la entrada QA.

```python
def command(action, ticks):
    if not active():
        return "stale"
    return page.evaluate(
        "([id, action, ticks]) => window.luchtarQA?.(id, action, ticks) ?? 'stale'",
        [session, action, ticks],
    )
```

Espera a que el juego esté montado. El adaptador reclama un único juego activo. Rechaza varias instancias, una pausa previa y órdenes de otra sesión. Una sustitución del juego, un cambio de ciclo de vida o 30 segundos sin control invalidan la sesión. Pausa antes de avanzar de 1 a 60 pasos. Cada paso solicita al motor 1/60 s. El contador indica pasos manuales confirmados. No mide FPS, tiempo continuo ni pasos de física. No se ofrece velocidad reducida. Verifica movimiento y entrada mediante capturas. Ante una respuesta incierta, descarta la referencia y reconcilia el estado sin repetir el gesto.

Una solicitud que combina toque y avance debe partir de una pausa confirmada. Si aparece otro juego mientras QA mantiene la pausa, se libera solo la instancia propia aún montada. Para reproducir la regresión copia [main.dart](../tests/flutter/main.dart) y [orbit.dart](../tests/flutter/orbit.dart) en el `lib` del ejemplo descartable, guarda la revisión en Git y prepara QA con `main.dart`. Con la página montada y enfocada a 420 × 320, llama a `checkPauseOwner(page, session)` de [owner.mjs](../tests/flutter/owner.mjs) desde Playwright. Usa el identificador sin espacios ni salto final.

### Producción y retirada

La compilación de producción parte de la entrada original en otra exportación. El verificador contrasta dependencias del compilador y mapa de fuentes de dart2js con el JavaScript generado. Retira el mapa local antes de calcular el SHA-256 del árbol de archivos. Comprueba también los nombres y bytes de los recursos y rechaza los marcadores del adaptador y varios formatos de archivo comprimido. Conserva el recibo emitido por el Job en un canal independiente y verifica los mismos bytes antes de usarlos.

El Job genera `evidence.json` junto a `web`. Para producción el firmante autorizado debe comprobar la procedencia y firmar esos bytes exactos con `openssl dgst -sha256` en su propio entorno. Obtén la clave pública esperada de una fuente independiente del build y del recibo. No incluyas la clave privada en el proyecto ni en el Job. El verificador exige una firma separada de producción y compara el digest, el identificador, la entrada, el perfil, la plataforma y la revisión esperada.

```sh
python3 -IB tools/flutter_qa.py verify "$JOB/release/web" --profile release \
  --policy "$POLICY" --revision "$SHA" --evidence "$TRUSTED_RECEIPT" \
  --signature "$SIG" --public-key "$PUBKEY"
```

Ejecuta además el build en otro contexto y comprueba que ni `window.luchtarSemantics` ni `window.luchtarQA` están presentes. La firma acredita el recibo Web. La publicación y la firma nativa son operaciones separadas. Quedan fuera de esta verificación otros adaptadores, contenedores opacos arbitrarios, compilación Wasm y artefactos nativos de Android o iOS.

Al finalizar, cierra solo el navegador y el servidor del Job. Retira sus salidas privadas una vez conservada la evidencia. Si un proceso terminó por fuerza, reconcilia su directorio antes de limpiarlo. La retirada de un ejemplo descartable no requiere cambiar Flutter ni desinstalar dependencias de otros proyectos.

## Unity 6

### Preparación

En **Integraciones → Herramientas de compilación → Unity CLI**, consulta la versión, verifica la CLI y usa **Verificar proyecto** con la raíz que contiene `Assets`, `Packages` y `ProjectSettings`. En un monorepo identifica una raíz explícita. El diagnóstico no abre escenas. Comprueba la licencia, la versión exacta de `ProjectVersion.txt`, la sesión y los módulos locales. La presencia del ejecutable no acredita un build.

**Configurar** reutiliza la CLI externa. Para una instalación nueva revisa la versión, la URL del CDN de Unity, el SHA-256 y el prefijo privado antes de aceptar. La descarga es solo de la CLI de Linux. Sin la CLI, la licencia y los módulos quedan sin comprobar. El Editor, sus módulos y la activación corresponden al operador. No se activa interoperabilidad Windows. Si el Editor no funciona en WSL, usa un host Linux compatible o la ruta nativa de tu proyecto y vuelve a verificar allí. No abras el proyecto con otra versión para desbloquearlo.

La actualización y la retirada usan el recibo de herramientas y requieren inactividad. Si falla la preparación conserva la instalación anterior. Para revertir, usa **Desinstalar** solo sobre la CLI administrada. No retires el Editor, licencias, instalaciones externas o datos del juego. Si hay un Editor abierto, deja su sesión intacta.

### Comandos del Job

Ejecuta desde la raíz del kit. Usa una revisión Git autorizada, limpia y con paquetes fijados en el manifiesto y el lock. No ejecutes importadores, plugins ni scripts de un proyecto sin revisar su procedencia y los servicios que utilizan. Reserva un directorio privado por Job y una salida nueva por variante.

```sh
python3 -IB tools/unity_qa.py check "$PROJECT"
python3 -IB tools/unity_qa.py build "$PROJECT" --target Linux --profile qa --output "$JOB/qa"
python3 -IB tools/unity_qa.py build "$PROJECT" --target Linux --profile development --output "$JOB/dev"
python3 -IB tools/unity_qa.py build "$PROJECT" --target Linux --profile release --output "$JOB/release"
```

El Editor compila las escenas habilitadas en orden, con los ajustes de esa revisión, en un directorio temporal. Solo QA añade `Assets/LuchtarQA`, el símbolo de ese build y el sufijo de identidad. La entrada de Editor se agrega a la copia descartable. El original conserva escenas, ajustes, dependencias y cachés. Con una cancelación forzosa puede quedar una salida incompleta. Antes de retirarla verifica que pertenece al Job terminado. No reutilices una salida previa.

Para Android usa `--target Android --profile qa` con una salida distinta. La compilación usa `aapt` y `apksigner` del SDK del Editor. Para volver a verificar Android por separado, define `ANDROID_HOME` con las Build Tools instaladas. El recibo de Android incluye el paquete, el código de versión y el SHA-256 del firmante que requiere el [ciclo de instalación del Job](../local-bridge/README.md#instalar-y-retirar-una-variante-qa). Solo se genera un APK de desarrollo depurable, con identificador terminado en `.qa` y sin el keystore personalizado del proyecto. Comprueba identificador completo, firma de prueba, ABI, servicios aislados, permisos, revisión y digest antes de instalar. No se sustituyen paquetes automáticamente. El adaptador no separa por sí solo endpoints o cuentas reales. Si el proyecto depende de ellos, prepara su configuración de pruebas antes del build.

### Canal visual de #17

El productor privado usa `project_os_bridge.unity.serve_unity(mailbox, apply_gesture, active)` sobre el descriptor de `visual_exchange` del Job. La captura procede del framebuffer de la aplicación a demanda. No hay servidor de escucha del adaptador. No equivale a vídeo continuo ni incluye audio. Espera a que la escena esté lista antes de comparar imágenes.

- En Linux crea `DirectoryMailbox` con una ruta nueva privada y pasa `LUCHTAR_QA_DIR` solo al proceso hijo. Espera su archivo `ready`. El escenario comprueba el PID y el foco antes de cada gesto. No automatices el escritorio global.
- En Android, `AndroidMailbox(run_as)` requiere un ejecutor privado que entregue bytes, cite cada argumento por separado y limite `run-as` al paquete QA, su proceso y el transporte reservado. El Job debe verificar la confianza, el perfil, el arranque y la identidad antes de operar, incluso tras una reconexión. No expongas ese ejecutor al chat. El dispositivo debe admitir `mv -nT` en el directorio privado de QA. El buzón escribe la orden completa en un archivo temporal del mismo directorio y rechaza el envío si ya hay una orden pendiente. El ejecutor debe propagar los errores del comando.
- El llamador mantiene la reserva exclusiva y comprueba con `active` la autorización y el destino vigentes. El identificador de sesión detecta cambios de instancia. No es una frontera de seguridad entre procesos del mismo usuario. Tras un resultado incierto abandona la referencia y reconcilia el estado. No repitas un gesto.
- `pause` detiene el tiempo escalado, `slow` usa un cuarto de la escala original, `step` avanza de 1 a 60 actualizaciones con delta de 1/60 s y queda en pausa. `resume` restaura los valores propios. El tick cuenta actualizaciones con delta positivo. Los 60 Hz describen el avance controlado. No son FPS medidos ni pasos de física. Tiempo real, audio, animaciones sin escala y simulaciones propias requieren comprobación aparte.
- Cerrar el canal solicita restauración si conserva autoridad. La pérdida de foco, suspensión o vencimiento tras 30 s sin solicitudes invalidan la sesión. Una pausa previa del juego impide reclamar el reloj. Al cancelar sin canal, el Player recupera el control al procesar el vencimiento o perder foco.

### Exclusión y verificación

Reserva `LUCHTAR_QA` para el perfil de QA. Si el proyecto declara el símbolo en ajustes, archivos de respuesta del compilador como `Assets/csc.rsp` o definiciones de versión de un ensamblado, la preparación se detiene antes de abrir el Editor. Retira la definición persistente y repite el build desde una revisión limpia.

La vía de producción cubierta es Linux Mono. Comprueba la composición del Player, la ausencia de marcadores de la integración, el contenido del ZIP frente a cada archivo y el SHA-256. No distribuyas si no puedes inspeccionar el backend o los recursos. No se certifican contenedores opacos, código personalizado equivalente ni publicación Android. El build de QA tampoco autoriza una publicación.

En desarrollo sin QA y en producción, el empaquetado y `verify` inspeccionan también los recursos de `StreamingAssets`. Rechazan los contenedores detectados que no pueden inspeccionar, incluidos gzip y ZIP aunque se renombren. Un recibo con digest coincidente no exime de la inspección. Si aparece un contenedor, retíralo o prepara los recursos en un formato inspeccionable.

Conserva el recibo del Job en un canal independiente de confianza. Verifica de nuevo los bytes exactos antes de su consumo. No aceptes un recibo proporcionado junto a un ZIP de procedencia desconocida.

```sh
python3 -IB tools/unity_qa.py verify "$ZIP" --evidence "$TRUSTED_RECEIPT" --revision "$SHA" --profile release --target Linux
```

### MCP opcional y pruebas

Un cliente compatible puede lanzar `python3 -IB tools/unity_qa.py mcp "$PROJECT"` por stdio. El lanzador selecciona `unity-status` por su nombre exacto. Llama a esa herramienta con `project_path` igual a la ruta absoluta del proyecto y confirma que la única instancia coincide en ruta y PID y está en estado `ready`. No uses la presencia de una herramienta como prueba de conexión.

Sin Pipeline conectado, Unity CLI 1.4.0 añade el diagnóstico `unity-cli-status`. La llamada a `unity-status` informa de error y devuelve cero instancias. Conserva el diagnóstico y usa la ruta batch. Al cerrar el cliente termina el servidor MCP. El lanzador no instala paquetes ni registra clientes.

Para probar ambos estados con el entorno del Bridge, elige un proyecto descartable sin Editor abierto. Ejecuta el primer comando y luego abre ese proyecto con Pipeline, espera a que esté listo y usa el PID de esa instancia en el segundo. Las pruebas no abren ni cierran el Editor.

```sh
LUCHTAR_TEST_UNITY_PROJECT="$PROJECT" local-bridge/.venv/bin/python -IB -m unittest discover -s local-bridge/tests -p test_unity_mcp.py -k disconnected
LUCHTAR_TEST_UNITY_PROJECT="$PROJECT" LUCHTAR_TEST_UNITY_PID="$EDITOR_PID" local-bridge/.venv/bin/python -IB -m unittest discover -s local-bridge/tests -p test_unity_mcp.py -k connected_reports_only
```

Validación con Unity CLI 1.4.0 y Editor 6000.7.1f1 en Linux/WSL. En una escena descartable con un objeto móvil y fondo sensible al clic, comprobar el mismo tick e imagen al pausar, un avance de doce ticks, gesto con cambio de fondo, cámara lenta y restauración. Repetir con pérdida de foco y caducidad. Abrir desarrollo y producción con un buzón de prueba vacío y comprobar que no se activa. Contrastar los tres Players y sus paquetes.
