# Luchtar by CodeFusion

**Prepara tu entorno de desarrollo, compila y prueba tus proyectos desde una sola consola.** Luchtar configura Ubuntu en Windows mediante WSL2. Abre Codex desde el menú o conecta ChatGPT desde el navegador.

[Instalar](#instalar-y-actualizar) · [Configurar](#configuración-inicial) · [Probar](#primera-tarea) · [Ver ejemplos](https://luchtar.codefusion.cl/es/) · [Resolver un problema](#si-algo-falla)

## Qué puedes hacer

**[Project OS](PROJECT_OS.md) es la metodología de Luchtar.** Los agentes la usan para planificar el trabajo, probar los cambios y mostrar qué comprobaron. La consola de administración (TUI) te permite elegir las herramientas y gestionar el acceso.

![Project OS guía el trabajo de los agentes. La consola administra el entorno, Local Bridge conecta ChatGPT, Job Monitor muestra las tareas y Luchtar QA registra las pruebas de Android.](docs/luchtar.svg)

- [Comparte decisiones](#proyectos-y-memoria) entre repositorios y [sigue tareas en paralelo](#job-monitor).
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
3. **Abre el menú.** Si se solicita un reinicio, vuelve a ejecutar `luchtar` después. Ya puedes [abrir Codex](#primera-tarea).

Trabaja en el sistema de archivos de Linux. Por defecto, Ubuntu no monta automáticamente las unidades de Windows ni ejecuta sus programas directamente.

**Si eliges una distribución existente**, usa una cuenta sin privilegios administrativos. La nueva distribución usa `projectos`. Si el nombre está ocupado, elige uno libre o cancela. Sin distribuciones registradas, el plan incluye cerrar la máquina virtual de WSL. Si hay otras y vas a cambiar ajustes globales, guarda el trabajo y usa `wsl --shutdown` desde otra consola antes de confirmar. Si aparece el asistente de alta de Ubuntu, cancela y revisa la inicialización.

## Configuración inicial

**Elige cómo trabajar con un agente.** Puedes abrir [Codex desde el menú](#primera-tarea) sin configurar Local Bridge o [conectar ChatGPT](#conectar-con-chatgpt) para trabajar desde el navegador. Ambos pueden usar Project OS. Los datos que envíes a un modelo en la nube salen del equipo.

**Para revisar herramientas sin iniciar sesión**, abre **Entorno y diagnóstico → SDKs y herramientas de build**. Si `node` figura **en PATH**, Ubuntu lo encuentra. Consulta la versión en **Integraciones → Herramientas de compilación → Node.js / npm / npx → Verificar**. Si falta, elige **Configurar**.

### Conectar con ChatGPT

<details>
<summary>Opcional · Configurar Local Bridge para ChatGPT y probar un Job</summary>

Para ejecutar tareas desde ChatGPT en Ubuntu, configura **Local Bridge** una sola vez. Necesitas ChatGPT web con permiso para servidores MCP personalizados, una organización en OpenAI Platform, WorkOS con AuthKit y Connect, y salida HTTPS desde WSL. El agente podrá usar los archivos, la red y las sesiones del usuario de Ubuntu. Usa una cuenta dedicada. El conector de GitHub por sí solo permite trabajar con repositorios autorizados en GitHub.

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

En el menú principal, elige **Abrir Codex**. Selecciona tu proyecto, elige otra carpeta de Ubuntu o abre `~/MiProyecto` para empezar desde cero. Si falta la CLI, revisa la instalación que propone Luchtar. [Inicia sesión en Codex](https://developers.openai.com/codex/cli/) si te lo pide. Puedes escribir directamente en esa terminal.

> Ejecuta `luchtar --methodology` y aplica Project OS. Confirma la revisión y la carpeta actual. Comprueba si tengo Git y Node.js e indica qué versiones encontraste. No cambies archivos ni instales nada.

Comprueba que la carpeta coincida con la elegida. Al salir de Codex vuelves al menú. Para que el agente consulte la metodología en futuras sesiones, incorpora la [entrada de terminal](adapters/terminal-agent.md) al `AGENTS.md` del proyecto y conserva sus instrucciones propias.

## Proyectos y memoria

Puedes trabajar sin registrar una carpeta. Para compartir decisiones entre repositorios necesitas Local Bridge configurado.

1. En **Proyectos → Crear proyecto** escribe el nombre, marca los repositorios con Espacio y elige **Guardar proyecto**. Si falta alguno, usa **Ingresar ruta de repositorio**. Compartirán el historial del proyecto.
2. Copia la [entrada para el agente](adapters/browser-chat.md) en las instrucciones privadas del proyecto de ChatGPT. Sustituye el JSON vacío por el bloque `project_ref` generado. Nunca lo pegues en el chat, Git ni informes.
3. Pide al agente que guarde una decisión del equipo, como enviar fechas en UTC. Abre el chat de la app en el mismo proyecto y pídele que recupere la decisión y su versión.

**Editar repositorios** requiere una nueva lectura con la misma referencia. **Desactivar memoria** conserva las notas. Al reactivar, actualiza la referencia privada. Si vienes de la versión 2.8, actualiza el catálogo del complemento.

## Integraciones y herramientas

Abre **Integraciones** para conectar una cuenta. Entra en **Herramientas de compilación** para instalar o verificar los componentes de tu proyecto.

| Uso | Herramientas disponibles |
|---|---|
| Código y agentes | Git y GitHub (GitHub CLI), Codex CLI, Local Bridge |
| Datos y servicios | Supabase, Firebase, Infisical, Sentry |
| Web y nube | Vercel, Cloudflare (Wrangler), Netlify, AWS CLI v2, OCI CLI, Google Cloud CLI |
| Archivos y correo | Google Drive, Resend |
| Desarrollo | Node.js / npm / npx, Flutter / Dart, Unity CLI |
| Android | Java JDK, Android SDK, Gradle, ADB, Google Play mediante Google Cloud CLI |

Usa cuentas dedicadas y los campos ocultos del proveedor. En Git y GitHub, **Agregar cuenta** autoriza GitHub CLI y **Editar autor Git** configura los commits. **Abrir Codex** respeta los permisos actuales. **Integraciones → Codex → Configurar** también ofrece activar el modo autónomo. Acéptalo solo si permites ejecutar tareas sin confirmación con acceso completo como usuario de Ubuntu.

Si se necesitan paquetes de Ubuntu, revisa el plan y confirma en Windows. Vuelve a **Configurar** en la TUI. Nunca introduzcas allí una contraseña administrativa.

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

Sigue hasta siete Jobs independientes a la vez. Puedes probar la API mientras compilas la app en otro repositorio. Las tareas que comparten carpeta, sus directorios superiores o subcarpetas esperan su turno. Un solo Job usa el canal Android a la vez.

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

1. Guarda tus proyectos y artefactos. Espera a que terminen los Jobs y el mantenimiento. En **Integraciones → Local Bridge → Opciones avanzadas**, elige **Detener servicio y retirar acceso**. Revoca también los permisos externos en sus proveedores.
2. Para quitar el comando, retira solo la entrada `%LOCALAPPDATA%\Luchtar` del PATH de usuario y sus archivos `luchtar.ps1`, `administrative.sha256` y `distribution.txt`. Revisa la copia descargada y conserva los respaldos necesarios.
3. Puedes conservar Ubuntu. Si decides eliminar la distribución dedicada, identifica su nombre, [expórtala y verifica el respaldo](https://learn.microsoft.com/windows/wsl/basic-commands). **`wsl --unregister NOMBRE` borra todos sus datos.** Conserva las demás distribuciones y revisa los cambios posteriores antes de restaurar `.wslconfig`.

## Si algo falla

| Síntoma | Qué revisar |
|---|---|
| PowerShell no reconoce el comando | Comprueba el registro y sigue en la misma consola. Si persiste, vuelve a iniciar sesión en Windows. Respeta la [política de ejecución](local-bridge/SECURITY.md#consola-de-administración). |
| El túnel no responde | Revisa el espacio de trabajo, HTTPS y **Local Bridge → tu túnel → Verificar**. Comprueba `health` y que `methodology_context()` devuelva solo `PROJECT_OS.md` con la misma revisión y `complete=true`. |
| Error 401 o 403 | Revisa el consentimiento, el usuario y la URL del recurso. Comprueba los permisos de Platform y el permiso Browser del túnel. |
| El monitor muestra datos antiguos | Pulsa **Actualizar**. Una lectura fallida no garantiza que la cola esté vacía. |
| El teléfono no aparece | Revisa el cable y la autorización. Si ADB está detenido, ejecuta `adb.exe start-server` en Windows. **Desconectar dispositivo** elimina el registro. |
| No se graba la app | Comprueba el paquete, el foco, la accesibilidad y la versión 1.3 del auxiliar. Respeta las ventanas protegidas. Consulta el historial antes de repetir. |

Si necesitas [soporte](SUPPORT.md), informa de la versión y los pasos sin enviar credenciales, identificadores privados ni grabaciones. Sigue pendiente la validación física de una instalación limpia.

### Sobre el proyecto

[Proyecto independiente de CodeFusion](https://luchtar.codefusion.cl/es/), sin afiliación a OpenAI. El acceso depende del plan, los permisos y la configuración. [Privacidad](local-bridge/SECURITY.md#privacidad) · [Seguridad del entorno](local-bridge/SECURITY.md)

[Contribuir](CONTRIBUTING.md) · [Conducta](CODE_OF_CONDUCT.md) · [Gobernanza](GOVERNANCE.md) · [Reporte privado de vulnerabilidades](SECURITY.md)

[Apache-2.0](LICENSE) · [Avisos](NOTICE) · [Componentes de terceros](THIRD_PARTY_NOTICES.md) · [Marca](TRADEMARKS.md). La licencia del software permite uso comercial y no concede derechos sobre la marca.
