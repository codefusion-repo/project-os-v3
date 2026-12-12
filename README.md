# Project OS v3

Proyecto open source mantenido por [CodeFusion](https://github.com/codefusion-repo). Código y documentación propios bajo [Apache License 2.0](LICENSE). La [política de marca](TRADEMARKS.md) distingue las distribuciones oficiales de las derivadas.

Metodología común y entorno de desarrollo para agentes. Browser puede trabajar remotamente mediante GitHub Connector o usar el terminal general del Bridge en WSL. Codex CLI es opcional. La interfaz administrativa configura herramientas y observa Jobs.

## Estado del proyecto

La arquitectura de producción cuenta con [aceptación operativa C01–C10](https://github.com/codefusion-repo/project-os-v3/issues/117#issuecomment-7455433897). Los ciclos reales de preview, publicación y restauración de Vercel, Cloudflare, Netlify y Firebase Hosting cuentan con [aceptación operativa](https://github.com/codefusion-repo/project-os-v3/issues/80#issuecomment-7457008764). El desarrollo continúa en GitHub. El canal vigente es main protegido. Consulta el [contrato de producto](docs/PRODUCT.md). No se garantiza estabilidad de todas las integraciones ni soporte comercial. El entorno de producción utiliza WSL2 dedicado; no se requiere acceso a cuentas ni proyectos privados de CodeFusion.

## Instalar y actualizar

### Desde Windows

En PowerShell de 64 bits, descarga la entrada oficial por HTTPS en una carpeta privada de Windows. Puedes conservarla antes de retirar un entorno desechable. No necesitas Git. Ejecuta la copia recién obtenida desde el repositorio oficial, en una consola sin perfiles de agentes.

```powershell
$repo = 'https://api.github.com/repos/codefusion-repo/project-os-v3'
$sha = (Invoke-RestMethod "$repo/git/ref/heads/main" -MaximumRedirection 0).object.sha
if ($sha -cnotmatch '^[0-9a-f]{40}$') { throw 'No se confirmo main' }
$file = Join-Path $env:USERPROFILE ("luchtar-" + $sha + ".ps1")
Invoke-WebRequest "https://raw.githubusercontent.com/codefusion-repo/project-os-v3/$sha/provision.ps1" -UseBasicParsing -MaximumRedirection 0 -OutFile $file
powershell.exe -NoProfile -File $file
```

Si la política local exige firma o bloquea el archivo, revisa su procedencia y la política del dispositivo. El script comprueba su contenido contra el main actual al arrancar. Acepta la elevación nativa de Windows para instalar WSL si falta. Si Windows requiere reinicio, reinicia tú y repite la entrada. La política global [`.wslconfig`](local-bridge/WSL-VALIDATION.md#aprovisionar-y-repetir) se aplica antes de crear o reutilizar solo `Luchtar`. Si Ubuntu solicita una cuenta inicial, usa `wsladmin`. Guarda tu trabajo antes de autorizar el reinicio de Luchtar. El script nunca apaga todas las distribuciones.

### Desde Ubuntu 24.04 LTS en WSL2

Conserva el nombre de tu distribución dedicada. Inicia una sesión nueva del administrador humano con sudo y terminal propia. Usa la entrada desde su HOME privado, fuera de cualquier proyecto. Este comando descarga por HTTPS la entrada de main en un directorio temporal privado de root. Ubuntu incluye el descargador de APT y necesita certificados válidos para la descarga inicial.

```sh
exec /usr/bin/sudo -k /usr/bin/env -i HOME=/root PATH=/usr/sbin:/usr/bin:/sbin:/bin /bin/sh -ec '
cd /
umask 077
d=$(mktemp -d /run/luchtar.XXXXXXXX)
trap "rm -f $d/start; rmdir $d" EXIT
/usr/lib/apt/apt-helper -o Acquire::https::AllowRedirect=false download-file https://raw.githubusercontent.com/codefusion-repo/project-os-v3/main/provision.sh "$d/start"
/bin/sh "$d/start"
'
```

Si cambió `/etc/wsl.conf`, guarda tu trabajo, ejecuta `wsl --terminate "Nombre de tu distribución"` desde Windows y repite la entrada desde la sesión administrativa. Esta ruta deja intacta la configuración global de Windows. Las dos entradas comprueban main, CI y receipt y usan el mismo `./install.sh` sin privilegios. La primera instalación abre la TUI sin exigir Bridge ni proveedores.

### Volver a la TUI y actualizar

Para gestionar también paquetes de Ubuntu, entra directamente en la TUI desde una **consola nueva** de PowerShell. Sustituye la distribución y el administrador si ya usabas otros nombres.

```powershell
wsl.exe -d Luchtar -u wsladmin --cd / --exec /usr/bin/sudo -k /usr/bin/env -i HOME=/root PATH=/usr/sbin:/usr/bin:/sbin:/bin /usr/local/sbin/luchtar
```

Desde una sesión nueva del administrador en Ubuntu puedes usar `exec /usr/bin/sudo -k /usr/bin/env -i HOME=/root PATH=/usr/sbin:/usr/bin:/sbin:/bin /usr/local/sbin/luchtar`. La contraseña de sudo corresponde exclusivamente al inicio de esa consola. **Nunca la introduzcas en la TUI, un Job ni una terminal operativa**. La consola separa la [confirmación de APT](local-bridge/SECURITY.md#consola-de-administración) del proceso operativo y vuelve a la integración para continuar con **Configurar**. Mantiene una sesión operativa durante la espera y la instalación. Antes de salir de la consola comprueba los Jobs en curso. Si es la última sesión, la política de Ubuntu puede detener Bridge al cerrarla.

En una shell nueva del usuario operativo, `project-os-v3` abre la misma interfaz sin autoridad para APT. Elige **Actualización** para actualizar el producto. En un entorno ya preparado también puedes ejecutar `./install.sh` desde tu clon oficial como usuario operativo. El clon queda intacto. Repite el aprovisionamiento para renovar la entrada administrativa protegida. Si todo está al día se conservan refs, entornos y configuración. Con Bridge preparado, el mantenimiento nativo informa el ID de la solicitud.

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
