# Project OS v3

Proyecto open source mantenido por [CodeFusion](https://github.com/codefusion-repo). Código y documentación propios bajo [Apache License 2.0](LICENSE). La [política de marca](TRADEMARKS.md) distingue las distribuciones oficiales de las derivadas.

Metodología común y entorno de desarrollo para agentes. Browser puede trabajar remotamente mediante GitHub Connector o usar el terminal general del Bridge en WSL. Codex CLI es opcional. La interfaz administrativa configura herramientas y observa Jobs.

## Estado del proyecto

La arquitectura de producción cuenta con [aceptación operativa C01–C10](https://github.com/codefusion-repo/project-os-v3/issues/117#issuecomment-7455433897). Los ciclos reales de preview, publicación y restauración de Vercel, Cloudflare, Netlify y Firebase Hosting cuentan con [aceptación operativa](https://github.com/codefusion-repo/project-os-v3/issues/80#issuecomment-7457008764). El desarrollo continúa en GitHub. Consulta [producto](docs/PRODUCT.md) y [releases oficiales](https://github.com/codefusion-repo/project-os-v3/releases). No se garantiza estabilidad de todas las integraciones ni soporte comercial. El entorno de producción utiliza WSL2 dedicado; no se requiere acceso a cuentas ni proyectos privados de CodeFusion.

## Instalar y actualizar

Usa Ubuntu WSL2 dedicado con systemd, Git, Python 3.12 con venv y un usuario no privilegiado. Clona el repositorio canónico en el filesystem Linux. Comprueba que el SHA de main tiene revisión y CI satisfactorios antes de instalar; revisa el instalador.

```sh
git clone --branch main https://github.com/codefusion-repo/project-os-v3.git
cd project-os-v3
git rev-parse HEAD
```

Comprueba la revisión y los checks de ese SHA en GitHub. Introduce exactamente el SHA aprobado (40 caracteres) en el siguiente paso; no sustituyas un SHA revisado por otro más nuevo sin verificarlo.

```sh
REVIEWED_SHA=SHA_COMPLETO_REVISADO
./install.sh "$REVIEWED_SHA"
project-os-v3
```

En Integraciones configura las herramientas necesarias. Configura la cuenta operativa dedicada de cada proveedor que uses y selecciona el recurso explícitamente. AWS CLI v2, OCI CLI y gcloud se instalan solo cuando los eliges. [Sesiones nativas](local-bridge/WSL-VALIDATION.md#configuración-y-recuperación-de-sesiones-nativas). Si quieres acceso local desde Browser, prepara Local Bridge, vincula el conector WorkOS y verifica health autenticado desde Browser. La lista de proyectos puede quedar vacía. La sección Actualización consulta main integrado y reutiliza el coordinador de mantenimiento si Bridge está instalado. Las releases identifican revisiones publicadas; la instalación central sigue main canónico con SHA exacto, no un checkout detached de un tag. El receipt del Bridge identifica la revisión y el digest del wheel realmente instalados. [Instalación Bridge](local-bridge/README.md) · [WorkOS](local-bridge/WORKOS.md) · [Validación WSL](local-bridge/WSL-VALIDATION.md)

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
