# Project OS v3

Project OS v3 es un entorno de desarrollo con agentes de IA, pensado para operar proyectos reales desde ChatGPT Browser Chat sin depender de una conversación específica. La metodología central verificable, GitHub (issues, PRs, commits y checks) y la evidencia durable de Jobs permiten retomar trabajo desde una conversación independiente sin reconstruir manualmente su historial.

- **Entorno guiado:** prepara WSL2, adopta proyectos y configura herramientas y proveedores reales con una TUI administrativa.
- **Ejecución híbrida:** Browser implementa directamente mediante conectores y Local Bridge, o delega a Codex local cuando está autorizado y disponible. Usar Browser para tareas adecuadas puede reducir el consumo de cuota Codex; no implica cuota ilimitada de ChatGPT ni un ahorro medido.
- **Operación remota:** consulta contexto, aplica cambios autorizados, ejecuta testing y compilaciones mediante perfiles registrados y recupera evidencia verificable. Incluye builds Android QA y entrega privada; la disponibilidad depende de los permisos, herramientas y recursos efectivos.

## Instalar y actualizar

Requisitos: Ubuntu dedicado en WSL2, usuario no root, systemd, Git, Python 3.9+ y soporte venv. Usa una distribución dedicada con `automount.enabled=false`, `interop.enabled=false` y `appendWindowsPath=false` en `/etc/wsl.conf`; aplica los cambios reiniciando solo esa distribución. Esta separación no es un sandbox frente a código hostil. Consulta los [requisitos y recuperación avanzada](docs/PRODUCT.md#instalación-proveedores-y-actualización).

Desde Ubuntu, Git debe estar disponible para clonar. El instalador detecta Python/venv faltantes y ofrece instalarlos desde apt oficial en Ubuntu interactivo (sudo explícito); en modo no interactivo informa el requisito. Para una primera instalación:

```bash
command -v git >/dev/null 2>&1 || (sudo apt-get update && sudo apt-get install git)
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

Git y GitHub (sesión CLI HTTPS compartida con Bridge), Codex, Local Bridge, Infisical, Resend, Google Drive, Supabase, Vercel y ADB. La TUI guía la configuración y el enrolamiento de las integraciones elegidas. El alta inicial propone las cinco capacidades de instalación y las capacidades aplicables al proyecto en selecciones agrupadas; el operador puede desmarcarlas antes de confirmar. La edición posterior conserva la selección vigente, incluidas las revocaciones. Las capacidades propuestas no acreditan autorización del proveedor. En ChatGPT utiliza el conector **GitHub** para operar el repositorio, **Project OS Local Bridge OAuth** para contexto y operaciones locales tipadas, e **Infisical Skills** cuando trabajes con Infisical. Los conectores no transfieren permisos entre sí. La disponibilidad depende de configuración, autenticación y permisos efectivos; algunas capacidades tienen aceptación operativa pendiente.

## Roadmap

Los despliegues web multiproveedor ([#80](https://github.com/codefusion-repo/project-os-v3/issues/80)) y la publicación en Google Play ([#81](https://github.com/codefusion-repo/project-os-v3/issues/81)) son funcionalidades futuras. La configuración actual de CLI y conectores, los builds QA y su entrega no equivalen a despliegue o publicación productiva automatizada.

## Usar diariamente

Configura tu proyecto de ChatGPT con el [adapter Browser Chat](adapters/browser-chat.md) de la revisión central instalada y conecta las herramientas autorizadas. Pide directamente una operación indicando el repositorio y, cuando corresponda, el issue o PR. Por ejemplo: «Implementa el issue 64 de owner/repo y prepara el PR para revisión».

Browser recupera el contexto y la [metodología central](PROJECT_OS.md), selecciona el ejecutor autorizado y verifica los resultados. Usa `project-os-v3` cuando necesites administrar proyectos, proveedores, permisos, Jobs, diagnóstico o mantenimiento; no es necesario generar prompts en la terminal.

## Referencias

[Producto y arquitectura](docs/PRODUCT.md) · [Local Bridge](local-bridge/README.md) · [Seguridad](local-bridge/SECURITY.md) · [CLI no interactiva](docs/PRODUCT.md#uso-no-interactivo)
