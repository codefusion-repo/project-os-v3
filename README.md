# Project OS v3

Proyecto open source mantenido por [CodeFusion](https://github.com/codefusion-repo). Código y documentación propios bajo [Apache License 2.0](LICENSE). La [política de marca](TRADEMARKS.md) distingue las distribuciones oficiales de las derivadas.

Metodología común y entorno de desarrollo para agentes. Browser puede trabajar remotamente mediante GitHub Connector o usar el terminal general del Bridge en WSL. Codex CLI es opcional. La interfaz administrativa configura herramientas y observa Jobs.

## Estado del proyecto

La arquitectura de producción cuenta con [aceptación operativa C01–C10](https://github.com/codefusion-repo/project-os-v3/issues/117#issuecomment-7455433897). Los ciclos reales de preview, publicación y restauración de Vercel, Cloudflare, Netlify y Firebase Hosting cuentan con [aceptación operativa](https://github.com/codefusion-repo/project-os-v3/issues/80#issuecomment-7457008764). El desarrollo continúa en GitHub. El canal vigente es main protegido. Consulta el [contrato de producto](docs/PRODUCT.md). No se garantiza estabilidad de todas las integraciones ni soporte comercial. El entorno de producción utiliza WSL2 dedicado; no se requiere acceso a cuentas ni proyectos privados de CodeFusion.

## Instalar y actualizar

Guarda [la entrada oficial de Windows](https://raw.githubusercontent.com/codefusion-repo/project-os-v3/main/provision.ps1) como **Luchtar.ps1** en una carpeta privada de Windows. Usa PowerShell de 64 bits en esa carpeta. Conserva el archivo para abrir Luchtar. No necesitas Git, Bridge ni cuentas de proveedores.

### Desde Windows

Ejecuta una vez `.\Luchtar.ps1 -Install`. Si falta WSL, acepta la instalación de Windows. Si solicita reiniciar el equipo, reinicia y repite el mismo comando.

El asistente comprueba [la configuración global de WSL2](local-bridge/WSL-VALIDATION.md#aprovisionar-y-repetir) y crea o reutiliza únicamente Ubuntu **Luchtar**. Si Ubuntu pide una cuenta inicial, elige `wsladmin`. Revisa los cambios y guarda tu trabajo antes de autorizar el reinicio de Luchtar. Al terminar se abre la interfaz.

### Desde Ubuntu 24.04 LTS en WSL2

Si prefieres instalar en tu Ubuntu dedicado actual, conserva su nombre. En una sesión nueva del administrador humano, descarga el [archivo oficial de Ubuntu](https://raw.githubusercontent.com/codefusion-repo/project-os-v3/main/provision.sh) en su carpeta personal privada, fuera de cualquier proyecto. Usa un nombre libre.

```sh
url=https://raw.githubusercontent.com/codefusion-repo/project-os-v3/main/provision.sh
/usr/lib/apt/apt-helper -o Acquire::https::AllowRedirect=false download-file "$url" "$HOME/provision.sh"
exec sudo -k /usr/bin/env -i /bin/sh "$HOME/provision.sh"
```

Si Ubuntu pide un reinicio, guarda el trabajo, ejecuta `wsl --terminate "Mi Ubuntu"` en Windows con el nombre real y repite solo la última línea en la sesión del administrador. Esta preparación no accede a Windows. Al terminar comprueba el lanzador. Para la primera apertura compara el SHA256 mostrado con `Get-FileHash .\Luchtar.ps1` en Windows. Si difieren, comprueba la revisión antes de usarlo.

### Volver a la TUI y actualizar

Abre **`.\Luchtar.ps1`** en Windows. Si instalaste directamente en otra distribución, indica su nombre en la misma entrada, por ejemplo `.\Luchtar.ps1 "Mi Ubuntu"`. No se pide contraseña para abrirla.

En **Integraciones → Configurar**, acepta la preparación si falta alguna herramienta. Si hacen falta paquetes de Ubuntu, revisa el destino y los paquetes en la ventana de Windows y haz clic en **Instalar** o **Cancelar**. Volverás automáticamente a la integración. Elige **Configurar** para continuar o reintentar. Si falta Git, se ofrece repararlo antes de abrir el menú. Nunca escribas una contraseña de administración en la TUI. Comprueba los Jobs antes de salir.

**Actualización** gestiona el producto. Ambas vías de instalación usan el mismo `./install.sh` y comprueban main, CI y receipt. Para renovar las entradas de sistema, obtén los archivos oficiales actuales y repite la preparación de tu entorno. Respeta la política de scripts de Windows si bloquea el archivo. [Procedencia, permisos y límites](local-bridge/SECURITY.md#consola-de-administración)

La única distribución privada queda en `~/.local/share/luchtar` del usuario operativo. [Instalación opcional de Bridge](local-bridge/README.md#instalación-limpia) · [Confianza y recuperación](local-bridge/WSL-VALIDATION.md#mantenimiento-y-recuperación)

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
