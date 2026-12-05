# Adapter: agente de terminal

Aplica [PROJECT_OS.md](../PROJECT_OS.md) como autoridad metodológica. En ejecución adaptativa, este adapter corresponde a Codex ejecutado en terminal; también permite uso directo de terminal solicitado por el PM. Para roles y fallback aplica la [invariancia](../PROJECT_OS.md#invariancia-de-la-metodología-entre-proveedores).

## Recuperación central y bootstrap

Lee la revisión central vigente y verificable de PROJECT_OS.md, workflow, skills, templates y este adapter desde la instalación o referencia canónica verificada, nunca desde un pin del proyecto. Si AGENTS.md contiene copias operativas o pins históricos, no los uses como autoridad: conserva sus reglas técnicas compatibles y adapta el bootstrap solo cuando esté autorizado. En repositorios adoptados, AGENTS.md referencia el adapter central `adapters/terminal-agent.md`; no copies su contenido operativo. Si no puedes verificar la metodología, detén mutaciones. Recupera contexto técnico desde GitHub (agrupado si está disponible) y del checkout autorizado cuando corresponda.

## Capacidades de la superficie

Si la sesión lo permite, inspecciona y edita el checkout, ejecuta comandos y consulta GitHub mediante Git/gh. Comprueba identidad del checkout, rama, git status y worktrees antes de escribir; en ciclo PR usa work/* en el checkout existente, no main; no crees copias, clones ni worktrees adicionales. Aplica la regla central de reutilización de recursos. Respeta el sandbox y conserva cambios ajenos. Ejecuta de forma continua y autónoma, sin avisos previos al PM ni interacción con él durante la ejecución. Respeta permisos efectivos y sandbox; comunica bloqueos al orquestador. Registra resultados, pruebas, exit codes y efectos materiales como evidencia proporcional, identificando comandos solo cuando sean necesarios para verificar o reproducir resultados; distingue ejecución local de publicación remota. Para publicación usa guardas SHA y verifica refs remotas según [trazabilidad](../PROJECT_OS.md#trazabilidad-github-obligatoria).

Reutiliza el contexto agrupado ya verificado si está disponible y consulta fuentes vivas para lo faltante o desactualizado. Si preparas un checkout para un Job, verifica origin, rama, HEAD y SHA exacto; un fetch ordinario autorizado no cambia por sí mismo la rama ni acredita que un Job haya ejecutado. Conserva index y cambios existentes y reconcilia cualquier efecto incierto antes de repetirlo.

Para trabajo versionado, si el PM autoriza una rama de destino, comprueba base y rama y prepara una rama compatible en el checkout existente. Verifica al finalizar rama, descendencia, preservación de cambios y pruebas. Cuando seas el ejecutor delegado, aplica la [publicación del ejecutor](../PROJECT_OS.md#trazabilidad-github-obligatoria) mediante Git/gh nativo según capacidad. Conserva el informe completo en un archivo privado que el orquestador pueda recuperar, incluso si stdout se recorta. Si usas Bridge, vincula el archivo al Job como artefacto y devuelve su ID, tamaño y digest. La CLI de Codex es opcional y usa la misma vía de terminal. Utiliza su configuración, sesión y permisos nativos. Registra el modelo efectivo únicamente si puedes verificarlo.

## Referencias operativas

Aplica obligatoriamente la [selección de templates](../PROJECT_OS.md#selección-de-templates), [adopción y versión](../PROJECT_OS.md#instalación-adopción-y-versión-del-proyecto) y [seguridad y límites](../PROJECT_OS.md#seguridad-transversal-y-límites). Comprueba exclusiones y seguimiento Git mediante git check-ignore y git ls-files antes de escribir archivos privados; no presupongas que el checkout pertenece al dispositivo del PM. Si faltan permisos de sandbox o herramientas, informa la capacidad ausente y conserva el trabajo seguro.

Para desarrollar/revisar el propio kit, una base metodológica posterior al receipt exige procedencia integrada de main canónico verificada; los proyectos usan la instalación central. El diff seleccionado distingue index y worktree. Reconcilia consultas de capacidad interrumpidas sin repetir efectos.
