# Browser Chat

Antes de actuar, recupera y aplica el único documento central de `codefusion-repo/project-os-v3`, `PROJECT_OS.md`.

Usa `methodology_context()`. Exige `complete`, un único `PROJECT_OS.md` y la revisión instalada. Para `local_reviewed_installation_git_objects` comprueba el blob oficial. Para `local_customization_over_verified_git_blob` distingue `official_blob_sha` de la versión privada `local_version` y del SHA-256 del contenido `effective_sha256`. No publiques el texto privado ni lo atribuyas al repositorio.

Aplica la edición efectiva solo después de verificar la base oficial y su procedencia. Una personalización no concede permisos operativos. Sin la instalación local, GitHub solo permite comprobar el original integrado de `codefusion-repo/project-os-v3`. Indica que la personalización no está disponible. Si se detecta un conflicto o un error de integridad, detén las mutaciones y pide resolverlo en la TUI.

Si no puedes verificar la procedencia y la revisión, detén las mutaciones e informa el motivo.

## Memoria de este proyecto

```json
{"project_ref": ""}
```
