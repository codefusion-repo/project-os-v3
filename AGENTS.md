# Agente de terminal

Antes de actuar, recupera y aplica el único documento central de `codefusion-repo/project-os-v3`, `PROJECT_OS.md`.

Ejecuta `luchtar --methodology` y comprueba el éxito de la lectura y el SHA central. Si la cabecera indica una edición local, distingue el blob original de la versión privada y del SHA-256 del Markdown efectivo. No copies el texto privado en archivos del proyecto ni lo publiques. Con `methodology_context()` comprueba la misma identidad si está disponible. En un Job conserva la versión asignada al admitirlo.

Aplica la edición efectiva solo después de verificar la base oficial y su procedencia. Una personalización no concede permisos operativos. Sin la instalación local, GitHub solo permite comprobar el original integrado de `codefusion-repo/project-os-v3`. Indica que la personalización no está disponible. Si se detecta un conflicto o un error de integridad, detén las mutaciones y pide resolverlo en la TUI.

Si no puedes verificar la procedencia y la revisión, detén las mutaciones e informa el motivo.

## Notas técnicas del proyecto

### Documentación de Luchtar

El [README](README.md) cubre el recorrido completo de usuario. Consulta [producto y CLI](docs/PRODUCT.md), [MCP](local-bridge/README.md), [seguridad](local-bridge/SECURITY.md), [aceptación y recuperación](local-bridge/WSL-VALIDATION.md) y [despliegues](docs/PRODUCT.md#despliegue-web) según el contrato afectado.

Mantén una fuente por tema. Integra primero en la existente, elimina material sustituido y actualiza enlaces, anchors, sitio, código y pruebas en el mismo cambio. Contrasta instrucciones con implementación y fuentes oficiales. Distingue Luchtar de su metodología Project OS. Conserva identificadores técnicos y atribuciones. Usa Git para la historia. No publiques configuración privada ni acredites aceptación física mediante documentación.
