# Luchtar by CodeFusion

**Desarrolla, prueba y compila en paralelo.** Luchtar prepara un entorno de Ubuntu en Windows con WSL2. Abre Codex CLI desde el menú o conecta ChatGPT para trabajar desde el navegador.

[Instalar](#instalar-y-actualizar) · [Configurar](#configuración-inicial) · [Probar](#primera-tarea) · [Ver ejemplos](https://luchtar.codefusion.cl/es/) · [Resolver un problema](#si-algo-falla)

## Qué puedes hacer

Desde la consola de Luchtar (TUI) conectas las herramientas de tus proyectos. Codex CLI y ChatGPT pueden usar esas herramientas, recuperar las mismas decisiones y elegir [guías oficiales](#guías-oficiales) para cada tarea. [Project OS](PROJECT_OS.md) es la metodología que siguen los agentes.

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
3. **Abre el menú.** Si se solicita un reinicio, vuelve a ejecutar `luchtar`. Elige [Codex CLI](#empezar-con-codex-cli) o [ChatGPT](#conectar-con-chatgpt).

Trabaja en el sistema de archivos de Linux. Por defecto, Ubuntu no monta automáticamente las unidades de Windows ni ejecuta sus programas directamente.

**Si eliges una distribución existente**, usa una cuenta sin privilegios administrativos. La nueva distribución usa `projectos`. Si el nombre está ocupado, elige uno libre o cancela. Sin distribuciones registradas, el plan incluye cerrar la máquina virtual de WSL. Si hay otras y vas a cambiar ajustes globales, guarda el trabajo y usa `wsl --shutdown` desde otra consola antes de confirmar. Si aparece el asistente de alta de Ubuntu, cancela y revisa la inicialización.

## Configuración inicial

Elige dónde quieres trabajar. Puedes cambiar de agente y conservar la [memoria del proyecto](#proyectos-y-memoria). Los datos que envíes a un modelo en la nube salen del equipo.

### Empezar con Codex CLI

En el menú principal, elige **Abrir Codex**. Selecciona la carpeta de tu proyecto o abre `~/MiProyecto` para empezar desde cero. Si falta la CLI, revisa la instalación propuesta e [inicia sesión](https://developers.openai.com/codex/cli/) cuando te lo pida.

Luchtar carga el adaptador Terminal Agent para que Codex consulte Project OS. Puedes pasar a tu [primera tarea](#primera-tarea) sin configurar Local Bridge, abrir WSL a mano ni editar `AGENTS.md`. Al salir de Codex vuelves al menú.

La sesión interactiva tiene acceso a Internet y puede escribir en el proyecto y en carpetas autorizadas de los proveedores. Para otras operaciones puede pedirte permiso. Abrirla no cambia los permisos de las delegaciones autónomas.

### Conectar con ChatGPT

Al conectar ChatGPT, permites que el agente use los archivos, Internet y las cuentas abiertas en el entorno aislado de Ubuntu que prepara Luchtar. El acceso continúa aunque cierres el menú. Puedes retirarlo desde **Integraciones → Local Bridge → Opciones avanzadas → Detener servicio y retirar acceso**.

<details>
<summary>Configurar Local Bridge y probar la conexión</summary>

Necesitas ChatGPT web con permiso para servidores MCP personalizados, una organización en OpenAI Platform, WorkOS con AuthKit y Connect, y salida HTTPS desde WSL. Si ya configuraste Local Bridge, pasa a [probar un Job](#probar-un-job-desde-chatgpt).

1. En [Platform → Tunnels](https://platform.openai.com/settings/organization/tunnels), asocia el túnel al espacio de ChatGPT. Para crearlo o editarlo necesitas **Tunnels Read + Manage**. Guarda la URL exacta `https://api.openai.com/v1/mcp/ID_DEL_TUNEL` sin barra final.
2. Crea una [clave restringida](https://platform.openai.com/settings/organization/api-keys) con **Tunnels Read + Use**. Quien selecciona o ejecuta el túnel también necesita ese permiso. Nunca envíes la clave al chat.
3. En [WorkOS](https://dashboard.workos.com/) habilita el inicio de sesión alojado de AuthKit. Invita a un usuario dedicado, comprueba el acceso y copia su ID de **Users**. En **Connect → Configuration** activa **CIMD** y registra la URL del túnel como **Resource Indicator**. Si restringes clientes, permite `https://chatgpt.com/oauth/client.json`.
4. En **Integraciones → Local Bridge → Configurar**, revisa la versión y prepara el servicio, HTTPS local y el cliente del túnel. Introduce el dominio HTTPS de AuthKit y la URL del túnel. Usa los campos ocultos para el ID de usuario y la clave. Si aceptas el acceso, elige **Conceder permiso → Iniciar → Verificar**. No abras puertos entrantes.
5. En [Plugins de ChatGPT](https://chatgpt.com/plugins) elige **+ → Add custom MCP server → Connection → Tunnel**. Selecciona el túnel y **OAuth con CIMD**. Si pide emisor, usa el dominio AuthKit. Pulsa **Create as a plugin**, instala el complemento, inicia sesión con WorkOS y [prueba la conexión](#probar-un-job-desde-chatgpt).

[Guía del túnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) · [Permisos](https://github.com/openai/tunnel-client/blob/master/docs/permissions.md) · [AuthKit MCP](https://workos.com/docs/authkit/mcp) · [Complementos privados](https://developers.openai.com/api/docs/guides/custom-mcp-server)

### Probar un Job desde ChatGPT

En ChatGPT, selecciona el complemento de Luchtar con `@`. Si usas otra cuenta de Ubuntu, cambia la carpeta del ejemplo.

> Ejecuta un único Job con `pwd` en `/home/projectos`. Devuélveme el identificador, la carpeta, el código de salida y el estado de limpieza. No modifiques archivos.

Abre el Job en **Job Monitor**. Si ya terminó, busca en **Ver historial**. En **stdout** debe aparecer la carpeta elegida. En **Resultado y eventos** comprueba el código `0` y la limpieza confirmada. Si falla, consulta **stderr**.

### Conectar otras cuentas al mismo Bridge

Todas comparten el usuario de WorkOS, el terminal, las sesiones, la cola y el historial. Para cada cuenta, usa un túnel propio y añade su URL a WorkOS sin quitar la anterior. Espera a que terminen los Jobs y el mantenimiento antes de elegir **Integraciones → Local Bridge → Agregar túnel**. La parada afecta a todos los túneles hasta que los reinicies. Repite la autorización y comprueba cada conexión por separado.

</details>

## Primera tarea

En Codex escribe en la terminal. En ChatGPT selecciona el complemento de Luchtar e indica la carpeta de Ubuntu en la que quieres trabajar. Prueba la misma petición en cualquiera de los dos.

> Aplica PROJECT_OS.md. Confirma la carpeta del proyecto y comprueba qué versiones de Git y Node.js están disponibles. Si falta algo, dime cómo prepararlo. No cambies archivos ni instales nada.

Comprueba que la carpeta coincida con la que elegiste. Cuando trabajes desde ChatGPT también puedes [consultar el resultado del Job](#job-monitor).

## Proyectos y memoria

Con la **memoria inteligente** puedes buscar decisiones por tema y recuperar notas relacionadas entre repositorios. Los agentes comparten lo que guardan en el proyecto. Cada conversación mantiene su propio historial.

En **Proyectos → Crear proyecto**, escribe un nombre y marca con Espacio uno o varios repositorios de GitHub. Si falta alguno, usa **Ingresar ruta de repositorio**. Elige **Guardar proyecto**. Después, sigue la opción que uses.

- **En Codex CLI**, abre uno de esos repositorios desde Luchtar. Codex reconoce el proyecto por su origen Git. La memoria funciona en Ubuntu sin Local Bridge.
- **En ChatGPT**, conecta Local Bridge y elige **Proyectos → tu proyecto → Mostrar referencia de Browser Chat**. Copia la [entrada de Browser Chat](adapters/browser-chat.md) en las instrucciones privadas del proyecto de ChatGPT y sustituye el JSON vacío por el bloque `project_ref` generado. Nunca lo pegues en el chat, en Git ni en informes.

Si ya usabas Codex, al configurar el Bridge puedes aceptar la copia del historial local. Se conserva el original. Si empezaste con ChatGPT, basta con abrir el repositorio registrado en Codex.

**Pruébalo con tu API y tu app.** En Codex, pide «Guarda que la API enviará las fechas en UTC para evitar errores de zona horaria». En ChatGPT, pregunta «¿Qué acordamos sobre las fechas y por qué?». También funciona en el sentido inverso.

**Editar repositorios** requiere volver a leer la memoria. **Desactivar memoria** conserva las notas. Al reactivarla, actualiza la referencia privada en ChatGPT.

## Integraciones y herramientas

Abre **Integraciones** para conectar una cuenta. En **Herramientas de compilación** puedes instalar o verificar los componentes de tu proyecto.

| Uso | Herramientas disponibles |
|---|---|
| Código y agentes | Git, GitHub CLI, Codex CLI, Local Bridge |
| Datos y servicios | Supabase, Firebase, Infisical, Sentry |
| Web y nube | Vercel, Cloudflare (Wrangler), Netlify, AWS CLI v2, OCI CLI, Google Cloud CLI |
| Archivos y correo | Google Drive, Resend |
| Desarrollo | Node.js / npm / npx, Flutter / Dart, Unity CLI |
| Android | Java JDK, Android SDK, Gradle, ADB, Google Play mediante Google Cloud CLI |

**Sin iniciar sesión**, revisa **Entorno y diagnóstico → SDKs y herramientas de build**. Si `node` figura **en PATH**, Ubuntu lo encuentra. Consulta su versión en **Integraciones → Herramientas de compilación → Node.js / npm / npx → Verificar**. Si falta, elige **Configurar**.

Usa cuentas dedicadas y los campos ocultos de cada proveedor. En **Git y GitHub**, **Agregar cuenta** autoriza GitHub CLI y **Editar autor Git** configura los commits. Activa el modo autónomo en **Integraciones → Codex → Configurar** solo si autorizas delegaciones sin confirmación con acceso completo como usuario de Ubuntu.

Si se necesitan paquetes de Ubuntu, revisa el plan y confirma en Windows. Vuelve a **Configurar** en la TUI. Nunca introduzcas allí una contraseña administrativa.

### Guías oficiales

Las **skills** son guías que los agentes pueden consultar al trabajar. En **Integraciones → proveedor → Guías oficiales**, revisa el origen y la versión. Elige **Continuar** para instalar o actualizar la guía, u **Omitir** para decidir más tarde. La conexión sigue disponible y una misma instalación sirve para todos tus proyectos.

- **Instalación desde Luchtar.** Una guía por integración para Vercel, Netlify, Cloudflare (Wrangler), Supabase, Firebase, GitHub (Agentic Workflows), Infisical Agent, Google Cloud (Cloud Run), Resend y Android CLI desde ADB.
- **Gestión del proveedor.** AWS Agent Toolkit gestiona las guías de AWS. Para Codex, Google Drive, Sentry y OCI, la consola indica dónde consultarlas. Google Play se configura [por separado](#pruebas-internas-en-google-play).

**La selección es automática.** Abre una sesión nueva y pide «Planifica una vista previa en Vercel sin publicar nada». Ambos agentes pueden elegir la guía instalada sin que tengas que nombrarla. Para resumir un texto, por ejemplo, pueden trabajar sin abrir ninguna. Instalar una guía no autoriza despliegues.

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

Con Local Bridge puedes seguir hasta siete Jobs independientes a la vez. Prueba la API mientras compilas la app en otro repositorio. Las tareas que comparten carpeta o subcarpetas esperan su turno. Solo un Job puede usar el canal Android a la vez. Los comandos directos de Codex CLI se ven en su terminal.

- **Volver al trabajo.** Filtra por proyecto, tipo o estado. Si el chat deja de esperar, busca el ID antes de repetir. La misma clave y entrada recuperan el Job original.
- **Detener o recuperar.** Pide al agente `cancel_job` para el ID concreto. Si quedó interrumpido, pide `reconcile_job` y comprueba la limpieza y los efectos externos.
- **Recibir un archivo.** Pide registrarlo como artefacto y verifica su tamaño y huella SHA-256 al descargarlo.

Cerrar la consola mantiene el acceso autorizado. Mientras el Bridge siga activo puedes volver con `luchtar`. Detener WSL o reiniciar Windows interrumpe la sesión.

## QA Android asistido

**Tú usas la app o juegas.** Revisa si hay texto cortado, controles superpuestos o cambios inesperados en pantalla. Luchtar QA graba vídeo sin audio y registros sincronizados sin modificar la app instalada. El agente puede revisar ambos. Para una imagen puntual pide `observe`.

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
| Las guías no aparecen | Abre una sesión nueva. Revisa las guías disponibles con `luchtar skills`. En ChatGPT, actualiza el catálogo del complemento y comprueba que incluya `skill_context`. |
| El monitor muestra datos antiguos | Pulsa **Actualizar**. Una lectura fallida no garantiza que la cola esté vacía. |
| El teléfono no aparece | Revisa el cable y la autorización. Si ADB está detenido, ejecuta `adb.exe start-server` en Windows. **Desconectar dispositivo** elimina el registro. |
| No se graba la app | Comprueba el paquete, el foco, la accesibilidad y la versión 1.3 del auxiliar. Respeta las ventanas protegidas. Consulta el historial antes de repetir. |

Si necesitas [soporte](SUPPORT.md), informa de la versión y los pasos sin enviar credenciales, identificadores privados ni grabaciones. Sigue pendiente la validación física de una instalación limpia.

### Sobre el proyecto

[Proyecto independiente de CodeFusion](https://luchtar.codefusion.cl/es/), sin afiliación a OpenAI. El acceso depende del plan, los permisos y la configuración. [Privacidad](local-bridge/SECURITY.md#privacidad) · [Seguridad del entorno](local-bridge/SECURITY.md)

[Contribuir](CONTRIBUTING.md) · [Conducta](CODE_OF_CONDUCT.md) · [Gobernanza](GOVERNANCE.md) · [Reporte privado de vulnerabilidades](SECURITY.md)

[Apache-2.0](LICENSE) · [Avisos](NOTICE) · [Componentes de terceros](THIRD_PARTY_NOTICES.md) · [Marca](TRADEMARKS.md). La licencia del software permite uso comercial y no concede derechos sobre la marca.
