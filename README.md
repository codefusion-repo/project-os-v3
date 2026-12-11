# Project OS v3

Proyecto open source mantenido por [CodeFusion](https://github.com/codefusion-repo). Código y documentación propios bajo [Apache License 2.0](LICENSE). La [política de marca](TRADEMARKS.md) distingue las distribuciones oficiales de las derivadas.

Metodología común y entorno de desarrollo para agentes. Browser puede trabajar remotamente mediante GitHub Connector o usar el terminal general del Bridge en WSL. Codex CLI es opcional. La interfaz administrativa configura herramientas y observa Jobs.

## Estado del proyecto

La arquitectura de producción cuenta con [aceptación operativa C01–C10](https://github.com/codefusion-repo/project-os-v3/issues/117#issuecomment-7455433897). Los ciclos reales de preview, publicación y restauración de Vercel, Cloudflare, Netlify y Firebase Hosting cuentan con [aceptación operativa](https://github.com/codefusion-repo/project-os-v3/issues/80#issuecomment-7457008764). El desarrollo continúa en GitHub. El canal vigente es main protegido. Consulta el [contrato de producto](docs/PRODUCT.md). No se garantiza estabilidad de todas las integraciones ni soporte comercial. El entorno de producción utiliza WSL2 dedicado; no se requiere acceso a cuentas ni proyectos privados de CodeFusion.

## Instalar y actualizar

Usa Ubuntu WSL2 dedicado con systemd, Git, curl y Python 3.12 con venv. Ejecuta el mismo comando como usuario no privilegiado desde cualquier carpeta.

```sh
project_os_entry=$(/usr/bin/curl --disable --fail --silent --show-error --proto '=https' --max-time 30 \
  'https://raw.githubusercontent.com/codefusion-repo/project-os-v3/b039f85e28ecaf89a6126296fd4ec1df2e897025/local-bridge/src/project_os_bridge/distribution.py') &&
  /usr/bin/python3 -I -B -c "$project_os_entry"
```

Abre la TUI con `"$HOME/.local/bin/project-os-v3"`. Puedes volver a ejecutar el comando anterior o elegir **Actualización** en la TUI. Si la instalación ya está al día, conserva sus refs, entornos y configuración. Si hay una revisión nueva, el instalador comprueba su CI integrado y solicita confirmación. Una actualización con Bridge usa el mantenimiento nativo e informa el ID desde el que se consulta el resultado.

El punto de entrada del comando está fijado a una revisión inmutable elegida por el mantenedor. Esa es la confianza inicial que aceptas al ejecutar el comando oficial. El script acredita el HEAD exacto de main antes de ejecutar código candidato. Si main cambia, el CI no acredita esa revisión o el receipt ha vencido, conserva la instalación existente y espera a que main tenga evidencia válida. [Confianza y recuperación](local-bridge/WSL-VALIDATION.md#mantenimiento-y-recuperación)

La distribución privada queda en `~/project-os-v3`. El alta de la TUI funciona sin Bridge, cuentas de proveedores ni herramientas opcionales. Configura solo las integraciones que necesites. Usa rutas distintas para tus clones de desarrollo. [Instalación opcional de Bridge](local-bridge/README.md) · [Sesiones nativas](local-bridge/WSL-VALIDATION.md#configuración-y-recuperación-de-sesiones-nativas)

## Usar la metodología

Lee [PROJECT_OS.md](PROJECT_OS.md) y [AGENTS.md](AGENTS.md). En repositorios adoptados conserva las reglas técnicas y referencia la instalación central vigente. Browser puede recuperar la metodología mediante `methodology_context` cuando Bridge está disponible. También puedes leer Markdown directamente o preparar un prompt privado con la CLI.

```sh
project-os-v3 --list
project-os-v3 --repo owner/repo --workflow implement --locator 42
```

La intención y la autorización de la superficie delimitan efectos. Para trabajo versionado conserva issue, rama, PR, revisión y evidencia según el workflow. Un prototipo local descartable puede trabajarse y entregarse sin repositorio.

## Desarrollo del kit

Usa la revisión central integrada, el workflow y las reglas del checkout. La aceptación operativa de producción se registra en GitHub. La configuración local y las credenciales permanecen privadas. [Producto](docs/PRODUCT.md) · [Contrato Bridge](local-bridge/README.md) · [Seguridad](local-bridge/SECURITY.md)

## Comunidad y licencia

- [Contribuir](CONTRIBUTING.md) · [Código de conducta](CODE_OF_CONDUCT.md) · [Gobernanza](GOVERNANCE.md).
- [Soporte](SUPPORT.md) · [Reporte privado de vulnerabilidades](SECURITY.md).
- [Apache-2.0](LICENSE) · [Avisos](NOTICE) · [Componentes de terceros](THIRD_PARTY_NOTICES.md) · [Marca](TRADEMARKS.md).

El software puede utilizarse, modificarse y distribuirse comercialmente según Apache-2.0. El nombre y la identidad oficial no se licencian como marca mediante Apache-2.0. Los servicios de terceros tienen sus propios términos.
