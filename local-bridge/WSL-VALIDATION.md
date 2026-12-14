# Aceptación y recuperación de Luchtar en WSL

Aplica las pruebas pertinentes en un entorno dedicado autorizado. Registra SHA, digest, resultados y límites. Distingue fixtures, CI del PR, push integrado y aceptación física. Conserva evidencia privada sin publicar credenciales, rutas ni logs.

## Aprovisionar y repetir

1. Sigue el [alta oficial](../README.md#instalar-y-actualizar). En Windows PowerShell 5.1 y PowerShell 7 comprueba que una descarga fallida impide la ejecución, que rechazar el registro conserva el PATH y que se respeta la política efectiva. Registra la marca de Internet observada sin asumir que curl la conserva. En una consola nueva y desde otra carpeta, `Get-Command luchtar -All` debe resolver solo el script registrado. Comprueba preservación del PATH y rechazo de alias, funciones, archivos ajenos y políticas incompatibles. Contrasta la evidencia administrativa generada con el launcher; verifica apertura sin red y rechazo de un registro ausente, alterado o de otra revisión. Prueba la [renovación segura](SECURITY.md#consola-de-administración) con otra versión oficial registrada. Cancela, acepta y repite. Compara los bytes de la copia y del nuevo archivo, PATH y selección. Comprueba que repetir no pide confirmación ni crea otro respaldo.
2. Prueba Windows sin WSL, WSL2 sin destino, apertura en frío y selección explícita con `luchtar "Mi Ubuntu"`. En alta nueva sin distribuciones, comprueba selección automática de Luchtar, un plan de preparación autorizado una sola vez, rechazo sin crear ni escribir la configuración global y reinicio automático solo del nuevo destino. La habilitación de WSL y el registro Windows conservan su autorización independiente. En PowerShell comprueba `wsl --list --verbose`. Preserva las demás distribuciones. Revisa virtualización y reinicios si falla la habilitación. El alta nueva usa Ubuntu 24.04 sin lanzamiento interactivo y prepara `projectos` con UID 1000. Si aparece el asistente de alta de Ubuntu, cancela y revisa la [inicialización](https://ubuntu.com/wsl/docs/latest/reference/instance_configuration/) y posibles recetas cloud-init.
3. Verifica desde PowerShell `wsl -d Luchtar --exec id` y `wsl -d Luchtar -u root --exec id -u`, sustituyendo el nombre por el elegido. La segunda orden debe devolver 0. Como administrador de Ubuntu comprueba `sudo -l -U projectos` con la cuenta efectiva, grupos, permisos y [accesos equivalentes](SECURITY.md#separación-de-privilegios). En un destino existente comprueba reutilización y el caso de cuentas incompatibles con `projectos` ocupado. Verifica la causa indicada, cancela la propuesta y luego prueba un nombre libre. Comprueba que la denegación nativa inequívoca de sudo no descarta una cuenta válida con código 0 o 1; permisos parciales, errores y salidas ambiguas nunca acreditan ausencia de privilegios. Compara usuarios, UID, permisos y datos antes y después. Comprueba que un home huérfano conserva un UID distinto y que se reutiliza el operador al reiniciar. Si cambia la cuenta, comprueba la renovación de la entrada protegida y el reintento tras una interrupción.
4. En la sesión operativa Ubuntu, verifica `ps -p 1 -o comm=` (systemd), `systemctl --user is-system-running`, login, D-Bus, Git y Python 3.12 con venv. Investiga estados distintos de `running`. Contrasta `free -h`, `nproc` y `swapon --show`. Comprueba automount, interop y appendWindowsPath desactivados tras reiniciar. Descarta unidades compartidas, WSLInterop activo y PATH heredado. Distingue el montaje interno `/usr/lib/wsl/drivers`.
5. Comprueba que el comando instalado (`command -v luchtar`) resuelve al launcher gestionado en `~/.local/bin`, no a la entrada administrativa de sistema. En actualizaciones desde el nombre anterior, comprueba que hay un único ejecutable y que el nombre público es un enlace relativo verificado al anterior, preservación ante colisión y recuperación con el runtime previo. Contrasta `git -C "$HOME/.local/share/luchtar" rev-parse refs/project-os/installed-v1` con el [contrato de distribución](../docs/PRODUCT.md#superficies-y-estado) y el [CI integrado](https://github.com/codefusion-repo/project-os-v3/actions). Confirma que se abre la TUI al terminar y en frío sin repetir descargas ni pedir contraseña. Repite con actualización rechazada y sin conexión. Comprueba que no pide selección ni administración, que se abre el menú y que no cambian los archivos compatibles. Los repositorios de trabajo quedan intactos.

### Política global de WSL

Si falta `%USERPROFILE%\.wslconfig`, contrasta la propuesta con la mitad de RAM en GiB y de CPU lógicas redondeadas hacia abajo (mínimo una CPU) y un cuarto de RAM para swap redondeado hacia arriba, máximo 8 GiB. En [hosts compatibles](https://learn.microsoft.com/windows/wsl/wsl-config) comprueba mirrored, firewall, DNS tunneling, proxy automático, una hora de inactividad y recuperación gradual de memoria. Ante fallo de red revisa la conectividad antes de consentir NAT.

Prueba firewall activo en mirrored, NAT y transición. Comprueba `[wsl2]` y `[experimental]`, ausencia de clave y corrección propuesta de `false` o `0`. En hosts sin soporte del modo explícito, verifica la propuesta de comentarlo. Archivos compatibles y cambios rechazados conservan bytes, incluidos LF/CRLF y unidades válidas. Duplicados, CR aislado o continuaciones ambiguas deben detener la escritura. Compara la copia con el original. Antes de restaurarla reconcilia ediciones posteriores.

Guarda el trabajo de todas las distribuciones antes de cerrar WSL por un cambio global. Espera la salida de la VM y repite `luchtar`. Para `/etc/wsl.conf` basta terminar y verificar el destino.

### TUI y paquetes

- Prueba reparación de Git, gh, ADB y prerrequisitos de AWS presentes y ausentes. Comprueba que un Job, Intro y texto pendiente no aprueban APT. Cancela, simula fallo, reintenta y confirma con clic. Verifica el regreso a la integración en la misma ventana. Si falta Git, rechazar la reparación deja pendiente la apertura.
- Sin linger ni otra terminal, mantén un Job activo durante el diálogo y la instalación de prerrequisitos. Supera `UserStopDelaySec` y el plazo de inactividad de WSL. Compara `InvocationID` de `user@UID.service` y Bridge, túnel y progreso del Job. Al salir verifica liberación de la espera y preservación de otras sesiones.
- Comprueba encabezados, selección, descripciones, estados y formularios en terminal estrecho y ancho. Al volver debe limpiarse la vista sin borrar scrollback ni logs. Una PTY comprueba texto y color emitido. Observa Windows Terminal para validar el aspecto efectivo.
- En **Proyectos → Agregar carpeta** comprueba detección acotada en el home, selección múltiple con Espacio y entrada manual. Distingue rutas de un mismo remoto y excluye recursos de instalación y rutas ya registradas. Editar o quitar preferencias conserva Git y las carpetas.

## Aceptación integral y pruebas de recuperación

1. Completa la [conexión](../README.md#conectar-con-chatgpt). Correlaciona unidad, túnel, `health` y `methodology_context` completo con el SHA efectivo. Comprueba HTTP 401 sin credencial y 403 al revocar localmente con token válido. Restablece acceso solo si corresponde. Contrasta la última fase y código de **Servicio local** del arranque actual. Los fallos de configuración requieren corregir la causa antes de reiniciar.
2. Prueba Jobs en carpeta sin Git y checkout existente. Observa estados, tiempos, logs paginados y cancelación en cola y activa. Con ocho directorios aislados comprueba siete ejecuciones solapadas y una en espera. Incluye hermanos nuevos con `create_cwd`, inicialización de fixture, alias y solapamientos padre/hijo. Contrasta paginación, filtros combinados, totales, actualización automática y mantenimiento de **Job Monitor** con la base privada.
3. Interrumpe el worker de prueba. Consulta `get_job_evidence` y `reconcile_job`. Verifica que el Job conserve `INTERRUPTED` sin reejecución. Una parada local puede vaciar el cgroup. Sin resultado durable, cambio de boot o quiescencia registrada conserva la incertidumbre. Comprueba por separado los efectos externos.
4. Comprueba GitHub Connector sin Bridge y `github_context` fuera del registro de proyectos. Para GitHub, Infisical y Vercel documenta permisos efectivos o denegación. Según el cambio prueba Codex o la ejecución directa, builds Flutter y Expo/React Native, APK instalable, [artefactos y entrega](README.md#artefactos-y-entrega). Ante fallos conserva la referencia y verifica recuperación sin reconstruir. Usa dobles para avisos y cuentas salvo pruebas reales autorizadas.

## Mantenimiento y recuperación

### Distribución y TUI

Repite `luchtar`. Si falla el login antes del menú, ejecuta `luchtar -Reparar` y verifica que se cierre la sesión fallida antes de autorizar la preparación. Con entrada vigente comprueba que la recuperación se ejecuta como operador bajo bloqueo. Si hay journal y falta el launcher, la preparación usa el instalador acreditado. El journal `~/.local/share/luchtar/.git/project-os-ui-pending` identifica predecesor o `initial`, destino, launcher, CI y digest. Ante identidad incompleta o cambios ajenos conserva todo y diagnostica.

| Estado observado | Acción y verificación |
|---|---|
| Falta el launcher sin journal | Repite `luchtar` con la entrada vigente. Comprueba que la propuesta muestra el SHA instalado y la ruta. Cancela y reintenta sin red. Con origen oficial, main limpio y HEAD y ambos refs iguales, acepta restaurar solo el archivo. Verifica modo 0700, bytes de `git -C "$HOME/.local/share/luchtar" show refs/project-os/installed-v1:tools/launcher.py` y reapertura sin otra confirmación. Si hay conflicto, conserva los archivos y revisa su procedencia. |
| Ref instalado ya publicado | Confirma launcher y entorno localmente, incluso sin transporte. Verifica retirada de la guarda. |
| Actualización pendiente antes del ref | Reanuda solo con el mismo main y evidencia vigente. Si avanzó, caducó el receipt o falta transporte, consiente retirar el intento. Comprueba refs, launcher y entorno anteriores y journal archivado como `.git/project-os-ui-retired-SHA` con sufijo libre si procede. Reintenta tras liberarse un bloqueo Git solo con el árbol exacto del intento. |
| Alta sin predecesor y main avanzado | Retiro asistido bajo bloqueo exclusivo de `.git`. Exige journal privado `initial` completo, origen correcto, rama limpia, HEAD y ambos refs en el SHA registrado y ausencia de instancia y runtime Bridge. Si hay launcher, verifica modo privado 0700 y bytes del blob de ese SHA. Archívalo dentro de `.git` y mueve la distribución completa a un directorio privado hermano, sin sobrescribir. Comprueba journal, checkout, refs y rutas liberadas antes de repetir el alta. Detente ante cualquier discrepancia. |
| UI dañada sin journal | Con HEAD y ambos refs iguales ejecuta `luchtar -Reparar` en PowerShell. La entrada vigente ofrece reparar el entorno del lock instalado antes de abrir la interfaz. Cancela y comprueba que conserva los archivos. Al aceptar puede requerir PyPI. Verifica importación aislada, mismos refs y runtime intacto, también con Bridge sin instancia. Si falla el lock nuevo debe seguir disponible el anterior. |

Prueba el rechazo de main distinto o evidencia ausente, incompleta o vencida (retención del artefacto de CI de 90 días). Comprueba que no se ejecutan módulos candidatos antes de acreditar la publicación.

### Runtime de Bridge

- **Alta interrumpida.** Conserva `local-bridge/.venv-install.guard/active.json`. Si todavía corresponde a main, usa **Integraciones → Local Bridge → Configurar → Reintentar alta del runtime**. Se exige el mismo intento, escritor terminado y CI válido. Comprueba el receipt completo o la conservación del candidato parcial bajo `candidate-*`.
- **Main avanzado durante el alta.** Con SHA y digest originales ejecuta en Ubuntu `/usr/bin/python3 -I -B ~/.local/share/luchtar/local-bridge/scripts/upgrade.py retire-initial SHA --expected-wheel DIGEST`. Requiere grupo escritor inactivo, sin instancia ni respaldo de mantenimiento. Comprueba candidato preservado si existía y journal archivado en la guarda como `retired-SHA-DIGEST.json`. Ante corte repite la misma retirada. Solo después usa **Actualización** y configura Bridge. Una guarda inválida o ilegible bloquea la operación.
- **Cola.** La preparación crea SQLite en una transacción con marca durable que permite reanudar únicamente la primera creación vacía. El esquema v1 exige colación binaria de la clave idempotente e índices únicos exactos de `jobs`. Admite índices auxiliares no únicos. Si la cola vinculada falta o es incompatible, conserva archivos, historial y artefactos. Recupera la base antes de arrancar, reconectar, mantener o eliminar evidencia.
- **Reconexión.** Comprueba la unidad y la evidencia de la invocación y autorización actuales. Tras consentir se revalida el estado y se suspende la admisión bajo bloqueo. Si aparece una barrera, espera cola y limpieza vacías, elige **Confirmar parada y retirar la barrera de reconexión**, actualiza el estado y consiente **Reconectar**. **Opciones avanzadas** controla mantenimiento remoto.

### Actualización y rollback de Bridge

Consulta la solicitud original en **Actualización** o Job Monitor. Un rollback restaura únicamente el respaldo inmediato verificable de `local-bridge/.venv-install.rollback`. La reaplicación reconstruye con la evidencia vigente de main. **Autorizar un nuevo intento** requiere resultado terminal y unidad transitoria libre, incluso durante avisos. El siguiente intento puede desplazar el respaldo. Los archivos desplazados y parciales se conservan como evidencia.

Comprueba que el coordinador publica en la misma ruta. Antes del rollback, un respaldo inválido o un launcher ausente o inválido debe dejar la solicitud en `BLOCKED` durante `preflight`, con acceso y servicio intactos. Tras un rollback sano verifica que el runtime restaurado acepta el launcher del ref instalado.

Utiliza el ID original de 64 caracteres hexadecimales. El launcher admite también `luchtar bridge-local disconnect` para retirar acceso.

1. Consulta `luchtar bridge-local update-status ID`. Ante resultado incierto usa **Reconciliar solicitud local** o `luchtar bridge-local update-reconcile ID`. Confirma la proyección o completa el archivo de un resultado verificado. `outcome_confirmed: true` con `LOCAL_RECOVERY_REQUIRED` y `archived: false` acredita el diagnóstico y conserva la barrera.
2. Con mantenimiento libre, ejecuta `luchtar bridge-local stop`. Comprueba con `luchtar bridge-local status` la unidad exacta detenida y el acceso retirado. Espera cola y limpiezas vacías.
3. Ejecuta `luchtar bridge-local update-recover ID`. Verifica receipts, digests, journal, escritores y bloqueos. En una actualización confirma el predecesor intacto o restaura su respaldo si falló el runtime nuevo. En rollback confirma el destino ya restaurado o conserva el runtime intacto y su respaldo si no empezó la restauración física (transacción `installed` sin journal físico en `quiescing`, `stopped`, `fenced` o `restoring`).
4. Espera `LOCAL_READY` y `archived: true`. Contrasta el receipt efectivo con el destino solicitado. Comprueba auditoría, registro OAuth y diagnóstico archivado por ID en `service/maintenance`. Si pierdes la respuesta repite con el mismo ID. Código 1 deja pendiente el conflicto. Reconecta explícitamente tras verificar la recuperación.

Un corte entre la publicación del ref integrado y la del instalado puede dejar `integrated-main-v1` adelantado tras recuperar el predecesor. Si HEAD, `installed-v1` y el launcher vuelven a coincidir, comprueba la apertura normal y reintenta la actualización verificada de Bridge cuando proceda. En ese estado `-Reparar` conserva la divergencia y no reconstruye la UI. Si tampoco abre, usa `bridge-local` para consultar el estado y conserva el ID y los respaldos para diagnóstico. No fuerces los refs.

### Renovar TLS o archivar auditoría

Como propietario WSL consulta incluso si falla HTTPS:

```sh
bridge_python="$HOME/.local/share/luchtar/local-bridge/.venv/bin/python"
bridge_root="$HOME/.project-os-bridge"
"$bridge_python" -I -m project_os_bridge.admin --root "$bridge_root" tls-status
"$bridge_python" -I -m project_os_bridge.admin --root "$bridge_root" audit-status
```

Revisa vigencia de CA y servidor y saldo conjunto de auditoría (4 MiB). Espera Jobs, limpieza y mantenimiento resueltos. Desconecta y verifica la parada de la unidad. Ejecuta solo la acción necesaria con las mismas variables.

- `"$bridge_python" -I -m project_os_bridge.admin --root "$bridge_root" renew-tls` valida CA, clave, certificado y handshake antes de publicar. Conserva las identidades.
- `"$bridge_python" -I -m project_os_bridge.admin --root "$bridge_root" archive-audit` conserva originales y manifiesto SHA-256 privado en `service/maintenance/audit-<id>`.

Con `renewal_pending` o `archive_pending` conserva la guarda, mantén el servicio detenido y repite la misma acción. El archivo pendiente deja saldo cero. La renovación sustituye candidatos vencidos y sin guarda inicia otra renovación. Comprueba el estado antes de reconectar, luego HTTPS local y `health` autenticado.

## Desinstalar Luchtar

La retirada no necesita otro instalador. Distingue el registro de Windows, el entorno Ubuntu y las cuentas externas.

1. Si configuraste Bridge, revisa Jobs y mantenimiento, usa **Integraciones → Local Bridge → Desconectar** y confirma la parada y limpieza. Revoca las autorizaciones de WorkOS, el complemento/túnel y las sesiones de proveedores que ya no necesites en sus servicios. Guarda tus repositorios, artefactos y otros datos antes de retirar el entorno.
2. En Windows identifica el destino exacto con el nombre que seleccionaste y la lista de WSL. Si quieres eliminar la Ubuntu dedicada, expórtala primero a un archivo privado y verifica el respaldo mediante los [comandos nativos de WSL](https://learn.microsoft.com/windows/wsl/basic-commands). Solo entonces utiliza `wsl --unregister NOMBRE`, sustituyendo NOMBRE por la distribución dedicada que decidiste eliminar. **Esta operación borra todos los datos de esa distribución**, incluidos proyectos, sesiones y herramientas. No la uses sobre una Ubuntu que quieras conservar ni sobre otras distribuciones. Si prefieres conservarla, puedes mantenerla desconectada como respaldo; no se promete revertir automáticamente su preparación ni los paquetes instalados.
3. En las variables de entorno de usuario de Windows retira solo la entrada correspondiente a `%LOCALAPPDATA%\Luchtar` del PATH. Identifica y elimina únicamente los archivos propios `luchtar.ps1`, `administrative.sha256` y `distribution.txt` (si existen) de esa carpeta y la copia descargada de `luchtar-install.ps1`. Revisa por separado los respaldos de renovación que hayas conservado. Conserva archivos ajenos. Abre una consola nueva y confirma que `Get-Command luchtar -All` ya no resuelve el launcher retirado.
4. Conserva WSL, otras distribuciones, herramientas y configuraciones globales que utilicen otros proyectos. Si necesitas restaurar `.wslconfig`, reconcilia primero cambios posteriores con el respaldo; no lo borres por rutina. Las cuentas y datos de los proveedores no se eliminan al desinstalar localmente.

## Herramientas y SDKs

Comprueba el hook idempotente de `.bashrc` y el perfil Bash de login efectivo. Revisa perfiles enlazados o inseguros sin sustituirlos. Compara `command -v` en una shell nueva, **Entorno y diagnóstico → SDKs y herramientas de build** y un Job. Para variables exclusivas de la shell usa rutas absolutas en [environment.d](https://freedesktop.org/software/systemd/man/latest/environment.d.html) del usuario. Recarga el gestor, reabre la TUI y reconecta sin Jobs. El runner incluye al final el bin del venv para `project-os-drive` y `project-os-resend`. El mantenimiento usa rutas fijas.

### Versiones de proveedores

En **Consultar versiones** distingue candidata, instalación externa o superior y falta de evidencia. Confirma destino, versión y efecto antes de instalar. Si cambian metadatos, repite la consulta. Verifica la ruta y versión final. Para reemplazos y retiradas detén Bridge y cierra builds locales.

| Herramientas | Canal y evidencia de la operación |
|---|---|
| Git, GitHub CLI, ADB | apt-cache de repositorios Ubuntu configurados y política de firmas APT. Refrescar índices es una propuesta separada. Windows muestra candidata exacta para instalar/actualizar. El instalador de sistema revalida tras el clic y verifica dpkg. Sin downgrade ni rollback prometido. |
| Codex, Vercel, Wrangler, Netlify, Firebase, Infisical | npm registry oficial, etiqueta estable, plataforma y engines.node. Wrangler 4 por contrato de publicación. Tarball exacto con SRI SHA-512, npm engine-strict, dependencias y enlaces comprobados en preparación privada sin scripts de ciclo de vida. Infisical además coteja release nativa Linux y SHA-256. Node LTS 24 si falta runtime compatible. |
| Supabase, tunnel-client | GitHub oficial, release estable y asset único Linux x64/ARM64 con digest SHA-256 publicado. |
| AWS CLI v2 | versión estable v2 del endpoint oficial, instalador oficial con versión exacta y verificación GPG. |
| OCI CLI | PyPI, wheel universal no retirado compatible con Python y SHA-256 del archivo, venv aislado y pip nativo. |
| Google Cloud CLI | canal rapid estable, archivo Linux con su propio SHA-256 publicado y VERSION interna antes de ejecutar. El hash del alias nunca se usa para otro nombre. |
| Node/npm/npx, Flutter/Dart, Temurin JDK, Gradle, Android SDK | Node LTS 24, Flutter stable, Temurin 17 LTS, Gradle final y Android estable. Verifica SHA-256 de archivo exacto. Componentes de Android mediante sdkmanager y licencias nativas. |

Conserva directorios ajenos y respaldos `.previous-<tool>` o `.failed-<tool>-<id>` hasta diagnosticar la interrupción. Solo sustituye instalaciones administradas con propiedad acreditada. **Configurar** permite reintentar preparaciones incompletas identificadas por su marca privada. Las actualizaciones externas preservan los receipts de Luchtar.

- [Node](https://nodejs.org/dist/) conserva prefijos y paquetes globales ajenos. Adoptarlo exige consentimiento y cotejo de archivos, enlaces y ejecutabilidad. Usa dependencias de proyecto para [Expo](https://docs.expo.dev/guides/local-app-development/) y React Native.
- Verifica [Flutter](https://docs.flutter.dev/platform-integration/android/setup) con `flutter doctor`, comprueba `javac`, `JAVA_HOME` y `ANDROID_HOME`. Android y Gradle ofrecen preparar Java. Si Adoptium falla por conexión o 403, exige el digest de la release oficial de GitHub. Prefiere [Gradle Wrapper](https://docs.gradle.org/current/userguide/gradle_wrapper.html).
- En Android x86_64 exige SHA-256 oficial del archivo Linux exacto. SHA-1 del XML es insuficiente. Selecciona plataforma y build-tools en [sdkmanager](https://developer.android.com/tools/sdkmanager) y acepta licencias. Se admiten componentes consentidos en un SDK externo reconocido sin asumir propiedad. El respaldo de herramientas conserva `latest/` y receipt. Los componentes y licencias permanecen en el SDK. Comprueba el build por separado.

### Configuración y recuperación de sesiones nativas

- **Git y GitHub** reutiliza gh para Git HTTPS, contexto y mantenimiento. **Reconectar** abre login nativo. Selecciona el destino con `--repo OWNER/REPO` o remoto HTTPS sin credenciales.
- **Codex** usa el `CODEX_HOME` efectivo o `~/.codex` privado, sin enlaces y fuera de Git. Comprueba que crea `config.toml` o agrega solo claves ausentes y al repetir conserva contenido y fecha. Ante perfiles activos, política incompatible o requisitos sin confirmar, conserva la configuración y consulta al administrador. Para probar sin sesión usa HOME y CODEX_HOME temporales sin credenciales fuera de proyectos. Consulta `codex app-server --print-startup-config` y [config/read](https://developers.openai.com/codex/app-server/) sin overrides ni turno. Tras consentir espera `approval_policy = "never"` y `sandbox_mode = "danger-full-access"`. Comprueba login, directorio, modelo, esfuerzo y política efectiva del Job por separado con la [invocación canónica de Codex](../adapters/browser-chat.md#invocación-de-codex-en-wsl-dedicado).
- **Infisical** separa SSO y Machine Identity. Verifica el [método elegido](../docs/PRODUCT.md#descubrimiento-de-integraciones). **Google Drive** usa OAuth Desktop y **Resend** conserva la credencial del servicio. Su verificación distingue lectura restringida (`restricted_api_key`), rechazo y estado incierto sin enviar correo. Comprueba [entrega y avisos](README.md#artefactos-y-entrega) por separado.
- Para Vercel, Cloudflare, Firebase y Netlify consulta [sesiones y despliegue](WEB-DEPLOYMENT.md).

## CLI opcionales de infraestructura

Instala en espacio de usuario. Para AWS v2, **Configurar** ofrece preparar `unzip` y `gpg` faltantes mediante Windows. Repite **Configurar** tras APT. Conserva AWS v1 externo. Para OCI comprueba que la ruta añadida solo expone `oci`. Verifica una lectura autorizada del recurso además de la sesión.

- **[AWS CLI v2](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sso.html)**. En IAM Identity Center necesitas asignación, URL de inicio o emisor, región SSO, cuenta y rol. Usa `aws configure sso --profile default` con `sso:account:access` y renueva con `aws sso login --profile default`. Sin navegador local añade `--use-device-code --no-browser`. **Verificar** muestra el ARN de STS. Usa campos ocultos para claves y token temporal. Antes de pasar a SSO identifica la fuente de `default` en config o credentials. **Desconectar** retira y comprueba una sola fuente local. Revisa métodos mezclados, herencia o SSO incompleto. [Logout](https://docs.aws.amazon.com/cli/latest/reference/sso/logout.html) afecta todas las cachés SSO y conserva configuración. La revocación remota queda sin confirmar.
- **[OCI](https://docs.oracle.com/en-us/iaas/Content/API/Concepts/apisigningkey.htm)**. Prepara OCID de usuario y tenancy, región y huella de la clave pública registrada. Para cambiar `DEFAULT` usa **Reconectar**, conserva la ruta temporal, rechaza generar claves e indica ruta absoluta del PEM. Introduce la frase solo en el prompt nativo sin guardarla. Se publica el perfil tras comprobar namespace del firmante con RC vacío, salida JSON y sin compartimento alternativo. Sin interacción puede quedar sin confirmar. Selecciona región y compartimento por recurso. Desconectar conserva clave y datos efectivos de las otras secciones.
- **[Google Cloud](https://docs.cloud.google.com/sdk/gcloud/reference/auth/login)**. Usa el navegador o `gcloud auth login --force --no-launch-browser`. La verificación solo acredita token disponible para la cuenta activa, incluso de caché. Comprueba `gcloud projects describe ID --account CUENTA` con `resourcemanager.projects.get`. Desconectar revoca la cuenta elegida y verifica su ausencia en la lista local. Si falla la consulta, la retirada queda sin confirmar. Gestiona ADC por separado.
