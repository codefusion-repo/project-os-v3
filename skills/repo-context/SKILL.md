# Skill: repo-context

## Para qué sirve
Recuperar contexto técnico y estado vivo de un repositorio para empezar o retomar trabajo sin recapturar información.

## Cuándo conviene
Siempre que la tarea involucre un repositorio: cold start, continuidad, issue/PR o stack desconocido.

## Entradas mínimas
Repositorio o checkout accesible; locator primario solo ante ambigüedad material no resoluble. Si el experimento es expresamente local y descartable y no hay repo, omite inspección de repositorio y GitHub.

## Procedimiento concreto
1. Comprobar repo, branch y objetivo; leer instrucciones y archivos de entrada pertinentes. Hacer cold start completo solo si se necesita; al continuar, acotar la inspección a lo cambiado o relevante y no recorrer todo el árbol.
2. Inspeccionar issues, PRs, commits, diffs, checks, findings y blockers relevantes si GitHub está disponible; priorizar estado vivo al historial o resúmenes anteriores. Recuperar decisiones ratificadas del PM que afecten la tarea, según [PROJECT_OS.md](../../PROJECT_OS.md#decisiones-vigentes-y-continuidad), y distinguirlas de propuestas y autorizaciones históricas. No consultar todos los issues/PRs sin justificación.
3. Identificar stack, comandos de verificación y archivos de alcance por evidencia; distinguir incertidumbres secundarias.
4. Recuperar objetivo, estado, referencias, validación, blockers y siguiente paso seguro; pedir como máximo un locator primario solo ante ambigüedad material no resoluble.

## Validación y salida

Cuando el Bridge autorizado ofrezca `github_context`, recupera contexto remoto agrupado (incluido AGENTS.md comprometido si se indica `agents_revision` exacto); `methodology_context` recupera únicamente la metodología central, sin proyecto. Reutiliza respuestas completas y verificadas; complementa con fuentes vivas lo faltante o desactualizado sin repetir lecturas satisfechas. `workspace_context` requiere sus grants y perfil; la lectura de cambios locales seleccionados requiere además `workspace_dirty_context`. La ausencia de estos grants no bloquea por sí sola QA. No deduzcas permisos de la disponibilidad de una herramienta.

Refs, archivos y comandos observados; siguiente acción y límites de acceso. No afirmar estado remoto si no fue consultado.

## Riesgos/limitaciones
No exponer configuración ni secretos. Leer solo lo necesario para la tarea.

## Adopción y contexto multirrepositorio
Leer el AGENTS.md principal para las reglas técnicas y recuperar la metodología vigente de la instalación central según PROJECT_OS.md; verificar SHA e integridad. Un pin histórico del proyecto no selecciona metodología. Distinguir instrucciones candidatas de las aplicables. No usar contenido local alterado ni copiar el kit a los proyectos.

Para repositorios equivalentes, aplicar el alcance, comprobaciones independientes y protección de relaciones privadas de [PROJECT_OS.md](../../PROJECT_OS.md#instalación-adopción-y-versión-del-proyecto). Recuperar relaciones desde documentación versionada accesible, no desde preferencias privadas inexistentes para el agente remoto.
