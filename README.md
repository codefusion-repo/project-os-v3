# Luchtar by CodeFusion

**Prepara un entorno de desarrollo en Windows y trabaja con tus proyectos desde la terminal o desde ChatGPT.** Luchtar reúne herramientas, tareas y resultados en una consola. Las tareas del Bridge se ejecutan en Ubuntu dentro de tu equipo. Tú eliges qué conectar y qué trabajo autorizar.

[Ver ejemplos en la web](https://luchtar.codefusion.cl/es/) · [Instalar](#instalar-y-actualizar) · [Probar la conexión](#primera-tarea) · [Resolver un problema](#si-algo-falla)

## Qué puedes hacer

![La consola administra las herramientas locales. Local Bridge conecta ChatGPT, Job Monitor muestra el trabajo y Luchtar QA reúne vídeo y logs.](docs/luchtar.svg)

| Quiero… | Empieza aquí |
|---|---|
| Preparar mi PC sin instalar cada herramienta por separado | [Instalación](#instalar-y-actualizar) y [configuración inicial](#configuración-inicial) |
| Pedir una tarea a un agente y comprobar qué ejecutó | [Primera tarea](#primera-tarea) |
| Retomar una decisión del backend al trabajar en el frontend | [Proyectos y memoria](#proyectos-y-memoria) |
| Preparar una compilación o conectar una cuenta | [Integraciones y herramientas](#integraciones-y-herramientas) |
| Seguir varias tareas a la vez y entender la cola | [Job Monitor](#job-monitor) |
| Reproducir un fallo en una app o un juego y revisar el vídeo con sus logs | [QA Android asistido](#qa-android-asistido) |
| Mantener el entorno o recuperar una instalación | [Actualización y recuperación](#actualización-y-recuperación) y [solución de problemas](#si-algo-falla) |

En esta guía, **TUI** es el menú que abres en la terminal, **Local Bridge** conecta ChatGPT con tu Ubuntu y **Job** es una tarea que puedes seguir por su identificador. [Project OS](PROJECT_OS.md) es la metodología que guía al agente para planificar, ejecutar y revisar el trabajo.

## Instalar y actualizar

Necesitas Windows compatible con WSL2, virtualización habilitada, conexión a Internet y PowerShell de 64 bits (5.1 o 7). Luchtar prepara el entorno. No necesitas Git ni una Ubuntu previa. Si ya tienes Luchtar, ve a [actualización y recuperación](#actualización-y-recuperación).

### Registrar el comando una vez

Abre PowerShell en una carpeta vacía. Descarga el instalador oficial y ejecútalo solo si la descarga termina correctamente.

```powershell
curl.exe -fsSL -o luchtar-install.ps1 https://luchtar.codefusion.cl/luchtar-install.ps1; if ($LASTEXITCODE -eq 0) { .\luchtar-install.ps1 }
```

Confirma los cambios propuestos. Para renovar un comando anterior, repite este paso en otra carpeta vacía. Si Luchtar reconoce la versión instalada, muestra dónde guardará la copia y conserva la distribución elegida. Si no la reconoce, revisa la [procedencia del archivo y el PATH](local-bridge/SECURITY.md#consola-de-administración). El instalador aún no está firmado. Respeta la política de PowerShell.

### Instalar y volver a abrir

En PowerShell usa siempre el mismo comando.

```powershell
luchtar
```

1. **Elige Ubuntu.** Si falta WSL, acepta su habilitación. Para crear la distribución se requiere WSL 2.4.10 o posterior. Si no hay distribuciones, se propone automáticamente crear **Luchtar**. Si ya hay distribuciones, selecciona Luchtar o escribe el nombre exacto de una Ubuntu 24.04 LTS dedicada y de confianza en WSL2. Se recordará la selección.
2. **Guarda tu trabajo en todas las distribuciones.** Revisa el plan antes de confirmar. La configuración global de recursos y red puede afectar a toda la máquina virtual de WSL. Si no hay distribuciones registradas, el plan incluye cerrarla antes de crear Ubuntu. Con otras distribuciones, si necesitas cambiar esa configuración, cierra primero las cargas y usa `wsl --shutdown` desde otra consola.
3. **Comprueba el resultado.** El plan nuevo prepara dependencias, aislamiento, instalación y reinicio de la distribución. Sigue los avisos de reinicio y vuelve a ejecutar `luchtar`. Cuando veas el menú principal, abre **Entorno y diagnóstico** y comprueba la distribución y el estado.

<details>
<summary>Qué cambia en Ubuntu y cómo reutilizar una distribución</summary>

Luchtar prepara systemd, Git y Python, desactiva el montaje automático y la integración con Windows y usa una cuenta operativa sin privilegios (`projectos` en un alta nueva). Los reinicios de Windows o de un entorno existente son explícitos. Evita cambios globales mientras otra carga inicia WSL. Si aparece el asistente de alta de Ubuntu, cancela y revisa la inicialización.

**Ubuntu existente.** Luchtar muestra el motivo si descarta una cuenta. Si ninguna sirve y el nombre o directorio habitual está ocupado, indica un nombre libre para una cuenta operativa nueva o pulsa Intro para cancelar. Revisa la cuenta y el plan antes de aceptar. Los proyectos, permisos y sesiones de la cuenta anterior permanecen allí.

Si Ubuntu aún no está listo, Luchtar vuelve a comprobar el arranque una vez antes de abrir la interfaz. Si el error persiste, revisa el diagnóstico de PID 1, montajes, fecha de `/etc/wsl.conf` o sesión de usuario. Guarda los trabajos antes de reiniciar la distribución afectada. Usa `-Reparar` solo cuando corresponda revalidar la instalación.

</details>

## Configuración inicial

- **Solo en tu equipo.** Abre **Integraciones** y configura las [herramientas](#integraciones-y-herramientas) de tu proyecto. Puedes usar la consola sin ChatGPT. Codex CLI es opcional.
- **Solo en GitHub.** El conector de GitHub permite trabajar en los repositorios autorizados desde ChatGPT sin dar acceso al terminal de tu PC.
- **Desde ChatGPT en tu equipo.** Configura Local Bridge una vez si quieres ejecutar Jobs, consultar memoria desde el chat o coordinar una prueba Android. La conexión comparte el acceso del usuario de Ubuntu, incluidos sus archivos, red y sesiones. Usa una cuenta dedicada.

### Conectar con ChatGPT

Este paso es opcional. Necesitas ChatGPT web con permiso para añadir y usar servidores MCP personalizados, una organización de OpenAI Platform, un entorno WorkOS con AuthKit y Connect y salida HTTPS desde WSL. Comprueba las restricciones del workspace, incluido Lockdown, con su administrador. El propietario de la organización de Platform o su administrador de roles concede los permisos del túnel por separado.

<details>
<summary>Configurar el túnel, la identidad y el complemento paso a paso</summary>

#### 1. Crear el túnel

1. En [Platform → Tunnels](https://platform.openai.com/settings/organization/tunnels), crea o elige un túnel para Luchtar y asócialo al workspace de ChatGPT. Reutiliza ese mismo túnel para todos los proyectos. Para crear o editar necesitas **Tunnels Read + Manage**. Guarda su ID y la URL MCP exacta `https://api.openai.com/v1/mcp/ID_DEL_TUNEL`, sin barra final.
2. En [API keys](https://platform.openai.com/settings/organization/api-keys) crea una clave de ejecución **Restricted** con **Tunnels Read + Use**. El titular y quien selecciona el túnel al crear el complemento necesitan ese permiso de uso. Reserva la clave para el campo oculto de la TUI. Nunca la envíes al chat.

#### 2. Preparar WorkOS

1. En [WorkOS Dashboard](https://dashboard.workos.com/) crea o selecciona el entorno dedicado. Habilita el inicio de sesión alojado de AuthKit y copia su dominio, por ejemplo `https://ejemplo.authkit.app`, sin barra final. En **Users** crea o invita un usuario dedicado, comprueba que puede iniciar sesión y copia su ID `user_…`.
2. En **Connect → Configuration** activa **Client ID Metadata Document (CIMD)**. Registra como **Resource Indicator** la URL MCP exacta del túnel. Si restringes clientes, permite `https://chatgpt.com/oauth/client.json`. ChatGPT publica ahí su redirección. Usa OAuth sin crear un callback manual ni un secreto estático. Bridge exige `openid` y admite `profile`, `email` y `offline_access`. No necesitas una clave administrativa de WorkOS.

#### 3. Preparar Local Bridge

En la TUI abre **Integraciones → Local Bridge → Configurar**. Revisa el SHA y acepta instalar el runtime verificado si falta. Sigue el asistente de HTTPS local y autoriza la preparación del cliente oficial del túnel.

| Campo | Qué introducir |
|---|---|
| Dominio AuthKit | El dominio HTTPS alojado de WorkOS |
| URL MCP del complemento | La misma URL registrada como Resource Indicator |
| ID de usuario WorkOS (oculto) | El ID de Users, distinto del correo y la organización |
| Clave runtime de OpenAI (oculta) | La clave restringida del túnel |

Abre el túnel de la lista. Elige **Conceder permiso** solo si aceptas dar a esa identidad acceso a un terminal con los archivos, la red y las sesiones del usuario WSL. Pulsa **Iniciar** y usa **Verificar** para consultar el cliente y HTTPS local. El túnel inicia conexiones salientes. No abras puertos entrantes. El servicio activo todavía no acredita una conexión autenticada.

#### 4. Autorizar el complemento y probarlo

1. En [Plugins de ChatGPT](https://chatgpt.com/plugins) pulsa **+ → Add custom MCP server**. Ponle un nombre, selecciona **Connection → Tunnel** y el túnel asociado. Elige **OAuth** con **CIMD**. Si se pide emisor, introduce el dominio AuthKit. Revisa la advertencia, acepta si corresponde y pulsa **Create as a plugin**. Instálalo en el workspace autorizado y completa el inicio de sesión y el consentimiento de WorkOS con el usuario dedicado.
2. Al terminar el consentimiento, sigue la [primera tarea](#primera-tarea) para verificar la conexión desde el chat.

[Guía del túnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) · [Permisos](https://github.com/openai/tunnel-client/blob/master/docs/permissions.md) · [AuthKit MCP](https://workos.com/docs/authkit/mcp) · [Complementos privados](https://developers.openai.com/api/docs/guides/custom-mcp-server)

</details>

<details>
<summary>Administrar permisos, detener el servicio o conectar otra cuenta</summary>

#### Conectar otras cuentas al mismo Bridge

Cada cuenta puede usar su propio túnel y complemento. Todas las conexiones autorizadas comparten el mismo usuario WorkOS, terminal, sesiones locales, cola, historial y evidencias. Usa esta opción solo cuando las cuentas deban tener el mismo acceso.

1. En la cuenta adicional repite el paso 1. En el mismo entorno WorkOS añade la nueva URL MCP como **Resource Indicator** y conserva la anterior.
2. Cuando terminen los Jobs y el mantenimiento, selecciona **Integraciones → Local Bridge → Agregar túnel**. Si el servicio está activo se te pedirá detenerlo, conservando los permisos. Esto cierra todos los túneles hasta que vuelvas a iniciarlos, incluso si cancelas el alta después de la parada. Introduce la nueva URL y su clave restringida en el campo oculto.
3. Abre el nuevo túnel y elige **Conceder permiso**. Usa **Iniciar** para ese túnel o vuelve a la lista y elige **Iniciar todos**. En cada cuenta completa el paso 4 con su propio túnel y el mismo usuario WorkOS. Comprueba `health` desde cada chat.
4. Para probar el uso simultáneo, solicita dos Jobs en carpetas independientes con distintas `request_key`. Consulta ambos en **Job Monitor**. Las [reglas de la cola](#job-monitor) se aplican al conjunto.

Abre un túnel de la lista para ver sus acciones, incluso si solo hay uno. La lista y la ficha reaccionan a cambios del cliente y sus permisos. Se comprueba periódicamente el servicio por si cambia sin emitir un evento. Puedes pulsar **F5** para consultar de inmediato.

- **Iniciar** arranca el cliente elegido. Si el servicio está apagado se inicia con ese cliente. **Detener** cierra el cliente y conserva el permiso. El Bridge sigue ejecutando los Jobs admitidos.
- **Conceder permiso** y **Quitar permiso** controlan el acceso de Browser. Quitar el permiso bloquea solicitudes nuevas y conserva el cliente y los Jobs admitidos.
- **Verificar** consulta el estado actual, el permiso y, si el cliente está en ejecución, los metadatos HTTPS de su recurso. **Diagnóstico del túnel** añade indicaciones para ese resultado y muestra por separado los últimos fallos observados del servicio compartido. La última conexión del servicio puede proceder de cualquiera de las cuentas.
- En **Opciones avanzadas** del túnel puedes asignar un nombre local, renovar la clave o eliminar el túnel. Para los dos últimos cambios se aplica la misma parada que al agregar. Eliminar borra la clave, el permiso y el estado local del cliente. Las claves y autorizaciones externas se gestionan en sus proveedores.

Con varios túneles, **Verificar todos** y **Diagnóstico de todos los túneles** muestran cada resultado por separado. **Iniciar todos** aparece cuando todos están detenidos y **Detener todos** cuando todos están en ejecución. **Conceder permiso a todos** aparece si ninguno tiene permiso y **Quitar permiso a todos** si todos lo tienen. Estas dos condiciones se evalúan por separado. Para un cambio colectivo revisa la lista exacta antes de confirmar.

En **Opciones avanzadas** de la lista, un servicio activo ofrece **Detener servicio y conservar permisos**. Si está detenido o falló, aparece **Iniciar servicio** con la selección y los permisos guardados. Ambas acciones requieren una cola vacía y limpieza confirmada. Ante un fallo revisa primero el diagnóstico. También puedes elegir **Iniciar** en una ficha o **Iniciar todos** desde la lista.

</details>

## Primera tarea

Comprueba primero que el agente ve el entorno correcto. Si usas el complemento de ChatGPT, selecciónalo con `@`. Pídele `health` y `methodology_context()`. Comprueba que la segunda consulta devuelve un único archivo, `PROJECT_OS.md`, con `complete=true` y la misma revisión instalada que indica `health`. Si el estado es limitado, revisa el [diagnóstico](#si-algo-falla).

En un alta nueva prueba este encargo. Si elegiste otro usuario, cambia la carpeta.

> Ejecuta un único Job en `/home/projectos` para mostrar el directorio actual con `pwd`. Devuélveme el identificador, la salida, el código de salida y la limpieza. No modifiques archivos.

En **Job Monitor** busca el mismo identificador y abre **Resultado y eventos**. Debes ver la carpeta elegida, código `0` y limpieza confirmada. El ejemplo comprueba la conexión al terminal. Para comprobar tu proyecto cambia de tarea.

> Revisa el repositorio de la tienda. Identifica cómo probar el carrito y ejecuta solo esas pruebas locales. Dime qué falló, qué pasó y qué quedó sin probar. No publiques cambios.

Con un agente de terminal puedes hacer esta segunda petición desde la carpeta del proyecto. Indica el repositorio exacto si hay varios. Los Jobs del monitor corresponden a tareas enviadas al Bridge.

## Proyectos y memoria

Guarda el código en el sistema de archivos Linux. Puedes trabajar en una carpeta sin registrarla. Crea un proyecto cuando quieras que varios repositorios compartan decisiones entre conversaciones.

1. Abre **Proyectos → Crear proyecto** y escribe un nombre. Marca con Espacio los repositorios del mismo proyecto. Si falta uno, usa **Ingresar ruta de repositorio**.
2. Revisa la lista y elige **Guardar proyecto**. Todos los miembros comparten el historial completo. Detectar una carpeta por sí solo no concede acceso.
3. En ChatGPT copia la [entrada para el agente](adapters/browser-chat.md) en las **instrucciones privadas del proyecto**. Sustituye el JSON vacío por el bloque `project_ref` que muestra Luchtar. Nunca lo pegues en el chat, Git, capturas ni informes. En terminal, abre un repositorio registrado con origen GitHub verificable.
4. Comprueba la continuidad. Por ejemplo, registra en el backend de prueba que la API entrega fechas en UTC. Desde el frontend pide al agente recuperar esa decisión y su versión antes de modificar el formato de fecha. Usa GitHub para el informe de ejecución. Reserva la memoria para decisiones que sirvan en la próxima tarea.

**Editar repositorios** permite cambiar los miembros. Si cambian, el agente debe volver a leer la memoria con la misma referencia. **Desactivar memoria** revoca el acceso y conserva las notas. Al reactivar, sustituye la referencia privada. Si vienes de la 2.8, actualiza el catálogo del complemento para que acepte la referencia.

## Integraciones y herramientas

En **Integraciones**, elige solo lo que necesites. Las acciones varían según la herramienta.

- **Configurar** prepara la herramienta y reutiliza tu sesión cuando es posible.
- **Reconectar** permite volver a autenticar la cuenta o restablecer el acceso.
- **Consultar versiones** permite instalar o actualizar la herramienta.
- **Verificar** consulta el estado de la herramienta o la sesión.
- **Desconectar** retira la sesión o el acceso local.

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

En **Herramientas de compilación** elige las versiones que pide el proyecto. Usa Node.js para Expo o React Native, Flutter para Flutter o Flame y Unity CLI para Unity. Para Android revisa también Java, el SDK y Gradle. Antes de compilar confirma la carpeta, la versión y si el destino es de prueba o de producción.

En **Android SDK → Configurar**, Luchtar consulta el catálogo de Google y propone por separado la última API estable y la última versión estable de Build-tools. Pulsa Intro en cada campo para aceptar la propuesta o edita la versión. Si falta una propuesta, completa el campo manualmente o pulsa Esc para cancelar. Revisa los paquetes antes de confirmar y acepta las licencias en `sdkmanager`. Puedes volver a **Configurar** para añadir otras versiones.

Usa una cuenta dedicada y comprueba el destino y el permiso sobre cada recurso. Introduce credenciales solo en el flujo del proveedor o en el campo oculto indicado.

- En **Git y GitHub**, autoriza GitHub CLI en el navegador. El autor de los commits se configura por separado.
- En **Infisical**, usa Universal Auth para agentes y selecciona la sesión personal solo cuando corresponda.
- **Codex** es una CLI opcional. Autoriza la configuración autónoma solo si aceptas que actúe sin confirmación con todo el acceso del usuario WSL, incluidas sus sesiones.

Si se necesitan paquetes de Ubuntu, revisa el destino y los paquetes en el diálogo de Windows. Haz clic en **Confirmar** o **Cancelar**. Al volver a la integración, elige **Configurar** para continuar. Nunca escribas una contraseña administrativa en la TUI.

Para preparar un despliegue pide al agente identificar cuenta, equipo, proyecto y entorno. Revisa el resultado de la compilación y el destino antes de autorizar la publicación. Desconectar una sesión local puede dejar permisos vigentes en el proveedor.

## Job Monitor

Un Job sigue ejecutándose aunque el chat deje de esperar. Abre **Job Monitor**, filtra por estado, tipo o proyecto y consulta **Resultado y eventos**. El filtro reúne los repositorios del proyecto. Los totales de uso de CPU y memoria siguen siendo globales.

| Situación | Qué comprobar |
|---|---|
| Quiero avanzar en dos proyectos | Pide un Job por carpeta independiente. Por ejemplo, pruebas de la API y compilación de la app en dos repositorios distintos. Revisa los dos identificadores y sus intervalos de ejecución. Coordina los recursos externos que compartan. |
| Hay plazas libres y un Job en cola | El Bridge admite hasta siete ejecuciones simultáneas entre las elegibles. Una carpeta ocupada reserva también padres, subcarpetas y alias. Solo un Job usa el canal Android a la vez. Con aislamiento disponible puede coincidir con trabajo independiente. |
| Se cortó la respuesta | Busca el ID antes de repetir. Con la misma `request_key` y la misma entrada recuperas el Job original. Una petición nueva podría repetir efectos externos. |
| Quiero parar una tarea | Pide al agente `cancel_job` solo para ese ID. Si quedó interrumpida, pide `reconcile_job` y confirma limpieza y efectos remotos antes de reintentar. |
| Necesito el archivo generado | Pide registrarlo como artefacto. Comprueba tamaño y SHA-256 después de descargarlo. El éxito del proceso por sí solo no acredita la entrega. |

Al salir de la TUI abierta desde Windows con `luchtar`, la sesión de WSL sigue abierta mientras se ejecuta Local Bridge o su mantenimiento. Puedes cerrar PowerShell y volver a abrir la TUI con `luchtar`. Cerrar la interfaz **mantiene el acceso autorizado**. Terminar la distribución, apagar WSL o reiniciar Windows interrumpe la sesión. Luchtar no activa el inicio automático.

## QA Android asistido

**Tú manejas la aplicación o el juego. El agente guía la prueba y compara el vídeo sin audio con los logs de la aplicación.** Puedes reproducir un fallo en una app ya instalada sin modificarla. Para una sola imagen pide observación puntual (`observe`). Para investigar solo mensajes pide únicamente logs.

### Preparar un dispositivo

Necesitas Android 14 o posterior con el usuario principal, pantalla desbloqueada y opción de [compartir una aplicación](https://developer.android.com/media/grow/media-projection). En Luchtar necesitas el [Bridge activo](#conectar-con-chatgpt) y acceso Browser habilitado para la cola. La primera compilación del auxiliar necesita JDK, Android SDK 35 y Build Tools.

1. **Elige un destino.** Usa un único emulador de Windows en ejecución o conecta un solo teléfono de confianza por USB con depuración activa. Para el registro USB necesitas Windows PowerShell, Programador de tareas, una cuenta operativa con grupo privado y [usbipd-win](https://github.com/dorssel/usbipd-win) con `state` JSON.
2. **Registra el teléfono una vez** en **Integraciones → ADB → Agregar dispositivo**. Revisa la solicitud de Windows para [compartirlo con WSL](https://learn.microsoft.com/windows/wsl/connect-usb). Aprueba la depuración en Android solo para tu equipo. Confirma **Verificar conexión USB**. Se conserva un registro por distribución aunque desconectes el cable. El emulador no necesita registro.
3. **Instala el auxiliar** desde **QA Android → Instalar o verificar Luchtar QA**. Elige el destino y acepta el aviso si aparece. Si falta, Luchtar lo compila y firma localmente. Si ya existe, comprueba su huella y conserva la instalación. Este paso no graba.
4. En Android abre **Ajustes → Accesibilidad → Luchtar QA** y habilita el servicio. Tiene acceso sensible a las ventanas. Si Android lo impide, detente. Desactívalo al terminar de usarlo.

### Grabar una sesión asistida

Abre la app en el dispositivo con datos de prueba. Acuerda los pasos y el resultado esperado. Por ejemplo, para una app puedes pedir lo siguiente.

> Inicia QA asistido con Luchtar QA en `org.example.app` durante 30 segundos. Graba vídeo y logs. Abriré Ajustes, desplazaré la lista y volveré. Comprueba si el botón Guardar tapa el último campo.

Para un juego cambia el paquete y el caso. Por ejemplo, pierde una vida y reintenta el nivel para verificar si se reinicia el marcador. Usa el identificador real de la edición que abriste.

1. **Inicia una sola sesión.** Si la inició el agente, ábrela en **QA Android**. También puedes iniciarla ahí con **Grabar en el teléfono USB** o **Grabar en el emulador**, elegir el paquete y grabar 15, 30, 60 o 120 segundos. El agente puede seguir ese mismo Job.
2. **Comparte una sola aplicación** en el diálogo de Android y elige la solicitada. Si solo se ofrece la pantalla completa, cancela. Al ver **Grabando**, realiza los pasos sin cambiar de app ni de orientación. Evita cuentas, códigos, pagos y datos personales.
3. **Comprueba la cobertura.** Abre la sesión en **QA Android** o consulta **Job Monitor → Resultado y eventos**. Compara duración solicitada, vídeo, eventos y limpieza. `PARTIAL` puede aparecer incluso con un Job exitoso. `COMPLETE` acredita duración, sin garantizar cada fotograma.

### Revisar el resultado

El menú muestra la carpeta privada de evidencia. En `android-qa` verifica las huellas con `session.json`. Reproduce `video.mp4` junto a `video.srt`. Para el detalle consulta `logcat.jsonl`. Los subtítulos incluyen como máximo un evento por segundo. Los mensajes se recuperan del búfer al terminar y pueden faltar.

Pide al agente el instante del fallo, la diferencia entre lo esperado y lo observado, los eventos próximos (`at_ms`) y los intervalos sin imagen. Una coincidencia temporal es una pista, no prueba la causa. Conserva la sesión en privado y acuerda qué material compartir antes de enviarlo al chat o a un informe.

## Actualización y recuperación

- **En los siguientes inicios**, Luchtar te ofrece instalar una revisión nueva si puede verificarla. Puedes rechazarla. Sin conexión, evidencia o permiso de mantenimiento se abre la instalación sana. Tras una actualización correcta, vuelve a ejecutar `luchtar`. En la TUI puedes consultar **Entorno y diagnóstico** y buscar revisiones manualmente en **Actualización**.
- **Con Local Bridge preparado**, el coordinador requiere una sesión de GitHub CLI de sistema (`gh`), acceso local habilitado y permiso de mantenimiento remoto. Espera a que terminen los Jobs activos y en cola y confirma la limpieza antes de continuar. Solo si aceptas ambos alcances, abre el túnel en **Integraciones → Local Bridge**, elige **Conceder permiso** e **Iniciar**. Vuelve a la lista y selecciona **Opciones avanzadas → Habilitar mantenimiento remoto del kit**. Puedes solicitar la actualización desde la TUI o desde Browser con autorización. Si la solicitud queda en curso, comprueba el resultado en **Job Monitor** antes de salir. Actualizar el entorno Ubuntu no renueva el [comando de Windows](local-bridge/SECURITY.md#consola-de-administración).

Si se interrumpe la actualización, vuelve a abrir `luchtar`. Revisa el intento antes de aceptar una restauración. Conserva el identificador de mantenimiento y las copias de respaldo. Si falla la sesión o la interfaz, usa `luchtar -Reparar`. Si la sesión funciona, solo se comprueba la interfaz instalada. Revisa el plan antes de aceptar una nueva preparación.

Antes de desconectar o reemplazar herramientas revisa los Jobs. En una emergencia, **Opciones avanzadas → Detener servicio y retirar acceso** revoca todos los permisos locales de Browser y detiene Bridge. Puede interrumpir tareas y conserva el historial. Revoca por separado las autorizaciones de WorkOS y los proveedores cuando corresponda.

<details>
<summary>Cómo retirar la instalación sin perder otros entornos</summary>

### Desinstalar Luchtar

La retirada no necesita otro instalador. Distingue el registro de Windows, el entorno Ubuntu y las cuentas externas.

1. Si configuraste Bridge, revisa Jobs y mantenimiento, usa **Integraciones → Local Bridge → Opciones avanzadas → Detener servicio y retirar acceso** y confirma la parada y limpieza. Revoca las autorizaciones de WorkOS, el complemento/túnel y las sesiones de proveedores que ya no necesites en sus servicios. Guarda tus repositorios, artefactos y otros datos antes de retirar el entorno.
2. En Windows identifica el destino exacto con el nombre que seleccionaste y la lista de WSL. Si quieres eliminar la Ubuntu dedicada, expórtala primero a un archivo privado y verifica el respaldo mediante los [comandos nativos de WSL](https://learn.microsoft.com/windows/wsl/basic-commands). Solo entonces utiliza `wsl --unregister NOMBRE`, sustituyendo NOMBRE por la distribución dedicada que decidiste eliminar. **Esta operación borra todos los datos de esa distribución**, incluidos proyectos, sesiones y herramientas. No la uses sobre una Ubuntu que quieras conservar ni sobre otras distribuciones. Si prefieres conservarla, puedes mantenerla desconectada como respaldo. No se promete revertir automáticamente su preparación ni los paquetes instalados.
3. En las variables de entorno de usuario de Windows retira solo la entrada correspondiente a `%LOCALAPPDATA%\Luchtar` del PATH. Identifica y elimina únicamente los archivos propios `luchtar.ps1`, `administrative.sha256` y `distribution.txt` (si existen) de esa carpeta y la copia descargada de `luchtar-install.ps1`. Revisa por separado los respaldos de renovación que hayas conservado. Conserva archivos ajenos. Abre una consola nueva y confirma que `Get-Command luchtar -All` ya no resuelve el launcher retirado.
4. Conserva WSL, otras distribuciones, herramientas y configuraciones globales que utilicen otros proyectos. Si necesitas restaurar `.wslconfig`, reconcilia primero cambios posteriores con el respaldo. No lo borres por rutina. Las cuentas y datos de los proveedores no se eliminan al desinstalar localmente.

</details>

## Si algo falla

| Síntoma | Siguiente paso |
|---|---|
| Alta o actualización interrumpida | Sigue los pasos de [recuperación](#actualización-y-recuperación) y conserva los respaldos. |
| Herramienta ausente o sin acceso | Consulta **Entorno y diagnóstico** y **Verificar** en la integración. Distingue ruta, sesión y permiso del recurso. |
| Complemento ausente o túnel desconectado | Comprueba instalación, workspace, asociación, salida HTTPS y **Local Bridge → túnel → Verificar**. Si falla TLS revisa CA, vigencia y auditoría. Mantén la validación activa. |
| 403 en Platform | Para gestionar revisa **Read + Manage**. Para seleccionar o ejecutar revisa **Read + Use**, también en la clave runtime. |
| 401 en MCP | Revisa consentimiento, usuario, emisor, cliente, expiración y audiencia exacta. Reautoriza y prueba `health`. |
| 403 en MCP con token válido | Verifica el cliente y el permiso Browser del túnel. Si corresponde, usa **Conceder permiso**. Iniciar el cliente conserva las revocaciones. |
| Monitor con datos desactualizados | Pulsa **Actualizar**. Si el agente ve `queue_busy`, espera y consulta `health` otra vez. Una lectura fallida no garantiza que la cola esté vacía. |
| El teléfono registrado no aparece | Revisa cable, depuración y autorización. Si el servidor ADB de Windows está detenido, ejecuta `adb.exe start-server` desde PowerShell con ADB en el PATH. Vuelve a **Verificar conexión USB**. **Desconectar dispositivo** elimina el registro. |
| No empieza la grabación | Confirma paquete, edición, foco, accesibilidad y auxiliar 1.3. Consulta los Jobs recientes antes de repetir. Si Android detiene la proyección o se pierde el acceso, la sesión puede descartarse. |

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

Si persiste, usa [Soporte](SUPPORT.md) con la versión, los pasos y el resultado esperado. Omite credenciales, referencias privadas, identificadores del teléfono y grabaciones. La aceptación física de una instalación limpia sigue pendiente.

### Sobre el proyecto

[Proyecto independiente de CodeFusion](https://luchtar.codefusion.cl/es/), sin afiliación a OpenAI. El acceso depende del plan, los permisos y la configuración. [Privacidad](local-bridge/SECURITY.md#privacidad) · [Seguridad del entorno](local-bridge/SECURITY.md)

[Contribuir](CONTRIBUTING.md) · [Conducta](CODE_OF_CONDUCT.md) · [Gobernanza](GOVERNANCE.md) · [Reporte privado de vulnerabilidades](SECURITY.md)

[Apache-2.0](LICENSE) · [Avisos](NOTICE) · [Componentes de terceros](THIRD_PARTY_NOTICES.md) · [Marca](TRADEMARKS.md). La licencia del software permite uso comercial y no concede derechos sobre la marca.
