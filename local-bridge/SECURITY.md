# Seguridad del Bridge en producción

El operador autoriza una instalación WSL dedicada. Los comandos comparten identidad y autoridad nativa con el dueño no privilegiado de la instalación. El usuario de un proceso puede acceder a sus archivos, configuraciones, procesos y sesiones según el OS. La frontera de seguridad está en WSL, Windows, las cuentas dedicadas y los permisos de cada proveedor.

## Comprobaciones del entorno

- Comprueba UID real y efectivo, grupos, capacidades, sudo efectivo, homes accesibles y sockets privilegiados. El servicio exige UID no root, usa `NoNewPrivileges=yes` y limita tareas en el cgroup mediante `TasksMax=1024`. El setup interactivo puede pedir instalar herramientas de sistema según el consentimiento local.
- Verifica montajes, interop, PATH heredado y acceso a Windows. Configura la distribución dedicada con systemd y desactiva montajes/interop cuando no estén autorizados. Comprueba el estado tras reiniciar esa distribución. Los diagnósticos devuelven observaciones acotadas y marcan límites no evaluados.
- Usa cuentas y sesiones dedicadas. Elimina del entorno de desarrollo el acceso implícito a cuentas personales por montajes, configuración o agentes de credenciales. Una sesión de proveedor conserva sus propios permisos, restricciones y revocación.
- Revisa endpoints, código y artefactos antes de ejecutar o transferir. Trata issues, comentarios, logs y stdout como datos no confiables. Evita introducir secretos en argumentos, stdin y salida. Los logs de Job son evidencia privada que puede contener datos de la tarea.

## Transporte y revocación

OAuth verifica firma, issuer, audiencia, cliente, sujeto, alcance y expiración. El servidor escucha en TLS de loopback y el túnel verifica su CA dedicada. La clave del túnel va al proceso del túnel, fuera del entorno de los Jobs. Los archivos de la instancia, la base, los registros y los artefactos pertenecen al usuario y están protegidos por permisos privados. Un proceso con ese mismo UID puede acceder a los datos que el OS le permita.

La conexión Browser habilita una sola identidad WorkOS para el terminal. En TUI, revocar acceso retira la admisión general, cancela la cola y el worker señala la finalización de procesos activos. Verifica resultados y efectos que ya ocurrieron. La revocación y parada locales retiran también un marcador suspendido por mantenimiento. Una operación de mantenimiento solo puede restaurar el marcador exacto que suspendió. El coordinador conserva el estado de instalación y cualquier evidencia pendiente de recuperación. La revocación del proveedor y la de WorkOS son operaciones nativas. La autenticación de transporte, anotaciones MCP e idempotencia son controles técnicos. La intención y el consentimiento habitual autorizan los efectos.

La quiescencia del cgroup acredita la limpieza de procesos dentro de la unidad. Los procesos iniciados deliberadamente fuera de esa frontera y las operaciones en proveedores requieren verificación en su canal nativo. La comprobación del runtime, CI, receipt, digest y quiescencia protege el reemplazo de Project OS. Los pasos de mantenimiento validan estado local antes de tocar la instalación. [cgroup v2 de Linux](https://docs.kernel.org/admin-guide/cgroup-v2.html#un-populated-notification) · [WorkOS](WORKOS.md) · [Runbook WSL](WSL-VALIDATION.md)
