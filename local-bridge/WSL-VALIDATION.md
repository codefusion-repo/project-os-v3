# Validación y recuperación de producción en WSL

## Instalación y salud

En una distribución nueva y dedicada, confirma WSL2, usuario no root, systemd de usuario y los límites de [seguridad](SECURITY.md). Las opciones `[automount] enabled=false` y `[interop] enabled=false` con `appendWindowsPath=false` requieren comprobar los efectos tras reiniciar la distribución. Usa herramientas nativas ya instaladas cuando sean apropiadas.

1. Sigue el [setup](README.md#instalación-limpia) desde una revisión integrada. Guarda SHA y hash de wheel observados y comprueba que las preferencias pueden comenzar vacías.
2. Prepara la instancia privada y conecta Browser. Correlaciona el estado local del servicio con una llamada autenticada `health`. Comprueba el SHA y `complete` de la metodología. Comprueba el resultado autenticado antes de trabajar.

## Aceptación integral y pruebas de recuperación

Estas comprobaciones se aplican a la aceptación de producto o a cambios que afecten su comportamiento, no como pasos obligatorios de cada instalación o tarea. Reutiliza evidencia vigente. Para las negativas de transporte, comprueba HTTP 401 sin credencial y 403 al revocar localmente un token todavía válido; restaura el acceso solo si la prueba lo autoriza.

1. Desde Browser, ejecuta una tarea autorizada en carpeta no Git y otra sobre el checkout existente. Observa persistencia tras la espera, exit codes, logs paginados, cancelación en cola y activa y reconciliación tras reinicio. Registra el mismo Job en la TUI. Verifica la quiescencia local y cualquier efecto en proveedor antes de volver a actuar.
2. Usa GitHub Connector con Bridge desconectado. Con Bridge, prueba la lectura agrupada de issues y comentarios de un repo accesible fuera de la lista opcional. Lee archivos técnicos por medios nativos. Verifica operaciones de lectura de GitHub, Infisical y Vercel con cuentas del agente. Conserva una denegación real si ocurre.
3. En Browser directo, construye un APK autónomo e instalable en carpeta sin Git y prueba otro build de checkout existente. Acredita Flutter y Expo/React Native según toolchains disponibles. Registra tamaño y SHA-256, verifica los bytes conservados y el canal privado, y distingue aceptación del proveedor, acceso del destinatario y recepción. Si el resultado exige verificación desde otra identidad, comprueba el permiso nativo y el digest de su descarga; deja explícita la evidencia que falte. Acredita la preservación del artefacto ante un fallo de entrega cuando corresponda. Conserva el artefacto y la referencia del Job si falla el canal. Incluye evidencia de Codex opcional o del fallback observado cuando corresponda.

Para validar paralelismo, usa ocho directorios aislados y procesos ligeros con salida identificable. Comprueba siete RUNNING, uno QUEUED y el despacho al soltar un slot. Prueba solapamientos padre/hijo y alias, cancelación individual, revocación y recuperación de owners sin repetir comandos. En Job Monitor verifica actualización sin teclas, filtros combinados, navegación por varias páginas, detalle y contadores contra el estado durable. Incluye actividad y ausencia de actividad, mantenimiento y fallo en una PTY ancha y estrecha. Usa solo notificaciones y credenciales de fixture para estas pruebas.

Las suites en temporales comprueban contratos, lifecycle y seguridad. Registra la ejecución real por separado de los dobles de proveedor o de setup. La aceptación de la unidad y el cierre se rigen por la revisión de GitHub y la autorización vigente.

## Herramientas y SDKs

La instalación normal añade un hook idempotente para Bash interactivo, en `.bashrc` y el perfil Bash de login efectivo. Abre una shell nueva y comprueba los nombres gestionados con `command -v node codex project-os-drive project-os-resend`. El instalador conserva perfiles enlazados o con permisos inseguros y señala el archivo que requiere revisión. El mantenimiento verifica su entorno fijo independientemente de esos perfiles.

**Entorno y diagnóstico → SDKs y herramientas de build** indica qué ejecutables resuelve la TUI y orienta la preparación. Reutiliza herramientas instaladas. Si una ruta o variable de SDK existe solo en la shell interactiva, configura sus valores nativos para systemd de usuario mediante `~/.config/environment.d/`, con rutas absolutas. Recarga la configuración de usuario, abre de nuevo la TUI y reinicia el Bridge cuando sus Jobs estén inactivos. Comprueba desde un Job `command -v` y las versiones de las herramientas requeridas. Prueba los clientes instalados con `project-os-drive --help` y `project-os-resend --help`. `github_context` usa el mismo `gh` y su sesión nativa en disco. El verificador de mantenimiento conserva el PATH del sistema. [Entorno de servicios de usuario de systemd](https://freedesktop.org/software/systemd/man/latest/environment.d.html)

- Flutter/Dart. Reutiliza el SDK Flutter, agrega su `bin` al PATH del servicio y ejecuta `flutter doctor` para identificar componentes de Android pendientes. [Preparación de Flutter para Android](https://docs.flutter.dev/platform-integration/android/setup)
- Android. Selecciona el JDK y SDK que requiere el proyecto. Comprueba `javac`, `JAVA_HOME` y `ANDROID_HOME`. Usa el gestor nativo para preparar la plataforma y los build-tools requeridos. Si el proyecto incluye `gradlew`, ejecuta su wrapper. [Herramientas de Android](https://developer.android.com/tools) · [Gradle Wrapper](https://docs.gradle.org/current/userguide/gradle_wrapper.html)
- Expo/React Native. Usa la versión de Node indicada por el proyecto y su gestor de paquetes. Prepara las dependencias y usa las CLI locales del proyecto para el build. [Expo local](https://docs.expo.dev/guides/local-app-development/) · [Entorno React Native](https://reactnative.dev/docs/set-up-your-environment)

## Mantenimiento y recuperación

La TUI consulta CI y main. El coordinador de producción usa una instalación canónica revisada, detiene el servicio, verifica locks y cola, conserva el runtime anterior y valida los receipts. Usa `maintenance_status` con la clave original después de un corte de transporte. Solo las revisiones con el mismo contrato de estado participan en actualización y rollback.

Si la actualización queda pendiente de recuperación, comprueba los registros privados en `service/maintenance`, el SHA del checkout y el receipt. Conserva el guard de instalación y el backup offline para diagnosticar. El CLI `local-bridge/scripts/install.sh --help` enseña las acciones del coordinador. Usa el SHA exacto y el intérprete ligado al servicio. Los cambios de identidad, estado o digest requieren reconciliación antes de iniciar el servicio. Conserva la misma base de Jobs y las sesiones. Un rollback puede dejar checkout integrado más nuevo con el wheel anterior retenido, identificado por receipt. Después de un rollback remoto completado, la transacción restaurada conserva el candidato verificado fuera del slot activo. Si main sigue en ese SHA y el CI acredita el mismo wheel, una nueva solicitud de actualización nativa desde el runtime anterior (clave de solicitud nueva; no repetir la clave de la instalación original) reactiva ese candidato sin reconstruirlo. El coordinador verifica identidad, digest, compatibilidad y quiescencia; conserva el respaldo anterior y el historial de mantenimiento. No borres ni muevas manualmente transacciones retenidas.

En **Integraciones → Local Bridge**, **Desconectar** retira primero el acceso y verifica la parada de la unidad systemd de usuario ligada a la instancia, incluso si faltan el receipt, el venv o la configuración OAuth. Conserva la configuración y el historial; puede cancelar Jobs. **Reconectar** reutiliza la instancia, detiene el servicio si procede y solo intenta iniciar y autorizar de nuevo tras confirmar la parada. No reintenta efectos inciertos ni inicia durante una transición o mantenimiento no terminal. **Opciones avanzadas** contiene el mantenimiento remoto. La TUI muestra por separado el estado nativo y cualquier transición pendiente. Si la parada queda sin confirmar, observa esa unidad y consulta la evidencia de Jobs y mantenimiento antes de reintentar.

Si el servicio pierde un Job, consulta `get_job_evidence` y `reconcile_job`. La lectura `health` distingue capacidad perdida del dispatcher, mantenimiento y cwd solapados. Si queda limpieza sin confirmar, verifica el estado de la unidad. Una parada local autorizada puede vaciar su cgroup tras la pérdida del dueño. Verifica la parada, conecta explícitamente si corresponde y comprueba que el Job anterior conserva `INTERRUPTED`. Si falta evidencia de la frontera, conserva la incertidumbre hasta un resultado durable o cambio de boot. Revocar o parar durante mantenimiento conserva sus registros y puede requerir recuperación local del runtime. Verifica por separado los efectos en proveedores. El runner nunca reejecuta trabajo despachado. Para artefactos usa el registro original, comprueba los bytes y reconcilia los efectos de entrega mediante el identificador nativo guardado.

Ver [contrato Bridge](README.md), [WorkOS](WORKOS.md) y [operación remota WSL](REMOTE-WSL.md).


### Configuración y recuperación de sesiones nativas

- Git y GitHub → **Configurar** reutiliza la sesión existente. **Reconectar** puede iniciar sesión nuevamente. Project OS crea o restringe automáticamente el directorio efectivo de gh (GH_CONFIG_DIR, XDG_CONFIG_HOME/gh o ~/.config/gh) a 0700 al seleccionar Configurar o Reconectar, antes de autenticar y sin una instrucción manual ni confirmación adicional para esos permisos. No usa sudo ni modifica recursivamente otros archivos. Verificar no cambia permisos. Si una ruta está dentro de Git, tiene un propietario ajeno, enlaces o archivos de configuración inseguros, la operación se detiene sin reemplazar credenciales.
- Infisical → **Configurar** permite elegir usuario por navegador/SSO, Machine Identity mediante Universal Auth o usuario por CLI, incluso si la otra sesión ya existe; reutiliza la sesión elegida si está verificada. **Reconectar** vuelve a autenticar solo el método elegido. Universal Auth usa la instancia HTTPS elegida. Si la autenticación nativa funciona, conserva únicamente sus variables de entrada en un archivo privado del usuario (~/.config/project-os/infisical-machine.env, 0600); no almacena el token devuelto, ni añade credenciales al entorno global de systemd o al Bridge. No envíes ese archivo ni su contenido a Browser/GitHub. La sesión de usuario queda independiente en el almacenamiento nativo de la CLI. Verificar comprueba la sesión de usuario y, si existe la configuración de Machine Identity, solicita un acceso temporal sin mostrar el token. Desconectar distingue retirar la configuración local de cerrar la sesión de usuario; la revocación remota se realiza en Infisical.
- Para una operación nativa como Machine Identity, usa un subshell con el archivo privado y solicita un token en cada operación según las necesidades de la CLI. Ejemplo de verificación (no imprime el token):

```bash
(
  set +x
  # Solo el archivo generado por Project OS, nunca uno recibido de terceros.
  file="$HOME/.config/project-os/infisical-machine.env"
  test -f "$file" && test ! -L "$file" && test -O "$file" &&
    test "$(stat -c '%a:%h' -- "$file")" = "600:1" || exit 1
  unset INFISICAL_TOKEN INFISICAL_UNIVERSAL_AUTH_ACCESS_TOKEN
  set -a
  . "$file" || exit 1
  set +a
  token=$(infisical login --method=universal-auth --silent --plain --domain "$INFISICAL_DOMAIN") || exit 1
  test -n "$token" || exit 1
  unset INFISICAL_UNIVERSAL_AUTH_CLIENT_ID INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET
  INFISICAL_TOKEN="$token" infisical login status --json --domain "$INFISICAL_DOMAIN"
)

```

Entorno y diagnóstico presenta observaciones locales de WSL, herramientas, servicio y red aunque Browser esté desconectado o el runtime no esté preparado. Jobs y auditoría requieren la instancia y runtime revisados. Las observaciones locales no certifican la conexión remota. Los fallos de configuración del arranque del Bridge no se reintentan como si fueran transitorios; consulta Servicio local para la última fase y código sanitizados observados en el boot actual. Tras instalar una revisión correctiva con el coordinador nativo y su digest verificado, reinicia el servicio desde Integraciones y comprueba TLS local y health autenticado en Browser.

### Aceptación visual de la TUI

Para validar cambios visuales, reabre `project-os-v3` después de actualizar. Comprueba el menú principal: encabezado, estado del Bridge, conexión observada, descripciones por acción, color de selección y separadores. Recorre Integraciones, diagnóstico, Job Monitor, actualización y formularios. Confirma navegación y lectura de alcance también en un terminal estrecho, con acciones contextualizadas y sin permisos paralelos. La prueba PTY verifica contenido y SGR del render real; el aspecto de Windows Terminal depende de su paleta y tamaño y requiere aceptación visual local.

### Proyectos opcionales

En Proyectos → Agregar carpeta, comprueba que aparecen checkouts del home no vinculados (nombre, rama y origin GitHub sin URL cruda). Marca varios con Espacio y elige Agregar seleccionados. Para carpetas no detectadas, fuera del home o sin Git usa Ingresar ruta manualmente. No existe una opción de carpeta de búsqueda; la detección automática es acotada. Administrar proyectos permite consultar, editar y quitar preferencias sin borrar carpetas ni cambiar Git. Distintos checkouts/worktrees del mismo remoto son rutas diferentes; una ruta ya vinculada no se agrega otra vez.

### Guías contextuales y limpieza de pantalla

Cada menú de Integraciones incluye preparación, autenticación y límites propios del proveedor. Drive recupera los pasos de Google Cloud y JSON Desktop; Infisical distingue SSO y Universal Auth; Local Bridge remite a WORKOS.md. Verificar no sustituye una prueba de acceso a recursos o entrega. Al volver de menús y reconocer resultados, se limpia la vista visible del terminal sin borrar scrollback ni logs de Jobs; las salidas nativas de configuración se conservan hasta reconocer el resultado.

### Herramientas de compilación administradas

Integraciones → Herramientas de compilación ofrece Configurar, Verificar y Actualizar/Desinstalar para instalaciones con receipt de propiedad. Node LTS 24, Flutter estable, Temurin 17 LTS, Gradle final y Android Command-line Tools fijadas a una release oficial. Se verifica SHA-256 antes de extraer, con metadatos oficiales HTTPS (no firma independiente). Android x86_64: elige API/build-tools y acepta licencias en sdkmanager interactivo. No se instala Expo/React Native globalmente; respeta las dependencias locales y Gradle Wrapper. SDKs externos se conservan. Node histórico puede adoptarse con consentimiento y comparación completa de archivos, enlaces y ejecutabilidad contra su release oficial verificada. Las instalaciones nuevas no requieren detener Bridge; cierra builds locales y detén Bridge para reemplazos o retiradas. Abre shell nueva y reconecta para aplicar variables. Temurin usa la API Adoptium y, si falla la conexión o responde HTTP 403, el release oficial de GitHub con SHA-256 publicado. Android y Gradle ofrecen configurar Java antes de continuar; se informa la etapa, el error HTTP, código de salida o diagnóstico seguro de stderr sin exponer salidas privadas. Si queda .previous-<tool> por una interrupción, conserva los directorios y diagnostica antes de reintentar. Verificar versiones no acredita build real. Fuentes: https://nodejs.org/dist/ ; https://docs.flutter.dev/install/archive ; https://adoptium.net/installation/ci-scripts ; https://services.gradle.org/versions/current ; https://developer.android.com/studio ; https://developer.android.com/tools/sdkmanager .

Si Node contiene paquetes globales fuera de npm/corepack en su propio SDK, se conserva hasta migrarlos; el prefijo npm separado de proveedores permanece intacto. Si se detecta un sdkmanager externo con raíz reconocible, Configurar permite añadir componentes explícitamente a ese SDK, sin apropiarse de su instalación ni ofrecer su eliminación. La validación de Android requiere plataforma y build-tools además de los binarios.

Resend: Verificar distingue consulta permitida, consulta restringida (incluido HTTP 401/403 con `restricted_api_key`), credenciales rechazadas explícitamente y estado sin confirmar. No envía correos ni exige permisos administrativos. Solo un envío autorizado con destinatario explícito puede acreditar aceptación del proveedor; la recepción es independiente.

- Netlify → **Configuración de la instalación** conserva Infisical; reutiliza una referencia ya verificada, o guía conexión Universal Auth, selección/creación de proyecto y entorno, secreto vacío sin sobrescritura y dashboard. **Verificar** actualiza la identidad observada; **Desconectar** retira solo la referencia, sin modificar sesiones externas. Consulta [despliegue web](WEB-DEPLOYMENT.md#netlify-mediante-infisical).


## Perfiles de integración

En **Integraciones → proveedor → Configurar** conecta una credencial mediante el flujo local del proveedor. El alta verifica identidad o acceso según lo que expone la herramienta. La TUI pide una etiqueta local desde el primer perfil si la identidad queda sin confirmar. También la pide para otra credencial del mismo titular. En la fila del perfil puedes editar la etiqueta para indicar el uso o alcance esperado, por ejemplo `lectura` o `publicación`. La etiqueta es descriptiva y los permisos efectivos se consultan en el proveedor.

Reconectar comprueba la identidad antes de reemplazar la sesión. Si difiere, deja la anterior intacta y permite conectar la nueva credencial por separado desde **Configurar**. Si el proveedor carece de identidad verificable, confirma explícitamente el reemplazo del perfil por su etiqueta. También se conserva la sesión anterior si cancelas o falla la verificación. Desconectar elimina la sesión local del perfil. La revocación remota se gestiona en el proveedor.

Las entradas de GitHub y Codex del runtime y las de Resend y Drive del servicio administran las credenciales usadas por esas funciones de Bridge. Se conserva el launcher de Netlify para instalaciones con una referencia PAT existente. Los comandos elegidos mediante perfiles usan sus propios almacenes y nunca recurren al canal de la instalación.

El agente ejecuta estos comandos en WSL, mediante un Job local de Browser o desde Codex con el launcher en PATH. La salida del inventario contiene identificadores e identidades privadas de la instalación. Consúltala en el entorno autorizado y evita copiarla al chat, a comentarios o a evidencia pública.

```sh
project-os-v3 accounts list
project-os-v3 accounts list aws
project-os-v3 accounts run aws PERFIL --verify
project-os-v3 accounts run aws PERFIL ec2 describe-instances --region REGION
project-os-v3 accounts run oci PERFIL compute instance list --compartment-id COMPARTIMENTO
project-os-v3 accounts run gcloud PERFIL compute instances list --project PROYECTO
project-os-v3 accounts run github PERFIL issue list --repo OWNER/REPO
project-os-v3 accounts run github PERFIL git fetch origin
project-os-v3 accounts run github PERFIL git push origin HEAD
```

Indica el ID completo incluso si hay un solo perfil. Comprueba los destinos nativos del encargo (región, tenancy, equipo, repositorio, proyecto o dominio). **Verificar** o `--verify` ejecutan la consulta nativa a pedido. Una operación ordinaria invoca directamente la CLI con el almacén seleccionado y devuelve su resultado. El alta y la reconexión sí comprueban la sesión antes de guardarla. Universal Auth de Infisical obtiene el token requerido al invocar, sin una consulta adicional de estado.

Para Git usa un remoto con URL `https://github.com/OWNER/REPO.git` sin autenticación incorporada ni otros mecanismos de autenticación HTTP fuera del helper (por ejemplo, `.netrc`). En el proceso Git se deshabilitan los prompts y se reemplazan los helpers configurados por `gh auth git-credential` con el `GH_CONFIG_DIR` seleccionado. Git conserva el directorio de trabajo, los remotos y la configuración de autoría de la instalación y del repositorio. Las credenciales del helper viajan por el protocolo de Git, sin aparecer en los argumentos.

El selector aísla la configuración nativa por proceso. Vercel usa el almacén de archivo y el selector rechaza los overrides directos de token, almacén y API. gcloud usa su directorio y cuenta seleccionados, y el selector rechaza el archivo de flags y los overrides directos de credencial. OCI rechaza `--config-file` y Netlify rechaza `--auth`, que sustituirían el archivo o token del perfil. No uses comandos administrativos nativos ni opciones que sustituyan la identidad del perfil; administra las conexiones desde la TUI. Los Jobs y el operador comparten el usuario WSL y sus permisos de sistema. Trata los comandos, la configuración y el código del repositorio como parte de ese límite de confianza. La autorización del encargo y los permisos nativos rigen cada efecto. Evita incluir secretos en argv, prompts, logs y resultados de comandos nativos. Los argv de Jobs se registran antes de lanzar la CLI. [Opciones Vercel](https://vercel.com/docs/cli/global-options) · [Flags gcloud](https://docs.cloud.google.com/sdk/gcloud/reference) · [Helpers de Git](https://git-scm.com/docs/gitcredentials)

| ID | Configuración nativa y alcance de la verificación |
|---|---|
| `github` | `GH_CONFIG_DIR` privado por perfil, con host `github.com`; `gh api user` devuelve el login y el ID de la cuenta. Usa el subcomando `git` para el transporte HTTPS con el mismo perfil. |
| `codex` | `CODEX_HOME` privado con almacén nativo de archivo. `codex login status` confirma sesión local y no publica su identidad. |
| `supabase` | `SUPABASE_HOME` privado, con keyring desactivado. La lista de proyectos confirma acceso al API; no identifica al titular del token. |
| `vercel`, `cloudflare`, `netlify`, `firebase` | Configuración de usuario aislada. Vercel y Wrangler usan almacenamiento de archivo. Netlify usa OAuth con `NETLIFY_USE_LEGACY_AUTH_STORAGE=1` en el home dedicado. Firebase consulta proyectos y la cuenta guardada. Un perfil no elige un sitio ni vincula un proyecto. |
| `infisical` | Usuario/SSO en vault de archivo nativo o Universal Auth con los inputs privados ya usados por el kit. Un token de máquina llega solo al proceso Infisical seleccionado. |
| `resend`, `drive` | Clientes del runtime verificado de Bridge y archivos privados independientes. Resend consulta dominios, con posible acceso restringido en claves de solo envío. El resultado no identifica al titular ni acredita envíos. Drive consulta el ID de usuario de Drive con el scope `drive.file`. Usa `accounts run resend PERFIL send …` o `accounts run drive PERFIL deliver …` para acciones explícitas. |
| `aws` | AWS CLI v2 con IAM Identity Center o claves existentes, config/credenciales y caché AWS privadas. STS devuelve el ARN efectivo. |
| `oci` | OCI CLI usa clave API existente, configuración privada y el perfil `DEFAULT` del directorio dedicado. Conserva las opciones de ruta predeterminadas del asistente nativo. Se valida acceso al namespace y se muestra el OCID del usuario del config. |
| `gcloud` | `CLOUDSDK_CONFIG` privado. Se comprueba cuenta activa en ese directorio y la obtención de un token sin mostrarlo; puede reutilizar un token aún vigente. La verificación de permisos para el recurso sigue a cargo del comando nativo. |

ADB usa transporte nativo, Git mantiene autoría separada y Local Bridge conserva la instancia, HTTPS y WorkOS de la instalación. El perfil OAuth de gcloud corresponde al CLI. Los flujos de Application Default Credentials de SDKs y service accounts externos se administran nativamente en su entorno autorizado.

Si falta una CLI cloud, **Configurar** ofrece instalarla en el espacio del usuario. Se reutilizan binarios compatibles en PATH. AWS usa su instalador oficial v2, que verifica el bundle con GPG. OCI usa el paquete oficial `oci-cli` fijado en un venv y la caché de pip. gcloud usa el archivo Linux versionado y comprueba SHA-256 antes de extraerlo. La instalación no inicia sesión ni necesita root. Fuentes [AWS](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html), [OCI](https://docs.oracle.com/en-us/iaas/Content/generative-ai/setup-oci-api-auth.htm), [Google Cloud](https://docs.cloud.google.com/sdk/docs/downloads-versioned-archives).
