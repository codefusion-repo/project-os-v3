# Luchtar by CodeFusion

**La capa de ingeniería de código abierto para ChatGPT.**

Luchtar reúne herramientas para preparar y operar tu propio entorno de ingeniería de software. Combina una TUI administrativa, Local Bridge MCP autenticado, herramientas nativas, preparación guiada de WSL2 y **Project OS**, su metodología versionada de ingeniería. No es otro agente ni sustituye a ChatGPT o Codex. Los agentes trabajan con la autorización y los permisos reales del operador.

Proyecto independiente de [CodeFusion](https://github.com/codefusion-repo), sin patrocinio ni aval de OpenAI. [Sitio oficial](https://luchtar.codefusion.cl/es/) · [Apache-2.0](LICENSE) · [Identidad y marca](TRADEMARKS.md).

```mermaid
flowchart TB
    L["LUCHTAR<br/>by CodeFusion"]
    subgraph P["Componentes de Luchtar"]
        direction TB
        M["Project OS<br/>Metodología de ingeniería"]
        B["Local Bridge MCP<br/>Conexión y ejecución desde ChatGPT"]
        T["Administrative TUI<br/>Configuración y administración"]
        N["Native Tools<br/>Herramientas e integraciones"]
        W["WSL2 Setup Guide<br/>Preparación del entorno de desarrollo"]
        M ~~~ B ~~~ T ~~~ N ~~~ W
    end
    L --> P
    classDef item fill:#1B2430,color:#F3F5F7,stroke:#39D0FF,stroke-width:1px
    classDef method fill:#1B2430,color:#C8F169,stroke:#C8F169,stroke-width:2px
    classDef brand fill:#0C0F14,color:#F3F5F7,stroke:#39D0FF,stroke-width:2px
    class B,T,N,W item
    class M method
    class L brand
```

El diagrama es conceptual; no representa dependencias de runtime. Configura solo las capacidades que necesites. Bridge ofrece ejecución autenticada, hasta siete Jobs compatibles en paralelo, monitorización y evidencia privada. GitHub Connector permite trabajar remotamente sin Bridge. Project OS vincula las tareas versionadas con issues, PRs, pruebas y revisiones; también permite prototipos locales. Los servicios mantienen sus propios permisos, requisitos, límites y costes.

## Estado del proyecto

La arquitectura de producción anterior cuenta con [aceptación operativa C01–C10](https://github.com/codefusion-repo/project-os-v3/issues/117#issuecomment-7455433897). Los ciclos reales de preview, publicación y restauración de Vercel, Cloudflare, Netlify y Firebase Hosting cuentan con [aceptación operativa](https://github.com/codefusion-repo/project-os-v3/issues/80#issuecomment-7457008764). El desarrollo continúa en GitHub. La aceptación física limpia de las mejoras recientes sigue pendiente. El canal vigente es main protegido. Consulta el [contrato de producto](docs/PRODUCT.md). No se garantiza estabilidad de todas las integraciones ni soporte comercial. El entorno de producción utiliza WSL2 dedicado; no se requiere acceso a cuentas ni proyectos privados de CodeFusion.

## Instalar y actualizar

### 1. Preparar Windows y WSL2

Necesitas Windows con virtualización y WSL2 disponibles, conexión HTTPS al origen oficial y una PowerShell de 64 bits compatible (Windows PowerShell 5.1 o PowerShell 7, FullLanguage). Para una distribución nueva, Luchtar requiere WSL 2.4.10 o posterior y Ubuntu 24.04 LTS. El instalador puede habilitar WSL con consentimiento; no necesitas una Ubuntu previamente creada. Usa exclusivamente una distribución dedicada y de confianza. No necesitas un clon manual, otra cuenta administrativa en Linux ni Git en Windows.

En PowerShell consulta:

```powershell
$PSVersionTable.PSVersion
[Environment]::Is64BitProcess
$ExecutionContext.SessionState.LanguageMode
Get-ExecutionPolicy -List
wsl --version
wsl --list --verbose
```

Si WSL aún no está instalado, su consulta puede fallar; el paso siguiente ofrece su habilitación. Si la política no permite el script oficial sin firmar, detente; no uses Bypass ni retires restricciones. Antes de aceptar cambios globales de WSL guarda el trabajo de todas las distribuciones.

### 2. Registrar el comando una vez

Desde Windows, guarda [luchtar-install.ps1 del main oficial](https://raw.githubusercontent.com/codefusion-repo/project-os-v3/main/luchtar-install.ps1) con ese nombre en una carpeta privada nueva. Antes de ejecutar, abre el [repositorio oficial](https://github.com/codefusion-repo/project-os-v3) en GitHub, selecciona main y abre el commit actual de esa rama. Copia su SHA completo; desde ese commit abre `luchtar-install.ps1` y guarda su **Raw** por HTTPS como `luchtar-install-verificado.ps1` en la misma carpeta. Usa PowerShell 7 o Windows PowerShell 5.1 de 64 bits en esa carpeta. No necesitas Git ni Bridge.

```powershell
Get-FileHash -Algorithm SHA256 -Path .\luchtar-install.ps1, .\luchtar-install-verificado.ps1
```

Comprueba que ambas huellas sean idénticas y que Raw corresponda al SHA de main que acabas de verificar. Si difieren o no puedes verificar el origen, detente sin ejecutar ninguno de los archivos. Respeta la política de scripts y la [frontera de confianza de Windows](local-bridge/SECURITY.md#consola-de-administración).

Ejecuta `.\luchtar-install.ps1` y acepta el registro. Se coteja el archivo con el SHA actual de main y se agrega la carpeta privada al PATH de tu usuario. En otra sesión, comprueba con `Get-Command luchtar -All` que solo aparece `%LOCALAPPDATA%\Luchtar\luchtar.ps1`. Si Windows aún conserva el PATH anterior, vuelve a iniciar sesión. Ante una colisión o bloqueo de política, detente y revisa el origen.

### 3. Instalar y volver a abrir

En PowerShell ejecuta **`luchtar`**.

- Si falta WSL, acepta su habilitación en Windows. Si exige reiniciar, guarda tu trabajo y repite `luchtar` después.
- La primera vez, pulsa Intro para crear o reutilizar **Luchtar**. Para usar otra Ubuntu 24.04 LTS WSL2 dedicada y de confianza, escribe su nombre exacto. También puedes elegirla con `luchtar "Mi Ubuntu"`. Se recuerda el destino tras validar la sesión. Si desaparece, revisa el nombre antes de elegir otro.
- Revisa la propuesta global de WSL2 antes de autorizar: para un archivo nuevo se reserva aproximadamente la mitad de RAM/CPU y swap de un cuarto de RAM con máximo 8 GiB; el modo de red compatible conserva firewall activo. Un archivo compatible no se reescribe. Si hay ambigüedad o falta consentimiento, detente. [Detalle técnico y pruebas](local-bridge/WSL-VALIDATION.md#aprovisionar-y-repetir). Guarda el trabajo antes de permitir que se termine el destino. Windows usa root durante la preparación. El alta nueva crea solo `projectos`, sin sudo. Si Ubuntu pide crear una cuenta interactiva, cancela y revisa la inicialización.
- Tras instalar se abre la TUI. En adelante, `luchtar` abre la misma interfaz sin pedir una contraseña administrativa.

Comprueba desde Windows (sustituye Luchtar por el nombre real elegido y, en la última orden, usa el home que devuelve la tercera):

```powershell
wsl --list --verbose
wsl -d Luchtar --exec id
wsl -d Luchtar --exec printenv HOME
wsl -d Luchtar --exec git -C /home/projectos/.local/share/luchtar rev-parse refs/project-os/installed-v1
```

La distribución debe ser WSL2, el usuario operativo no root y la última orden debe devolver el SHA instalado. Consulta el [CI del repositorio canónico](https://github.com/codefusion-repo/project-os-v3/actions) para el push de ese SHA en main y su receipt de mantenimiento. La instalación coteja el SHA, los cuatro checks y el digest del wheel antes de publicar; no instala un candidato sin evidencia. Si no se puede verificar la revisión, conserva la instalación y diagnostica. En una instalación existente el launcher y los subcomandos de Linux conservan el nombre técnico histórico `project-os-v3`; no es un segundo instalador. Las entradas Windows y Linux tienen responsabilidades distintas.

Comprueba en **Entorno y diagnóstico** el sistema WSL, las herramientas y la seguridad. El preparador usa systemd, usuario dedicado sin sudo ni accesos equivalentes, y configura automount e interoperabilidad según la política del entorno. Verifica tras el reinicio con `ps -p 1 -o comm=` que PID 1 es systemd y con `systemctl --user is-system-running` que el gestor de usuario está disponible (investiga cualquier estado distinto de running antes de continuar). Comprueba que no hay montajes de unidades Windows ni PATH/interop Windows no autorizados. No debilites el aislamiento para resolver un fallo; consulta [seguridad](local-bridge/SECURITY.md) y los procedimientos de recuperación.

### 4. Configurar herramientas opcionales

En **Integraciones**, selecciona la herramienta y **Configurar**; acepta la preparación si falta alguna herramienta. Si hacen falta paquetes de Ubuntu, revisa el destino y los paquetes en la ventana de Windows y haz clic en **Confirmar** o **Cancelar**. Volverás automáticamente a la integración. Elige **Configurar** para continuar o reintentar. Si falta Git, se ofrece repararlo antes de abrir el menú. Nunca escribas una contraseña de administración en la TUI. Comprueba los Jobs antes de salir.

En el menú de la herramienta, **Consultar versiones** permite consultar la versión instalada y la candidata oficial. Instala o actualiza únicamente la herramienta seleccionada, con consentimiento, sin volver a autenticar por rutina. Las consultas no instalan; si falta integridad o compatibilidad, se conserva lo existente. Para APT, refresca índices por separado y confirma la candidata exacta en Windows. Detén Bridge y cierra operaciones locales antes de reemplazar herramientas. Consulta los [canales, integridad y recuperación](local-bridge/WSL-VALIDATION.md#versiones-de-proveedores).

En **Integraciones → Codex → Configurar**, autoriza la ejecución autónoma solo en el WSL dedicado. La CLI podrá actuar sin pedir aprobación con todo el acceso del usuario operativo. La TUI ofrece añadir los valores predeterminados a `config.toml` antes del login opcional. [Configuración y comprobación por Job](local-bridge/WSL-VALIDATION.md#configuración-y-recuperación-de-sesiones-nativas)

La TUI permite preparar herramientas sin registrar proyectos. Cada proveedor mantiene su cuenta operativa, sus permisos y su sesión. Instalar, autenticar y comprobar acceso al recurso son acciones distintas. En Git y GitHub, configura la cuenta y autor Git por separado; en Infisical, elige Universal Auth para agentes cuando lo necesites, no confundirlo con SSO del usuario. Consulta las [sesiones nativas y recuperación](local-bridge/WSL-VALIDATION.md#configuración-y-recuperación-de-sesiones-nativas) y [SDKs](local-bridge/WSL-VALIDATION.md#herramientas-y-sdks) para operaciones avanzadas.

## Conectar con ChatGPT

Local Bridge es opcional. Si solo vas a trabajar remotamente con GitHub Connector, no necesitas preparar WorkOS ni el túnel. Para ejecución local, el recorrido siguiente usa el complemento MCP privado de ChatGPT, un túnel oficial y OAuth de WorkOS. No se publica un servidor abierto a Internet. Consulta los requisitos del proveedor: [Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels), [MCP privado en ChatGPT](https://developers.openai.com/api/docs/guides/custom-mcp-server) y [AuthKit MCP](https://workos.com/docs/authkit/mcp), contrastados el 13-12-2026. Los nombres de pantalla y la disponibilidad pueden variar por cuenta y política; si no dispones de un control, no eludas la restricción. El ejemplo describe el flujo implementado, no un alta real ejecutada para tu cuenta. Antes de crear el túnel, verifica en ChatGPT web que puedes añadir y usar servidores MCP personalizados en el workspace de destino. Si está administrado, solicita al administrador esos permisos y comprueba restricciones de seguridad, incluido Lockdown. Por separado, el propietario de la organización de Platform o su administrador RBAC debe conceder los permisos del túnel que correspondan a cada operador.

### 5. Crear el túnel privado y la identidad OAuth

1. En [OpenAI Platform, configuración de túneles](https://platform.openai.com/settings/organization/tunnels), utiliza una organización autorizada. Crea o reutiliza un túnel dedicado con permisos Tunnels Read + Manage para el operador que lo administra. Asócialo al workspace de ChatGPT que usará el complemento. Copia el ID real del túnel y su URL MCP exacta; Luchtar admite la forma `https://api.openai.com/v1/mcp/ID_DEL_TUNEL`, sin barra final. El recurso no es la dirección privada `127.0.0.1` ni un endpoint arbitrario. Para ejecutar el cliente o seleccionar el túnel al crear el complemento, el titular de la clave runtime y el creador del complemento necesitan Tunnels Read + Use; Read + Manage por sí solo no basta. Si el túnel no aparece, comprueba asociación y permisos.
2. En [Runtime API keys de Platform](https://platform.openai.com/settings/organization/api-keys), prepara una clave runtime de tipo Restricted con Tunnels Read + Use, bajo una identidad autorizada. Consulta la [guía oficial de permisos](https://github.com/openai/tunnel-client/blob/master/docs/permissions.md). Resérvala para el campo oculto de Luchtar; no la pongas en comandos, Git, archivos de ejemplo o conversaciones. No uses una clave con administración de túneles para ejecutar el cliente.
3. En [WorkOS Dashboard](https://dashboard.workos.com/) crea o selecciona el proyecto y entorno AuthKit dedicado. Habilita AuthKit con el flujo de inicio de sesión de usuario alojado. Copia el dominio HTTPS asignado por AuthKit, de la forma `https://ejemplo.authkit.app`, sin barra final. Luchtar no admite aquí un emisor personalizado arbitrario. En Users, crea o invita una cuenta dedicada que puedas autenticar con el mecanismo elegido en WorkOS; copia su ID `user_...`, no el email ni el ID de organización.
4. En Connect → Configuration, activa Client ID Metadata Document (CIMD). Añade el Resource Indicator exactamente igual a la URL MCP del paso 1. No uses wildcards ni el client ID por defecto del entorno como audiencia. Si restringes clientes, admite `https://chatgpt.com/oauth/client.json`, que es el cliente estable que verifica Luchtar. La negociación usa el redirect publicado por el CIMD de ChatGPT; no registres un callback inventado ni crees un cliente estático/secret innecesario. El servidor exige `openid` y admite los scopes OIDC `profile`, `email` y `offline_access` según la negociación. La renovación depende del consentimiento y del proveedor.

| Dato del proveedor | Entrada local de Luchtar |
|---|---|
| Dominio AuthKit alojado | Dominio AuthKit |
| URL MCP exacta del túnel asociado | URL MCP del complemento |
| ID WorkOS de usuario dedicado | ID de usuario WorkOS (oculto) |
| Clave runtime de OpenAI, Read + Use | Clave runtime de OpenAI del túnel (oculta) |

No se requiere una API key administrativa de WorkOS. No copies tokens de acceso, refresh tokens ni secretos del cliente OAuth de ChatGPT: el consentimiento se realiza en el proveedor.

### 6. Preparar y conectar Local Bridge

1. Abre `luchtar` desde Windows. En **Integraciones → Local Bridge → Configurar**, revisa el SHA propuesto y acepta instalar el runtime verificado si falta. La TUI verifica el wheel acreditado y crea `~/.local/share/luchtar/local-bridge/.venv`. No cambia cuentas ni proveedores opcionales.
2. Introduce los cuatro datos de la tabla cuando los solicite el asistente. El cliente oficial tunnel-client se prepara con la integridad de la release y tu consentimiento. La instancia privada queda en `~/.project-os-bridge`. El asistente genera su CA y certificado de loopback, y guarda la configuración y la clave del túnel de forma privada. Preparar no significa que el servicio ya esté iniciado o autorizado.
3. Elige **Reconectar** y revisa el alcance: terminal remoto para la identidad WorkOS configurada, con los permisos del usuario WSL. La reconexión respeta quiescencia, Jobs y mantenimiento; si queda una barrera o una limpieza pendiente, consulta estado y recupera primero. Verifica en **Actualizar estado** o **Verificar** la unidad, la red y el diagnóstico. El cliente del túnel requiere HTTPS saliente; no abras un puerto inbound en Windows ni expongas el servidor local. El supervisor comprueba metadata y TLS con su CA dedicada antes de iniciar el túnel. Servicio activo y conexión autenticada son comprobaciones diferentes.
4. En [ChatGPT Plugins](https://chatgpt.com/plugins), en la web y en el workspace autorizado, usa el botón de añadir y **Add custom MCP server**. Indica un nombre identificable (por ejemplo Local Bridge de Luchtar). En Connection selecciona Tunnel y el túnel del paso 1, o introduce su ID válido. Elige OAuth con CIMD, no autenticación anónima ni credenciales estáticas. Si solicita el emisor, usa el dominio AuthKit exacto. Lee la advertencia de riesgo; crea el complemento privado únicamente si aceptas el alcance. Instálalo en el workspace y completa la autorización nativa de WorkOS con el usuario dedicado del paso 3. No confundas el permiso de túnel con la autorización OAuth del MCP.
5. En una conversación Browser selecciona el complemento instalado (por ejemplo con `@`). Pide consultar `health` mediante ese Bridge. Comprueba que devuelve la revisión efectiva y el estado, y que **Actualizar estado** refleja evidencia autenticada para la invocación actual. Pide `methodology_context` para el workflow pertinente, con las skills y templates correspondientes: exige `complete=true`, SHA aplicable y blobs verificables; si no se confirma, no autorices mutaciones metodológicas. Un 401 sin token es esperado; un token válido con acceso local retirado recibe 403. No confundas el health de transporte con la autorización de una acción concreta.

### 7. Primer uso y trabajo cotidiano

Para probar el canal sin efectos externos, autoriza un Job que ejecute `pwd` en el home operativo existente, con un cwd absoluto confirmado por ti (por ejemplo `/home/projectos` si esa es tu cuenta). Solicita a Browser que use `submit_terminal_job` con `"command": ["pwd"]` (argv) y una `request_key` única; después `get_job_status` y `get_job_evidence`. Confirma ID, ruta, salida, exit code 0 y limpieza en Job Monitor. No uses una carpeta ni una identidad deducida de un ejemplo sin comprobarla. Repetir la misma clave con la misma entrada recupera ese Job; una operación nueva requiere otra clave y autorización.

El Bridge ejecuta, no decide arquitectura. Browser coordina el encargo, puede usar GitHub directamente o terminal y, cuando convenga, Codex CLI opcional. Verifica identidad, alcance y revisión antes de actuar. Para entregar un artefacto registra el archivo exacto y compara los bytes/digest al recibirlo; un exit code no acredita una entrega o un efecto remoto. **Proyectos** es una lista privada opcional, no concede permisos. Consulta [contrato MCP, Jobs, evidencia, artefactos e integraciones](local-bridge/README.md) y [despliegues web](local-bridge/WEB-DEPLOYMENT.md) para uso avanzado.

Si necesitas cancelar, solicita `cancel_job` y observa estado y limpieza; si hay interrupción, `reconcile_job` vuelve a comprobar y registra la evidencia de limpieza local sin repetir el comando. Comprueba efectos remotos por su canal nativo antes de reintentar. Si Bridge se desconecta, conserva su Job y refs; el Connector permite continuar únicamente operaciones remotas compatibles.

## Usar la metodología

Lee [PROJECT_OS.md](PROJECT_OS.md) y [AGENTS.md](AGENTS.md). En repositorios adoptados conserva las reglas técnicas y referencia la instalación central vigente. Browser puede recuperar la metodología mediante `methodology_context` cuando Bridge está disponible. También puedes leer Markdown directamente o preparar un prompt privado con la CLI.

```sh
project-os-v3 --list
project-os-v3 --repo owner/repo --workflow implement --locator 42
```

La intención y la autorización de la superficie delimitan efectos. Para trabajo versionado conserva issue, rama, PR, revisión y evidencia según el workflow. Un prototipo local descartable puede trabajarse y entregarse sin repositorio.

## Mantenimiento y recuperación

Usa **Actualización** en la TUI. Si se interrumpe el alta o una actualización, repite `luchtar`. Una actualización ya publicada se confirma localmente. Si no se puede acreditar el intento pendiente, puedes autorizar la restauración de la versión anterior. Toda publicación nueva exige main protegido, SHA exacto, CI de push y receipt vigente. Para [reparar el entorno de la UI instalada](local-bridge/WSL-VALIDATION.md#mantenimiento-y-recuperación) usa `luchtar -Reparar`.

La única distribución privada queda en `~/.local/share/luchtar` del usuario operativo.

Antes de reemplazar herramientas o reconectar, comprueba Jobs y operaciones locales. **Desconectar** retira el acceso Browser y detiene el servicio conservando datos; puede interrumpir Jobs, por lo que debes comprobar su limpieza. WorkOS administra la revocación y rotación de sus propias credenciales. Retirar la conexión no revoca automáticamente cuentas de otros proveedores.

Si no conecta, observa **Integraciones → Local Bridge → Verificar**, el estado de unidad y túnel, y la última evidencia autenticada. Revisa emisor, cliente, usuario, Resource Indicator y audiencia ante 401; un 403 de Platform o del cliente del túnel requiere comprobar permisos Read + Use y asociación antes de diagnosticar OAuth. Un 403 del MCP tras un token válido indica revocación local. El audit local registra códigos HTTP y categorías OAuth sin valores de claims. Si el TLS falla, verifica la CA y expiración con [tls-status](local-bridge/WSL-VALIDATION.md#mantenimiento-y-recuperación); no omitas la validación del certificado. Si cambia el token, confirma health tras el intervalo efectivo de expiración y contrasta eventos de WorkOS cuando existan; no infieras emisión/rotación solo por un health exitoso. Si falla PATH o la sesión, verifica la herramienta y el recurso por separado. Si hay receipt, mantenimiento o limpieza sin confirmar, conserva el ID, logs y respaldos; no repitas una escritura ambigua ni reinstales a ciegas. El [runbook de mantenimiento y recuperación](local-bridge/WSL-VALIDATION.md#mantenimiento-y-recuperación) contiene reparación local, retirada de intentos, rollback, recuperación de TLS y auditoría.

La aceptación física limpia del producto y una nueva release son operaciones independientes. Consulta las [pruebas de aceptación](local-bridge/WSL-VALIDATION.md#aceptación-integral-y-pruebas-de-recuperación) si eres responsable de validar una candidata.

## Desarrollo del kit

Usa la revisión central integrada, el workflow y las reglas del checkout. La aceptación operativa de producción se registra en GitHub. La configuración local y las credenciales permanecen privadas. [Producto](docs/PRODUCT.md) · [Contrato Bridge](local-bridge/README.md) · [Seguridad](local-bridge/SECURITY.md)

## Comunidad y licencia

- [Contribuir](CONTRIBUTING.md) · [Código de conducta](CODE_OF_CONDUCT.md) · [Gobernanza](GOVERNANCE.md).
- [Soporte](SUPPORT.md) · [Reporte privado de vulnerabilidades](SECURITY.md).
- [Apache-2.0](LICENSE) · [Avisos](NOTICE) · [Componentes de terceros](THIRD_PARTY_NOTICES.md) · [Marca](TRADEMARKS.md).

El software puede utilizarse, modificarse y distribuirse comercialmente según Apache-2.0. El nombre y la identidad oficial no se licencian como marca mediante Apache-2.0. Los servicios de terceros tienen sus propios términos.
