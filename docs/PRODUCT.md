# Luchtar · contratos de distribución y CLI

[Instalación y uso](../README.md) · [Seguridad](../local-bridge/SECURITY.md) · [Aceptación y recuperación](../local-bridge/WSL-VALIDATION.md)

## Superficies y estado

| Superficie | Responsabilidad |
|---|---|
| Windows | `luchtar` selecciona una Ubuntu dedicada, coordina la preparación y abre la TUI. Solo la autoridad Windows puede confirmar las propuestas administrativas. |
| Ubuntu | El usuario operativo conserva herramientas, sesiones y proyectos en Linux. La TUI administra una distribución por ruta gestionada. **Proyectos** gestiona la memoria privada del operador. Las cuentas de proveedores se administran en **Integraciones**. |
| ChatGPT | GitHub Connector opera sobre GitHub con permisos propios. [Local Bridge](../local-bridge/README.md) ejecuta Jobs en Ubuntu. Codex es una CLI opcional que comparte el mismo terminal y usuario. |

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

### Guías compartidas entre Browser Chat y Codex

[Project OS](../PROJECT_OS.md#ejecución-y-continuidad) define el descubrimiento automático para ambos agentes. Tras actualizar Luchtar, basta con iniciar una sesión nueva en los proyectos que ya consultan la metodología central. No hace falta editar `AGENTS.md` ni las instrucciones privadas de ChatGPT.

En la [selección de guías](../README.md#configurar-herramientas), cada descarga se verifica por separado. Si una falla, se omiten las que dependen de ella y continúan las demás. Vuelve a marcar la guía principal para reintentar. **PgUp** muestra los detalles y **PgDn** vuelve a las opciones.

Por ejemplo, al marcar `recipe-email-drive-link`, la TUI incluye en la confirmación las guías necesarias que falten. Al pedir la receta se leen `gws-shared`, `gws-drive` y `gws-gmail` antes de la principal. Consultar las guías no instala paquetes ni envía correos.

El [catálogo de esta revisión](../tools/official_skills.py) enumera los nombres, el propósito, la revisión de origen y la huella de los documentos admitidos. La tabla cuenta **guías ofrecidas**. Para ver las **instaladas** y disponibles en tu entorno, ejecuta `luchtar skills`. Para **comprobar el uso real**, pide una tarea en una sesión nueva y revisa qué guía abrió el agente en la actividad de herramientas.

| Integración | Fuente y guías ofrecidas | Alcance y dependencias |
|---|---|---|
| Git y GitHub | [GitHub](https://github.com/github/gh-aw) · 8 | Flujos de agentes, revisión y diagnóstico. Algunos ejemplos requieren gh aw. |
| Codex | [OpenAI](https://github.com/openai/skills) · 2 | Objetivos y diseño de CLI. Consulta las nativas en `/skills`. |
| Infisical | [Infisical](https://github.com/Infisical/ai-skills) · 17 | Agente, API, sincronización y rotación. |
| Resend | [Resend](https://github.com/resend/resend-skills) · 4 | CLI, bandeja y correo. El paquete general incluye un script. |
| Google Drive | [Google Workspace](https://github.com/googleworkspace/cli) · 11 | Archivos, cargas y recetas de Drive. Incluye referencias de Workspace, Gmail y Eventos. Los ejemplos usan `gws`. Instalar las guías no conecta esos servicios. |
| Supabase | [Supabase](https://github.com/supabase/agent-skills) · 2 | Plataforma y PostgreSQL. |
| Vercel | [Vercel Labs](https://github.com/vercel-labs/agent-skills) · 4 | Despliegue, CLI, diseño y redacción. |
| Cloudflare | [Cloudflare](https://github.com/cloudflare/skills) · 23 | Workers, Wrangler y servicios. La guía general supera el límite de documentos. |
| Netlify | [Netlify](https://github.com/netlify/context-and-tools) · 16 | Despliegues, configuración, funciones y formularios. |
| Firebase | [Firebase](https://github.com/firebase/agent-skills) · 13 | Hosting, autenticación, Firestore y diagnóstico. El nombre publicado de Data Connect difiere de su directorio. |
| Sentry | [CLI](https://github.com/getsentry/cli) y [Sentry for AI](https://github.com/getsentry/sentry-for-ai) · 4 | CLI, alertas, OpenTelemetry y Cocoa. Los asistentes con scripts siguen en el complemento de Sentry. |
| AWS CLI v2 | [AWS](https://github.com/aws/agent-toolkit-for-aws) · 16 | Guías centrales de despliegue, datos, costes y otros servicios. Las instaladas por AWS Agent Toolkit se actualizan allí. |
| OCI CLI | [Oracle](https://github.com/oracle/skills) · 9 | Functions, OKE y bases de datos. Algunas requieren OCI API MCP. |
| Google Cloud CLI | [Google Cloud](https://github.com/google/skills/tree/main/skills/cloud) · 138 | Cloud Run, BigQuery, GKE y otros servicios de la sección Cloud. |
| Google Play | [Android](https://github.com/android/skills/tree/main/play) · 2 | En **Google Cloud CLI → Guías oficiales de Google Play**. Facturación y Engage. La publicación se gestiona aparte. |
| ADB | [Android](https://github.com/android/skills) · 37 | Desarrollo, interfaz y pruebas. Android CLI es una herramienta aparte. |

Luchtar comprueba los documentos Markdown de cada selección antes de instalar o actualizar. Admite hasta 64 documentos por guía. Las copias externas o modificadas se conservan. Cuando se desconoce una versión externa, se indica en la TUI. La instalación de guías no añade herramientas, no activa hooks ni concede permisos. Local Bridge es el canal de acceso de ChatGPT. Los SDK se administran en Herramientas de compilación.

- `luchtar skills`, el campo `skills` de `luchtar integrations` y `data.skills` de `operational_diagnostics(section="integrations")` comparten el mismo inventario. Solo se devuelven nombres y estado. `partial` indica que se alcanzó el límite de 512 entradas examinadas. La consulta por nombre exacto sigue disponible. `unavailable` indica que el directorio o las preferencias no se pudieron verificar.
- `skill_context(name="NOMBRE")` en ChatGPT y `luchtar skills NOMBRE` en terminal reciben solo el nombre de la guía principal. Si hay requisitos obligatorios, `dependencies` contiene cada guía una vez, en orden de lectura. Cada documento lleva `untrusted_content`. La lectura conjunta admite hasta 128 KiB de texto. El Bridge requiere acceso activo.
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

Autoriza el programa y sus descendientes para los secretos seleccionados. Reciben un HOME temporal y el PATH del programa, sin variables reservadas de arranque. Protege también sus salidas. Para `luchtar cloudflare` y `luchtar netlify` consulta [despliegue web](../local-bridge/WEB-DEPLOYMENT.md).

### Vercel CLI

En **Integraciones → Vercel**, elige una fila para gestionar esa cuenta. Cada perfil con nombre muestra su alias e ID de usuario. La fila `default` corresponde a la sesión global de Vercel CLI y puede representar la misma identidad que otro perfil. `luchtar integrations --verify Vercel` comprueba solo la identidad predeterminada.

Para otra identidad, elige **Agregar cuenta**, asigna un alias local de 1 a 48 caracteres (`a-z`, dígitos, `-` y `_`, empieza por letra o número, `default` reservado) y confirma el login nativo. Revisa la cuenta en el navegador. La CLI guarda su sesión en archivos privados bajo `~/.config/project-os/vercel/PERFIL/USUARIO_ID`. El menú incorpora el perfil tras verificar el ID de usuario. No hay un selector global.

- **Verificar identidad** consulta solo el usuario de la cuenta elegida. ChatGPT elige cuenta, equipo y proyecto según el contexto de cada operación y consulta al PM si hay ambigüedad. El [Job de Vercel](../local-bridge/WEB-DEPLOYMENT.md#vercel-por-usuario-equipo-y-proyecto) verifica los tres IDs y los vínculos desde la fuente autorizada.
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

Al cancelar o fallar una reconexión se conserva el acceso anterior. La retirada es local y afecta solo a la fila seleccionada. Los Jobs que ya recibieron el token conservan su copia en memoria. La revocación remota se gestiona en Cloudflare. ChatGPT resuelve [cuenta, Worker y entorno por Job](../local-bridge/WEB-DEPLOYMENT.md#publicación-precompilada-de-cloudflare) y pregunta si hay ambigüedad.

### Netlify CLI

**Integraciones → Netlify** muestra una fila OAuth por ID de usuario registrado y otra de servicio si hay una referencia PAT en Infisical. Abre una fila para verificar, reconectar o desconectar esa cuenta. La lista se prepara localmente. ChatGPT resuelve la identidad, el equipo y el sitio para [cada Job](../local-bridge/WEB-DEPLOYMENT.md#netlify-mediante-infisical) y pide el dato que falte si hay ambigüedad.

**Agregar cuenta** ejecuta el login nativo en un HOME temporal. La TUI comprueba el usuario antes de incorporar su entrada al [archivo de Netlify CLI](https://docs.netlify.com/api-and-cli-guides/cli-guides/get-started-with-cli/). En WSL usa almacenamiento privado en archivo con `NETLIFY_USE_LEGACY_AUTH_STORAGE=1`. No administra el llavero del sistema. Una reconexión exige el mismo ID y conserva la sesión anterior ante cancelación o fallo. La escritura se coordina entre operaciones de Luchtar. Evita editar la configuración con otra CLI al mismo tiempo.

**Desconectar cuenta** retira la entrada OAuth elegida y deja vacía la selección nativa si era la activa. Cada Job en curso conserva su credencial en memoria. La revocación remota se gestiona en Netlify. Retirar la referencia de servicio conserva el secreto remoto y las sesiones OAuth. Comprueba las dependencias de [la cuenta de servicio](#infisical) antes de reconfigurarla.

### Firebase CLI

En **Integraciones → Firebase**, usa **Conectar cuenta** para la primera sesión (`firebase login`) y **Agregar cuenta** para las siguientes (`firebase login:add`). Comprueba el correo en el navegador antes de autorizarlo.

Con una sesión verás el correo y sus acciones directamente. Con varias verás los correos de Firebase CLI y una marca junto a la cuenta predeterminada. Elige un correo para **Verificar conexión**, **Reconectar cuenta** o **Desconectar cuenta**. **Agregar cuenta** permanece en el menú principal de Firebase. Elegir un correo en la TUI conserva la cuenta predeterminada. **Verificar conexión** consulta la lista de proyectos con el correo elegido. Para una comprobación automática del ID exacto, usa el [comando por Job](../local-bridge/WEB-DEPLOYMENT.md#firebase-por-cuenta-y-proyecto).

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

`luchtar aws --profile NOMBRE --verify` comprueba solo la identidad. La forma `luchtar aws --profile NOMBRE SERVICIO OPERACIÓN` admite como única opción adicional `--cli-input-json` con un objeto literal. Usa operaciones de API nativas, argumentos sin secretos y protege la salida del recurso. El proceso recibe una copia temporal de la asignación SSO y su región, sin credenciales alternativas ni variables AWS heredadas. STS debe confirmar la cuenta y el rol de ese perfil en la misma invocación. Si falta, cambia durante la comprobación o falla la identidad, la operación se bloquea. El comando devuelve el código de la operación cuando llega a ejecutarla. La protección se limita a esta vía explícita. La terminal y los demás Jobs conservan su entorno.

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

En el menú principal abre **QA Android → Instalar o verificar Luchtar QA**. Desbloquea el teléfono USB registrado o inicia un único emulador. Elige el destino para autorizar la verificación y la instalación si falta. Mantén la pantalla encendida y acepta el aviso de Android si aparece. Si ya está instalado, se comprueba la huella sin reemplazar el paquete. Habilita **Luchtar QA** en **Ajustes → Accesibilidad** del dispositivo. Consulta [preparación y requisitos](../tools/android-window/README.md#preparar-un-dispositivo).

Para iniciar la prueba, abre la aplicación y pide al agente **QA asistido con Luchtar QA**. Si un agente ya inició la [grabación asistida](../local-bridge/README.md#grabar-una-sesión-asistida), selecciona su sesión para seguir el mismo Job. Para grabar manualmente elige el teléfono USB registrado o el único emulador, selecciona un paquete reciente o introduce el identificador de la app abierta y elige **Grabar** durante 15, 30, 60 o 120 segundos. Requiere el Bridge activo, acceso Browser habilitado para la cola y Luchtar QA con accesibilidad habilitada.

En Android comparte únicamente la aplicación elegida. Si solo ofrece pantalla completa, cancela. Empieza al ver **Grabando**. Volver al menú deja el Job en curso. Si pierdes la respuesta, consulta **Job Monitor** antes de repetir.

El menú muestra las sesiones identificadas entre los últimos 50 Jobs del operador. Abre una sesión para comprobar los archivos y ver la carpeta local, la duración y los eventos, incluidos los que quedaron sin vídeo. También puedes consultar **Job Monitor → Resultado y eventos**. Los archivos se conservan en privado. La TUI no reproduce contenido ni muestra mensajes de la app.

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

En algunos dispositivos Xiaomi, [el control mediante ADB](https://github.com/Genymobile/scrcpy#prerequisites) requiere activar **Depuración USB (ajustes de seguridad)** y reiniciar. Comprueba un gesto con efecto visible dentro de la app autorizada. Conserva las protecciones de captura y la verificación de aplicaciones. No hace falta desactivar la caducidad de las autorizaciones ni desbloquear el cargador de arranque. Consulta los [límites de acceso](../local-bridge/SECURITY.md#recuperación-de-usb-en-wsl).

### Google Play

En **Integraciones → Google Cloud CLI** conecta la cuenta de origen. Google Play reutiliza esa sesión nativa de gcloud.

Al agregar una cuenta, la pantalla de éxito ofrece un mensaje opcional para pedir ayuda al agente conectado a Luchtar. Si usas varias cuentas, indica cuál corresponde al proyecto. El mensaje no se envía automáticamente.

El agente puede ayudarte a preparar el acceso sin claves permanentes. Reutiliza la cuenta de publicación autorizada o solicita permiso para crearla si hace falta. Un administrador concede acceso en Play Console. Para comprobarlo, pide al agente que consulte el paquete y el canal de una aplicación existente sin publicar nada.

Antes del primer Job, en **Google Cloud → APIs y servicios → Biblioteca**, selecciona el proyecto de Google Cloud que usará la integración. Comprueba estas dos APIs y solicita su habilitación al administrador si falta alguna.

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

Cada operador tiene un historial por proyecto. Frontend, backend y otros repositorios del mismo proyecto comparten decisiones, versiones, sugerencias y búsquedas. Los reportes de ejecución quedan en GitHub. Un solo Bridge, túnel y complemento sirven para todos los proyectos.

### Alta inicial de un proyecto

1. En **Proyectos → Crear proyecto** escribe el nombre. Luchtar busca checkouts en tu directorio personal y muestra el origen GitHub y la ruta local. Marca uno o varios con Espacio. Si falta uno, usa **Ingresar ruta de repositorio**. Una subcarpeta se resuelve a la raíz del checkout.
2. Comprueba los repositorios marcados y elige **Guardar proyecto**. Compartirán el historial completo, incluidos los recuerdos disponibles de la 2.8. Para cancelar antes de guardar, pulsa Esc o selecciona **Volver**.
3. En las instrucciones privadas del proyecto de ChatGPT usa la [entrada de Browser Chat](../adapters/browser-chat.md). Sustituye el JSON vacío por la salida de Luchtar, que contiene únicamente `project_ref`. Nunca lo pegues en el chat, en un informe ni en un archivo del repositorio. Al actualizar desde la 2.8 refresca el catálogo del complemento para que `memory_context` acepte la referencia y deje de pedir un repositorio.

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
