# Skill: github-traceability

## Para qué sirve
Mantener continuidad verificable con issues, PRs, commits y checks de GitHub.

## Cuándo conviene
Al preparar trabajo, implementar, revisar, cambiar de ejecutor o cerrar. Un experimento expresamente local y descartable sin repositorio queda exento.

## Entradas mínimas
Objetivo y alcance autorizado, repositorios y unidad viva existente. Pide un locator solo ante ambigüedad material sin resolver.

## Procedimiento concreto
1. Aplica [repo-context](../repo-context/SKILL.md) por repositorio. Comprueba identidad, visibilidad, rama, SHA y permisos efectivos. Reutiliza issue y PR. Aplica [decisiones vigentes](../../PROJECT_OS.md#decisiones-vigentes-y-continuidad) al actualizar el contrato y la unidad cuando cambie una decisión del PM.
2. Sigue la [trazabilidad central](../../PROJECT_OS.md#trazabilidad-github-obligatoria), incluida delegación. Para integración, prepara únicamente cambios propios, revisa el diff y publica un commit significativo en la rama de trabajo con guarda SHA. Comprueba el remoto y sus checks.
3. Aplica la [selección obligatoria de templates](../../PROJECT_OS.md#selección-de-templates). Conserva sus secciones sustantivas y tablas de evidencia. Actualiza la descripción vigente del PR cuando corresponda. Registra cada ejecución material autorizada con un comentario nuevo, incluidos fallos y bloqueos. No edites el historial ni dupliques un resultado ya registrado por review o merge según la operación solicitada.
4. Para revisión y cierre aplica [review_for_close](../../workflows/review_for_close.md). El [adapter Browser](../../adapters/browser-chat.md#review-y-closeout-en-una-operación) concreta lectura, publicación, idempotencia y salida de esa superficie.
5. Antes de publicar inspecciona contenido, archivos rastreados y relaciones divulgables. Después relee autor, URL, marcador, contenido y SHA. Si el resultado es incierto, busca el identificador en todas las páginas antes de reintentar.

## Validación y salida
Enlaza unidad, commit, comentario o review y checks comprobados. Distingue pruebas reales, fallos y límites. Sin confirmación conserva un borrador privado recuperable e informa trazabilidad pendiente, referencia, causa y siguiente acción.

## Riesgos/limitaciones
Una consulta de solo lectura no publica. Un commit local no acredita entrega remota. No divulgues secretos, rutas ni relaciones privadas. Permisos y resultados de un repositorio no se trasladan a otro.
