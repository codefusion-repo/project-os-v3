# Luchtar by CodeFusion

**Desarrolla, prueba y compila en paralelo.** Luchtar prepara un entorno de Ubuntu en Windows con WSL2. Abre Codex CLI, Claude Code o Antigravity CLI desde el menú o conecta ChatGPT para trabajar desde el navegador.

[Instalar](#instalar-y-actualizar) · [Configurar](#configuración-inicial) · [Probar](#primera-tarea) · [Ver ejemplos](https://luchtar.codefusion.cl/es/) · [Resolver un problema](#si-algo-falla)

## Qué puedes hacer

Conecta tus herramientas en la consola de Luchtar (TUI). Los agentes de terminal y ChatGPT pueden usarlas con los permisos que les concedas. Siguen la metodología [Project OS](PROJECT_OS.md), recuperan las decisiones del proyecto y eligen [guías oficiales y sus dependencias](#guías-oficiales) según la tarea.

![Abre Codex en la consola o conecta ChatGPT mediante Local Bridge. Job Monitor muestra los Jobs del Bridge y Luchtar QA registra pruebas en Android.](docs/luchtar.svg)

- [Retoma decisiones con la memoria inteligente](#proyectos-y-memoria) y [sigue los Jobs en paralelo](#job-monitor).
- [Prepara tus herramientas](#integraciones-y-herramientas) y [distribuye un juego a tu equipo en Google Play](#pruebas-internas-en-google-play).
- [Prueba una app o un juego de Android](#qa-android-asistido) con vídeo y registros sincronizados.
- [Actualiza, repara o desinstala Luchtar](#actualización-y-recuperación).

## Instalar y actualizar

Necesitas Windows compatible con WSL2, virtualización activa, Internet y PowerShell de 64 bits (5.1 o 7). Luchtar puede preparar Ubuntu y Git por ti.

### Registrar el comando una vez

Abre PowerShell en una carpeta privada nueva y vacía. Este comando descarga el instalador oficial y lo ejecuta si la descarga tiene éxito. El script aún no está firmado. Respeta la política de tu equipo.

```powershell
curl.exe -fsSL -o luchtar-install.ps1 https://luchtar.codefusion.cl/luchtar-install.ps1; if ($LASTEXITCODE -eq 0) { .\luchtar-install.ps1 }
```

Cuando aparezca **Comando registrado**, escribe lo siguiente en la misma consola. Usa el mismo comando cada vez que quieras abrir Luchtar.

```powershell
luchtar
```

1. **Elige Ubuntu.** Si falta WSL, sigue los avisos para habilitarlo. Para crear la distribución Luchtar necesitas WSL 2.4.10 o posterior. También puedes elegir una distribución dedicada de Ubuntu 24.04 LTS en WSL2.
2. **Guarda el trabajo de todas tus distribuciones.** Revisa el plan y los reinicios antes de confirmar. Los cambios globales de red y recursos afectan a todo WSL2.
3. **Abre el menú.** Si se solicita un reinicio, vuelve a ejecutar `luchtar`. Elige [Codex CLI](#empezar-con-codex-cli), [Claude Code o Antigravity CLI](#empezar-con-claude-code-o-antigravity-cli) o [ChatGPT](#conectar-con-chatgpt).

Trabaja en el sistema de archivos de Linux. Por defecto, Ubuntu no monta automáticamente las unidades de Windows ni ejecuta sus programas directamente.

**Si eliges una distribución existente**, usa una cuenta sin privilegios administrativos. La nueva distribución usa `projectos`. Si el nombre está ocupado, elige uno libre o cancela. Sin distribuciones registradas, el plan incluye cerrar la máquina virtual de WSL. Si hay otras y vas a cambiar ajustes globales, guarda el trabajo y usa `wsl --shutdown` desde otra consola antes de confirmar. Si aparece el asistente de alta de Ubuntu, cancela y revisa la inicialización.

## Configuración inicial

Desde PowerShell, ejecuta `luchtar` y elige el agente que quieres abrir. Si prefieres trabajar desde ChatGPT en el navegador, configura **Local Bridge**. Todos pueden usar la misma [memoria del proyecto](#proyectos-y-memoria). Los datos que envíes a un modelo en la nube salen del equipo.

### Empezar con Codex CLI

En el menú principal, elige **Abrir Codex**. Selecciona la carpeta de tu proyecto o abre `~/MiProyecto` para empezar desde cero. Si falta la CLI, revisa la instalación propuesta e [inicia sesión](https://developers.openai.com/codex/cli/) cuando te lo pida.

Luchtar carga el adaptador Terminal Agent para que Codex consulte Project OS. Puedes pasar a tu [primera tarea](#primera-tarea) sin configurar Local Bridge, abrir WSL a mano ni editar `AGENTS.md`. Al salir de Codex vuelves al menú.

La sesión interactiva puede usar Internet y escribir en el proyecto. Si están disponibles, también puede actualizar las configuraciones locales de Google Cloud, Firebase, Netlify y Sentry. Para otras operaciones puede pedirte permiso. Abrirla no cambia los permisos de las delegaciones autónomas.

### Empezar con Claude Code o Antigravity CLI

1. En **Integraciones**, elige [Claude Code](https://code.claude.com/docs/es/cli-reference) o [Antigravity CLI](https://antigravity.google/docs/cli/reference/). Comprueba la versión de Ubuntu. Si falta, revisa y confirma el instalador oficial.
2. Elige **Iniciar sesión** y completa el acceso en la terminal. Usa **Verificar** para confirmar la sesión. La cuota y los modelos dependen de tu cuenta. También puedes actualizar o cerrar sesión desde aquí.
3. Elige **Abrir Claude Code** o **Abrir Antigravity CLI**. Selecciona un repositorio registrado, otra carpeta de Ubuntu o `~/MiProyecto`. Revisa la carpeta antes de confiar en ella y aprueba solo los comandos necesarios. Sal de la CLI para volver al menú.

La apertura funciona sin Local Bridge. Claude recibe Terminal Agent como instrucción del sistema. Antigravity recibe una petición inicial para comprobar la metodología y puede consumir cuota al abrir. Si aparece el asistente inicial, elige tu tema y revisa las opciones de privacidad. El comando `luchtar --methodology` lee la revisión instalada. Luchtar no copia instrucciones a la carpeta del proyecto.

### Conectar con ChatGPT

Al conectar ChatGPT, permites que el agente use los archivos, Internet y las cuentas abiertas en el entorno aislado de Ubuntu que Luchtar prepara en WSL2. El acceso continúa aunque cierres el menú. Puedes retirarlo desde **Integraciones → Local Bridge → Opciones avanzadas → Detener servicio y retirar acceso**.

<details>
<summary>Configurar Local Bridge y probar la conexión</summary>

Necesitas ChatGPT web con permiso para servidores MCP personalizados, una organización en OpenAI Platform, WorkOS con AuthKit y Connect, y salida HTTPS desde WSL. Si ya configuraste Local Bridge, pasa a [probar un Job](#probar-un-job-desde-chatgpt).

1. En [Platform → Tunnels](https://platform.openai.com/settings/organization/tunnels), asocia el túnel al espacio de ChatGPT. Para crearlo o editarlo necesitas **Tunnels Read + Manage**. Guarda la URL exacta `https://api.openai.com/v1/mcp/ID_DEL_TUNEL` sin barra final.
2. Crea una [clave restringida](https://platform.openai.com/settings/organization/api-keys) con **Tunnels Read + Use**. Quien selecciona o ejecuta el túnel también necesita ese permiso. Nunca envíes la clave al chat.
3. En [WorkOS](https://dashboard.workos.com/) habilita el inicio de sesión alojado de AuthKit. Invita a un usuario dedicado, comprueba el acceso y copia su ID de **Users**. En **Connect → Configuration** activa **CIMD** y registra la URL del túnel como **Resource Indicator**. Si restringes clientes, permite `https://chatgpt.com/oauth/client.json`.
4. En **Integraciones → Local Bridge → Configurar**, revisa la versión y prepara el servicio, HTTPS local y el cliente del túnel. Introduce el dominio HTTPS de AuthKit y la URL del túnel. Usa los campos ocultos para el ID de usuario y la clave. Si aceptas el acceso, elige **Conceder permiso → Iniciar → Verificar**. No abras puertos entrantes.
5. En [Plugins de ChatGPT](https://chatgpt.com/plugins) elige **+ → Add custom MCP server → Connection → Tunnel**. Selecciona el túnel y **OAuth con CIMD**. Si pide emisor, usa el dominio AuthKit. Pulsa **Create as a plugin**, instala el complemento, inicia sesión con WorkOS y [prueba la conexión](#probar-un-job-desde-chatgpt).

[Guía del túnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) · [Permisos](https://github.com/openai/tunnel-client/blob/master/docs/permissions.md) · [AuthKit MCP](https://workos.com/docs/authkit/mcp) · [Complementos privados](https://developers.openai.com/api/docs/guides/custom-mcp-server)

### Delegar desde ChatGPT

Para delegar en Codex CLI, Claude Code o Antigravity CLI, vincula el proyecto a ChatGPT. En **Integraciones → agente → Delegaciones de ChatGPT**, selecciona el proyecto y revisa sus repositorios. La autorización básica permite leer archivos y decisiones del proyecto. El proveedor puede recibir ese contenido y consumir cuota. Usa tu entorno dedicado.

Puedes autorizar por separado la edición local, el registro de una nota de memoria y las comprobaciones de Git, GitHub, Python, npm y Flutter. Todos los extras están desmarcados inicialmente. Cada encargo debe pedirlos expresamente. Los scripts pueden ejecutar código modificado con tus permisos. Marca solo los que quieras permitir en todos los repositorios del proyecto. Para cambiar la lista, retira y renueva la autorización.

Indica a ChatGPT el agente, modelo, esfuerzo, objetivo y operaciones permitidas. Pídele que revise el resultado del Job. Si cambia la cuenta o la composición del proyecto, retira y renueva los permisos. Retirar un permiso evita nuevos encargos. Para parar un proceso en curso cancela su Job y verifica la limpieza. Este control cubre `luchtar delegate`. La terminal general de Local Bridge conserva su alcance.

### Probar un Job desde ChatGPT

En ChatGPT, selecciona el complemento de Luchtar con `@`. Si usas otra cuenta de Ubuntu, cambia la carpeta del ejemplo.

> Ejecuta un único Job con `pwd` en `/home/projectos`. Devuélveme el identificador, la carpeta, el código de salida y el estado de limpieza. No modifiques archivos.

Abre el Job en **Job Monitor**. Si ya terminó, busca en **Ver historial**. En **stdout** debe aparecer la carpeta elegida. En **Resultado y eventos** comprueba el código `0` y la limpieza confirmada. Si falla, consulta **stderr**.

### Conectar otras cuentas al mismo Bridge

Todas comparten el usuario de WorkOS, el terminal, las sesiones, la cola y el historial. Para cada cuenta, usa un túnel propio y añade su URL a WorkOS sin quitar la anterior. Espera a que terminen los Jobs y el mantenimiento antes de elegir **Integraciones → Local Bridge → Agregar túnel**. La parada afecta a todos los túneles hasta que los reinicies. Repite la autorización y comprueba cada conexión por separado.

</details>

## Primera tarea

En **Codex CLI**, **Claude Code** o **Antigravity CLI**, escribe en la terminal que abrió Luchtar. En **ChatGPT**, selecciona el complemento de Luchtar e indica la carpeta del proyecto en Ubuntu. Prueba esta petición en el agente que hayas elegido.

> Aplica PROJECT_OS.md. Confirma la carpeta del proyecto y comprueba qué versiones de Git y Node.js están disponibles. Si falta algo, dime cómo prepararlo. No cambies archivos ni instales nada.

Comprueba que la carpeta coincida con la que elegiste. Cuando trabajes desde ChatGPT también puedes [consultar el resultado del Job](#job-monitor).

### Personalizar Project OS

En el menú principal, elige **Project OS → la sección → la instrucción**. Puedes editar una sección completa, agregar instrucciones o recuperar elementos eliminados. El editor conserva el orden y muestra qué cambió. Usa **Ctrl+S** para volver al borrador y **Ctrl+G** para cancelar la edición del texto. Pulsa **Av Pág** para pasar de un texto largo a sus opciones.

Si una entrada es inválida, se conserva el último cambio válido del borrador. Si al editar varios elementos juntos resulta ambiguo qué texto sustituye a cada uno, verás eliminaciones y adiciones por separado. Al restaurar una instrucción, revisa también esas adiciones. Para mantener una correspondencia exacta, edita cada instrucción por separado.

Cada sección e instrucción tiene un identificador interno. Puedes cambiar el título, repetirlo o usar **Subir** y **Bajar** para reordenar elementos sin perder su identidad. Cuando dos reglas tienen el mismo texto, usa esas acciones para mover la que seleccionaste. Las adiciones reciben un identificador propio. La vista previa muestra cada tabulador como `⟦TAB⟧` y conserva el carácter al guardar.

Al resolver una actualización, el editor usa los identificadores oficiales de cada revisión y los de tu edición privada. El Markdown pegado o editado en bloque carece de identificadores. Revisa las altas y las bajas antes de confirmar. Si una edición anterior muestra como modificación una regla que querías agregar por separado, elige **Restaurar y conservar mi texto como adición**. Las ediciones antiguas se incorporan al formato nuevo al guardar. Los archivos históricos se conservan sin cambios.

Compara el borrador con lo guardado o con el original. **Revisar y guardar** muestra las diferencias y pide confirmación. Para deshacer un guardado, elige **Recuperar la versión anterior** y revisa el resultado. **Restaurar todo** prepara la versión oficial y descarta las adiciones cuando confirmes el guardado.

Si cambia el original y el editor no puede interpretar el nuevo Markdown, elige **Preparar la versión oficial → Revisar y guardar**. Compara el texto y confirma para volver al original verificado. El historial conserva la edición privada. Podrás leer el original aunque su estructura impida editarlo por secciones.

La edición es privada de tu usuario de Ubuntu. Se comparte con los agentes que consultan la metodología en esa instalación. Evita secretos. Los Jobs que ya entraron en la cola conservan su edición. Si cambia el original, abre **Project OS** para comparar, resolver las diferencias y guardar de nuevo. Los agentes reciben un solo Markdown efectivo. Los identificadores de secciones e instrucciones quedan fuera de ese texto y de la cabecera de lectura.

Al actualizar una instalación anterior, renueva la [entrada de Browser Chat](adapters/browser-chat.md) conservando tu referencia privada. En proyectos que ya tienen `AGENTS.md`, actualiza solo la [entrada de terminal](adapters/terminal-agent.md) y conserva sus notas. GitHub solo permite recuperar el original oficial.

## Proyectos y memoria

La **memoria inteligente** permite buscar decisiones por tema y recuperar notas relacionadas entre repositorios. Los agentes comparten las notas guardadas en el proyecto. Las conversaciones siguen separadas.

En **Proyectos → Crear proyecto**, escribe un nombre y marca con Espacio uno o varios repositorios de GitHub. Si falta alguno, usa **Ingresar ruta de repositorio**. Elige **Guardar proyecto**. Después, sigue la opción que uses.

- **En la terminal**, abre uno de esos repositorios desde Luchtar. El agente reconoce el proyecto por su origen Git. La memoria funciona en Ubuntu sin Local Bridge.
- **En ChatGPT**, conecta Local Bridge y elige **Proyectos → tu proyecto → Mostrar referencia de Browser Chat**. Copia la [entrada de Browser Chat](adapters/browser-chat.md) en las instrucciones privadas del proyecto de ChatGPT y sustituye el JSON vacío por el bloque `project_ref` generado. Nunca lo pegues en el chat, en Git ni en informes.

Si empezaste en la terminal, al configurar el Bridge puedes copiar las notas locales del proyecto. Se conserva el historial original. Si empezaste con ChatGPT, basta con abrir el repositorio registrado con tu CLI.

**Pruébalo con tu API y tu app.** En Codex, pide «Guarda que la API enviará las fechas en UTC para evitar errores de zona horaria». En ChatGPT, pregunta «¿Qué acordamos sobre las fechas y por qué?». También funciona en el sentido inverso.

**Editar repositorios** requiere volver a leer la memoria. **Desactivar memoria** conserva las notas. Al reactivarla, actualiza la referencia privada en ChatGPT.

## Integraciones y herramientas

Abre **Integraciones** para conectar una cuenta. En **Herramientas de compilación** puedes instalar o verificar los componentes de tu proyecto.

| Uso | Herramientas disponibles |
|---|---|
| Código y agentes | Git, GitHub CLI, Codex CLI, Claude Code, Antigravity CLI, Local Bridge |
| Datos y servicios | Supabase, Firebase, Infisical, Sentry |
| Web y nube | Vercel, Cloudflare (Wrangler), Netlify, AWS CLI v2, OCI CLI, Google Cloud CLI |
| Archivos y correo | Google Drive, Resend |
| Desarrollo | Node.js / npm / npx, Flutter / Dart, Unity CLI |
| Android | Java JDK, Android SDK, Gradle, ADB, Google Play mediante Google Cloud CLI |

**Sin iniciar sesión**, revisa **Entorno y diagnóstico → SDKs y herramientas de build**. Si `node` figura **en PATH**, Ubuntu lo encuentra. Consulta su versión en **Integraciones → Herramientas de compilación → Node.js / npm / npx → Verificar**. Si falta, elige **Configurar**.

Usa cuentas dedicadas y los campos ocultos de cada proveedor. En **Git y GitHub**, **Agregar cuenta** autoriza GitHub CLI y **Editar autor Git** configura los commits. El comando de delegación de Codex usa una sesión acotada sin necesitar acceso completo. Activa el modo autónomo en **Integraciones → Codex → Configurar** solo si autorizas delegaciones sin confirmación con acceso completo como usuario de Ubuntu.

Si se necesitan paquetes de Ubuntu, revisa el plan y confirma en Windows. Vuelve a **Configurar** en la TUI. Nunca introduzcas allí una contraseña administrativa.

Ejecuta `luchtar integrations` para consultar las herramientas, los SDK y las comprobaciones de cada proveedor. En `resource_check.command` reemplaza los marcadores por el destino autorizado. Una sesión puede estar activa y carecer de acceso al proyecto. En las CLI comprueba por separado sesión, permiso de delegación y cuota. Cuando un dato no se puede verificar, queda sin confirmar.

### Guías oficiales

Las **skills** son guías que publican los proveedores. Tú eliges cuáles instalar. ChatGPT y los agentes de terminal eligen la guía principal según la tarea. Pueden reutilizar lo leído o prescindir de guías, por ejemplo para resumir un texto.

1. En **Integraciones → proveedor → Guías oficiales**, marca una o varias con **Espacio** y pulsa **Enter**. Para Google Play, abre **Google Cloud CLI → Guías oficiales de Google Play**.
2. Revisa el origen y la versión. Luchtar añade a la lista las **dependencias obligatorias** que te falten. **Continuar** confirma la lista completa. **Omitir** conserva tu conexión y las guías que ya tienes.
3. Abre una sesión nueva en el agente elegido y describe la tarea. El agente puede leer la guía y todas sus dependencias en una sola consulta, sin repetir guías ni abrir enlaces opcionales.

**Prueba con Drive y Gmail.** En Google Drive, marca `recipe-email-drive-link`. Luchtar incluirá las guías de Workspace, Drive y Gmail que te falten. Confirma la selección y prueba esta petición en una sesión nueva.

> Aplica PROJECT_OS.md. ¿Cómo comparto un archivo de Drive con permiso de lectura y envío el enlace por Gmail? Dame dos pasos e indica qué guías usaste. No consultes cuentas ni envíes nada.

Puedes comprobarlo en la actividad de ChatGPT (`skill_context`) o de las tres CLI (`luchtar skills --automatic recipe-email-drive-link`). Los cuatro agentes reciben `gws-shared` una sola vez, seguida de `gws-drive`, `gws-gmail` y la receta. Instalar guías no conecta cuentas, no concede permisos ni instala herramientas como `gws`.

<details>
<summary>Consultar el catálogo de 306 guías por integración</summary>

El catálogo reúne 16 integraciones. Para ver cuáles puede usar el agente en tu equipo, ejecuta `luchtar skills` en Ubuntu. Las guías se comparten entre tus proyectos.

| Integración | Guías | Usos y fuentes |
|---|---:|---|
| Git y GitHub | 8 | Flujos de agentes, revisión y diagnóstico. Algunos ejemplos requieren `gh aw` · [GitHub](https://github.com/github/gh-aw) |
| Codex | 2 | Objetivos y diseño de CLI. Consulta las nativas en `/skills` · [OpenAI](https://github.com/openai/skills) |
| Infisical | 17 | Agente, API, sincronización y rotación · [Infisical](https://github.com/Infisical/ai-skills) |
| Resend | 4 | CLI, bandeja y correo. El paquete general con scripts queda fuera · [Resend](https://github.com/resend/resend-skills) |
| Google Drive | 11 | Archivos, cargas y recetas con Gmail y eventos de Workspace · [Google Workspace](https://github.com/googleworkspace/cli) |
| Supabase | 2 | Plataforma y PostgreSQL · [Supabase](https://github.com/supabase/agent-skills) |
| Vercel | 4 | Despliegue, CLI, diseño y redacción · [Vercel Labs](https://github.com/vercel-labs/agent-skills) |
| Cloudflare | 23 | Workers, Wrangler y servicios. La guía general excede el límite de 64 documentos por guía · [Cloudflare](https://github.com/cloudflare/skills) |
| Netlify | 16 | Despliegues, configuración, funciones y formularios · [Netlify](https://github.com/netlify/context-and-tools) |
| Firebase | 13 | Hosting, autenticación, Firestore y diagnóstico. El nombre publicado de Data Connect difiere de su directorio · [Firebase](https://github.com/firebase/agent-skills) |
| Sentry | 4 | CLI, alertas, OpenTelemetry y Cocoa. Los asistentes con scripts siguen en el complemento de Sentry · [CLI](https://github.com/getsentry/cli) y [Sentry for AI](https://github.com/getsentry/sentry-for-ai) |
| AWS CLI v2 | 16 | Guías centrales de despliegue, datos, costes y otros servicios. Actualiza las de AWS Agent Toolkit desde ese gestor · [AWS](https://github.com/aws/agent-toolkit-for-aws) |
| OCI CLI | 9 | Functions, OKE y bases de datos. Algunas requieren OCI API MCP · [Oracle](https://github.com/oracle/skills) |
| Google Cloud CLI | 138 | Cloud Run, BigQuery, GKE y otros servicios de la sección Cloud · [Google Cloud](https://github.com/google/skills/tree/main/skills/cloud) |
| Google Play | 2 | Facturación y Engage. La [distribución interna](#pruebas-internas-en-google-play) se gestiona aparte · [Android](https://github.com/android/skills/tree/main/play) |
| ADB | 37 | Desarrollo, interfaz y pruebas. Android CLI es una herramienta aparte · [Android](https://github.com/android/skills) |

Para actualizar, vuelve al mismo menú. Luchtar conserva las copias externas y las que hayas editado. Si una descarga falla, se omiten las guías que la necesitan y continúan las demás. Vuelve a marcar la principal para reintentar. Usa **PgUp** para ver detalles y **PgDn** para volver a las opciones.

</details>

### Desplegar una web

Conecta tu cuenta en **Integraciones**. Puedes usar Vercel, Netlify, Firebase Hosting o Cloudflare Workers. Antes de autorizar el despliegue, recuerda que la vista previa puede ser pública.

> Verifica la cuenta y el sitio en el proveedor que conecté. Ejecuta las pruebas y prepara una vista previa. Comprueba que la página cargue y pásame el enlace. Espera mi autorización para publicar en producción.

### Pruebas internas en Google Play

> Crea un juego de plataformas con Flutter y Flame. Genera un Android App Bundle (AAB) firmado, ayúdame a conectar Play Console y muéstrame el paquete y la versión. Espera mi autorización para subirlo a pruebas internas de Google Play.

También puedes usar Unity con Unity CLI, el editor, la licencia y los módulos de Android.

1. Registra la app y configura la firma en Play Console. Completa la primera carga manual si corresponde.
2. Conecta la cuenta de origen en **Integraciones → Google Cloud CLI**. Verifica las API de IAM Credentials y Android Publisher, y los [permisos de la cuenta de servicio](https://developers.google.com/android-publisher/getting_started) para esa app.
3. Pide al agente que verifique el AAB, el certificado de subida, la versión y el canal. Con tu autorización, Luchtar puede subirlo desde un Job y comprobar su estado. Si queda pendiente, revisa Play Console antes de reintentar. Este flujo solo distribuye a pruebas internas.

## Job Monitor

**Job Monitor** funciona también sin Bridge. Muestra la cola de esta instalación. Filtra por proyecto, estado, agente y origen. Abrir una sesión interactiva no crea un Job. Para conservar evidencia inicia el trabajo con `luchtar jobs submit`.

### Usar Jobs desde la terminal

Desde cualquiera de las tres CLI, puedes guardar un encargo en la cola sin abrir ChatGPT. En una instalación sin Bridge, ejecuta estos dos comandos desde una carpeta de prueba. El segundo procesa la cola local en primer plano.

```sh
luchtar jobs submit --key ejemplo-1 --label "Comprobar Python" -- python3 --version
luchtar jobs run
```

Si ya tienes el Bridge configurado, omite `run`. El servicio procesa la cola compartida cuando está habilitado. Copia el `job_id` de la respuesta y reemplaza `ID` en los siguientes comandos.

```sh
luchtar jobs list --limit 10
luchtar jobs list --agent agy --origin chatgpt
luchtar jobs status ID --wait 10
luchtar jobs evidence ID --stream stdout
```

Para detener un encargo usa `luchtar jobs cancel ID`. Si quedó interrumpido usa `luchtar jobs reconcile ID`. Verifica la limpieza y los cambios antes de repetir. Cada encargo nuevo requiere una clave distinta.

En **Resultado y eventos** compara el modelo y el esfuerzo pedidos con los que la CLI confirmó. El esfuerzo previo de Antigravity corresponde a una consulta anterior al turno. Un agente declarado al enviar un Job local identifica la sesión que lo pidió. Los campos vacíos indican que no hay evidencia.

Para conservar un archivo de un Job usa `luchtar jobs register-artifact ID RUTA`. Busca su ID, tamaño y SHA-256 con `luchtar jobs list-artifacts ID`. Recupera la copia privada con `luchtar jobs get-artifact ID_ARTEFACTO` y comprueba `verified`. Para reanudar una descarga por páginas, usa `--cursor` con el último `next_cursor` confirmado. Decodifica cada página de base64 y comprueba el tamaño y SHA-256 del archivo reconstruido.

Para probar un programa que admita el canal visual, usa `luchtar jobs submit --key prueba-1 --visual-plan capturas -- PROGRAMA < plan.json`. Con un archivo que contenga `[]` obtendrás la imagen inicial en `capturas/00.png`. Para una app Android instalada, sigue los pasos de [QA asistida](#qa-android-asistido).

### Seguir los Jobs del Bridge

Con Local Bridge puedes seguir hasta siete Jobs independientes a la vez. Prueba la API mientras compilas la app en otro repositorio. Las tareas que comparten carpeta o subcarpetas esperan su turno. Solo un Job puede usar el canal Android a la vez. Los comandos directos de los agentes interactivos se ven en su terminal.

- **Volver al trabajo.** Filtra por proyecto, tipo o estado. Si el chat deja de esperar, busca el ID antes de repetir. La misma clave y entrada recuperan el Job original.
- **Detener o recuperar.** Pide al agente `cancel_job` para el ID concreto. Si quedó interrumpido, pide `reconcile_job` y comprueba la limpieza y los efectos externos.
- **Recibir un archivo.** Pide registrarlo como artefacto y verifica su tamaño y huella SHA-256 al descargarlo.

Cerrar la consola mantiene el acceso autorizado. Mientras el Bridge siga activo puedes volver con `luchtar`. Detener WSL o reiniciar Windows interrumpe la sesión.

## QA Android asistido

**Tú usas la app o juegas.** Luchtar QA graba vídeo sin audio y sincroniza los registros de la app sin modificarla. Pide al agente que compare ambos para localizar texto cortado, controles superpuestos o cambios inesperados. Para una imagen puntual pide `observe`.

### Preparar un dispositivo

Necesitas Android 14 o posterior con el usuario principal, pantalla desbloqueada y opción de [compartir una app](https://developer.android.com/media/grow/media-projection). Activa Local Bridge y el permiso Browser. Para compilar el auxiliar necesitas JDK, Android SDK 35 y Build Tools.

1. Inicia un único emulador de Windows o conecta un teléfono con depuración USB. Para el teléfono necesitas [usbipd-win](https://learn.microsoft.com/windows/wsl/connect-usb), Windows PowerShell, el Programador de tareas y una cuenta operativa con grupo privado.
2. Solo para USB, selecciona **Integraciones → ADB → Agregar dispositivo**. Confirma el equipo de confianza y elige **Verificar conexión USB**. Se registra un teléfono por distribución.
3. Abre **QA Android → Instalar o verificar Luchtar QA**. Se comprueba la huella si ya existe. En Android, activa el servicio en **Ajustes → Accesibilidad → Luchtar QA** y desactívalo al terminar.

### Grabar una sesión asistida

Abre la app con datos de prueba y usa su paquete real en lugar de `org.example.game`.

> Graba 30 segundos de mi partida en `org.example.game` con Luchtar QA. Al volver a jugar, el personaje a veces pierde dos vidas. Compara el vídeo con los registros y dime en qué instante ocurre.

1. Si el agente inició la grabación, sigue ese mismo Job en **QA Android**. El agente puede solicitar de 5 a 120 segundos. Desde la TUI puedes elegir 15, 30, 60 o 120 segundos.
2. En Android selecciona **Una sola aplicación**. Si solo ofrece pantalla completa, cancela. Al ver **Grabando**, realiza los pasos sin cambiar de app ni de orientación. Evita cuentas, pagos y datos personales.
3. Abre la sesión para comparar duración y eventos. `PARTIAL` indica vídeo incompleto aunque el Job haya terminado bien. `COMPLETE` acredita duración, sin garantizar cada fotograma.

Conserva la carpeta privada. Reproduce `video.mp4` con `video.srt` y consulta `logcat.jsonl` para ver el detalle. Acuerda qué compartir con el agente. Puede faltar información y la coincidencia temporal por sí sola no demuestra la causa.

## Actualización y recuperación

Al abrir `luchtar` puedes aceptar o posponer una actualización verificada. También puedes buscarla en **Actualización**. Al terminar, vuelve a ejecutar `luchtar`. Para renovar el comando de Windows, [regístralo de nuevo](#registrar-el-comando-una-vez) desde otra carpeta vacía.

**Con Local Bridge**, espera a que no haya Jobs activos ni en cola y confirma la limpieza. El mantenimiento remoto requiere una sesión de GitHub CLI del sistema y permiso local. Si aceptas, inicia el túnel autorizado y elige **Integraciones → Local Bridge → Opciones avanzadas → Habilitar mantenimiento remoto del kit**.

Si se interrumpe la actualización, abre `luchtar` y revisa el intento antes de restaurar. Conserva el identificador y los respaldos. Si falla la sesión o la interfaz, usa `luchtar -Reparar` y revisa el plan.

### Desinstalar Luchtar

1. Guarda tus proyectos y artefactos. Espera a que terminen los Jobs y el mantenimiento. [Retira el acceso de ChatGPT](#conectar-con-chatgpt) y revoca los permisos externos en cada proveedor.
2. Para quitar el comando, retira solo la entrada `%LOCALAPPDATA%\Luchtar` del PATH de usuario y sus archivos `luchtar.ps1`, `administrative.sha256` y `distribution.txt`. Revisa la copia descargada y conserva los respaldos necesarios.
3. Puedes conservar Ubuntu. Si decides eliminar la distribución dedicada, identifica su nombre, [expórtala y verifica el respaldo](https://learn.microsoft.com/windows/wsl/basic-commands). **`wsl --unregister NOMBRE` borra todos sus datos.** Conserva las demás distribuciones y revisa los cambios posteriores antes de restaurar `.wslconfig`.

## Si algo falla

| Síntoma | Qué revisar |
|---|---|
| PowerShell no reconoce el comando | Comprueba el registro y sigue en la misma consola. Si persiste, vuelve a iniciar sesión en Windows. Respeta la [política de ejecución](local-bridge/SECURITY.md#consola-de-administración). |
| El túnel no responde | Revisa el espacio de trabajo, HTTPS y **Local Bridge → tu túnel → Verificar**. Comprueba `health` y que `methodology_context()` devuelva solo `PROJECT_OS.md` con la misma revisión y `complete=true`. |
| Error 401 o 403 | Revisa el consentimiento, el usuario y la URL del recurso. Comprueba los permisos de Platform y el permiso Browser del túnel. |
| Falta una guía | Abre una sesión nueva y consulta `luchtar skills` en Ubuntu. Si falta una dependencia, está desactivada o exige una petición explícita, el agente no recibirá una guía incompleta. Revisa [Guías oficiales](#guías-oficiales) y las preferencias de Codex. En ChatGPT, comprueba que el complemento incluya `skill_context`. |
| El monitor muestra datos antiguos | Pulsa **Actualizar**. Una lectura fallida no garantiza que la cola esté vacía. |
| El teléfono no aparece | Revisa el cable y la autorización. Si ADB está detenido, ejecuta `adb.exe start-server` en PowerShell. Si no está en el PATH, usa `& "$env:LOCALAPPDATA\Android\Sdk\platform-tools\adb.exe" start-server` o la ruta de tu SDK. Con el teléfono registrado y el inventario pendiente, ejecuta `luchtar -AndroidUsb Actualizar` y pulsa F5 en ADB. **Desconectar dispositivo** elimina el registro. |
| No se graba la app | Comprueba el paquete, el foco, la accesibilidad y la versión 1.3 del auxiliar. Respeta las ventanas protegidas. Consulta el historial antes de repetir. |

Si necesitas [soporte](SUPPORT.md), informa de la versión y los pasos sin enviar credenciales, identificadores privados ni grabaciones. La instalación del auxiliar de Android en un teléfono que nunca lo haya tenido sigue pendiente de validación física.

### Sobre el proyecto

[Proyecto independiente de CodeFusion](https://luchtar.codefusion.cl/es/), sin afiliación a OpenAI. El acceso depende del plan, los permisos y la configuración. [Privacidad](local-bridge/SECURITY.md#privacidad) · [Seguridad del entorno](local-bridge/SECURITY.md)

[Contribuir](CONTRIBUTING.md) · [Conducta](CODE_OF_CONDUCT.md) · [Gobernanza](GOVERNANCE.md) · [Reporte privado de vulnerabilidades](SECURITY.md)

[Apache-2.0](LICENSE) · [Avisos](NOTICE) · [Componentes de terceros](THIRD_PARTY_NOTICES.md) · [Marca](TRADEMARKS.md). La licencia del software permite uso comercial y no concede derechos sobre la marca.
