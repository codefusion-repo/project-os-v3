# Validación y recuperación de producción en WSL

## Instalación y salud

En una distribución nueva y dedicada, confirma WSL2, usuario no root, systemd de usuario y los límites de [seguridad](SECURITY.md). Las opciones `[automount] enabled=false` y `[interop] enabled=false` con `appendWindowsPath=false` requieren comprobar los efectos tras reiniciar la distribución. Usa herramientas nativas ya instaladas cuando sean apropiadas.

1. Sigue el [setup](README.md#instalación-limpia) desde una revisión integrada. Guarda SHA y hash de wheel observados y comprueba que las preferencias pueden comenzar vacías.
2. Prepara la instancia privada y conecta Browser. Correlaciona el estado local del servicio con una llamada autenticada `health`. Comprueba el SHA y `complete` de la metodología. Comprueba también HTTP 401 sin credencial y 403 al revocar localmente un token todavía válido. Restaura el acceso solo si la prueba lo autoriza.
3. Desde Browser, ejecuta una tarea autorizada en carpeta no Git y otra sobre el checkout existente. Observa persistencia tras la espera, exit codes, logs paginados, cancelación en cola y activa y reconciliación tras reinicio. Registra el mismo Job en la TUI. Verifica la quiescencia local y cualquier efecto en proveedor antes de volver a actuar.
4. Usa GitHub Connector con Bridge desconectado. Con Bridge, prueba la lectura agrupada de issues y comentarios de un repo accesible fuera de la lista opcional. Lee archivos técnicos por medios nativos. Verifica operaciones de lectura de GitHub, Infisical y Vercel con cuentas del agente. Conserva una denegación real si ocurre.
5. En Browser directo, construye un APK autónomo e instalable en carpeta sin Git y prueba otro build de checkout existente. Acredita Flutter y Expo/React Native según toolchains disponibles. Registra tamaño y SHA-256 y verifica la entrega privada de los mismos bytes, incluso tras un intento de entrega fallido. Incluye evidencia de Codex opcional o del fallback observado cuando corresponda.

Las suites en temporales comprueban contratos, lifecycle y seguridad. Registra la ejecución real por separado de los dobles de proveedor o de setup. La aceptación de la unidad y el cierre se rigen por la revisión de GitHub y la autorización vigente.

## Herramientas y SDKs

**Entorno y diagnóstico → SDKs y herramientas de build** indica qué ejecutables resuelve la TUI y orienta la preparación. Reutiliza herramientas instaladas. Si una ruta o variable de SDK existe solo en la shell interactiva, configura sus valores nativos para systemd de usuario mediante `~/.config/environment.d/`, con rutas absolutas. Recarga la configuración de usuario, abre de nuevo la TUI y reinicia el Bridge cuando sus Jobs estén inactivos. Comprueba desde un Job `command -v` y las versiones de las herramientas requeridas. Prueba los clientes instalados con `project-os-drive --help` y `project-os-resend --help`. `github_context` usa el mismo `gh` y su sesión nativa en disco. El verificador de mantenimiento conserva el PATH del sistema. [Entorno de servicios de usuario de systemd](https://freedesktop.org/software/systemd/man/latest/environment.d.html)

- Flutter/Dart. Reutiliza el SDK Flutter, agrega su `bin` al PATH del servicio y ejecuta `flutter doctor` para identificar componentes de Android pendientes. [Preparación de Flutter para Android](https://docs.flutter.dev/platform-integration/android/setup)
- Android. Selecciona el JDK y SDK que requiere el proyecto. Comprueba `javac`, `JAVA_HOME` y `ANDROID_HOME`. Usa el gestor nativo para preparar la plataforma y los build-tools requeridos. Si el proyecto incluye `gradlew`, ejecuta su wrapper. [Herramientas de Android](https://developer.android.com/tools) · [Gradle Wrapper](https://docs.gradle.org/current/userguide/gradle_wrapper.html)
- Expo/React Native. Usa la versión de Node indicada por el proyecto y su gestor de paquetes. Prepara las dependencias y usa las CLI locales del proyecto para el build. [Expo local](https://docs.expo.dev/guides/local-app-development/) · [Entorno React Native](https://reactnative.dev/docs/set-up-your-environment)

## Mantenimiento y recuperación

La TUI consulta CI y main. El coordinador de producción usa una instalación canónica revisada, detiene el servicio, verifica locks y cola, conserva el runtime anterior y valida los receipts. Usa `maintenance_status` con la clave original después de un corte de transporte. Solo las revisiones con el mismo contrato de estado participan en actualización y rollback.

Si la actualización queda pendiente de recuperación, comprueba los registros privados en `service/maintenance`, el SHA del checkout y el receipt. Conserva el guard de instalación y el backup offline para diagnosticar. El CLI `local-bridge/scripts/install.sh --help` enseña las acciones del coordinador. Usa el SHA exacto y el intérprete ligado al servicio. Los cambios de identidad, estado o digest requieren reconciliación antes de iniciar el servicio. Conserva la misma base de Jobs y las sesiones. Un rollback puede dejar checkout integrado más nuevo con el wheel anterior retenido, identificado por receipt.

Si el servicio pierde un Job, consulta `get_job_evidence` y `reconcile_job`. Preserva los procesos y los archivos aún necesarios para comprobar el resultado. El runner nunca reejecuta trabajo despachado. Para artefactos usa el registro original, comprueba los bytes y reconcilia los efectos de entrega mediante el identificador nativo guardado.

Ver [contrato Bridge](README.md), [WorkOS](WORKOS.md) y [operación remota WSL](REMOTE-WSL.md).
