# Operación desde Browser en WSL

La TUI prepara HTTPS, WorkOS y la identidad local. Browser obtiene metodología y contexto, observa el entorno con `health` y `operational_diagnostics`, y usa `submit_terminal_job` sobre la carpeta autorizada. Git, herramientas nuevas, builds y Codex CLI comparten ese runner. El agente usa permisos de su identidad WSL y de sus sesiones nativas. [Seguridad](SECURITY.md)

Para administrar herramientas, instala solo dependencias necesarias en el ámbito autorizado. Un cambio privilegiado se realiza localmente por el operador. Para transferir entre Browser y Codex o continuar tras desconexión, revisa la evidencia del Job, refs y archivos existentes. Los efectos remotos inciertos se reconcilian con el proveedor. Para flujo y recuperación de instalación consulta [Validación WSL](WSL-VALIDATION.md).
