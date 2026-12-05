# Skill: github-traceability

## Para qué sirve
Mantener continuidad verificable con issues, PRs, commits y checks sin state machine propia.

## Cuándo conviene
Crear unidad de trabajo, implementar, revisar, cambiar de agente o preparar cierre.

## Entradas mínimas
Repo, scope autorizado y locator de issue/PR si existe.

## Procedimiento concreto
1. Para tareas con repositorio, consultar issue, PR, commits, diff, checks, findings y bloqueos pertinentes; en un experimento expresamente local y descartable sin repo, omitir consultas GitHub; recuperar la unidad existente y no crear otro PR para el mismo outcome.
2. Para cambios versionados destinados a integración, implementar y validar el alcance autorizado; preparar un commit significativo solo con cambios propios, sin commits vacíos.
3. Aplica la autorización y límites de [trazabilidad central](../../PROJECT_OS.md#trazabilidad-github-obligatoria). Verifica el SHA en GitHub, estado del PR y checks disponibles; registra comandos/tests, resultados y riesgos reales.
4. Si falta acceso, permiso o autorización, continuar el trabajo seguro y reportar **trazabilidad pendiente**, bloqueo y siguiente paso. Un commit solo local no es publicación remota ni entrega completa en GitHub.
5. Si existe issue/PR y publicar está autorizado, crear y verificar un comentario nuevo por cada ejecución material, incluidos intentos fallidos, bloqueos y validaciones fallidas. Registrar resultado, cambios o intento, SHA si existe, tests/checks observados, riesgos y siguiente paso. En el closeout de browser chat, cuando el merge ya proporciona trazabilidad suficiente, no se exige un comentario redundante salvo que el PM lo haya pedido. Nunca editar ni reemplazar entradas anteriores ni usar la descripción del PR como sustituto; evitar duplicar el mismo resultado. Sin acceso o autorización, preparar borrador e informar trazabilidad pendiente. Las consultas o reviews de solo lectura no producen commits. Solo los experimentos expresamente locales y descartables se exceptúan de publicación; si además no hay repositorio, no requieren consultas GitHub. Los cambios destinados a integración no se exceptúan.

## Contrato de templates y verificación

Cuando el PM ratifique o sustituya una decisión material, actualizar el contrato operativo existente y la unidad GitHub afectada con referencia, alcance y estado; conservar historia y verificar publicación. Aplicar [decisiones vigentes y continuidad](../../PROJECT_OS.md#decisiones-vigentes-y-continuidad). No crear un registro paralelo ni inferir permisos.

Aplica la [selección de templates](../../PROJECT_OS.md#selección-de-templates) obligatoriamente a los artefactos GitHub. Usa issue para issues, pull-request para descripción vigente del PR, execution o comment para registro material, review/review-comment para findings, decision para decisiones materiales, merge y close para sus registros, release para preparación de release. Conserva secciones sustantivas y tablas del template elegido; adapta campos y declara evidencia pendiente. Verifica estructura, contenido, permisos y ausencia de datos sensibles antes de publicar; relee el resultado y confirma URL y SHA. Al cambiar materialmente el PR actualiza su resumen y conserva el historial de comentarios. No confundas un texto libre, un commit o un check verde con cumplimiento del template. Si falta capacidad de lectura/publicación informa trazabilidad pendiente; no declares conformidad ni inventes evidencia. Este contrato no cambia por usar Local Bridge, terminal u otro proveedor.

En delegación aplica la [responsabilidad del ejecutor](../../PROJECT_OS.md#trazabilidad-github-obligatoria). Comprueba el usuario efectivo y la visibilidad del destino, lee el SHA remoto antes y después, y verifica autor, marcador, contenido y URL del comentario recuperado. Si el resultado de la escritura es incierto, busca el marcador en todas las páginas de comentarios antes de decidir sobre un reintento. Mantén el informe privado completo recuperable si queda trazabilidad pendiente.

## Publicación de review desde browser chat

El [adapter browser](../../adapters/browser-chat.md) concreta los mecanismos de `review.read` y `review.publish`, incluido el estado **review no publicado**. La autoridad sobre autorización, SHA e idempotencia es [PROJECT_OS.md](../../PROJECT_OS.md#trazabilidad-github-obligatoria). Aplica [review_for_close](../../workflows/review_for_close.md).

Para review y closeout de un PR en browser chat, el [adapter](../../adapters/browser-chat.md#review-y-closeout-en-una-operación) define ejecución, idempotencia, fallback y salida. Aplica los gates de [implementación, testing y review](../../PROJECT_OS.md#implementación-testing-y-review).

## Validación y salida
SHA o URL remotos verificados, issue/PR, enlace al comentario nuevo confirmado o borrador pendiente, checks, tests, fallos y riesgos reales. No inventar resultados ni declarar publicación sin evidencia.

## Riesgos/limitaciones
La skill no concede permisos. Aplica contrato de operación solicitada de PROJECT_OS.md; no mutar por la sola existencia de APIs de escritura.

## Publicación y continuidad seguras
Antes de enviar un commit, review o comentario, inspeccionar proporcionalmente su contenido real por secretos, datos privados y relaciones entre repositorios que no puedan divulgarse. Verificar si los archivos privados ya están bajo seguimiento; `.gitignore` no los retira. Sin autorización o ante posible exposición detener esa publicación y conservar un borrador seguro. Las relaciones técnicas necesarias para continuidad remota deben estar documentadas en Git solo cuando su divulgación esté autorizada; los checkouts y configuraciones locales nunca se publican automáticamente.


## Trazabilidad por repositorio
Cuando una tarea involucre varios repositorios equivalentes, recuperar y reutilizar las unidades existentes de cada uno. Verificar por separado permisos, visibilidad, ramas, modificaciones, commits, PRs, checks y comentarios autorizados. Una autorización o publicación en un repositorio no concede permisos ni acredita resultados en otro. No divulgar rutas locales ni asociaciones privadas.
