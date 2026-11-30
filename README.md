# Project OS v3

Kit Markdown-first para desarrollar y prototipar con agentes de IA, evidencia verificable y continuidad entre sesiones. Usa una instalación central y adopción ligera por proyecto. La TUI configura el entorno y abre el selector de encargos. Local Bridge amplía el entorno con Jobs locales acotados.

- [Producto, arquitectura y operación avanzada](docs/PRODUCT.md)
- [Metodología obligatoria](PROJECT_OS.md) · [Bootstrap](AGENTS.md)
- [Local Bridge y seguridad](local-bridge/README.md)

## Instalar y actualizar

Usa Ubuntu en WSL2 con un usuario no root, Git, Python 3.9+ y el paquete de entornos virtuales de Python. En Windows comprueba `wsl --status` y crea una distribución Ubuntu dedicada con nombre elegido por el operador; no modifica otras distribuciones. Configura en `/etc/wsl.conf` `systemd=true`, `automount.enabled=false`, `interop.enabled=false` y `appendWindowsPath=false` en las secciones `[boot]`, `[automount]` e `[interop]` correspondientes. Reinicia esa distribución de forma controlada desde Windows y verifica `uname -r` e `id -u` en Ubuntu. Esta separación reduce exposición accidental; no es un sandbox frente a código hostil. Instala prerrequisitos desde los repositorios oficiales de Ubuntu con sudo puntual cuando sea necesario.

El instalador requiere prompt_toolkit 3.0.53 y sus dependencias en un venv privado; reutiliza un entorno válido y detiene la instalación si falta o es incompatible. La CLI no interactiva no requiere la biblioteca. El guardado protegido requiere soporte POSIX de apertura de directorios sin seguir symlinks, operaciones relativas a descriptores y enlaces duros en el filesystem de destino. Si no está disponible, conserva la vista previa y usa un destino protegido compatible; no desactives los controles. En Bash, clona main integrado e inspecciona el código antes de instalar:

    git --version
    python3 --version
    git clone --branch main https://github.com/codefusion-repo/project-os-v3.git "$HOME/project-os-v3-central"
    cd "$HOME/project-os-v3-central"
    git rev-parse HEAD
    sed -n '1,220p' install.sh

Si es el código esperado:

    ./install.sh
    export PATH="$HOME/.local/bin:$PATH"
    command -v project-os-v3
    project-os-v3 --help
    project-os-v3 --list

PATH solo para esta sesión; no modifica .bashrc ni requiere sudo. Para actualizar, desde el mismo checkout central:

    cd "$HOME/project-os-v3-central"
    git status --short
    ./install.sh
    git rev-parse HEAD

Al migrar desde una revisión anterior que aún permite el selector sin prompt_toolkit, ejecuta el instalador de la nueva revisión integrada antes de avanzar el checkout. Desde el mismo checkout limpio, verifica primero el SHA completo revisado de main y su instalador (sin modificar main local):

    git fetch --no-tags origin main
    REVIEWED_SHA=$(git rev-parse --verify 'FETCH_HEAD^{commit}')
    git show "$REVIEWED_SHA:install.sh"

Confirma que el SHA y el código son los revisados; luego, desde la raíz del checkout:

    INSTALLER=$(git show "$REVIEWED_SHA:install.sh") && \
        sh -c "$INSTALLER" project-os-install --project-os-internal "$PWD" "$REVIEWED_SHA"

