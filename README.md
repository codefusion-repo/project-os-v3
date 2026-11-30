# Project OS v3

Kit Markdown-first para desarrollar y prototipar con agentes de IA, evidencia verificable y continuidad entre sesiones. Una instalación central, adopción ligera por proyecto, selector de prompts; Local Bridge opcional para trabajos locales acotados. El selector no ejecuta workflows ni concede permisos.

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

- **Integraciones** comprueba la CLI instalada y reutiliza sus sesiones. Selecciona cada instalación o inicio de sesión. Las sesiones de CLI, GitHub Connector y el lector dedicado del Bridge se autorizan por separado.
- **Local Bridge** permite seleccionar una instancia existente, preparar HTTPS, verificar el ciclo de vida y administrar consentimientos. Consulta [el recorrido supervisado](local-bridge/README.md#enrolamiento-desde-project-os-v3) para las comprobaciones previas de WorkOS, HTTPS y túnel.
- **Proyectos y workflows** toma el contexto del checkout actual o de `--project`. **Añadir carpeta o repositorio** busca Git en la carpeta elegida. Puedes elegir varios checkouts, agruparlos en un workspace y preparar un diff de adopción conservando las reglas técnicas. El alcance de herramientas, perfiles y recursos se elige explícitamente en cada proyecto.
- **Job Monitor** lee el estado persistido y la evidencia de Jobs autorizados. Puedes filtrar por proyecto, recurso, estado y periodo, y actualizar la consulta. Las notificaciones operan en el Bridge y se configuran por separado.
- **Actualización** usa el instalador central existente. La operación y recuperación del Bridge conservan su ciclo de vida explícito.

## Adaptar un proyecto

Desde raíz del checkout Git del proyecto (no del kit central), sustituye los ejemplos:

    cd /ruta/al/proyecto
    git rev-parse --show-toplevel
    git status --short
    project-os-v3 --project "$PWD" --configure --name "Mi proyecto" --repo OWNER/REPO
    project-os-v3 --project "$PWD" --adopt
    find .project-os/prompts -maxdepth 1 -type f -name 'project-os-prompt-*.md' -print

$PWD es la ruta actual. El wizard prepara preferencias privadas y un encargo; entrega el prompt a un agente terminal autorizado para adaptar AGENTS.md y .gitignore, validar y publicar el cambio autorizado. No copia kit ni ejecuta la adopción. AGENTS.md conserva un bootstrap mínimo que referencia PROJECT_OS.md y adapters/terminal-agent.md centrales, más las reglas técnicas propias; no una copia del adapter ni un SHA fijado por proyecto. Después comprueba:

    git status --short
    git diff -- AGENTS.md .gitignore
    grep 'PROJECT_OS.md' AGENTS.md
    git check-ignore -v .project-os/config.json .project-os/prompts/example.md
    git ls-files -- .project-os/

Revisa archivos nuevos también; Referencia central verificable, exclusión efectiva y ningún archivo privado rastreado. Si hay contenido rastreado, detén publicación; ignore no lo retira. [Adopción y migración avanzadas](docs/PRODUCT.md#adopción-privacidad-y-actualización-de-proyecto).

## Usar diariamente

Desde el proyecto ejecuta `project-os-v3` y abre **Proyectos y workflows → Elegir workflow o generar prompt**. Selecciona workflow, skills y contexto, previsualiza y guarda. También puedes usar la CLI:

    project-os-v3 --project "$PWD" --workflow continue
    project-os-v3 --project "$PWD" --prototype --objective "Validar una hipótesis con datos simulados"
    project-os-v3 --project "$PWD" --workflow implement --objective "Implementar una tarea concreta"
    project-os-v3 --project "$PWD" --workflow review_for_close --locator 123 --objective "Revisar este PR"

Sustituye 123 por el PR real. Review requiere evidencia; review_for_close solicitado incluye closeout con PASS y gates satisfechos, sin otro GO. Para uso directo lee [PROJECT_OS.md](PROJECT_OS.md) y documentos pertinentes de la versión aplicable. Para desarrollar el kit usa [checkout separado](docs/PRODUCT.md#desarrollar-project-os-con-su-wizard). La certificación independiente y dogfood real son distintas de los tests del kit.

    python3 -m unittest discover -s tests -v
