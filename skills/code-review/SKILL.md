# Skill: code-review

## Para qué sirve
Detectar defectos, regresiones y problemas de mantenibilidad mediante inspección real.

## Cuándo conviene
Review de PR, diff significativo o verificación posterior a corrección.

## Entradas mínimas
Base/head o archivos/diff, criterios, checks reales.

## Procedimiento concreto
1. Leer diff y el código final alrededor de áreas modificadas; inspeccionar tests y checks asociados.
2. Contrastar el cambio con los [criterios de ingeniería](../../PROJECT_OS.md#criterios-de-ingeniería) y buscar fallos de lógica, casos límite, autenticación, permisos, rendimiento y experiencia de desarrollo.
3. Ubicar cada hallazgo en el diff y fundamentarlo con un escenario reproducible o evidencia directa del código.
4. Ordenar por severidad/impacto y separar bloqueante/no bloqueante.
5. Indicar decisión y limitaciones. Las correcciones vuelven al mismo PR.

## Validación y salida
Sustentar la decisión en la inspección directa del cambio. Al publicar, seguir la [selección de templates](../../PROJECT_OS.md#selección-de-templates).

## Riesgos/limitaciones
No divulgar secretos del diff ni etiquetar tests como pasados sin observar CI/comandos.