Esto evita ejecutar la lógica antigua de actualización. Si falla, revisa origen, estado y PATH; no descartes cambios. Actualizar central actualiza la metodología de todos los proyectos sin modificar sus repositorios. Abre `project-os-v3` en una terminal WSL o VS Code para configurar proveedores. El [setup revisado por SHA y rollback](docs/PRODUCT.md#instalación-proveedores-y-actualización) describe el recorrido del instalador. `--providers terminal|chatgpt|both` conserva la guía CLI.

## Primera configuración y enrolamiento

Ejecuta `project-os-v3`. La pantalla inicial muestra herramientas detectadas. Usa flechas para moverte, Espacio para marcar varias opciones, Enter para elegir y Escape para volver.

- **Integraciones** ofrece Git, GitHub CLI y Git SSH, Codex, Local Bridge, Infisical, Resend, Google Drive, Supabase, Vercel y ADB. Elige solo lo necesario. La TUI distingue binario ausente, incompatible e instalado, comprueba la sesión nativa y permite retomar una selección pendiente. Las sesiones de CLI, GitHub Connector y el lector dedicado del Bridge tienen consentimientos propios.
- En Ubuntu x64 o ARM64, Codex y Vercel reutilizan Node/npm compatibles. Si faltan, la TUI ofrece el archivo oficial de Node.js 24 con SHA-256 fijado. Instala los paquetes seleccionados con npm en un prefijo del usuario y recupera el PATH gestionado al abrir el menú. Supabase usa su archivo Linux oficial con SHA-256 fijado. Puedes usar tus CLIs existentes. [Node.js](https://nodejs.org/dist/v24.22.3/) · [Codex](https://developers.openai.com/codex/cli) · [Vercel](https://vercel.com/docs/cli) · [Supabase](https://github.com/supabase/cli/releases/tag/v3.4.0)
- **Git SSH** comprueba la conexión a GitHub, puede preparar una clave Ed25519 y usa GitHub CLI para añadir únicamente la parte pública con consentimiento. Si autorizas GitHub CLI por primera vez con Git SSH seleccionado, la pantalla de OAuth incluye el permiso para añadir claves públicas. Puedes añadir la clave en GitHub con una sesión existente y regresar al menú para verificarla. Verifica la huella de GitHub en la primera conexión. La preferencia SSH de GitHub CLI se configura por separado y conserva los remotos existentes. [Configurar y probar SSH](https://docs.github.com/en/authentication/connecting-to-github-with-ssh/testing-your-ssh-connection)
- **Local Bridge** permite seleccionar una instancia existente, preparar HTTPS, consultar el ciclo de vida y administrar consentimientos. Una sesión Codex verificada se puede reutilizar al completar la preparación del Bridge. Consulta [el recorrido supervisado](local-bridge/README.md#enrolamiento-desde-project-os-v3) para las comprobaciones previas de WorkOS, HTTPS y túnel.
- **Proyectos y workflows** toma el contexto del checkout actual o de `--project`. **Añadir carpeta o repositorio** busca Git en la carpeta elegida. Puedes agrupar varios checkouts en un workspace y aplicar la adopción local tras revisar los archivos afectados y consentir. Elige explícitamente los permisos por proyecto. El Bridge activo admite los nuevos permisos compatibles sin reinicio por destino. Comprueba el alcance guardado desde la TUI y consulta `health(project=…)` desde Browser para verificar admisión activa.
- **Job Monitor** lee el estado persistido y la evidencia de Jobs autorizados. Puedes filtrar por proyecto, recurso, estado y periodo, y actualizar la consulta. Las notificaciones operan en el Bridge y se configuran por separado.
- **Actualización** usa el instalador central existente. La operación y recuperación del Bridge conservan su ciclo de vida explícito.

## Adoptar un proyecto

En **Proyectos y workflows → Añadir carpeta o repositorio**, selecciona el checkout y, si corresponde, confirma la adopción. La TUI aplica los cambios locales a `AGENTS.md` y `.gitignore`, conserva las reglas técnicas propias y referencia la instalación central. Revisa el diff y los archivos nuevos. Antes de publicar, verifica la exclusión de `.project-os/` con `git check-ignore` y comprueba que `git ls-files -- .project-os/` esté vacío. La publicación sigue el workflow autorizado.

Para automatización y recuperación, consulta [adopción avanzada y CLI](docs/PRODUCT.md#adopción-privacidad-y-actualización-de-proyecto). Los flags `--configure`, `--adopt` y `--providers terminal|chatgpt|both` conservan el recorrido CLI para esos usos.

## Usar diariamente

Desde el proyecto ejecuta `project-os-v3` y abre **Proyectos y workflows → Elegir workflow o generar prompt**. Selecciona workflow, skills y contexto, previsualiza y guarda. También puedes usar la CLI:

    project-os-v3 --project "$PWD" --workflow continue
    project-os-v3 --project "$PWD" --prototype --objective "Validar una hipótesis con datos simulados"
    project-os-v3 --project "$PWD" --workflow implement --objective "Implementar una tarea concreta"
    project-os-v3 --project "$PWD" --workflow review_for_close --locator 123 --objective "Revisar este PR"

Sustituye 123 por el PR real. Review requiere evidencia; review_for_close solicitado incluye closeout con PASS y gates satisfechos, sin otro GO. Para uso directo lee [PROJECT_OS.md](PROJECT_OS.md) y documentos pertinentes de la versión aplicable. Para desarrollar el kit usa [checkout separado](docs/PRODUCT.md#desarrollar-project-os-con-su-wizard). La certificación independiente y dogfood real son distintas de los tests del kit.

    python3 -m unittest discover -s tests -v
