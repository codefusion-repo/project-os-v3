# Luchtar by CodeFusion

**Prepara tus herramientas, ejecuta pruebas y sigue el trabajo de tus proyectos desde una sola consola.** Luchtar crea o prepara un entorno de desarrollo en Ubuntu mediante WSL2, el subsistema de Windows para Linux. Puedes empezar sin una cuenta de ChatGPT.

[Instalar Luchtar](#instalar-y-actualizar) · [Ya lo instalé](#configuración-inicial) · [Ver ejemplos](https://luchtar.codefusion.cl/es/) · [Resolver un problema](#si-algo-falla)

## Qué puedes hacer

- **Desde la terminal**, comprueba qué herramientas tienes y prepara solo las que pide tu proyecto. La interfaz de menús se llama **TUI**.
- **Con ChatGPT y Local Bridge**, pide al agente que pruebe tu código o compile una app en Ubuntu. Cada tarea del Bridge es un **Job** con identificador, estado y resultado. [Project OS](PROJECT_OS.md) guía al agente para planificar, ejecutar y revisar el trabajo.

| Quiero… | Ir a |
|---|---|
| Preparar el entorno por primera vez | [Instalación](#instalar-y-actualizar) y [configuración inicial](#configuración-inicial) |
| Comprobar mis herramientas o probar la conexión con el agente | [Primera tarea](#primera-tarea) |
| Retomar decisiones del backend al trabajar en el frontend | [Proyectos y memoria](#proyectos-y-memoria) |
| Conectar una cuenta o preparar una compilación | [Integraciones y herramientas](#integraciones-y-herramientas) |
| Seguir hasta siete tareas independientes en paralelo | [Job Monitor](#job-monitor) |
| Reproducir un fallo en una app o un juego y revisar el vídeo con sus registros | [QA Android asistido](#qa-android-asistido) |
| Actualizar, reparar o desinstalar Luchtar | [Actualización y recuperación](#actualización-y-recuperación) y [solución de problemas](#si-algo-falla) |

![La consola administra las herramientas locales. Local Bridge conecta ChatGPT, Job Monitor muestra el trabajo y Luchtar QA reúne vídeo y logs.](docs/luchtar.svg)

## Instalar y actualizar

**Requisitos.** Windows compatible con WSL2, virtualización habilitada, Internet y PowerShell de 64 bits (5.1 o 7). Luchtar puede preparar Ubuntu y Git por ti. Si ya lo usas, consulta [cómo actualizarlo](#actualización-y-recuperación).

**Dónde trabajas.** Abres Luchtar desde Windows y trabajas en una distribución dedicada de Ubuntu. Por defecto, las unidades de Windows no se montan automáticamente y la ejecución directa de programas de Windows desde Ubuntu está desactivada. Guarda tus repositorios en el sistema de archivos de Linux.

### Registrar el comando una vez

Abre PowerShell en una carpeta privada nueva y vacía. El siguiente comando descarga el instalador oficial y lo ejecuta si la descarga termina correctamente. El script aún no está firmado. Comprueba que la política de tu equipo permita ejecutarlo.

```powershell
curl.exe -fsSL -o luchtar-install.ps1 https://luchtar.codefusion.cl/luchtar-install.ps1; if ($LASTEXITCODE -eq 0) { .\luchtar-install.ps1 }
```

Revisa los cambios y confirma el registro. Cuando aparezca **Comando registrado**, continúa en la misma consola.

### Instalar y volver a abrir

Escribe este comando ahora y cada vez que quieras abrir Luchtar.

```powershell
luchtar
```

1. **Elige el entorno.** Si falta WSL, sigue los avisos para habilitarlo. Para crear la distribución necesitas WSL 2.4.10 o posterior. Si no tienes distribuciones, el asistente te propondrá crear **Luchtar**. Si ya tienes otras, selecciona Luchtar o indica el nombre exacto de una distribución de confianza dedicada a este uso, con Ubuntu 24.04 LTS en WSL2.
2. **Revisa el plan.** Guarda el trabajo de todas tus distribuciones antes de confirmar. Los ajustes globales de red y recursos afectan al conjunto de WSL2. El asistente indica qué va a preparar y qué necesita reiniciar.
3. **Abre el menú.** Si se solicita un reinicio, sigue las indicaciones y vuelve a ejecutar `luchtar`. Cuando veas el menú principal, ya puedes [comprobar tus herramientas](#primera-tarea).

<details>
<summary>Si ya usas WSL o quieres revisar qué cambia en Ubuntu</summary>

Luchtar recuerda la distribución elegida para los siguientes inicios. El plan prepara systemd, Git, Python y una cuenta operativa sin privilegios administrativos (`projectos` en una instalación nueva). Revisa los cambios antes de reutilizar una distribución con proyectos o sesiones existentes.

Si no hay distribuciones registradas, el plan incluye cerrar la máquina virtual de WSL antes de crear Ubuntu. Si hay otras y necesitas cambiar ajustes globales, guarda el trabajo y usa `wsl --shutdown` desde otra consola antes de confirmar. Evita que otra aplicación inicie WSL mientras se aplican los cambios.

Si el asistente descarta una cuenta, revisa el motivo. Si el nombre o directorio ya está ocupado, indica un nombre libre o pulsa Intro para cancelar. Los proyectos y las sesiones de la cuenta anterior permanecen allí. Si aparece el asistente de alta de Ubuntu, cancela y revisa la inicialización.

Si Ubuntu aún no está listo, Luchtar vuelve a comprobar el arranque una vez antes de abrir la interfaz. Si el error persiste, revisa el diagnóstico de PID 1, montajes, fecha de `/etc/wsl.conf` o sesión de usuario. Guarda los trabajos antes de reiniciar la distribución afectada. Usa `-Reparar` solo cuando corresponda revalidar la instalación.

</details>

## Configuración inicial

**Empieza en local.** Abre **Entorno y diagnóstico** para ver el sistema y la versión de Python. En **Integraciones** puedes [preparar herramientas y conectar cuentas](#integraciones-y-herramientas) cuando las necesites. Codex CLI es opcional. Puedes pasar directamente a la [primera tarea](#primera-tarea).

Si trabajas desde ChatGPT, elige el acceso que necesitas.

- **Solo GitHub.** El conector de GitHub permite revisar repositorios autorizados sin abrir la terminal de Ubuntu al agente.
- **Trabajar en Ubuntu.** Local Bridge permite ejecutar Jobs, consultar la memoria de tus proyectos desde el chat y coordinar pruebas de Android. El agente actúa con los permisos del usuario de Ubuntu, incluidos sus archivos, red y sesiones. Usa una cuenta dedicada. Los resultados que compartas con ChatGPT salen del entorno local.

### Conectar con ChatGPT

Esta conexión es opcional. Puedes reutilizar el mismo túnel para todos tus proyectos. Necesitas acceso a servidores MCP personalizados en ChatGPT web, una organización de OpenAI Platform, un entorno de WorkOS con AuthKit y Connect, y salida HTTPS desde WSL. Si tu organización restringe las conexiones, consulta al administrador del espacio de trabajo.

<details>
<summary>Configurar el túnel, la identidad y el complemento paso a paso</summary>

#### 1. Crear el túnel

1. En [Platform → Tunnels](https://platform.openai.com/settings/organization/tunnels), crea o elige un túnel para Luchtar y asócialo al espacio de trabajo de ChatGPT. Para crear o editar necesitas **Tunnels Read + Manage**. Guarda su ID y la URL MCP exacta `https://api.openai.com/v1/mcp/ID_DEL_TUNEL`, sin barra final.
2. En [API keys](https://platform.openai.com/settings/organization/api-keys) crea una clave de ejecución **Restricted** con **Tunnels Read + Use**. El titular y quien selecciona el túnel al crear el complemento necesitan ese permiso de uso. Reserva la clave para el campo oculto de la TUI. Nunca la envíes al chat.

#### 2. Preparar WorkOS

1. En [WorkOS Dashboard](https://dashboard.workos.com/) crea o selecciona el entorno dedicado. Habilita el inicio de sesión alojado de AuthKit y copia su dominio, por ejemplo `https://ejemplo.authkit.app`, sin barra final. En **Users** crea o invita un usuario dedicado, comprueba que puede iniciar sesión y copia su ID `user_…`.
2. En **Connect → Configuration** activa **Client ID Metadata Document (CIMD)**. Registra como **Resource Indicator** la URL MCP exacta del túnel. Si restringes clientes, permite `https://chatgpt.com/oauth/client.json`. ChatGPT publica ahí su redirección. Usa OAuth sin crear un callback manual ni un secreto estático. Bridge exige `openid` y admite `profile`, `email` y `offline_access`. No necesitas una clave administrativa de WorkOS.

#### 3. Preparar Local Bridge

En la TUI abre **Integraciones → Local Bridge → Configurar**. Revisa el identificador de la revisión (SHA) y acepta instalar el entorno de ejecución verificado si falta. Sigue el asistente de HTTPS local y autoriza la preparación del cliente oficial del túnel.

| Campo | Qué introducir |
|---|---|
| Dominio AuthKit | El dominio HTTPS alojado de WorkOS |
| URL MCP del complemento | La misma URL registrada como Resource Indicator |
| ID de usuario WorkOS (oculto) | El ID de la persona en Users, no su correo ni el ID de la organización |
| Clave de ejecución de OpenAI (oculta) | La clave restringida del túnel |

Abre el túnel de la lista. Elige **Conceder permiso** solo si aceptas dar a esa identidad acceso a un terminal con los archivos, la red y las sesiones del usuario WSL. Pulsa **Iniciar** y usa **Verificar** para consultar el cliente y HTTPS local. El túnel inicia conexiones salientes. No abras puertos entrantes. En el paso siguiente comprobarás la conexión desde el chat.

#### 4. Autorizar el complemento y probarlo

1. En [Plugins de ChatGPT](https://chatgpt.com/plugins) pulsa **+ → Add custom MCP server**. Ponle un nombre, selecciona **Connection → Tunnel** y el túnel asociado. Elige **OAuth** con **CIMD**. Si se pide emisor, introduce el dominio AuthKit. Revisa la advertencia, acepta si corresponde y pulsa **Create as a plugin**. Instálalo en el espacio de trabajo autorizado y completa el inicio de sesión y el consentimiento de WorkOS con el usuario dedicado.
2. Al terminar el consentimiento, sigue la [primera tarea](#primera-tarea) para verificar la conexión desde el chat.

[Guía del túnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) · [Permisos](https://github.com/openai/tunnel-client/blob/master/docs/permissions.md) · [AuthKit MCP](https://workos.com/docs/authkit/mcp) · [Complementos privados](https://developers.openai.com/api/docs/guides/custom-mcp-server)

</details>

<details>
<summary>Administrar permisos, detener el servicio o conectar otra cuenta</summary>

#### Conectar otras cuentas al mismo Bridge

Cada cuenta puede usar su propio túnel y complemento. Todas las conexiones autorizadas comparten el mismo usuario WorkOS, terminal, sesiones locales, cola, historial y evidencias. Usa esta opción solo cuando las cuentas deban tener el mismo acceso.

1. En la cuenta adicional repite el paso 1 del apartado anterior para crear otro túnel. En el mismo entorno WorkOS añade la nueva URL MCP como **Resource Indicator** y conserva la anterior.
2. Cuando terminen los Jobs y el mantenimiento, selecciona **Integraciones → Local Bridge → Agregar túnel**. Si el servicio está activo se te pedirá detenerlo, conservando los permisos. Esto cierra todos los túneles hasta que vuelvas a iniciarlos, incluso si cancelas el alta después de la parada. Introduce la nueva URL y su clave restringida en el campo oculto.
3. Abre el nuevo túnel y elige **Conceder permiso**. Usa **Iniciar** para ese túnel o vuelve a la lista y elige **Iniciar todos**. En cada cuenta completa el paso 4 con su propio túnel y el mismo usuario WorkOS. Comprueba `health` desde cada chat.
4. Para probar el uso simultáneo, solicita dos Jobs en carpetas independientes con claves de solicitud diferentes. Consulta ambos en **Job Monitor**. Las [reglas de la cola](#job-monitor) se aplican al conjunto.

Abre un túnel de la lista para ver sus acciones, incluso si solo hay uno. La lista y la ficha reaccionan a cambios del cliente y sus permisos. Se comprueba periódicamente el servicio por si cambia sin emitir un evento. Puedes pulsar **F5** para consultar de inmediato.

- **Iniciar** arranca el cliente elegido. Si el servicio está apagado se inicia con ese cliente. **Detener** cierra el cliente y conserva el permiso. El Bridge sigue ejecutando los Jobs admitidos.
- **Conceder permiso** y **Quitar permiso** controlan el acceso desde el navegador. Quitar el permiso bloquea solicitudes nuevas y conserva el cliente y los Jobs admitidos.
- **Verificar** consulta el estado actual, el permiso y, si el cliente está en ejecución, los metadatos HTTPS de su recurso. **Diagnóstico del túnel** añade indicaciones para ese resultado y muestra por separado los últimos fallos observados del servicio compartido. La última conexión del servicio puede proceder de cualquiera de las cuentas.
- En **Opciones avanzadas** del túnel puedes asignar un nombre local, renovar la clave o eliminar el túnel. Para los dos últimos cambios se aplica la misma parada que al agregar. Eliminar borra la clave, el permiso y el estado local del cliente. Las claves y autorizaciones externas se gestionan en sus proveedores.

Con varios túneles, **Verificar todos** y **Diagnóstico de todos los túneles** muestran cada resultado por separado. **Iniciar todos** aparece cuando todos están detenidos y **Detener todos** cuando todos están en ejecución. **Conceder permiso a todos** aparece si ninguno tiene permiso y **Quitar permiso a todos** si todos lo tienen. Estas dos condiciones se evalúan por separado. Para un cambio colectivo revisa la lista exacta antes de confirmar.

En **Opciones avanzadas** de la lista, un servicio activo ofrece **Detener servicio y conservar permisos**. Si está detenido o falló, aparece **Iniciar servicio** con la selección y los permisos guardados. Ambas acciones requieren una cola vacía y limpieza confirmada. Ante un fallo revisa primero el diagnóstico. También puedes elegir **Iniciar** en una ficha o **Iniciar todos** desde la lista.

</details>

## Primera tarea

### Comprobar una herramienta sin conectar cuentas

1. En **Entorno y diagnóstico → SDKs y herramientas de build**, busca una herramienta que necesites, por ejemplo `node` para un proyecto web.
2. **En PATH** significa que Ubuntu encuentra el comando. **Fuera de PATH** significa que la terminal no lo encuentra. Esto puede ser normal si aún no lo has configurado.
3. Para comprobar la versión, abre **Integraciones → Herramientas de compilación → Node.js / npm / npx → Verificar**. Si falta, elige **Configurar**, revisa la propuesta y vuelve a verificar.

Con eso ya sabes si tienes la versión que necesita el proyecto. Si solo vas a trabajar desde la terminal, continúa con las [integraciones](#integraciones-y-herramientas).

### Probar un Job desde ChatGPT

Si [conectaste Local Bridge](#conectar-con-chatgpt), selecciona el complemento con `@`. En una instalación nueva puedes copiar esta petición. Si elegiste otro usuario, cambia la carpeta.

> Comprueba la conexión con Luchtar y la revisión instalada. Ejecuta un único Job en `/home/projectos` con `pwd`, sin modificar archivos. Indica el identificador del Job, la carpeta, el código de salida y si terminó la limpieza.

En **Job Monitor**, abre el Job por su identificador. Si ya terminó y no aparece, elige **Ver historial**.

- **stdout** muestra lo que imprimió el comando. Debes ver la carpeta elegida.
- **Resultado y eventos** muestra el estado. Comprueba que terminó con código `0` y limpieza confirmada.
- Si falla, consulta **stderr** para leer el diagnóstico.

Ahora prueba con un proyecto. Sustituye la tienda por el nombre de tu repositorio y acota el trabajo que autorizas.

> En el repositorio de la tienda, identifica las pruebas del carrito y ejecuta solo esas pruebas locales. Resume cuáles pasaron, cuáles fallaron y qué quedó sin probar. No publiques cambios.

También puedes pedirlo a un agente de terminal desde la carpeta del proyecto. El monitor solo registra el trabajo que pasa por el Bridge.

## Proyectos y memoria

**Retoma una decisión sin volver a explicar todo el proyecto.** Si la aplicación y su API viven en repositorios distintos, puedes darles una memoria común. También puedes trabajar en una carpeta sin registrarla.

Para administrar la memoria desde la TUI necesitas tener Local Bridge instalado y configurado.

1. En **Proyectos → Crear proyecto**, escribe un nombre y marca los repositorios con la barra espaciadora. Si falta uno, usa **Ingresar ruta de repositorio**.
2. Revisa la selección y elige **Guardar proyecto**. Los repositorios elegidos compartirán el historial del proyecto. Detectar una carpeta no concede acceso por sí solo.
3. Para usar la memoria en ChatGPT, copia la [entrada para el agente](adapters/browser-chat.md) en las **instrucciones privadas del proyecto**. Sustituye el bloque JSON vacío por el que muestra Luchtar con `project_ref`. Nunca lo pegues en el chat ni lo incluyas en Git, capturas o informes. En la terminal, abre un repositorio registrado con origen de GitHub verificable.

**Prueba la continuidad.** Desde el repositorio de la API, pide guardar una decisión de prueba, por ejemplo que las fechas se envían en UTC. Desde el repositorio de la aplicación, pide recuperar esa decisión y su versión. Reserva la memoria para información reutilizable y deja los informes de ejecución en GitHub.

<details>
<summary>Editar repositorios, desactivar la memoria o migrar desde la versión 2.8</summary>

**Editar repositorios** permite cambiar la selección. Si la modificas, el agente debe volver a leer la memoria con la misma referencia. **Desactivar memoria** revoca el acceso y conserva las notas. Al reactivar, sustituye la referencia privada. Si vienes de la 2.8, actualiza el catálogo del complemento para que acepte la referencia.

</details>

## Integraciones y herramientas

Elige **Integraciones** para conectar un proveedor o **Integraciones → Herramientas de compilación** para preparar el entorno de un proyecto. Puedes añadir herramientas a medida que las necesites.

| Categoría | Integraciones |
|---|---|
| Desarrollo y versionado | Git y GitHub |
| Agentes | Codex |
| Conexión | Local Bridge |
| Secretos | Infisical |
| Backend | Supabase, Firebase |
| Observabilidad | Sentry |
| Despliegue | Vercel, Cloudflare, Netlify |
| Infraestructura | AWS CLI v2, OCI CLI, Google Cloud CLI |
| Archivos y comunicación | Google Drive, Resend |
| Móvil | ADB |

- **Git y GitHub.** Si falta GitHub CLI, elige **Preparar herramienta**. Usa **Agregar cuenta** y completa la autorización en el navegador. La opción **Editar autor Git** define la identidad que aparecerá en los commits.
- **Compilación.** Para Expo o React Native, revisa Node.js. Para Flutter o Flame, elige Flutter. En Unity, comprueba también la versión del editor, la licencia y los módulos. Si compilas para Android, revisa el JDK de Java, el SDK de Android y Gradle.
- **Codex CLI.** Puedes usar este agente en la terminal. Activa el modo autónomo solo si aceptas que ejecute acciones sin confirmación con los permisos y las sesiones del usuario de Ubuntu.
- **Credenciales.** Usa cuentas dedicadas. Introduce los datos de acceso en el flujo del proveedor o en el campo oculto indicado. Para agentes con Infisical, usa Universal Auth. Desconectar una cuenta local puede dejar permisos activos en el proveedor.

Antes de publicar, pide al agente que confirme la cuenta, el equipo, el proyecto y el entorno de destino. Revisa la compilación antes de autorizar el despliegue.

<details>
<summary>Configurar el SDK de Android o instalar paquetes de Ubuntu</summary>

En **Android SDK → Configurar**, Luchtar consulta el catálogo de Google y propone por separado la última API estable y la última versión estable de Build Tools. Pulsa Intro en cada campo para aceptar la propuesta o edita la versión. Si falta una propuesta, completa el campo manualmente o pulsa Esc para cancelar. Revisa los paquetes antes de confirmar y acepta las licencias en `sdkmanager`. Puedes volver a **Configurar** para añadir otras versiones.

Si se necesitan paquetes de Ubuntu, revisa el destino y los paquetes en el diálogo de Windows. Haz clic en **Confirmar** o **Cancelar**. Al volver a la integración, elige **Configurar** para continuar. Nunca escribas una contraseña administrativa en la TUI.

</details>

## Job Monitor

**Sigue las tareas aunque el chat deje de esperar.** Abre **Job Monitor** y filtra por estado, tipo o proyecto. El filtro de proyecto agrupa sus repositorios. Las cifras de CPU y memoria corresponden al conjunto del servicio.

Para trabajar en paralelo, pide al agente que pruebe la API en un repositorio y compile la app en otro. Cada Job tiene su propio identificador. En el monitor, elige **Ver historial** y compara los intervalos de ejecución y los resultados.

| Situación | Qué hacer |
|---|---|
| Hay plazas libres y una tarea espera | El Bridge ejecuta hasta siete Jobs a la vez. Una carpeta ocupada reserva también sus subcarpetas, sus directorios superiores y sus alias. Solo un Job puede usar el canal Android a la vez. Con el aislamiento disponible, otras tareas independientes pueden continuar. |
| Se perdió la respuesta | Busca el identificador antes de repetir. La misma clave de solicitud (`request_key`) y la misma entrada recuperan el Job original. Una nueva solicitud podría repetir una acción externa. |
| Quieres detener una tarea | Pide al agente que cancele únicamente ese Job (`cancel_job`). Si quedó interrumpido, solicita `reconcile_job` y comprueba la limpieza y los efectos externos antes de reintentar. |
| Necesitas descargar el resultado | Pide al agente que registre el archivo como artefacto. Comprueba el tamaño y la huella SHA-256 tras descargarlo. Que la tarea termine correctamente no garantiza la entrega del archivo. |

**Cerrar el menú mantiene el acceso autorizado.** Si abriste la TUI con `luchtar`, WSL sigue activo mientras se ejecuta Local Bridge o su mantenimiento. Puedes cerrar PowerShell y volver con el mismo comando. Detener la distribución, apagar WSL o reiniciar Windows interrumpe la sesión. Luchtar no activa el inicio automático.

## QA Android asistido

**Tú usas la app o juegas. El agente te guía y te ayuda a comparar lo que ocurrió en pantalla con los registros de la app.** Luchtar QA graba vídeo sin audio y sincroniza los registros (logs) sin modificar la app instalada. Para una sola imagen pide una observación puntual (`observe`). Si solo necesitas logs, indícalo.

### Preparar un dispositivo

Necesitas Android 14 o posterior, el usuario principal, la pantalla desbloqueada y la opción de [compartir una sola aplicación](https://developer.android.com/media/grow/media-projection). También necesitas [Local Bridge activo](#conectar-con-chatgpt) con acceso Browser habilitado para la cola. Para compilar el auxiliar por primera vez se requieren JDK, Android SDK 35 y Build Tools.

- **Emulador.** Inicia un único emulador de Windows. Puedes pasar directamente al paso de instalación del auxiliar.
- **Teléfono.** Conecta un solo teléfono de confianza por USB y activa la depuración USB. El registro requiere Windows PowerShell, el Programador de tareas, una cuenta operativa con grupo privado y [usbipd-win](https://github.com/dorssel/usbipd-win) compatible con `state` en formato JSON.

1. **Solo para el teléfono**, abre **Integraciones → ADB → Agregar dispositivo**. Revisa la solicitud de Windows para [compartirlo con WSL](https://learn.microsoft.com/windows/wsl/connect-usb). Autoriza la depuración en Android solo para tu equipo y elige **Verificar conexión USB**. Se conserva un registro por distribución aunque desconectes el cable.
2. **Instala el auxiliar** desde **QA Android → Instalar o verificar Luchtar QA**. Elige el destino y acepta el aviso si aparece. Si falta, Luchtar lo compila y firma localmente. Si ya existe, comprueba su huella y conserva la instalación. Este paso no graba.
3. En Android abre **Ajustes → Accesibilidad → Luchtar QA** y habilita el servicio. Tiene acceso sensible a las ventanas. Si Android lo impide, detente. Desactívalo al terminar de usarlo.

### Grabar una sesión asistida

Abre la app con datos de prueba. En este ejemplo sustituye `org.example.app` por el identificador de la edición que abriste.

> Inicia QA asistido con Luchtar QA en `org.example.app`. Graba 30 segundos de vídeo y logs. Abriré los ajustes de la app, desplazaré la lista y volveré al inicio. Comprueba si el botón Guardar tapa el último campo.

Para un juego puedes pedir que se revise el marcador después de perder una vida y reintentar el nivel.

1. **Inicia una sola sesión.** Si la inició el agente, ábrela en **QA Android**. El agente puede solicitar entre 5 y 120 segundos. Si prefieres iniciarla tú, elige **Grabar en el teléfono USB** o **Grabar en el emulador**, indica el paquete y selecciona 15, 30, 60 o 120 segundos.
2. Elige **Una sola aplicación** en Android y selecciona la app acordada. Si solo se ofrece la pantalla completa, cancela. Espera a ver **Grabando** o a que el agente confirme `RECORDING`. Mantén la app abierta y la misma orientación. Evita cuentas, pagos, códigos y datos personales.
3. **Revisa la sesión** en **QA Android** o en **Job Monitor → Resultado y eventos**. Compara los segundos solicitados con los grabados y comprueba el número de eventos. Un Job puede terminar correctamente y tener vídeo parcial (`PARTIAL`). `COMPLETE` indica que se alcanzó la duración solicitada, sin garantizar cada fotograma.

### Revisar el resultado

Pide al agente que identifique el instante del fallo, qué esperabas, qué se vio y qué eventos coincidieron. Debe señalar también los intervalos sin imagen. Una coincidencia temporal por sí sola no demuestra la causa.

Los archivos se guardan en una carpeta privada. Acuerda qué material compartir antes de enviarlo al chat o incluirlo en un informe. Para revisar el vídeo en tu equipo, abre la carpeta que indica la sesión y reproduce `video.mp4` con `video.srt`. El subtítulo muestra como máximo un evento por segundo. Consulta `logcat.jsonl` para ver el detalle y `session.json` para verificar las huellas. Los mensajes se recuperan al terminar y pueden faltar.

## Actualización y recuperación

Al abrir `luchtar` puedes aceptar o posponer una versión nueva si Luchtar consigue verificarla. También puedes buscarla desde **Actualización**. Al terminar, vuelve a ejecutar `luchtar`. Si falta conexión o no se puede verificar la actualización, puedes seguir usando la instalación actual si está en buen estado.

**El comando de Windows se actualiza por separado.** Para renovarlo, [regístralo de nuevo](#registrar-el-comando-una-vez) desde otra carpeta vacía. Si reconoce la instalación anterior, Luchtar muestra dónde guardará el respaldo y conserva la distribución elegida. Si no la reconoce, revisa la [procedencia del archivo y el PATH](local-bridge/SECURITY.md#consola-de-administración).

**Si se interrumpe una actualización**, abre `luchtar` y revisa el intento antes de aceptar una restauración. Conserva el identificador de mantenimiento y las copias de respaldo. Si falla la sesión o la interfaz, usa `luchtar -Reparar`. Si la sesión funciona, se comprueba únicamente la interfaz instalada. Revisa el plan antes de aceptar una nueva preparación.

<details>
<summary>Actualizar con Local Bridge y administrar el acceso remoto</summary>

Para actualizar mediante el Bridge necesitas una sesión de mantenimiento de GitHub CLI del sistema (`gh`), acceso local habilitado y permiso de mantenimiento remoto. Espera a que no haya Jobs activos ni en cola y comprueba que terminó la limpieza.

1. Si aceptas ambos permisos, abre el túnel en **Integraciones → Local Bridge**, elige **Conceder permiso** e **Iniciar**.
2. Vuelve a la lista y elige **Opciones avanzadas → Habilitar mantenimiento remoto del kit**.
3. Solicita la actualización desde la TUI o autorízala desde el chat. Si queda en curso, revisa **Job Monitor** antes de salir.

</details>

**Si necesitas cortar el acceso de inmediato**, usa **Integraciones → Local Bridge → Opciones avanzadas → Detener servicio y retirar acceso**. Esta opción retira los permisos locales del navegador y puede interrumpir tareas. Se conserva el historial. Si es necesario, revoca por separado los permisos en WorkOS y los demás proveedores.

<details>
<summary>Cómo retirar la instalación sin perder otros entornos</summary>

### Desinstalar Luchtar

La retirada no necesita otro instalador. Distingue el registro de Windows, el entorno Ubuntu y las cuentas externas.

1. Si configuraste Local Bridge, espera a que terminen los Jobs y el mantenimiento. Retira el acceso como se indica arriba y comprueba la parada y la limpieza. Revoca las autorizaciones de WorkOS, el complemento/túnel y las sesiones de proveedores que ya no necesites en sus servicios. Guarda tus repositorios, artefactos y otros datos antes de retirar el entorno.
2. En Windows identifica el destino exacto con el nombre que seleccionaste y la lista de WSL. Si quieres eliminar la distribución dedicada, expórtala primero a un archivo privado y verifica el respaldo mediante los [comandos nativos de WSL](https://learn.microsoft.com/windows/wsl/basic-commands). Solo entonces utiliza `wsl --unregister NOMBRE`, sustituyendo NOMBRE por la distribución dedicada que decidiste eliminar. **Esta operación borra todos los datos de esa distribución**, incluidos proyectos, sesiones y herramientas. No la uses sobre una distribución que quieras conservar ni sobre otras distribuciones. Si prefieres conservarla, puedes mantenerla desconectada como respaldo. No se promete revertir automáticamente su preparación ni los paquetes instalados.
3. En las variables de entorno de usuario de Windows retira solo la entrada correspondiente a `%LOCALAPPDATA%\Luchtar` del PATH. Identifica y elimina únicamente los archivos propios `luchtar.ps1`, `administrative.sha256` y `distribution.txt` (si existen) de esa carpeta y la copia descargada de `luchtar-install.ps1`. Revisa por separado los respaldos de renovación que hayas conservado. Conserva archivos ajenos. Abre una consola nueva y confirma que `Get-Command luchtar -All` ya no resuelve el comando retirado.
4. Conserva WSL, otras distribuciones, herramientas y configuraciones globales que utilicen otros proyectos. Si necesitas restaurar `.wslconfig`, reconcilia primero cambios posteriores con el respaldo. No lo borres por rutina. Las cuentas y datos de los proveedores no se eliminan al desinstalar localmente.

</details>

## Si algo falla

| Síntoma | Siguiente paso |
|---|---|
| PowerShell no reconoce `luchtar` | Comprueba que viste **Comando registrado**. Usa la misma consola. Si otra consola no reconoce el cambio, vuelve a iniciar sesión en Windows. |
| La política de PowerShell impide ejecutar el instalador | Comprueba la procedencia y consulta al administrador. No desactives la política de ejecución. |
| Instalación o actualización interrumpida | Sigue los pasos de [recuperación](#actualización-y-recuperación) y conserva los respaldos. |
| Herramienta ausente o sin acceso | Comprueba la ruta en **Entorno y diagnóstico**. Revisa la versión y la sesión en **Integraciones** y confirma los permisos del recurso. |
| Complemento ausente o túnel desconectado | Revisa el espacio de trabajo, la asociación del túnel y la salida HTTPS. Usa **Integraciones → Local Bridge → tu túnel → Verificar**. Si falla TLS, comprueba la autoridad certificadora y la vigencia del certificado. Mantén la validación activa. |
| Monitor con datos desactualizados | Pulsa **Actualizar**. Si el agente ve `queue_busy`, espera y vuelve a consultar. Una lectura fallida no garantiza que la cola esté vacía. |
| El teléfono registrado no aparece | Revisa cable, depuración y autorización. Si el servidor ADB de Windows está detenido, ejecuta `adb.exe start-server` desde PowerShell con ADB en el PATH. Vuelve a **Verificar conexión USB**. **Desconectar dispositivo** elimina el registro. |
| No empieza la grabación | Confirma paquete, edición, foco, accesibilidad y auxiliar 1.3. Consulta los Jobs recientes antes de repetir. Si Android detiene la proyección o se pierde el acceso, la sesión puede descartarse. |

<details>
<summary>Comprobar el acceso del agente y los errores 401 o 403</summary>

Pide al agente `health` y `methodology_context()`. La segunda consulta debe devolver un único archivo, `PROJECT_OS.md`, con `complete=true` y la revisión instalada que indica `health`.

- **403 en Platform.** Comprueba **Read + Manage** para gestionar túneles y **Read + Use** para seleccionarlos o ejecutarlos, también en la clave de ejecución.
- **401 en MCP.** Revisa consentimiento, usuario, emisor, cliente, caducidad y URL exacta del recurso. Vuelve a autorizar el complemento y prueba `health`.
- **403 en MCP con token válido.** Revisa el cliente y el permiso Browser del túnel. Si corresponde, elige **Conceder permiso**. Iniciar el cliente conserva las revocaciones anteriores.

</details>

<details>
<summary>Interpretar los códigos de Android</summary>

| Resultado | Acción segura |
| --- | --- |
| `ANDROID_API_34_REQUIRED` | Usa un dispositivo compatible autorizado. |
| `ANDROID_PROVIDER_MISSING`, `ANDROID_PROVIDER_UNVERIFIED`, `ANDROID_PROVIDER_CHANGED` | Comprueba la instalación y la huella del auxiliar generado localmente. No aceptes un APK distinto. |
| `ANDROID_PROVIDER_UNAVAILABLE`, `ANDROID_ACCESSIBILITY_DISABLED` | Comprueba el servicio de Luchtar QA y la autorización local. |
| `ANDROID_LOCKED`, `ANDROID_FOCUS`, `ANDROID_WINDOW`, `ANDROID_OVERLAY` | Espera a que el propietario vuelva a la ventana autorizada. No pulses sobre avisos del sistema. |
| `ANDROID_SECURE`, `ANDROID_SENSITIVE` | Detén la sesión. No retires protecciones ni intentes otra captura de esa superficie. |
| `ANDROID_SOURCE_MISMATCH`, `ANDROID_VERSION_CHANGED`, `ANDROID_APK_CHANGED`, `ANDROID_INSTALLATION_CHANGED` | Confirma qué compilación está autorizada antes de abrir otra sesión. |
| `ANDROID_RATE_LIMIT` | Espacia las observaciones. |
| `ANDROID_RECORDER_REQUIRED`, `ANDROID_RECORD_UNAVAILABLE` | Comprueba la versión 1.3, la firma y el servicio de accesibilidad. |
| `ANDROID_CONSENT_DENIED`, `ANDROID_RECORD_TIMEOUT` | La sesión no empezó. No vuelvas a solicitar permiso sin coordinarlo con la persona. |
| `ANDROID_RECORD_INTERRUPTED`, `ANDROID_RECORD_INCOMPLETE` | Comprueba el foco, el desbloqueo, el permiso y la conexión durante todo el clip. |
| `ANDROID_RECORD_UID`, `ANDROID_LOG_INCOMPLETE`, `ANDROID_LOG_FORMAT` | Verifica la identidad de la app y el soporte de logcat. Nunca amplíes la lectura a otros paquetes. |
| `ANDROID_INPUT_DENIED` | Solicita solo imágenes. La persona maneja la app. |

</details>

Si el problema persiste, usa [Soporte](SUPPORT.md) con la versión, los pasos y el resultado esperado. Omite credenciales, referencias privadas, identificadores del teléfono y grabaciones. La verificación de una instalación desde cero en un equipo físico sigue pendiente.

### Sobre el proyecto

[Proyecto independiente de CodeFusion](https://luchtar.codefusion.cl/es/), sin afiliación a OpenAI. El acceso depende del plan, los permisos y la configuración. [Privacidad](local-bridge/SECURITY.md#privacidad) · [Seguridad del entorno](local-bridge/SECURITY.md)

[Contribuir](CONTRIBUTING.md) · [Conducta](CODE_OF_CONDUCT.md) · [Gobernanza](GOVERNANCE.md) · [Reporte privado de vulnerabilidades](SECURITY.md)

[Apache-2.0](LICENSE) · [Avisos](NOTICE) · [Componentes de terceros](THIRD_PARTY_NOTICES.md) · [Marca](TRADEMARKS.md). La licencia del software permite uso comercial y no concede derechos sobre la marca.
