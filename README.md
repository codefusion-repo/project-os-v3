# Luchtar by CodeFusion

**Tu entorno de ingeniería para trabajar con ChatGPT.** Luchtar prepara Ubuntu en WSL2, reúne tus herramientas nativas en una interfaz de terminal (TUI) y permite ejecutar tareas autorizadas desde ChatGPT mediante Local Bridge MCP. **Project OS** es la metodología de Luchtar para planificar, implementar, probar y revisar con evidencia.

![Luchtar reúne cinco componentes independientes. Project OS aporta la metodología, Local Bridge conecta ChatGPT, la TUI administra el entorno, las herramientas nativas ejecutan el trabajo y la guía prepara WSL2.](docs/luchtar.svg)

[Proyecto independiente de CodeFusion](https://luchtar.codefusion.cl/es/), sin afiliación a OpenAI. El acceso depende de tu plan, permisos y configuración. Puedes usar la TUI sin ChatGPT o trabajar en GitHub mediante GitHub Connector sin conectar tu equipo.

## Instalar y actualizar

Necesitas Windows con virtualización y soporte WSL2, Internet por HTTPS y PowerShell de 64 bits (5.1 o 7, FullLanguage). Usa una sesión de Windows de confianza cuya política permita el script descargado sin firma. Si lo bloquea, detente y consulta al administrador. Conserva la política y la marca de descarga. No necesitas Git ni una Ubuntu previa.

### Registrar el comando una vez

1. Abre [main en el repositorio oficial](https://github.com/codefusion-repo/project-os-v3/tree/main) por HTTPS. Abre el último commit de **main**, copia su SHA completo (40 caracteres) y elige **Browse files**. Abre `luchtar-install.ps1` en esa revisión.
2. Elige **Raw**. Comprueba que la dirección sea `https://raw.githubusercontent.com/codefusion-repo/project-os-v3/SHA/luchtar-install.ps1` con ese SHA exacto. Guarda ese único archivo con su nombre original en una carpeta privada nueva. Ábrelo como texto, revisa el contenido frente al archivo de GitHub y déjalo sin editar. Si dudas del origen o hay diferencias, no lo ejecutes.
3. Abre PowerShell en esa carpeta y ejecuta `.\luchtar-install.ps1`. Comprueba el SHA mostrado y acepta con **s** el registro en tu PATH de usuario. El script coteja sus bytes con main y comprueba conflictos de nombre.
4. Antes del primer uso en tu consola habitual, `Get-Command luchtar -All` debe mostrar únicamente `%LOCALAPPDATA%\Luchtar\luchtar.ps1`. Si todavía no aparece, vuelve a iniciar sesión en Windows. Ante otra resolución, detente.

### Instalar y volver a abrir

En PowerShell usa siempre el mismo comando.

```powershell
luchtar
```

- **Primer inicio.** Si falta WSL, acepta su habilitación. Para crear la distribución se requiere WSL 2.4.10 o posterior. Pulsa Intro para crear o usar **Luchtar**, o escribe el nombre exacto de una Ubuntu 24.04 LTS dedicada y de confianza en WSL2. Se recordará la selección.
- **Preparación.** Guarda el trabajo de todas las distribuciones antes de aceptar cambios globales de recursos o red. Revisa el destino y autoriza la preparación administrativa. Si se exige reiniciar, hazlo y repite `luchtar`. Luchtar prepara systemd, Git y Python, desactiva el montaje automático y la integración con Windows y utiliza una cuenta operativa sin privilegios (`projectos` en un alta nueva). Si Ubuntu pide crear otra cuenta, cancela y revisa el alta.
- **Al abrir la TUI**, usa **Entorno y diagnóstico** para consultar el sistema, la seguridad y las herramientas. En **Actualización** consulta e instala revisiones verificadas de Luchtar. Si falta evidencia de la versión, conserva la instalación y espera a que se confirme.

### Configurar herramientas

En **Integraciones**, elige una herramienta y pulsa **Configurar**. Revisa la instalación propuesta, inicia sesión con una cuenta dedicada cuando corresponda y pulsa **Verificar**. Comprueba el permiso sobre el recurso concreto antes de usarlo. Solo configura lo que necesites.

- **Git y GitHub** permite autorizar GitHub CLI en el navegador y editar el autor de los commits por separado. Para mantenimiento de Bridge prepara también `gh` de sistema y su sesión.
- **Herramientas de compilación** prepara Node, Flutter, Java, Android y Gradle. Usa la versión que requiere tu proyecto. **Consultar versiones** en una integración permite comprobar su propia actualización.
- Para servicios cloud, selecciona la cuenta y el destino nativos. En Infisical usa Universal Auth para agentes y la sesión personal solo cuando corresponda. Introduce credenciales únicamente en el flujo del proveedor o el campo oculto indicado.
- **Codex es una CLI opcional**. Autoriza la configuración autónoma solo si aceptas que actúe sin confirmación con todo el acceso del usuario WSL, incluidas sus sesiones.

Si se necesitan paquetes de Ubuntu, revisa el destino y los paquetes en el diálogo de Windows. Haz clic en **Confirmar** o **Cancelar**. Al volver a la integración, elige **Configurar** para continuar. Nunca escribas una contraseña administrativa en la TUI.

## Conectar con ChatGPT

Este paso es opcional. Necesitas ChatGPT web con permiso para añadir y usar servidores MCP personalizados, una organización de OpenAI Platform, un entorno WorkOS con AuthKit y Connect y salida HTTPS desde WSL. Comprueba las restricciones del workspace, incluido Lockdown, con su administrador. El propietario de la organización de Platform o su administrador de roles concede los permisos del túnel por separado.

### 1. Crear el túnel

1. En [Platform → Tunnels](https://platform.openai.com/settings/organization/tunnels), crea o elige un túnel dedicado y asócialo al workspace de ChatGPT. Para crear o editar necesitas **Tunnels Read + Manage**. Guarda su ID y la URL MCP exacta `https://api.openai.com/v1/mcp/ID_DEL_TUNEL`, sin barra final.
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

Elige **Reconectar** solo si aceptas dar a esa identidad acceso a un terminal con los archivos, la red y las sesiones del usuario WSL. Usa **Verificar** para consultar el servicio y HTTPS local. El túnel inicia conexiones salientes. No abras puertos entrantes. El servicio activo todavía no acredita una conexión autenticada.

### 4. Autorizar el complemento y probarlo

1. En [Plugins de ChatGPT](https://chatgpt.com/plugins) pulsa **+ → Add custom MCP server**. Ponle un nombre, selecciona **Connection → Tunnel** y el túnel asociado. Elige **OAuth** con **CIMD**. Si se pide emisor, introduce el dominio AuthKit. Revisa la advertencia, acepta si corresponde y pulsa **Create as a plugin**. Instálalo en el workspace autorizado e completa el inicio de sesión y el consentimiento de WorkOS con el usuario dedicado.
2. Selecciónalo con `@` en una conversación. Pide consultar `health` y confirma la revisión y el estado. En Local Bridge pulsa **Actualizar estado** y comprueba la conexión de esa sesión. Pide `methodology_context` con el workflow, skills y templates pertinentes. Antes de modificar nada verifica `complete=true` y el SHA aplicable. Si el estado es limitado, resuelve el diagnóstico antes de enviar trabajo.
3. Prueba un Job sin efectos externos. En un alta nueva puedes pedir lo siguiente, ajustando primero la carpeta si tu usuario es otro.

   > Autorizo un único Job de prueba en `/home/projectos`. Usa `submit_terminal_job` con `command: ["pwd"]` y una `request_key` nueva. Consulta `get_job_status` y `get_job_evidence`. Indica el ID, la salida, el código de salida y la limpieza.

   En **Job Monitor** busca el mismo ID. Espera la carpeta elegida, código 0 y limpieza confirmada.

[Guía del túnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) · [Permisos](https://github.com/openai/tunnel-client/blob/master/docs/permissions.md) · [AuthKit MCP](https://workos.com/docs/authkit/mcp) · [Complementos privados](https://developers.openai.com/api/docs/guides/custom-mcp-server)

## Trabajo cotidiano

Guarda el código en el sistema de archivos Linux. **Proyectos** permite recordar carpetas sin conceder acceso. Indica al agente el resultado, la carpeta o repositorio y los efectos autorizados. Puedes pedir un prototipo local, compilar y probar un proyecto o preparar un PR con evidencia. [Project OS](PROJECT_OS.md) organiza el trabajo desde las reglas de cada repositorio hasta la revisión.

- Sigue hasta siete Jobs compatibles en **Job Monitor**. La misma clave y entrada recuperan el Job original. Para cancelar usa `cancel_job`. Ante una interrupción pide `reconcile_job` y comprueba la limpieza y los efectos remotos antes de reintentar.
- Para conservar un archivo pide registrarlo como artefacto. Verifica el tamaño y SHA-256 de la descarga. Un Job exitoso por sí solo no acredita entrega.
- Antes de salir o reemplazar herramientas revisa los Jobs. **Desconectar** retira acceso y detiene Bridge, puede interrumpir tareas y conserva el historial. Revoca por separado las autorizaciones de WorkOS y los proveedores cuando corresponda.

## Si algo falla

| Síntoma | Siguiente paso |
|---|---|
| Alta o actualización interrumpida | Reabre con `luchtar`. Si ofrece restaurar la versión anterior, revisa el intento antes de consentir. Para reparar solo la interfaz instalada usa `luchtar -Reparar`. Conserva el ID de mantenimiento y los respaldos. |
| Herramienta ausente o sin acceso | Consulta **Entorno y diagnóstico** y **Verificar** en la integración. Distingue ruta, sesión y permiso del recurso. |
| Complemento ausente o túnel desconectado | Comprueba instalación, workspace, asociación, salida HTTPS y **Local Bridge → Verificar**. Si falla TLS revisa CA, vigencia y auditoría. Mantén la validación activa. |
| 403 en Platform | Para gestionar revisa **Read + Manage**. Para seleccionar o ejecutar revisa **Read + Use**, también en la clave runtime. |
| 401 en MCP | Revisa consentimiento, usuario, emisor, cliente, expiración y audiencia exacta. Reautoriza y prueba `health`. |
| 403 en MCP con token válido | El acceso local está retirado. Comprueba Jobs y mantenimiento antes de autorizar **Reconectar**. |

Para incidencias persistentes consulta [recuperación y aceptación](local-bridge/WSL-VALIDATION.md). La aceptación física de la instalación limpia sigue pendiente.

## Referencias

[Contratos y CLI técnica](docs/PRODUCT.md) · [MCP y artefactos](local-bridge/README.md) · [Seguridad del entorno](local-bridge/SECURITY.md) · [Despliegue web](local-bridge/WEB-DEPLOYMENT.md)

[Contribuir](CONTRIBUTING.md) · [Conducta](CODE_OF_CONDUCT.md) · [Gobernanza](GOVERNANCE.md) · [Soporte](SUPPORT.md) · [Reporte privado de vulnerabilidades](SECURITY.md)

[Apache-2.0](LICENSE) · [Avisos](NOTICE) · [Componentes de terceros](THIRD_PARTY_NOTICES.md) · [Marca](TRADEMARKS.md). La licencia del software permite uso comercial y no concede derechos sobre la marca.
