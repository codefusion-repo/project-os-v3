# Project OS v3

Entorno de desarrollo con agentes de IA. Desde Browser Chat puedes coordinar implementación, revisión, testing y entrega con evidencia verificable. Una instalación central proporciona la metodología; Local Bridge permite ejecutar Jobs locales y delegar implementación a Codex cuando está autorizado.

## Instalar y actualizar

Requisitos: Ubuntu dedicado en WSL2, usuario no root, systemd, Git, Python 3.9+ y soporte venv. Usa una distribución dedicada con `automount.enabled=false`, `interop.enabled=false` y `appendWindowsPath=false` en `/etc/wsl.conf`; aplica los cambios reiniciando solo esa distribución. Esta separación no es un sandbox frente a código hostil. Consulta los [requisitos y recuperación avanzada](docs/PRODUCT.md#instalación-proveedores-y-actualización).

Desde Ubuntu, instala los prerrequisitos faltantes con los paquetes oficiales. Para una primera instalación:

```bash
git clone --branch main https://github.com/codefusion-repo/project-os-v3.git "$HOME/project-os-v3-central"
cd "$HOME/project-os-v3-central"
git rev-parse HEAD
cat install.sh
```

Tras verificar el código y la revisión integrada:

```bash
./install.sh
export PATH="$HOME/.local/bin:$PATH"
project-os-v3
```

La TUI guía la configuración inicial y la administración posterior. Elige únicamente las integraciones que necesites; reutiliza tu instalación existente. Para actualizar, usa **Actualización** en la TUI o el [mantenimiento autorizado del Bridge](local-bridge/README.md#single-installation-maintenance) según corresponda. No reinstales un entorno funcional.

## Integraciones

Git y GitHub (CLI, SSH y conector), Codex, Local Bridge, Infisical, Resend, Google Drive, Supabase, Vercel y ADB. Su disponibilidad depende de configuración, autenticación y permisos efectivos; algunas capacidades tienen aceptación operativa pendiente.

## Usar diariamente

Configura tu proyecto de ChatGPT con el [adapter Browser Chat](adapters/browser-chat.md) de la revisión central instalada y conecta las herramientas autorizadas. Pide directamente una operación indicando el repositorio y, cuando corresponda, el issue o PR. Por ejemplo: «Implementa el issue 64 de owner/repo y prepara el PR para revisión».

Browser recupera el contexto y la [metodología central](PROJECT_OS.md), selecciona el ejecutor autorizado y verifica los resultados. Usa `project-os-v3` cuando necesites administrar proyectos, proveedores, permisos, Jobs, diagnóstico o mantenimiento; no es necesario generar prompts en la terminal.

## Referencias

[Producto y arquitectura](docs/PRODUCT.md) · [Local Bridge](local-bridge/README.md) · [Seguridad](local-bridge/SECURITY.md) · [CLI no interactiva](docs/PRODUCT.md#uso-no-interactivo)
