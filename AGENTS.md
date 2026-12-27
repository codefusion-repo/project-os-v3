# Agente de terminal

Antes de actuar, recupera y aplica el único documento central de `codefusion-repo/project-os-v3`, `PROJECT_OS.md`.

Ejecuta `luchtar --methodology` y comprueba que la lectura verificada termine correctamente y muestre el SHA central. Si dispones de `methodology_context()`, puedes usar su respuesta completa para la misma revisión. Sin instalación, verifica el archivo en la revisión integrada aplicable del repositorio canónico.

Si no puedes verificar la procedencia y la revisión, detén las mutaciones e informa el motivo.

## Notas técnicas del proyecto

### Documentación de Luchtar

El [README](README.md) cubre el recorrido completo de usuario. Consulta [producto y CLI](docs/PRODUCT.md), [MCP](local-bridge/README.md), [seguridad](local-bridge/SECURITY.md), [aceptación y recuperación](local-bridge/WSL-VALIDATION.md) y [despliegues](local-bridge/WEB-DEPLOYMENT.md) según el contrato afectado.

Mantén una fuente por tema. Integra primero en la existente, elimina material sustituido y actualiza enlaces, anchors, sitio, código y pruebas en el mismo cambio. Contrasta instrucciones con implementación y fuentes oficiales. Distingue Luchtar de su metodología Project OS. Conserva identificadores técnicos y atribuciones. Usa Git para la historia. No publiques configuración privada ni acredites aceptación física mediante documentación.
