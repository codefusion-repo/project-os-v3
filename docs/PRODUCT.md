# Project OS v3 · producto

La decisión de producción define un entorno WSL dedicado para agentes, con Browser Chat como interfaz de desarrollo y una TUI administrativa. El PM establece objetivos y autoriza efectos mediante la solicitud y el consentimiento habitual. La metodología central se aplica a cualquier ejecutor. [Decisión #117](https://github.com/codefusion-repo/project-os-v3/issues/117)

- Browser puede implementar y revisar remotamente con GitHub Connector o trabajar localmente con Bridge. Una tarea remota puede completarse con Bridge desconectado.
- Local Bridge autentica la conexión, ejecuta un terminal general bajo el usuario WSL, conserva Jobs y evidencia privada, y mantiene su instalación verificada.
- Codex es una CLI opcional. Browser utiliza el mismo entorno para delegar o continuar directamente, previa reconciliación.
- Las herramientas y sus cuentas se configuran en Integraciones y aplican sus permisos nativos. La TUI ofrece asimismo una lista opcional de proyectos, diagnóstico, Job Monitor y actualización.
- La TUI conserva la jerarquía visual del MVP: paleta, encabezado, estados observados, descripciones por acción y selección contextual. Los estados de servicio y conexión no son equivalentes; solo una observación autenticada vinculada a la invocación vigente acredita conexión Browser. Las pantallas de producción no recuperan controles de permisos ni acciones duplicadas del MVP.
- Las acciones de integración distinguen Configurar, Verificar, Reconectar y Desconectar. Local Bridge ofrece esas acciones según el estado; Desconectar retira acceso y detiene el servicio, Reconectar reutiliza la instancia y restablece el servicio y acceso, y Opciones avanzadas contiene mantenimiento remoto. No se reemplazan las identidades ni la evidencia al reconectar.
- Los prototipos pueden crearse en carpetas sin Git. El trabajo versionado conserva la unidad GitHub, la revisión independiente y los controles de integración. Los artefactos se conservan y entregan de forma independiente. La identidad receptora verifica el acceso y los bytes cuando el resultado incluye recepción privada.

La instalación limpia en WSL es el recorrido de producción. Las revisiones compatibles de producción se actualizan y restauran mediante receipts, CI, digest del wheel y quiescencia. Las decisiones y evidencias del MVP se conservan en Git y GitHub. [Contrato Bridge](../local-bridge/README.md) · [Metodología](../PROJECT_OS.md) · [Validación de instalación](../local-bridge/WSL-VALIDATION.md)
