# Project OS v3

Proyecto open source mantenido por [CodeFusion](https://github.com/codefusion-repo). Código y documentación propios bajo [Apache License 2.0](LICENSE). La [política de marca](TRADEMARKS.md) distingue las distribuciones oficiales de las derivadas.

Metodología común y entorno de desarrollo para agentes. Browser puede trabajar remotamente mediante GitHub Connector o usar el terminal general del Bridge en WSL. Codex CLI es opcional. La interfaz administrativa configura herramientas y observa Jobs.

## Estado del proyecto

La arquitectura de producción cuenta con [aceptación operativa C01–C10](https://github.com/codefusion-repo/project-os-v3/issues/117#issuecomment-7455433897). Los ciclos reales de preview, publicación y restauración de Vercel, Cloudflare, Netlify y Firebase Hosting cuentan con [aceptación operativa](https://github.com/codefusion-repo/project-os-v3/issues/80#issuecomment-7457008764). El desarrollo continúa en GitHub. El canal vigente es main protegido. Consulta el [contrato de producto](docs/PRODUCT.md). No se garantiza estabilidad de todas las integraciones ni soporte comercial. El entorno de producción utiliza WSL2 dedicado; no se requiere acceso a cuentas ni proyectos privados de CodeFusion.

## Instalar y actualizar

Usa Ubuntu WSL2 dedicado con systemd, Git y Python 3.12 con venv. Ejecuta estos comandos como usuario sin privilegios.

```sh
git clone https://github.com/codefusion-repo/project-os-v3.git
cd project-os-v3
./install.sh
```

Abre una shell nueva y ejecuta `project-os-v3` para entrar a la TUI. Para actualizar, vuelve a ejecutar `./install.sh` desde el mismo clon o elige **Actualización** en la TUI. Si la instalación está al día, conserva sus refs, entornos y configuración. Con Bridge preparado, el mantenimiento nativo informa el ID de la solicitud.

La distribución privada queda en `~/.local/share/luchtar` y el clon fuente queda intacto. El alta de la TUI funciona sin Bridge, cuentas de proveedores ni herramientas opcionales. [Instalación opcional de Bridge](local-bridge/README.md#instalación-limpia) · [Confianza y recuperación](local-bridge/WSL-VALIDATION.md#mantenimiento-y-recuperación)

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
