# Project OS v3

Proyecto open source mantenido por [CodeFusion](https://github.com/codefusion-repo). Código y documentación propios bajo [Apache License 2.0](LICENSE). La [política de marca](TRADEMARKS.md) distingue las distribuciones oficiales de las derivadas.

Metodología común y entorno de desarrollo para agentes. Browser puede trabajar remotamente mediante GitHub Connector o usar el terminal general del Bridge en WSL. Codex CLI es opcional. La interfaz administrativa configura herramientas y observa Jobs.

## Estado del proyecto

La arquitectura de producción cuenta con [aceptación operativa C01–C10](https://github.com/codefusion-repo/project-os-v3/issues/117#issuecomment-7455433897). Los ciclos reales de preview, publicación y restauración de Vercel, Cloudflare, Netlify y Firebase Hosting cuentan con [aceptación operativa](https://github.com/codefusion-repo/project-os-v3/issues/80#issuecomment-7457008764). El desarrollo continúa en GitHub. Consulta [producto](docs/PRODUCT.md) y [releases oficiales](https://github.com/codefusion-repo/project-os-v3/releases). No se garantiza estabilidad de todas las integraciones ni soporte comercial. El entorno de producción utiliza WSL2 dedicado; no se requiere acceso a cuentas ni proyectos privados de CodeFusion.

## Instalar y actualizar

Usa Ubuntu WSL2 dedicado con systemd, Git, Python 3.12 con venv y un usuario no privilegiado. Comprueba en GitHub el SHA completo de `main`, la revisión y su CI de `push`. Descarga y revisa el script y el verificador de ese SHA. Puedes ejecutarlo desde cualquier carpeta, incluida una sin Git.

```sh
REVIEWED_SHA=SHA_COMPLETO_REVISADO
bootstrap=$(mktemp -d)
source_url="https://raw.githubusercontent.com/codefusion-repo/project-os-v3/$REVIEWED_SHA"
curl --disable --fail --silent --show-error --proto '=https' \
  -o "$bootstrap/install.sh" "$source_url/install.sh"
curl --disable --fail --silent --show-error --proto '=https' \
  -o "$bootstrap/bootstrap_gate.py" "$source_url/tools/bootstrap_gate.py"
# Revisa ambos archivos antes de ejecutar.
sh "$bootstrap/install.sh" --gate "$bootstrap/bootstrap_gate.py" "$REVIEWED_SHA"
rm -- "$bootstrap/install.sh" "$bootstrap/bootstrap_gate.py"
rmdir -- "$bootstrap"
"$HOME/.local/bin/project-os-v3"
```

El material revisado por el operador verifica `main`, el CI integrado del SHA y la evidencia del digest del wheel antes de ejecutar módulos de la distribución. Crea la distribución privada en `~/project-os-v3`, con sus objetos Git, el recibo de distribución y los entornos en sus rutas definitivas. El alta instala los wheels de la UI y su dependencia desde PyPI con los SHA-256 de `tools/requirements-ui.lock` del commit revisado y una configuración de pip aislada. Las actualizaciones conservan los entornos UI ya publicados. Para la primera instalación esa ruta debe estar libre. Si falla una dependencia o se interrumpe la publicación, vuelve a ejecutar el mismo SHA y destino desde el bootstrap revisado o desde el `install.sh` de la raíz ya publicada. El recibo y la referencia integrada permiten usar `--kit-base` desde la instalación sin un clon de desarrollo. Un directorio sin evidencia del intento, un alias o una instancia privada sin distribución vinculada se conservan y bloquean el alta. Usa otras carpetas para tus checkouts de desarrollo. Puedes registrar varios clones por su ruta, aunque tengan el mismo remoto.

En Integraciones configura las herramientas necesarias. Configura la cuenta operativa dedicada de cada proveedor que uses y selecciona el recurso explícitamente. AWS CLI v2, OCI CLI y gcloud se instalan solo cuando los eliges. Para acceso local desde Browser, prepara Local Bridge, vincula el conector WorkOS y verifica `health` autenticado. La lista de proyectos puede quedar vacía. **Actualización** verifica `main` y CI también cuando solo está instalada la TUI. Con Bridge usa el coordinador nativo y verifica además el digest del wheel que instala. [Sesiones nativas](local-bridge/WSL-VALIDATION.md#configuración-y-recuperación-de-sesiones-nativas) · [Instalación Bridge](local-bridge/README.md) · [WorkOS](local-bridge/WORKOS.md) · [Validación WSL](local-bridge/WSL-VALIDATION.md)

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
