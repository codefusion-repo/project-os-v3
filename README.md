# Luchtar by CodeFusion

**Tu entorno de ingeniería para trabajar con ChatGPT.** Luchtar prepara Ubuntu en WSL2, reúne tus herramientas nativas en una interfaz de terminal (TUI) y permite ejecutar tareas autorizadas desde ChatGPT mediante Local Bridge MCP. **Project OS** es la metodología de Luchtar para planificar, implementar, probar y revisar con evidencia.

![Luchtar reúne cinco componentes independientes. Project OS aporta la metodología, Local Bridge conecta ChatGPT, la TUI administra el entorno, las herramientas nativas ejecutan el trabajo y la guía prepara WSL2.](docs/luchtar.svg)

[Proyecto independiente de CodeFusion](https://luchtar.codefusion.cl/es/), sin afiliación a OpenAI. El acceso depende de tu plan, permisos y configuración. Puedes usar la TUI sin ChatGPT o trabajar en GitHub mediante GitHub Connector sin conectar tu equipo.

## Instalar y actualizar

Necesitas Windows compatible con WSL2, virtualización habilitada, conexión a Internet y PowerShell de 64 bits (5.1 o 7). Luchtar prepara el entorno; no necesitas Git ni una Ubuntu previa.

### Registrar el comando una vez

Abre PowerShell en una carpeta vacía y ejecuta:

```powershell
curl.exe -fsSL -o luchtar-install.ps1 https://luchtar.codefusion.cl/luchtar-install.ps1; if ($LASTEXITCODE -eq 0) { .\luchtar-install.ps1 }
```

Confirma los cambios propuestos. Para renovar un comando anterior, repite este paso en otra carpeta vacía. Si Luchtar reconoce la versión instalada, muestra dónde guardará la copia y conserva la distribución elegida. Si no la reconoce, revisa la [procedencia del archivo y el PATH](local-bridge/SECURITY.md#consola-de-administración). El instalador aún no está firmado. Respeta la política de PowerShell.

### Instalar y volver a abrir

En PowerShell usa siempre el mismo comando.

```powershell
luchtar
```

- **Primer inicio.** Si falta WSL, acepta su habilitación. Para crear la distribución se requiere WSL 2.4.10 o posterior. Si no hay distribuciones, se propone automáticamente crear **Luchtar**. Si ya hay distribuciones, selecciona Luchtar o escribe el nombre exacto de una Ubuntu 24.04 LTS dedicada y de confianza en WSL2. Se recordará la selección.
- **Preparación.** Guarda el trabajo de todas las distribuciones antes de aceptar cambios globales de recursos o red. En un alta nueva, revisa un único plan que incluye la configuración global propuesta, la creación de Ubuntu, dependencias, aislamiento, instalación oficial y el reinicio de la nueva distribución. Si no hay distribuciones registradas, el plan incluye cerrar la VM WSL (también si queda activa sin distribuciones) antes de crear Ubuntu. Guarda y cierra cualquier otra carga WSL. No se cierra automáticamente la VM global si hay otras distribuciones. Para cambiar la configuración global en ese caso, guarda el trabajo y cierra WSL con `wsl --shutdown` desde otra consola antes de confirmar. Los reinicios de Windows o de un entorno existente se mantienen explícitos; no edites la configuración global mientras otra carga arranca WSL. Luchtar prepara systemd, Git y Python, desactiva el montaje automático y la integración con Windows y utiliza una cuenta operativa sin privilegios (`projectos` en un alta nueva). Si aparece el asistente de alta de Ubuntu, cancela y revisa la inicialización.
- **Ubuntu existente.** Luchtar muestra el motivo si descarta una cuenta. Si ninguna sirve y el nombre o directorio habitual está ocupado, indica un nombre libre para una cuenta operativa nueva o pulsa Intro para cancelar. Revisa la cuenta y el plan antes de aceptar. Los proyectos, permisos y sesiones de la cuenta anterior permanecen allí.
- Si Ubuntu aún no está listo, Luchtar vuelve a comprobar el arranque una vez antes de abrir la interfaz. Si el error persiste, revisa el diagnóstico de PID 1, montajes, fecha de `/etc/wsl.conf` o sesión de usuario. Guarda los trabajos antes de reiniciar la distribución afectada. Usa `-Reparar` solo cuando corresponda revalidar la instalación.
- **En los siguientes inicios**, Luchtar te ofrece instalar una revisión nueva si puede verificarla. Puedes rechazarla. Sin conexión, evidencia o permiso de mantenimiento se abre la instalación sana. Tras una actualización correcta, vuelve a ejecutar `luchtar`. En la TUI puedes consultar **Entorno y diagnóstico** y buscar revisiones manualmente en **Actualización**.
- **Con Local Bridge preparado**, el coordinador requiere una sesión de GitHub CLI de sistema (`gh`), acceso local habilitado y permiso de mantenimiento remoto. Revisa los Jobs antes de continuar. Solo si aceptas ambos alcances, abre el túnel en **Integraciones → Local Bridge**, elige **Conceder permiso** e **Iniciar**. Vuelve a la lista y selecciona **Opciones avanzadas → Habilitar mantenimiento remoto del kit**. Puedes solicitar la actualización desde la TUI o desde Browser con autorización. Si la solicitud queda en curso, comprueba el resultado en **Job Monitor** antes de salir. Actualizar el entorno Ubuntu no renueva el [comando de Windows](local-bridge/SECURITY.md#consola-de-administración).

### Configurar herramientas

En **Integraciones**, elige solo lo que necesites. Las acciones varían según la herramienta.

- **Configurar** prepara la herramienta y reutiliza tu sesión cuando es posible.
- **Reconectar** permite volver a autenticar la cuenta o restablecer el acceso.
- **Consultar versiones** permite instalar o actualizar la herramienta.
- **Verificar** consulta el estado de la herramienta o la sesión.
- **Desconectar** retira la sesión o el acceso local.

En **Integraciones → proveedor → Guías oficiales**, marca una o varias con **Espacio**. Pulsa **Enter** para revisar la selección y las guías obligatorias que falten. Comprueba el origen y la versión antes de confirmar con **Continuar**. **Esc** u **Omitir** conservan la conexión. Desmarcar una guía o desconectar la cuenta tampoco la borra.

Abre un chat nuevo en ChatGPT o Codex CLI y pide «Planifica la entrega de mi web con AWS CodePipeline». Luego prueba «Compara DynamoDB y RDS para mis pedidos». Si instalaste ambas guías, el agente puede elegir la de despliegue y después la de bases de datos. No necesitas recordar sus nombres. Consulta la [cobertura por proveedor](docs/PRODUCT.md#guías-compartidas-entre-browser-chat-y-codex).

| Categoría | Integraciones |
|---|---|
| Desarrollo y versionado | Git y GitHub |
| Agentes | Codex |
| Conexión | Local Bridge |
| Secretos | Infisical |
| Backend | Supabase, Firebase |
| Observabilidad | [Sentry](docs/PRODUCT.md#sentry-cli) |
| Despliegue | Vercel, Cloudflare, Netlify |
| Infraestructura | AWS CLI v2, OCI CLI, Google Cloud CLI |
| Archivos y comunicación | Google Drive, Resend |
| Móvil | ADB |

En **Herramientas de compilación**, prepara las versiones de [Node para Expo y React Native](docs/EXPO.md), [Flutter y Flame](docs/FLUTTER.md), Java, Android, Gradle y [Unity CLI](docs/UNITY.md) que requiera tu proyecto.

En **Android SDK → Configurar**, Luchtar consulta el catálogo de Google y propone por separado la última API estable y la última versión estable de Build-tools. Pulsa Intro en cada campo para aceptar la propuesta o edita la versión. Si falta una propuesta, completa el campo manualmente o pulsa Esc para cancelar. Revisa los paquetes antes de confirmar y acepta las licencias en `sdkmanager`. Puedes volver a **Configurar** para añadir otras versiones.

Usa una cuenta dedicada y comprueba el destino y el permiso sobre cada recurso. Introduce credenciales solo en el flujo del proveedor o en el campo oculto indicado.

- En **Git y GitHub**, autoriza GitHub CLI en el navegador. El autor de los commits se configura por separado.
- En **Infisical**, usa Universal Auth para agentes y selecciona la sesión personal solo cuando corresponda.
- **Codex** es una CLI opcional. Autoriza la configuración autónoma solo si aceptas que actúe sin confirmación con todo el acceso del usuario WSL, incluidas sus sesiones.

Si se necesitan paquetes de Ubuntu, revisa el destino y los paquetes en el diálogo de Windows. Haz clic en **Confirmar** o **Cancelar**. Al volver a la integración, elige **Configurar** para continuar. Nunca escribas una contraseña administrativa en la TUI.

## Conectar con ChatGPT

Este paso es opcional. Necesitas ChatGPT web con permiso para añadir y usar servidores MCP personalizados, una organización de OpenAI Platform, un entorno WorkOS con AuthKit y Connect y salida HTTPS desde WSL. Comprueba las restricciones del workspace, incluido Lockdown, con su administrador. El propietario de la organización de Platform o su administrador de roles concede los permisos del túnel por separado.

### 1. Crear el túnel

1. En [Platform → Tunnels](https://platform.openai.com/settings/organization/tunnels), crea o elige un túnel para Luchtar y asócialo al workspace de ChatGPT. Reutiliza ese mismo túnel para todos los proyectos. Para crear o editar necesitas **Tunnels Read + Manage**. Guarda su ID y la URL MCP exacta `https://api.openai.com/v1/mcp/ID_DEL_TUNEL`, sin barra final.
2. En [API keys](https://platform.openai.com/settings/organization/api-keys) crea una clave de ejecución **Restricted** con **Tunnels Read + Use**. El titular y quien selecciona el túnel al crear el complemento necesitan ese permiso de uso. Reserva la clave para el campo oculto de la TUI. Nunca la envíes al chat.

### 2. Preparar WorkOS

1. En [WorkOS Dashboard](https://dashboard.workos.com/) crea o selecciona el entorno dedicado. Habilita el inicio de sesión alojado de AuthKit y copia su dominio, por ejemplo `https://ejemplo.authkit.app`, sin barra final. En **Users** crea o invita un usuario dedicado, comprueba que puede iniciar sesión y copia su ID `user_…`.
2. En **Connect → Configuration** activa **Client ID Metadata Document (CIMD)**. Registra como **Resource Indicator** la URL MCP exacta del túnel. Si restringes clientes, permite `https://chatgpt.com/oauth/client.json`. ChatGPT publica ahí su redirección. Usa OAuth sin crear un callback manual ni un secreto estático. Bridge exige `openid` y admite `profile`, `email` y `offline_access`. No necesitas una clave administrativa de WorkOS.

### 3. Preparar Local Bridge

En la TUI abre **Integraciones → Local Bridge → Configurar**. Revisa el SHA y acepta instalar el runtime verificado si falta. Sigue el asistente de HTTPS local y autoriza la preparación del cliente oficial del túnel.

| Campo | Qué introducir |
|---|---|
| Dominio AuthKit | El dominio HTTPS alojado de WorkOS |
| URL MCP del complemento | La misma URL registrada como Resource Indicator |
| ID de usuario WorkOS (oculto) | El ID de Users, distinto del correo y la organización |
| Clave runtime de OpenAI (oculta) | La clave restringida del túnel |

Abre el túnel de la lista. Elige **Conceder permiso** solo si aceptas dar a esa identidad acceso a un terminal con los archivos, la red y las sesiones del usuario WSL. Pulsa **Iniciar** y usa **Verificar** para consultar el cliente y HTTPS local. El túnel inicia conexiones salientes. No abras puertos entrantes. El servicio activo todavía no acredita una conexión autenticada.

### 4. Autorizar el complemento y probarlo

1. En [Plugins de ChatGPT](https://chatgpt.com/plugins) pulsa **+ → Add custom MCP server**. Ponle un nombre, selecciona **Connection → Tunnel** y el túnel asociado. Elige **OAuth** con **CIMD**. Si se pide emisor, introduce el dominio AuthKit. Revisa la advertencia, acepta si corresponde y pulsa **Create as a plugin**. Instálalo en el workspace autorizado y completa el inicio de sesión y el consentimiento de WorkOS con el usuario dedicado.
2. Selecciónalo con `@` en una conversación. Pide consultar `health` y confirma la revisión y el estado. En Local Bridge la última conexión del servicio se actualiza automáticamente. Pide `methodology_context()` sin argumentos. Comprueba que recibes solo `PROJECT_OS.md`, `complete=true` y el SHA de `health`. Si el estado es limitado, resuelve el diagnóstico antes de enviar trabajo.
3. Prueba un Job sin efectos externos. En un alta nueva puedes pedir lo siguiente, ajustando primero la carpeta si tu usuario es otro.

   > Autorizo un único Job de prueba en `/home/projectos`. Usa `submit_terminal_job` con `command: ["pwd"]` y una `request_key` nueva. Consulta `get_job_status` y `get_job_evidence`. Indica el ID, la salida, el código de salida y la limpieza.

   En **Job Monitor** busca el mismo ID. Espera la carpeta elegida, código 0 y limpieza confirmada.

### Conectar otras cuentas al mismo Bridge

Cada cuenta puede usar su propio túnel y complemento. Todas las conexiones autorizadas comparten el mismo usuario WorkOS, terminal, sesiones locales, cola, historial y evidencias. Usa esta opción solo cuando las cuentas deban tener el mismo acceso.

1. En la cuenta adicional repite el paso 1. En el mismo entorno WorkOS añade la nueva URL MCP como **Resource Indicator** y conserva la anterior.
2. Cuando terminen los Jobs y el mantenimiento, selecciona **Integraciones → Local Bridge → Agregar túnel**. Si el servicio está activo se te pedirá detenerlo, conservando los permisos. Esto cierra todos los túneles hasta que vuelvas a iniciarlos, incluso si cancelas el alta después de la parada. Introduce la nueva URL y su clave restringida en el campo oculto.
3. Abre el nuevo túnel y elige **Conceder permiso**. Usa **Iniciar** para ese túnel o vuelve a la lista y elige **Iniciar todos**. En cada cuenta completa el paso 4 con su propio túnel y el mismo usuario WorkOS. Comprueba `health` desde cada chat.
4. Para probar el uso simultáneo, solicita dos Jobs en carpetas independientes con distintas `request_key`. Consulta ambos en **Job Monitor**. Las [reglas de la cola](local-bridge/README.md#admisión-y-limpieza) se aplican al conjunto.

Abre un túnel de la lista para ver sus acciones, incluso si solo hay uno. La lista y la ficha reaccionan a cambios del cliente y sus permisos. Se comprueba periódicamente el servicio por si cambia sin emitir un evento. Puedes pulsar **F5** para consultar de inmediato.

- **Iniciar** arranca el cliente elegido. Si el servicio está apagado se inicia con ese cliente. **Detener** cierra el cliente y conserva el permiso. El Bridge sigue ejecutando los Jobs admitidos.
- **Conceder permiso** y **Quitar permiso** controlan el acceso de Browser. Quitar el permiso bloquea solicitudes nuevas y conserva el cliente y los Jobs admitidos.
- **Verificar** consulta el estado actual, el permiso y, si el cliente está en ejecución, los metadatos HTTPS de su recurso. **Diagnóstico del túnel** añade indicaciones para ese resultado y muestra por separado los últimos fallos observados del servicio compartido. La última conexión del servicio puede proceder de cualquiera de las cuentas.
- En **Opciones avanzadas** del túnel puedes asignar un nombre local, renovar la clave o eliminar el túnel. Para los dos últimos cambios se aplica la misma parada que al agregar. Eliminar borra la clave, el permiso y el estado local del cliente. Las claves y autorizaciones externas se gestionan en sus proveedores.

Con varios túneles, **Verificar todos** y **Diagnóstico de todos los túneles** muestran cada resultado por separado. **Iniciar todos** aparece cuando todos están detenidos y **Detener todos** cuando todos están en ejecución. **Conceder permiso a todos** aparece si ninguno tiene permiso y **Quitar permiso a todos** si todos lo tienen. Estas dos condiciones se evalúan por separado. Para un cambio colectivo revisa la lista exacta antes de confirmar.

En **Opciones avanzadas** de la lista, un servicio activo ofrece **Detener servicio y conservar permisos**. Si está detenido o falló, aparece **Iniciar servicio** con la selección y los permisos guardados. Ambas acciones requieren una cola vacía y limpieza confirmada. Ante un fallo revisa primero el diagnóstico. También puedes elegir **Iniciar** en una ficha o **Iniciar todos** desde la lista.

[Guía del túnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) · [Permisos](https://github.com/openai/tunnel-client/blob/master/docs/permissions.md) · [AuthKit MCP](https://workos.com/docs/authkit/mcp) · [Complementos privados](https://developers.openai.com/api/docs/guides/custom-mcp-server)

## Trabajo cotidiano

Guarda el código en el sistema de archivos Linux. En **Proyectos** administras la memoria de los agentes. Puedes trabajar en cualquier carpeta sin darla de alta. Indica al agente el resultado, la carpeta o repositorio y los efectos autorizados. Puedes pedir un prototipo local, compilar y probar un proyecto o preparar un PR con evidencia. [Project OS](PROJECT_OS.md) organiza el trabajo desde las reglas de cada repositorio hasta la revisión.

- Para retomar una decisión, consulta la [memoria del proyecto](docs/PRODUCT.md#memoria-compartida). En **Proyectos → Crear proyecto** marca uno o varios repositorios detectados o ingresa una ruta. **Guardar proyecto** activa una sola memoria para todos los miembros. Configura la referencia una sola vez en las instrucciones privadas del proyecto de ChatGPT. Todos tus proyectos pueden usar el mismo Bridge y túnel.
- Sigue hasta siete Jobs simultáneos en **Job Monitor**. Usa **Filtrar por proyecto** para ver juntos los Jobs de todos sus repositorios. La misma clave y entrada recuperan el Job original. Para cancelar usa `cancel_job`. Ante una interrupción pide `reconcile_job` y comprueba la limpieza y los efectos remotos antes de reintentar.
- Para conservar un archivo pide registrarlo como artefacto. Verifica el tamaño y SHA-256 de la descarga. Un Job exitoso por sí solo no acredita entrega.
- Al salir de la TUI abierta desde Windows con `luchtar`, la sesión de WSL sigue abierta mientras se ejecuta Local Bridge o su mantenimiento. Puedes cerrar PowerShell y volver a abrir la TUI con `luchtar`. Cerrar la interfaz **mantiene el acceso autorizado**. Terminar la distribución, apagar WSL o reiniciar Windows interrumpe la sesión. Luchtar no activa el inicio automático.
- Antes de desconectar o reemplazar herramientas revisa los Jobs. En una emergencia, **Opciones avanzadas → Detener servicio y retirar acceso** revoca todos los permisos locales de Browser y detiene Bridge. Puede interrumpir tareas y conserva el historial. Revoca por separado las autorizaciones de WorkOS y los proveedores cuando corresponda.

## Si algo falla

| Síntoma | Siguiente paso |
|---|---|
| Alta o actualización interrumpida | Reabre con `luchtar`. Si ofrece restaurar la versión anterior, revisa el intento antes de consentir. Si falla la sesión o la interfaz, usa `luchtar -Reparar`. Si la sesión funciona, solo se comprueba la interfaz instalada. Si no abre, revisa el plan de preparación antes de consentir. Conserva el ID de mantenimiento y los respaldos. |
| Herramienta ausente o sin acceso | Consulta **Entorno y diagnóstico** y **Verificar** en la integración. Distingue ruta, sesión y permiso del recurso. |
| Complemento ausente o túnel desconectado | Comprueba instalación, workspace, asociación, salida HTTPS y **Local Bridge → túnel → Verificar**. Si falla TLS revisa CA, vigencia y auditoría. Mantén la validación activa. |
| 403 en Platform | Para gestionar revisa **Read + Manage**. Para seleccionar o ejecutar revisa **Read + Use**, también en la clave runtime. |
| 401 en MCP | Revisa consentimiento, usuario, emisor, cliente, expiración y audiencia exacta. Reautoriza y prueba `health`. |
| 403 en MCP con token válido | Verifica el cliente y el permiso Browser del túnel. Si corresponde, usa **Conceder permiso**. Iniciar el cliente conserva las revocaciones. |

Para incidencias persistentes consulta [recuperación y aceptación](local-bridge/WSL-VALIDATION.md). La aceptación física de la instalación limpia sigue pendiente.

## Desinstalar Luchtar

Desconecta Local Bridge si lo usas, guarda tus proyectos y sigue la [desinstalación del entorno dedicado](local-bridge/WSL-VALIDATION.md#desinstalar-luchtar). No elimines una distribución con datos que quieras conservar.

## Referencias

[Contratos y CLI técnica](docs/PRODUCT.md) · [MCP y artefactos](local-bridge/README.md) · [Seguridad del entorno](local-bridge/SECURITY.md) · [Privacidad](local-bridge/SECURITY.md#privacidad) · [Despliegue web](local-bridge/WEB-DEPLOYMENT.md)

[Contribuir](CONTRIBUTING.md) · [Conducta](CODE_OF_CONDUCT.md) · [Gobernanza](GOVERNANCE.md) · [Soporte](SUPPORT.md) · [Reporte privado de vulnerabilidades](SECURITY.md)

[Apache-2.0](LICENSE) · [Avisos](NOTICE) · [Componentes de terceros](THIRD_PARTY_NOTICES.md) · [Marca](TRADEMARKS.md). La licencia del software permite uso comercial y no concede derechos sobre la marca.
