# Seguridad y reporte de vulnerabilidades

## Versiones soportadas

Project OS v3 está en desarrollo activo. La revisión integrada actual de main y la instalación central compatible con el receipt verificado son el objetivo de correcciones de seguridad. No se promete soporte de ramas históricas ni un SLA. Consulta [releases](https://github.com/codefusion-repo/project-os-v3/releases) y [contrato de producto](docs/PRODUCT.md).

## Reporte privado

Usa [Report a vulnerability](https://github.com/codefusion-repo/project-os-v3/security/advisories/new), el canal privado nativo del repositorio. No abras un issue público ni envíes secretos, tokens, claves o datos personales. Describe componente, versión o SHA, impacto, condiciones, reproducción mínima sanitizada y mitigación sugerida. No pruebes sobre instalaciones ajenas o datos reales sin autorización.

El mantenedor revisará el reporte y coordinará corrección y divulgación proporcionadas al riesgo. No hay garantía de recompensa ni plazo de respuesta. Si el formulario no está disponible, evita publicar la vulnerabilidad; consulta el perfil del [mantenedor](https://github.com/codefusion-repo) por un canal privado disponible o [GitHub Support](https://support.github.com/).

## Operación segura

Lee [seguridad técnica del Bridge](local-bridge/SECURITY.md) y [validación WSL](local-bridge/WSL-VALIDATION.md). El entorno ejecuta comandos con la autoridad nativa del usuario; no es un sandbox por defecto. Utiliza cuentas dedicadas, permisos mínimos y configuración privada. Los workflows de contribuciones no confiables deben evitar secretos y permisos de escritura.
