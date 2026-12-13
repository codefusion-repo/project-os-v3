# Project OS v3

Proyecto open source mantenido por [CodeFusion](https://github.com/codefusion-repo). Código y documentación propios bajo [Apache License 2.0](LICENSE). La [política de marca](TRADEMARKS.md) distingue las distribuciones oficiales de las derivadas.

Metodología común y entorno de desarrollo para agentes. Browser puede trabajar remotamente mediante GitHub Connector o usar el terminal general del Bridge en WSL. Codex CLI es opcional. La interfaz administrativa configura herramientas y observa Jobs.

## Estado del proyecto

La arquitectura de producción cuenta con [aceptación operativa C01–C10](https://github.com/codefusion-repo/project-os-v3/issues/117#issuecomment-7455433897). Los ciclos reales de preview, publicación y restauración de Vercel, Cloudflare, Netlify y Firebase Hosting cuentan con [aceptación operativa](https://github.com/codefusion-repo/project-os-v3/issues/80#issuecomment-7457008764). El desarrollo continúa en GitHub. El canal vigente es main protegido. Consulta el [contrato de producto](docs/PRODUCT.md). No se garantiza estabilidad de todas las integraciones ni soporte comercial. El entorno de producción utiliza WSL2 dedicado; no se requiere acceso a cuentas ni proyectos privados de CodeFusion.

## Instalar y actualizar

### Registrar el comando una vez

Desde Windows, guarda [luchtar-install.ps1 del main oficial](https://raw.githubusercontent.com/codefusion-repo/project-os-v3/main/luchtar-install.ps1) con ese nombre en una carpeta privada nueva. Comprueba la dirección, el [origen y la política de scripts](local-bridge/SECURITY.md#consola-de-administración) antes de ejecutarlo. Usa PowerShell 7 o Windows PowerShell 5.1 de 64 bits en esa carpeta. No necesitas Git ni Bridge.

Ejecuta `.\luchtar-install.ps1` y acepta el registro. Se coteja el archivo con el SHA actual de main y se agrega la carpeta privada al PATH de tu usuario. En otra sesión, comprueba con `Get-Command luchtar -All` que solo aparece `%LOCALAPPDATA%\Luchtar\luchtar.ps1`. Si Windows aún conserva el PATH anterior, vuelve a iniciar sesión. Ante una colisión o bloqueo de política, detente y revisa el origen.

### Instalar y volver a abrir

En PowerShell ejecuta **`luchtar`**.

- Si falta WSL, acepta su habilitación en Windows. Si exige reiniciar, guarda tu trabajo y repite `luchtar` después.
- La primera vez, pulsa Intro para crear o reutilizar **Luchtar**. Para usar otra Ubuntu 24.04 LTS WSL2 dedicada y de confianza, escribe su nombre exacto. También puedes elegirla con `luchtar "Mi Ubuntu"`. Se recuerda el destino tras validar la sesión. Si desaparece, revisa el nombre antes de elegir otro.
- Revisa la [configuración global de WSL2](local-bridge/WSL-VALIDATION.md#aprovisionar-y-repetir) y autoriza los cambios necesarios. Guarda el trabajo antes de permitir que se termine el destino. Windows usa root durante la preparación. El alta nueva crea solo `projectos`, sin sudo. Si Ubuntu pide crear una cuenta interactiva, cancela y revisa la inicialización.
- Tras instalar se abre la TUI. En adelante, `luchtar` abre la misma interfaz sin pedir una contraseña administrativa.

En **Integraciones → Configurar**, acepta la preparación si falta alguna herramienta. Si hacen falta paquetes de Ubuntu, revisa el destino y los paquetes en la ventana de Windows y haz clic en **Confirmar** o **Cancelar**. Volverás automáticamente a la integración. Elige **Configurar** para continuar o reintentar. Si falta Git, se ofrece repararlo antes de abrir el menú. Nunca escribas una contraseña de administración en la TUI. Comprueba los Jobs antes de salir.

En **Integraciones → Consultar versiones**, consulta la versión instalada y la candidata oficial. Instala o actualiza únicamente la herramienta seleccionada, con consentimiento, sin volver a autenticar por rutina. Las consultas no instalan; si falta integridad o compatibilidad, se conserva lo existente. Para APT, refresca índices por separado y confirma la candidata exacta en Windows. Detén Bridge y cierra operaciones locales antes de reemplazar herramientas. Consulta los [canales, integridad y recuperación](local-bridge/WSL-VALIDATION.md#versiones-de-proveedores).

En **Integraciones → Codex → Configurar**, autoriza la ejecución autónoma solo en el WSL dedicado. La CLI podrá actuar sin pedir aprobación con todo el acceso del usuario operativo. La TUI ofrece añadir los valores predeterminados a `config.toml` antes del login opcional. [Configuración y comprobación por Job](local-bridge/WSL-VALIDATION.md#configuración-y-recuperación-de-sesiones-nativas)

Usa **Actualización** en la TUI. Si se interrumpe el alta o una actualización, repite `luchtar`. Una actualización ya publicada se confirma localmente. Si no se puede acreditar el intento pendiente, puedes autorizar la restauración de la versión anterior. Toda publicación nueva exige main protegido, SHA exacto, CI de push y receipt vigente. Para [reparar el entorno de la UI instalada](local-bridge/WSL-VALIDATION.md#mantenimiento-y-recuperación) usa `luchtar -Reparar`.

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
