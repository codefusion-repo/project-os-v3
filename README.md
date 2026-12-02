# Project OS v3

Metodología común y entorno de desarrollo para agentes. Browser puede trabajar remotamente mediante GitHub Connector o usar el terminal general del Bridge en WSL. Codex CLI es opcional. La interfaz administrativa configura herramientas y observa Jobs.

## Instalar y actualizar

Usa un Ubuntu WSL2 dedicado con systemd, Git, Python 3.12 con venv y un usuario no privilegiado. Inspecciona el instalador de la revisión integrada y verificada antes de ejecutarlo. Obtén el SHA completo autorizado de main y sitúa el checkout en esa revisión.

```sh
./install.sh "$REVIEWED_SHA"
project-os-v3
```

En Integraciones configura las herramientas necesarias. Si quieres acceso local desde Browser, prepara Local Bridge, vincula el conector WorkOS y verifica health autenticado desde Browser. La lista de proyectos puede quedar vacía. La sección Actualización consulta main integrado y reutiliza el coordinador de mantenimiento si Bridge está instalado. [Instalación Bridge](local-bridge/README.md) · [WorkOS](local-bridge/WORKOS.md) · [Validación WSL](local-bridge/WSL-VALIDATION.md)

## Usar la metodología

Lee [PROJECT_OS.md](PROJECT_OS.md) y [AGENTS.md](AGENTS.md). En repositorios adoptados conserva las reglas técnicas y referencia la instalación central vigente. Browser puede recuperar la metodología mediante `methodology_context` cuando Bridge está disponible. También puedes leer Markdown directamente o preparar un prompt privado con la CLI.

```sh
project-os-v3 --list
project-os-v3 --repo owner/repo --workflow implement --locator 42
```

La intención y la autorización de la superficie delimitan efectos. Para trabajo versionado conserva issue, rama, PR, revisión y evidencia según el workflow. Un prototipo local descartable puede trabajarse y entregarse sin repositorio.

## Desarrollo del kit

Usa la revisión central integrada, el workflow y las reglas del checkout. La aceptación operativa de producción se registra en GitHub. La configuración local y las credenciales permanecen privadas. [Producto](docs/PRODUCT.md) · [Contrato Bridge](local-bridge/README.md) · [Seguridad](local-bridge/SECURITY.md)
