# Límites de confianza de Luchtar

El terminal remoto comparte la identidad y autoridad del usuario operativo. Un proceso de ese usuario puede acceder a sus archivos, sesiones y procesos según el sistema operativo. Mantén fuera de su alcance el escritorio, los archivos de Windows y las identidades administrativas o personales. Usa cuentas dedicadas con permisos mínimos. Trata código, issues y salidas como datos sin autoridad. Protege logs y artefactos privados. Evita secretos en comandos, stdin y salidas.

## Consola de administración

La [adquisición inicial](../README.md#registrar-el-comando-una-vez) permite un salto HTTPS desde el sitio oficial y exige una respuesta 200 del Raw exacto de main en GitHub. Como [curl.exe puede omitir la marca de Internet](https://learn.microsoft.com/powershell/module/microsoft.powershell.core/about/about_execution_policies), el bloque usa [Set-Content](https://learn.microsoft.com/powershell/module/microsoft.powershell.management/set-content) para escribir `Zone.Identifier` en la copia privada antes de pedir permiso para ejecutarla. Si falla, se detiene. El script se ejecuta confiando en el equipo y en el origen HTTPS y coteja sus bytes con main antes del registro. Este cotejo no es una firma independiente ni una verificación previa a la ejecución. No uses archivos de otras fuentes. Protege también perfiles, módulos, PATH y la carpeta de descarga.

El registro conserva el tipo y las variables del PATH, añade la carpeta al final y rechaza archivos distintos o enlazados. No edita perfiles. Un alias, función o ejecutable puede interceptar el nombre antes de que el script compruebe la [precedencia](https://learn.microsoft.com/powershell/module/microsoft.powershell.core/about/about_command_precedence). [RemoteSigned](https://learn.microsoft.com/powershell/module/microsoft.powershell.core/about/about_execution_policies) puede bloquear el archivo de Internet. Se rechazan Restricted, AllSigned y Bypass. Para renovar, identifica y aparta exclusivamente la copia registrada antes de repetir la adquisición. Para retirar, quita solo su entrada del PATH y conserva archivos ajenos. `distribution.txt` guarda la selección sin cambiar el destino global de WSL.

### Separación de privilegios

- El [propietario Windows](https://learn.microsoft.com/windows/wsl/basic-commands#run-as-a-specific-user) controla root en WSL. Usa una Ubuntu dedicada con arranque, administradores y orígenes APT de confianza. Revisa sudo, Polkit, perfiles, grupos, ACL, capacidades, sockets, otros homes y agentes de credenciales. Los controles automáticos cubren accesos conocidos. Verifica el [aislamiento](https://learn.microsoft.com/windows/wsl/wsl-config#interop-settings) tras reiniciar.
- La cuenta operativa necesita UID único, Bash, home propio 0700 y ausencia de sudo o permisos equivalentes. Se conserva cualquier cuenta incompatible. La creación se detiene si el nombre o el home están ocupados. El servicio usa `NoNewPrivileges=yes` y `TasksMax=1024` en su cgroup. Esos límites aplican a su árbol.
- Un `/etc/wsl.conf` compatible conserva grupo y ACL. Si debe reemplazarse, el preparador rechaza cambios de grupo, ACL extendida o herencia desde `/etc`. Sin Python o certificados, comprueba conservadoramente grupo y ACL antes de APT. Investiga bloqueos sin retirar permisos.
- Root verifica main y el blob antes de publicar `/usr/local/sbin/luchtar` en directorios protegidos. Su suma local vincula la cuenta y detecta alteraciones accidentales. Ante archivos ajenos o dañados revisa procedencia. El mantenimiento y la recuperación de usuario cargan blobs acreditados bajo el UID operativo sin entregar sus archivos a root.

### Consentimiento y continuidad

La TUI y su texto están bajo control del usuario WSL. Simular su navegación no concede APT. Al proponer paquetes libera bloqueos y termina. PowerShell admite únicamente reparar Git, instalar prerrequisitos de la lista cerrada, refrescar índices o instalar la versión candidata de Git, gh o ADB. Obtiene el destino de la apertura humana y consulta la versión con argumentos fijos y entorno vacío. Solo un clic en **Confirmar** autoriza la propuesta. Cerrar el diálogo, pulsar Intro o pegar texto no la aprueba.

La administración vuelve a validar aislamiento, permisos y paquetes. Para actualizar comprueba versión, gestor y Jobs sin privilegios, conserva el bloqueo de ciclo de vida durante APT y comprueba el resultado. Refrescar índices es otra operación. Cierra builds externos porque el bloqueo solo coordina Luchtar. APT puede dejar cambios parciales.

La preparación usa `systemd-run --scope` y `runuser` con PTY. Al abrir se comprueban usuario, sesión, runtime, socket y gestor. Una invocación sin privilegios permanece hasta EOF durante el diálogo, APT y regreso al menú. Al salir rige el ciclo nativo de WSL. [Systemd por sí solo no mantiene viva la distribución](https://devblogs.microsoft.com/commandline/systemd-support-is-now-available-in-wsl/).

## Herramientas y sesiones

Las [versiones de proveedores](WSL-VALIDATION.md#versiones-de-proveedores) se consultan sin credenciales. Los instaladores y pruebas de versión usan un HOME temporal sin sesiones. Los digests del proveedor y HTTPS dependen de la cadena de suministro de origen. Revisa la fuente y confirma el reemplazo. Preserva prefijos, sesiones y respaldos ante fallos.

La configuración autónoma de Codex afecta a todos los proyectos que usan su hogar. Requiere consentimiento en WSL dedicado. Conserva opciones incompatibles y verifica las [políticas efectivas](https://developers.openai.com/codex/config-basic/) y el encabezado del Job antes de delegar.

## Transporte y revocación

El servidor escucha en loopback por TLS. El túnel verifica su CA dedicada y recibe su clave fuera del entorno de los Jobs. Los permisos privados de instancia, cola y archivos protegen frente a otras cuentas. Los procesos con el mismo UID comparten la frontera de confianza.

El [verificador](src/project_os_bridge/workos_auth.py) exige firma RS256, emisor, audiencia, cliente, sujeto, vigencia y scopes del [alta OAuth](../README.md#conectar-con-chatgpt). Un token ausente o inválido produce 401. Con token válido, la revocación local produce 403. La auditoría registra categorías y códigos sin valores de claims. Para comprobar continuidad tras expirar el token, repite `health` y contrasta eventos de WorkOS antes de atribuir una renovación.

La autorización local admite una identidad WorkOS. Revocar cancela la cola y señala terminación a los Jobs activos. La marca por despacho detecta una revocación seguida de reconexión. Una parada o revocación retira también el marcador suspendido por mantenimiento. Solo puede restaurarse el marcador exacto suspendido. La [quiescencia del cgroup](https://docs.kernel.org/admin-guide/cgroup-v2.html#un-populated-notification) cubre procesos dentro de la unidad. Reconcilia por separado procesos externos y efectos en proveedores. Revoca sesiones en cada servicio cuando proceda. Para reparar TLS o mantenimiento conserva las guardas y sigue la [recuperación local](WSL-VALIDATION.md#mantenimiento-y-recuperación).
