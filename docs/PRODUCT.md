# Project OS v3 — producto y dirección de desarrollo

## Decisión vigente — ejecución exclusivamente en WSL local

[Decisión ratificada del PM, 28-11-2026](https://github.com/codefusion-repo/project-os-v3/issues/8#issuecomment-7233893145). La distribución WSL2 dedicada y configurada por el operador es el entorno de confianza para la ejecución local de Project OS. No se exige un nombre de distribución ni una segunda instalación para utilizar el producto. Browser y Codex son ejecutores complementarios; GitHub Connector conserva las operaciones remotas y Local Bridge las capacidades locales autenticadas y tipadas. Reutilizar terminal, SDK, dependencias y Jobs existentes. Retirar OCI/Podman, fixtures de contenedor, imágenes, auditorías y certificaciones asociadas, sin backend alternativo ni nueva infraestructura de aislamiento. Los requisitos OCI anteriores de este documento y los runbooks quedan sustituidos; se conservan únicamente como historial durante la migración. No exigir certificación adicional del entorno WSL del operador; conservar OAuth/HTTPS y los controles propios de las operaciones (grants, SHA, exclusividad, evidencia, privacidad, firma y entrega). Android Build v1 y la [reutilización de recursos](../PROJECT_OS.md#simplicidad-y-proporcionalidad--evitar-sobreingeniería) siguen vigentes. La migración de código aún está pendiente; no se afirma disponibilidad de ejecución local remota por esta decisión.


Documento de producto para PM y desarrolladores del kit. La metodología obligatoria para cualquier agente es [PROJECT_OS.md](../PROJECT_OS.md); este documento no la sustituye. Los contratos técnicos viven junto al componente que gobiernan; GitHub conserva decisiones, estado vivo y evidencia. Base de consolidación: [75a392b63ed21a364fc8195ad5dbdd062532df2c](https://github.com/codefusion-repo/project-os-v3/commit/75a392b63ed21a364fc8195ad5dbdd062532df2c), issue [#21](https://github.com/codefusion-repo/project-os-v3/issues/21). Estado de referencia al consolidar, no un registro de ejecución paralelo.

## Propósito y resultados esperados

Project OS v3 reduce fricción entre una intención del PM y un resultado verificable, incluyendo prototipos, desarrollo y continuidad entre agentes. Es un entorno de desarrollo con agentes, con Browser Chat como orquestador habitual y TUI administrativa; no es un SaaS, IDE, flota de agentes ni sistema de gestión de proyectos. La hipótesis es menor tiempo, créditos/tokens, intervención y retrabajo respecto de v2 sin sacrificar calidad ni seguridad; todavía requiere benchmark comparable. La estrategia original fue documentar → implementar → probar en proyecto real; el PM ratificó que el MVP funcional está logrado y que el objetivo actual es producción (LB-PLAN-20261124-28, [#8](https://github.com/codefusion-repo/project-os-v3/issues/8)). No confundir integración de un hito con release o certificación integral.

La propuesta de valor incluye continuidad entre conversaciones independientes: desde un locator, Browser recupera la metodología central, las decisiones, el estado GitHub y la evidencia durable autorizada, sin exigir que el PM copie el chat anterior. La TUI prepara y administra un entorno WSL dedicado para agentes, con enrolamiento guiado de proveedores nativos. Browser directo y Codex local permiten repartir el trabajo según capacidad y riesgo; evitar delegaciones innecesarias puede reducir el consumo de cuota Codex, pero Browser tiene sus propios límites y no existe aún una medición comparativa de ahorro. El Bridge permite operación remota, pruebas y compilaciones acotadas por perfiles, no shell irrestricto. Los conectores GitHub y Project OS Local Bridge OAuth cumplen funciones complementarias; Infisical Skills aporta contexto especializado cuando se utiliza ese proveedor, sin sustituir la autorización nativa.

## Arquitectura y límites ratificados

- Núcleo versionado: [metodología](../PROJECT_OS.md), [5 workflows](../workflows/), [9 skills](../skills/), [14 templates](../templates/), [2 adapters](../adapters/). La metodología Markdown central es obligatoria; la CLI no interactiva es compatible con automatización y no ejecuta workflows. Los cinco workflows son continue, create, implement, review_for_close y release; review/close legados fueron sustituidos por la operación única.
- [TUI administrativa](../tools/enrollment_tui.py) Python con prompt_toolkit obligatorio, configuración privada [project_local](../tools/project_local.py), integraciones [provider_setup](../tools/provider_setup.py) y [CLI compatible](../tools/select.py). La generación interactiva de prompts no forma parte de la TUI. Sin servidor, DB o estado de ejecución en el núcleo; no importa kernel, resolver, catálogo MOS, código ni historia de v2.
- Una instalación central por dispositivo, proyectos separados, AGENTS.md principal por repositorio con referencia central verificable; sin copiar kit, perfiles centrales ni repositorio principal en workspace.
- GitHub es la trazabilidad viva; un issue/PR por outcome, no unidades artificiales. Los templates se aplican obligatoriamente a artefactos GitHub y el historial no se reescribe.
- [Local Bridge](../local-bridge/MVP.md) es un proveedor opcional, autenticado, de trabajos locales tipados y acotados, no un motor de coordinación. Su SQLite privado conserva jobs, no reemplaza GitHub. El conector GitHub actúa independientemente y ninguno hereda permisos del otro.

### Ejecución adaptativa

Decisión LB-ARCH-20261124-29, [#8](https://github.com/codefusion-repo/project-os-v3/issues/8), [#18](https://github.com/codefusion-repo/project-os-v3/issues/18), [aclaración -45](https://github.com/codefusion-repo/project-os-v3/pull/20#issuecomment-7149970678): PM → Browser Chat (orquestador) → router pequeño → Codex o Browser Chat directo → estado/evidencia → Browser Chat review y closeout autorizado. Existen dos implementadores: Codex, que se ejecuta en el terminal, y ChatGPT Browser, que utiliza herramientas autorizadas de Project OS v3. Local Bridge y terminal no son implementadores. Browser define tarea, alcance y restricciones y revisa el resultado; Codex razona, prepara ramas, implementa, prueba y resuelve problemas. El Bridge transporta la tarea, ejecuta al agente, conserva evidencia y gestiona el ciclo de vida del Job. Un turno CLI completado no acredita cumplimiento; la rama final observada se evalúa en review, no mediante un segundo evaluador determinista del Bridge.

Auto prefiere Codex solo con permiso vigente, disponibilidad y capacidad/cuota confirmadas; si no está disponible o agota cuota confirmada, browser directo continúa mediante GitHub Connector y Bridge según permisos. Browser explícito no deriva a Codex; codex explícito no tiene fallback implícito. La TUI administrativa no es un segundo motor de ejecución. Cambio de ejecutor exige reconciliar HEAD, rama, diff, jobs, tests y efectos inciertos, confirmar que el anterior terminó y mantener exclusividad por worktree; no replay incierto ni credenciales transferidas. El handoff conserva identidad del trabajo, estado SQLite cuando corresponda y evidencias compartidas sin recaptura manual por el PM; GitHub/Git y estado durable local son fuentes complementarias. Browser conserva contexto, planificación, coordinación y verificación de permisos y realiza review basada en evidencia, separada de la ejecución, no autoevaluación del ejecutor ni aprobación humana ficticia. LB-09 está integrado. El recorrido supervisado de implementación y review tiene [evidencia operativa en #64](https://github.com/codefusion-repo/project-os-v3/issues/64#issuecomment-7333289708). Browser directo y terminal directo permanecen disponibles. Metodología y templates invariantes entre proveedores ([ratificación -44](https://github.com/codefusion-repo/project-os-v3/pull/20#issuecomment-7149887145)).

## Experiencia de usuario

[Decisión ratificada en #64](https://github.com/codefusion-repo/project-os-v3/issues/64#issuecomment-7281336992): Browser Chat es la interfaz habitual de ejecución. La TUI de `project-os-v3` reúne Proyectos, Integraciones, Entorno y diagnóstico, Job Monitor y Actualización. Job Monitor ofrece una única vista autorizada de Jobs operativos y mantenimiento, sin duplicar su almacenamiento; Resend permite consultar los destinatarios internos y ámbitos autorizados. Guía primera configuración, selección de proveedores, adopción, enrolamiento, revocación y recuperación; no genera encargos interactivos ni sustituye al orquestador. El usuario solicita operaciones directamente a Browser, que recupera la metodología central y aplica sus controles. La CLI no interactiva sigue disponible para automatización, no como requisito del flujo habitual.

## Instalación, proveedores y actualización

Requisitos de instalación: Linux/WSL, Git y Python 3.9+. [Inicio rápido](../README.md#instalar-y-actualizar). La instalación normal parte de main integrado, no refs de PR; inspeccionar código antes de ejecutar. install.sh verifica origen, ownership, checkout limpio y fast-forward; no sudo, autoupdate silencioso ni cambios de shell config. Launcher en ~/.local/bin, entorno aislado con prompt_toolkit obligatorio. El mantenimiento supervisado prepara el launcher y verifica la dependencia TUI para el SHA ya aprobado antes de confirmar el nuevo runtime; no avanza el checkout por separado cuando existe Bridge. Repetir el instalador desde el mismo checkout central actualiza explícitamente; no modifica preferencias ni SHA de proyectos. Si falla red, origen, divergencia o protección, conservar datos y diagnosticar sin reset/clean destructivo.

**Proveedores.** Selecciona Git y GitHub (una sesión HTTPS), Codex, Local Bridge, Infisical, Resend, Google Drive, Supabase, Vercel o ADB desde Integraciones. En Ubuntu limpio, la selección de Codex o Vercel prepara Node/npm únicamente si la CLI falta y los prerrequisitos son insuficientes. La selección de Supabase ofrece el binario oficial de Linux. El prefijo gestionado pertenece al usuario. La TUI muestra instalación, autenticación y autorizaciones de recurso por separado. Las sesiones y toolchains conformes se reutilizan al volver. Al conectar Codex se configuran idempotentemente dos perfiles nativos reutilizables (implementación y review) en su config.toml, conservando las demás preferencias y la confianza del proyecto. El Bridge selecciona el perfil por Job, sin generar perfiles por repositorio ni añadir grants; ambos tienen red habilitada. [Contratos de proveedores](../local-bridge/README.md#enrolamiento-desde-project-os-v3)

**Enrolamiento y diagnóstico.** En la primera preparación del Bridge se proponen las cinco capacidades de instalación (Browser, GitHub, diagnósticos, administración WSL y mantenimiento); la selección es editable y requiere confirmación agrupada. La preparación de runtime y la autenticación externa conservan su consentimiento propio. Para incorporar un proyecto, la identidad GitHub verificada precede a la propuesta de capacidades según manifiestos estáticos, herramientas y requisitos disponibles. No se ejecuta código del proyecto para descubrirlo. Al editar se muestran los permisos actuales, no se reactivan revocaciones ni se completan grupos parciales sin selección expresa. La identidad y los grants locales no sustituyen los permisos externos. El mismo recurso Infisical puede incorporar entornos explícitos dev, staging y prod sin reemplazar otros bindings; no se crea producción. Las pruebas de CI no acreditan acceso real a proveedores. El servicio multirrepo supervisado registra sus rutas desde el arranque con un registro vacío. Los nuevos recursos, perfiles y grants explícitos se comprueban en el servicio activo. La TUI verifica identidad y configuración guardada. Los permisos parciales se muestran y pueden completarse o revocarse; la revocación de notificaciones por proyecto conserva los demás ámbitos. `health(project=…)` informa admisión activa local. Las comprobaciones del proveedor siguen siendo específicas del recurso. El cambio de alias conserva el historial y exige una coincidencia de identidad para reutilizar firmas y bindings Infisical. No se migran bindings experimentales: los recursos sin identidad verificable permanecen denegados y se usa enrolamiento limpio, sin borrar recursos existentes. [Contrato de enrolamiento](../local-bridge/README.md#enrolamiento-desde-project-os-v3)

### Instalación revisada y recuperación avanzada

**WSL dedicado:** desde Windows comprueba `wsl --status` y crea una distribución Ubuntu dedicada con nombre elegido por el operador. En Ubuntu configura `/etc/wsl.conf` con `[boot] systemd=true`, `[automount] enabled=false` y `[interop] enabled=false`, `appendWindowsPath=false`. Reinicia solo esa distribución, comprueba `uname -r`, `id -u` (no root), systemd y ausencia de montajes Windows no autorizados. Instala Git, Python y python3-venv desde repositorios oficiales con sudo puntual si faltan. No modifica otras distros.

**Instalación de la TUI:** usa el instalador revisado del checkout central.

```bash
git fetch --no-tags origin main
REVIEWED_SHA=$(git rev-parse --verify 'FETCH_HEAD^{commit}')
git show "$REVIEWED_SHA:install.sh"
# Solo después de verificar el SHA y código revisados:
INSTALLER=$(git show "$REVIEWED_SHA:install.sh") && \
    sh -c "$INSTALLER" project-os-install --project-os-internal "$(pwd -P)" "$REVIEWED_SHA"
```

La CLI no interactiva no requiere prompt_toolkit. El guardado privado requiere las operaciones POSIX protegidas existentes; si faltan, conserva el preview y usa un destino compatible, sin desactivar controles.


Para setup revisado, definir REVIEWED_SHA como SHA completo previamente autorizado y usar `./install.sh "$REVIEWED_SHA" both` desde WSL. Rechaza deriva de main; instala o reutiliza prompt_toolkit fijado en el entorno aislado. Modos terminal, chatgpt, both; sin TTY la guía solo comprueba versiones, con TTY ofrece auth GitHub CLI y Bridge por SHA con consentimiento independiente. Los comandos no prueban conexión, permisos ni aislamiento. El wrapper PowerShell y sus pruebas exclusivas se retiraron; se conserva el CI Linux y los controles materiales de seguridad y activación.

Ver [instalación Bridge](../local-bridge/README.md), [WorkOS](../local-bridge/WORKOS.md) y [WSL](../local-bridge/WSL-VALIDATION.md). Tras instalación opcional exitosa se ofrece nueva instancia privada y preparación HTTPS/túnel sin activar servicio; la clave runtime se introduce solo en terminal privado. Verifica health autenticado desde el conector sin pegar tokens.

Ante interrupción comprobar HEAD, git status, launcher y entornos. No reutilizar venv Bridge parcial. [Decisión LB28-20261125-SINGLE-INSTALLATION-01](https://github.com/codefusion-repo/project-os-v3/issues/28#issuecomment-7159966742): conservar y actualizar la instalación original, con venv limpio en su ruta definitiva, rollback temporal y retiro de copias redundantes solo tras cutover verificado. Ver [mantenimiento](../local-bridge/README.md#single-installation-maintenance); no clones permanentes por PR/issue ni cambios automáticos de estado o grants. Desinstalación no destructiva: dejar de usar launcher, retirarlo manualmente solo tras comprobar identidad/ownership; conservar checkout, preferencias, instancias y entornos. Lifecycle operativo y rollback de servicio quedan en LB-04/LB-05.

### Rollback temporal del selector central

Solo para el checkout central limpio, con launcher revisado del entorno aislado y sin operaciones concurrentes. Comprueba el origen canónico, ownership, estado y ambos SHA completos previamente revisados. No modifica main, no reinstala Bridge, no migra instancias ni cambia versiones fijadas de proyectos. Si alguna comprobación falla, detente.

```bash
(
  set -eu
  : "${CURRENT_SHA:?}" "${PREVIOUS_SHA:?}"
  for sha in "$CURRENT_SHA" "$PREVIOUS_SHA"; do
    printf '%s\n' "$sha" | grep -Eq '^[a-f0-9]{40}$'
  done
  test "$(git rev-parse --show-toplevel)" = "$(pwd -P)"
  test "$(git config --local --get remote.origin.url)" = 'https://github.com/codefusion-repo/project-os-v3.git'
  test "$(git symbolic-ref --short HEAD)" = main
  test "$(git rev-parse HEAD)" = "$CURRENT_SHA"
  test "$(git rev-parse --verify "$PREVIOUS_SHA^{commit}")" = "$PREVIOUS_SHA"
  test -z "$(git status --porcelain)"
  git worktree list
  git merge-base --is-ancestor "$PREVIOUS_SHA" "$CURRENT_SHA"
  git checkout --detach --no-overwrite-ignore "$PREVIOUS_SHA"
  test "$(git rev-parse HEAD)" = "$PREVIOUS_SHA"
  python3 tools/select.py --help
)
```

Para restaurar, desde ese mismo checkout y tras comprobar identidad y ausencia de cambios:

```bash
(
  set -eu
  : "${CURRENT_SHA:?}" "${PREVIOUS_SHA:?}"
  test "$(git rev-parse --show-toplevel)" = "$(pwd -P)"
  test "$(git config --local --get remote.origin.url)" = 'https://github.com/codefusion-repo/project-os-v3.git'
  test "$(git rev-parse HEAD)" = "$PREVIOUS_SHA"
  test "$(git rev-parse main)" = "$CURRENT_SHA"
  test -z "$(git status --porcelain)"
  git checkout --no-overwrite-ignore main
  test "$(git rev-parse HEAD)" = "$CURRENT_SHA"
  python3 tools/select.py --help
)
```

No ejecutes el instalador mientras HEAD esté detached. La prueba descartable del recorrido usa commits sintéticos y no certifica rollback de servicios ni el host del PM.

## Adopción, privacidad y actualización de proyecto

Ejecutar comandos desde raíz Git del proyecto; $PWD es ruta absoluta del directorio actual. --configure guarda preferencias, --adopt genera encargo para agente terminal autorizado, no cambia AGENTS.md. Si no existe checkout local, indica owner/repo; no se inventa ruta ni configuración y solo se guarda en un destino externo elegido explícitamente. El agente inspecciona instrucciones, rama y diff, preserva reglas técnicas, adapta AGENTS.md y .gitignore y registra cambios autorizados. Bootstrap mínimo de un proyecto adoptado:

    Project OS: codefusion-repo/project-os-v3
    Lee PROJECT_OS.md y documentos pertinentes de la instalación central vigente y verificable.

Configuración v2 local en .project-os/config.json: nombre, lista no vacía repositories sin jerarquía, checkouts opcionales, destino de prompts. Admite opcionalmente github_context (project, repository y repository_id) para LB-06; no guarda credenciales, campos PM, permisos ni estado de issues. El principal se deriva del OAuth existente y el grant efectivo sigue siendo local y revocable. Default .project-os/prompts/. Antes de escribir, comprueba exclusiones efectivas y archivos ya rastreados; puede preparar info/exclude local y verificarlo. Agente incorpora .project-os/ a .gitignore. Si hay datos privados tracked no leerlos/escribir allí; ignore no los retira de historia. Ante imposibilidad de proteger, conserva preview y pide destino externo explícito y seguro; no uses carpetas temporales compartidas para prompts sensibles. Informa antes de reemplazar y cuando prepara una exclusión local. Guardado atómico, rechazo de traversal/symlinks y patrones heurísticos de secretos sin imprimir valores. Tras escribir reemplaza solo prompts atribuibles al mismo proyecto o conjunto remoto exacto (sin distinguir orden o mayúsculas), en la misma carpeta; conserva ajenos, antiguos sin identificación y anteriores ante fallo o cancelación. Si falla la limpieza posterior lo informa; no elimina symlinks ni archivos ajenos. Sin repositorio identificable no limpia prompts ajenos.

Workspace: --project prevalece, descubrimiento desde cwd/ancestros sin recorrer dispositivo; configuraciones anidadas incompatibles requieren selección, nunca se fusionan. --repo repetido limita operación, con --configure agrega repos; --repo limita temporalmente; checkouts privados no se incluyen en prompt. --configure --checkout organizacion/backend=/ruta/al/backend actualiza esa entrada y preserva otras. Verificación, permisos, AGENTS.md y trazabilidad independientes por repo. Documentar solo relaciones verificadas y divulgables.

Migración explícita de configuración central anterior: project-os-v3 --project /ruta/al/proyecto --configure --migrate-legacy --repo organizacion/repositorio. Exige correspondencia, conserva origen y prompts; si existe configuración local o formato desconocido, se detiene. Esquema local v1 reconocido se convierte a v2 deduplicando en orden y preservando rutas/destino; generación CLI convierte en memoria y --configure confirma escritura atómica protegida. Error o conflicto conserva original. No hay proyectos v3 reales cuya migración se haya demostrado; los fixtures no acreditan migración real. Para instrucciones v2/copia anterior el agente hace inventario, reemplaza instrucciones activas y preserva personalizaciones; no elimina componentes desconocidos por nombre.

Actualizar Project OS desde su instalación central; los proyectos no se actualizan individualmente. El selector usa su commit central como referencia común. `--adopt` prepara un bootstrap sin pin y conserva reglas técnicas. Verifica procedencia y señala documentos modificados; un borrador no verificado no autoriza cambios. Los marcadores antiguos se ignoran en la selección y pueden retirarse durante una adaptación autorizada.

### Desarrollar Project OS con su wizard

Usar checkout central instalado y checkout de desarrollo separados. Desde carpeta que contiene el central:

    git clone --branch main https://github.com/codefusion-repo/project-os-v3.git project-os-v3-dev
    project-os-v3 --project "$PWD/project-os-v3-dev" --configure --name 'Project OS v3' --repo codefusion-repo/project-os-v3
    cd project-os-v3-dev
    project-os-v3 --workflow implement --objective 'Describir el cambio'

El central se excluye de autodetección y no puede usarse como --project. Reutiliza el checkout de desarrollo existente; solo prepara uno si falta. Cada operación usa la metodología central verificable, sin pin individual.

### Uso no interactivo

    project-os-v3 --list
    project-os-v3 --project /ruta/al/proyecto --workflow implement --skill testing --objective 'Cambio concreto'
    project-os-v3 --project /ruta/al/proyecto --prototype --skill testing --objective 'Validar con datos simulados'
    project-os-v3 --project /ruta/al/proyecto --workflow review_for_close --locator 123
    project-os-v3 --project /ruta/al/proyecto --workflow continue --output-dir /ruta/a/mis-prompts

--prototype selecciona implement + rapid-prototype. Generación CLI no modifica preferencias salvo --configure; sin proyecto local o destino explícito solo preview. Flags desconocidos, incompatibles y locators inválidos fallan; no usar review/close antiguos. Markdown directo funciona sin Python.

## Local Bridge: capacidades, seguridad y evidencia

### Consolidación funcional de producción del Local Bridge

**Autoridad de producto:** esta sección define el propósito, alcance funcional, prioridades y aceptación de producción del Local Bridge. Decisión del PM [LB-PRODUCT-20261126-CAPABILITY-CONSOLIDATION-01](https://github.com/codefusion-repo/project-os-v3/issues/8#issuecomment-7185110551), precisada por el PM el 2026-11-26. Conserva el [alcance original #8](https://github.com/codefusion-repo/project-os-v3/issues/8), [MVP PR #9](https://github.com/codefusion-repo/project-os-v3/pull/9), [LB-PLAN-20261124-28](https://github.com/codefusion-repo/project-os-v3/pull/9#issuecomment-7140747952) y LB-ARCH-20261124-29. [MVP.md](../local-bridge/MVP.md) conserva el contrato técnico y el alcance demostrado del MVP, no un techo funcional de producción. PROJECT_OS.md sigue siendo la autoridad metodológica.

**Objetivo:** transformar una solicitud del PM en software implementado, compilado, probado y entregado desde Browser Chat, reduciendo intervención manual, consultas repetitivas, tiempo, tokens/créditos y retrabajo. El ahorro es una hipótesis que debe medirse, no un resultado demostrado. El MCP complementa GitHub Connector con contexto eficiente y operaciones que requieren ejecución local; no reemplaza el conector ni proporciona una terminal remota genérica.

#### Separación de responsabilidades

| Componente | Responsabilidad |
|---|---|
| ChatGPT Browser | Contexto, razonamiento, implementación directa, orquestación, review y closeout autorizado según PROJECT_OS.md |
| GitHub Connector | Issues y comentarios, código remoto, ramas y commits remotos, PRs y evidencia de review, CI alojado y merge/cierre autorizado |
| Local Bridge MCP | Contexto agrupado, preparación de workspaces, cambios locales acotados cuando sean necesarios, compilación/tests, Android QA y artefactos, ejecución opcional de Codex |
| GitHub | Fuente remota de código, unidades de trabajo, checks y trazabilidad |
| PC del operador / WSL2 | Entorno de ejecución local autorizado; emulador existente en Windows cuando corresponda |

No duplicar en MCP creación/modificación de issues, comentarios, ramas/commits remotos, PRs, consulta individual de código/diffs/checks remotos, merge ni cierre. Browser realiza review con evidencia del conector y de las validaciones locales. Git puede ser mecanismo interno para preparar un worktree, seleccionar un SHA y obtener un diff; no implica exponer cada comando Git. No ofrecer shell, ADB shell, filesystem ni administración general arbitrarios. Los permisos de cada proveedor son independientes.

#### A. Contexto eficiente desde GitHub — LB-06 (#15)

**Dogfooding progresivo ratificado por el PM (2026-11-26):** [decisión #15](https://github.com/codefusion-repo/project-os-v3/issues/15#issuecomment-7186180465). Usar `codefusion-repo/project-os-v3` como primer repositorio real de lectura agrupada, para apoyar el desarrollo de las siguientes capacidades y medir invocaciones Browser, peticiones upstream, latencia, volumen y completitud. La limitación inicial a un único repositorio real se amplía exclusivamente al segundo proyecto privado autorizado por el PM en [decisión posterior](https://github.com/codefusion-repo/project-os-v3/issues/15#issuecomment-7188268606); no autoriza escrituras MCP ni otros repositorios. El [PR #36 integrado](https://github.com/codefusion-repo/project-os-v3/pull/36#issuecomment-7186147361) acredita el incremento descartable, no una instalación. Mantener los gates comunes de host, transporte, credencial, autorización, auditoría, privacidad, review y mantenimiento, y los específicos de lectura. Conforme a la [decisión de gates por capacidad](https://github.com/codefusion-repo/project-os-v3/issues/14#issuecomment-7188545344), la certificación OCI de jobs no es prerrequisito para GitHub/metodología de solo lectura sin fixture; sigue siendo obligatoria para ejecución no confiable y cierre integral LB-05. No se convierte esta decisión en un grant permanente ni se presume ahorro. La configuración de LB-06 se consolida en .project-os/config.json; no crear github-context.json separado. Validar el ID numérico una sola vez al inicio de cada batch MCP y después recuperar el contenido solicitado con el lector existente; conservar revalidación local y procedencia sin consultas upstream redundantes. Decisión del PM del 2026-11-26.

**Evolución de UX y contexto metodológico ratificada el 2026-11-26:** [#15](https://github.com/codefusion-repo/project-os-v3/issues/15#issuecomment-7187918362). Primer dogfood observado: una invocación MCP, tres issues y 74 comentarios; #8 filtrado, #14/#15 completos, sin omisiones. No equivale a certificación de producción. La incorporación de proyectos usa el setup existente y la configuración privada de cada proyecto, con una única instancia y catálogo estable. El grant local mantiene el locator y la identidad autorizada de cada proyecto en la configuración privada existente del servicio; no descubre proyectos automáticamente, no amplía el token ni concede acceso por adopción. Revocación por recurso y revalidación durante cada batch. El cambio de proyecto no exige reinicio tras configurar el perfil multirrepo una vez. La incorporación parte de **Proyectos** en la TUI. Reutiliza la instancia, la credencial y las preferencias, verifica la identidad del repositorio y solicita consentimiento explícito para el grant. `--providers chatgpt --project RUTA` conserva la ruta CLI avanzada. La migración inicial del perfil anterior requiere el lifecycle detenido y el opt-in GitHub revocado; las altas posteriores no reinician el servicio.

`methodology_context`: una solicitud tipada de workflow, skills y templates devuelve exclusivamente PROJECT_OS.md, workflow, skills base y seleccionadas, templates solicitados y adapter browser desde objetos Git exactos de la instalación central. No acepta proyecto ni usa su checkout. `github_context` agrupa issues/comentarios y opcionalmente AGENTS.md comprometido del repositorio autorizado mediante `agents_revision` exacta. Para desarrollar/revisar el propio kit con una base integrada posterior, lee los documentos desde GitHub con procedencia verificada. No acepta rutas, no mezcla versiones, no copia Markdown, no descarga código ni depende de GitHub Connector para esa lectura. Ante versión/documento no disponible falla explícitamente. Mantener GitHub Connector para operaciones remotas no cubiertas. Alcance real autorizado: project-os-v3 y un segundo proyecto privado explícitamente seleccionado por el PM ([decisión](https://github.com/codefusion-repo/project-os-v3/issues/15#issuecomment-7188268606)). Reutilizar la sesión nativa GitHub HTTPS con acceso suficiente y grants locales independientes; la identidad privada se conserva en la configuración local. Los demás proyectos quedan excluidos de pruebas reales. La compilación, testing de aplicaciones y emulador son objetivos futuros separados, no autorizaciones de ejecución de este incremento.

El primer entregable es contexto real agrupado de issues y comentarios autorizados, reutilizando [GitHubReader](../local-bridge/src/project_os_bridge/github.py). En la base integrada del 2026-11-26, issue_context obtiene issue y comentarios; batch_issues acepta de uno a cinco números, deduplica y usa concurrencia acotada. Existen autorización, límites de respuesta/paginación y metadatos de completitud/frescura. PR #37 registró el lector real bajo configuración y autorización explícitas; el primer batch real está registrado arriba. La extensión multirrepo y metodología sigue siendo candidata hasta su integración y despliegue. No confundir código parcial o mocks con capacidad real habilitada.

| Interfaz candidata | Responsabilidad |
|---|---|
| github_context | Contexto agrupado de issues y comentarios |
| methodology_context | Metodología versionada y documentos operativos seleccionados, en una respuesta local sin GitHub Connector |
| github_pr_context | Contexto agrupado de PR, cambios, findings y checks |
| github_project_context | Contexto pertinente de varias unidades de trabajo autorizadas |

Las extensiones de PR y contexto de proyecto son propuestas; empezar por issues/comentarios y ampliar solo cuando reduzca consultas y aporte valor al workflow. No construir otro GitHub Connector. Aceptación: batch real autorizado y acotado, fuente, tiempo de recuperación, completitud/truncación y errores explícitos; pruebas negativas de autorización, revocación y acceso cruzado. Medir reducción de consultas. Conservar transporte GET, sesión nativa y grants exactos, saneamiento y demás criterios de [#15](https://github.com/codefusion-repo/project-os-v3/issues/15).

#### B. Preparación de proyectos y ejecución local — LB-07 (#16)

| Interfaz candidata | Responsabilidad |
|---|---|
| project_status | Estado local, SHA, rama y cambios pendientes |
| prepare_workspace | Preparar revisión exacta autorizada para trabajar o validar |
| workspace_context | Recuperar código/contexto y diff local no disponibles remotamente, cuando sea necesario |
| apply_patch | Aplicar cambios locales acotados y guardados cuando sea necesario |
| run_validation | Ejecutar perfiles registrados de tests, lint o análisis |
| build_project | Compilar mediante perfil autorizado |
| workspace_changes | Recuperar diff resultante para review |

El núcleo de preparación, jobs, validación, builds y evidencia es agnóstico al proyecto, framework y plataforma, según aclaración ratificada del PM en #16. Flutter y Expo/React Native son los primeros perfiles de referencia, sin acoplar el núcleo ni imponer Android a otros proyectos. Ejemplos adicionales: frontend (build, typecheck, lint, tests); backend (tests unitarios, integración, comprobaciones de Django); mobile (análisis, tests, compilación APK). Los perfiles definen operaciones y permisos; no son comandos libres ni perfiles ya disponibles. Pueden compartir handlers. Aceptación: Browser solicita una revisión real autorizada y recibe exit codes de build/tests, logs acotados, identidad de artefactos y diff cuando aplique, preservando cambios ajenos y exclusividad del worktree. [#16](https://github.com/codefusion-repo/project-os-v3/issues/16).

#### C. Android QA — LB-08 (#17)

Android QA es agnóstico al framework productor del APK (Flutter, Expo/React Native, Android nativo u otros compatibles). Reutilizar el emulador existente de Android Studio iniciado y autorizado por el PM en Windows. Browser solicita build y QA; Local Bridge en WSL2 compila o selecciona el APK; ADB Attach conecta con ese emulador; se instala, prueba y recupera evidencia y el mismo APK. No iniciar otro emulador, usar dispositivos personales ni cambiar Windows sin autorización.

| Interfaz candidata | Responsabilidad |
|---|---|
| android_status | Detectar emulador autorizado y verificar boot completo |
| android_build | Compilar y registrar el APK |
| android_install | Instalar exactamente el APK identificado |
| android_test | Ejecutar smoke tests y pruebas registradas |
| android_evidence | Recuperar resultados y evidencia de QA |
| get_artifact | Recuperar el mismo APK probado |

Aceptación: identidad autorizada y boot completo, QA real y negativos, APK ligado a SHA/job/package/version/signature y digest idéntico al instalar y recuperar; entregar los bytes probados sin rebuild. Capturas, logs de aplicación y evidencia visual son extensiones útiles; definir y verificar canal de entrega a Browser, sin asumir transporte de binarios por MCP. Ver arquitectura Android Attach y [#17](https://github.com/codefusion-repo/project-os-v3/issues/17).

#### D. Gestión de trabajos y evidencia — transversal

| Capacidad existente | Estado en el alcance actual |
|---|---|
| health | Implementada |
| operational_diagnostics | Implementada, con grant separado |
| get_job_status | Implementada |
| get_job_evidence | Implementada |
| cancel_job | Cancela Jobs propios en cola, incluso Jobs de workspace cuyo acceso al recurso se revocó |
| Recuperación e idempotencia | Implementadas para el alcance actual |

Reutilizar jobs autenticados, estado durable, ownership, grants, idempotencia, exclusividad, status/evidence/cancel y reconciliación para builds, tests y Android QA; no crear otro motor de ejecución ni registro paralelo. Los trabajos largos devuelven identidad durable; evidencia vincula revisión, perfil, resultado y digest de artefacto, con logs acotados/saneados y fallos explícitos. La cancelación de trabajos activos requiere semántica segura propia; no se presume implementada.

La TUI puede detener un Bridge sin trabajo activo ni pendiente aunque un Job terminal conserve efectos inciertos. La detención conserva la evidencia y el fence. El reinicio combinado y la actualización exigen además reconciliar los efectos. Para una cola bloqueada tras la revocación, el titular puede cancelar su Job de workspace encolado por ID y luego seguir el procedimiento del Job que conserva el fence. [Recuperación local](../local-bridge/WSL-VALIDATION.md#6-local-reconciliation-after-uncertain-effects).

#### E. Integración opcional de Codex — LB-09 (#18)

| Interfaz vigente | Responsabilidad |
|---|---|
| `codex_capabilities` | Consultar el catálogo autorizado, disponibilidad y señales soportadas de cuota |
| `submit_codex_job` | Solicitar implementación o review mediante Codex, con la cola y el worker existentes |
| `list_jobs`, `wait_job`, `get_job_status`, `get_job_evidence` | Consultar el trabajo durable y su evidencia dentro de la autorización vigente |

Router pequeño auto/browser/codex, no otro motor. Browser sigue siendo implementador directo; Codex es opcional. Aplicar la arquitectura adaptativa anterior, autorización, exclusividad, disponibilidad/cuota verificadas y reconciliación antes de transferir trabajo. Aceptación: fallback browser directo cuando proceda, handoff con evidencia compartida, sin doble ejecución ni efectos inciertos. [#18](https://github.com/codefusion-repo/project-os-v3/issues/18).

El contrato de uso, parámetros y grants está en el [runbook de Codex](../local-bridge/README.md#codex-local--lb-09).

#### Recorrido de aceptación de extremo a extremo

Ejemplo de producto: implementar una funcionalidad Flutter y probarla en el emulador del operador, con todos los permisos y gates aplicables.

1. Recuperar requisitos, comentarios, historial y criterios del issue mediante contexto agrupado o GitHub Connector.
2. Implementar el código y preparar la revisión mediante Browser Chat o Codex autorizado.
3. Preparar localmente el SHA exacto a validar mediante Local Bridge.
4. Ejecutar tests reales y compilar el APK con perfil Flutter autorizado.
5. Instalar el APK identificado y ejecutar QA en el emulador existente autorizado mediante ADB Attach.
6. Recuperar evidencia y el artefacto exacto probado, verificando su digest.
7. Browser revisa criterios, diff y pruebas, y completa integración/cierre autorizado mediante GitHub Connector cuando corresponda.

Resultado esperado: software implementado, compilado, probado y entregado sin que el PM copie prompts o logs entre aplicaciones. Medir tiempo transcurrido, tool calls, intervenciones PM, tokens/créditos cuando sean observables, retrabajo y calidad/resultado con evidencia comparable. Un fixture o CI verde por sí solo no demuestra este recorrido.

#### Mantenimiento desde Browser Chat

[Decisión PM 26-11-2026 / #48](https://github.com/codefusion-repo/project-os-v3/issues/48): reducir handoffs de mantenimiento de la instalación central. El candidato reutiliza instalador y lifecycle existentes: health informa receipt observado, maintenance_update solicita SHA integrado/CI y wheel aprobado (contrasta evidencia del digest del intento exacto del probe antes de detener el servicio, además de la validación independiente del instalador), maintenance_status consulta resultado durable y maintenance_rollback restaura el predecesor compatible retenido. Un servicio puntual systemd de usuario sobre Python host, fuera del proceso MCP, coordina la parada y arranque sin otro servidor permanente. Grant específico revocable mediante opt-in local, sin comandos/rutas/URLs libres, cambios de credenciales o pins, ni ampliación de grants. Sin segundo canal no hay progreso remoto durante la parada. Ante un update fallido, el runner puede recuperar el servicio anterior tras verificar la restauración física, ausencia de efectos inciertos, opt-ins vigentes y readiness local. El resultado del update conserva el fallo y registra aparte la recuperación. Tras una recuperación verificada y registrada, el historial conserva la consulta por la clave original y libera la admisión de otra operación autorizada. Los casos ambiguos requieren reconciliación local. Implementación y CI independientes de #15; los controles de mantenimiento de código revisado no requieren certificar OCI de código no confiable. No activar hasta review, instalación y aceptación específicos. Ver [runbook](../local-bridge/README.md#browser-maintenance-opt-in).

#### Administración remota de WSL

La [decisión transversal #82](https://github.com/codefusion-repo/project-os-v3/issues/82#issuecomment-7270943836) establece que todas las herramientas y proveedores se configuran en la instalación, no en cada proyecto. Los identificadores seleccionan recursos reales con autorización efectiva. #64 incorpora el consentimiento y la reutilización de configuración a la TUI. La [decisión revisada de #82](https://github.com/codefusion-repo/project-os-v3/issues/82#issuecomment-7270850270) habilita la administración WSL por instalación con consentimiento local, incluso con registro vacío y sin grants de repositorio. Browser consulta estado sanitizado y verifica únicamente recursos explícitamente autorizados. Infisical verifica metadata de un proyecto por su ID nativo con el lector de instalación existente y la autorización efectiva del proveedor; entorno/carpeta solo para el probe de secretos acotado que los necesita. No requiere un repo ni un nuevo binding para consultar metadata de un recurso no asociado. Si solo se conoce el nombre o slug nativo, el mismo probe resuelve una coincidencia exacta única mediante la API y devuelve su ID verificado, sin publicar listados de otros recursos. Resend consulta recibos de eventos de mantenimiento ya registrados bajo el alcance `installation`. La disponibilidad local, la prueba del proveedor y la recepción de correo se observan por separado. El [contrato operativo](../local-bridge/REMOTE-WSL.md) conserva los grants efectivos y la reconciliación. La decisión transversal de dos niveles de consentimiento elimina los planes privados por destino y los reinicios asociados: lectura con autenticación y permiso efectivo, escritura además con la autorización habitual del conector. No autoriza nuevos grants ni destinatarios por inferencia. [#64](https://github.com/codefusion-repo/project-os-v3/issues/64#issuecomment-7270852487) reutiliza la configuración válida y solicita consentimiento y selección de recursos según la operación. La revisión y CI preceden al dogfood.

#### Prioridad funcional y certificación

| Orden | Entregable | Valor práctico |
|---|---|---|
| 1 | Resolver mantenimiento pendiente (#14; corrección de pruebas PR #34 ya integrada) | Recuperar base operativa |
| 2 | Contexto GitHub agrupado real (#15) | Reducir consultas repetitivas |
| 3 | Preparación de proyectos locales (#16) | Trabajar sobre revisiones exactas |
| 4 | Compilación y tests locales (#16) | Validar software real |
| 5 | Android Attach y QA (#17) | Probar aplicaciones móviles |
| 6 | Recuperación de artefactos (#17) | Entregar APK efectivamente probado |
| 7 | Codex y routing automático (#18) | Eliminar handoffs manuales |
| 8 | Validación funcional y benchmark (#8) | Verificar preparación para producción |

Preservar evidencia aplicable de LB-05 y verificar solo controles materiales de la capacidad solicitada.

El mantenimiento detenido y protegido por fence conserva sus controles propios de integridad, revisión, CI, exclusividad, reconciliación y rollback. Las capacidades independientes usan evidencia aplicable sin depender de certificaciones de infraestructura. La decisión posterior [WSL único](https://github.com/codefusion-repo/project-os-v3/issues/8#issuecomment-7233893145) elimina los gates de ejecución OCI; la reutilización de recursos y la evidencia funcional siguen vigentes.

Contratos: [MVP y arquitectura](../local-bridge/MVP.md), [operación](../local-bridge/README.md), [seguridad](../local-bridge/SECURITY.md), [WorkOS](../local-bridge/WORKOS.md), [validación WSL/HTTPS/systemd](../local-bridge/WSL-VALIDATION.md). Bridge conserva una identidad WorkOS, HTTPS, contexto agrupado GitHub/metodología, diagnóstico, Jobs de preparación/ejecución, status/evidence/cancel, mantenimiento tipado, firma QA y Drive privado según grants. GitHub Connector mantiene las operaciones remotas. Sin shell remoto libre, backend alternativo ni infraestructura compartida.

Preservar evidencia histórica de autenticación, revocación, replay y rollback. Reusar el entorno WSL dedicado, credenciales y controles existentes; validar solo cambios materiales y el recorrido funcional autorizado, sin exigir otro host ni certificaciones.

La [decisión PM sobre NET-05 acotado](https://github.com/codefusion-repo/project-os-v3/issues/14#issuecomment-7190415791) dispone el riesgo residual de rutas LAN no probadas y reglas no inspeccionadas únicamente para el perfil supervisado single-operator sin fixture, probe/diagnóstico y lectura tipada LB-06. La [extensión ratificada #48](https://github.com/codefusion-repo/project-os-v3/issues/48#issuecomment-7193767732) incluye exclusivamente mantenimiento remoto tipado de esa misma instalación revisada: update/status/rollback con grant separado revocable, integridad SHA/CI/wheel, exclusividad, evidencia durable y recuperación local. Revisión y precondiciones antes del enrolamiento inicial para dogfood; validación operativa antes del uso rutinario y cierre de #48. No amplía a otras escrituras ni ejecución arbitraria. La evidencia acumulada favorable es reutilizable como `ACCEPTED_RESIDUAL` si conserva aplicabilidad y no hay discrepancias materiales; no es un PASS de aislamiento LAN. El [criterio finito](../local-bridge/WSL-VALIDATION.md#finite-network-acceptance-and-evidence-reuse) conserva listener loopback, TLS/OAuth, credencial read-only, grants, privacidad, auditoría y revisión independiente; mantiene controles completos de red para ruta estricta, ejecución y cierre integral LB-05, salvo la disposición de transporte acotada de LB-07 descrita al final. No exigir otra prueba LAN ni inventario Windows para las capacidades acotadas por mero reinicio o cambio no material. No implica reinstalar el runtime revisado ni activar recursos por la decisión.

### Política de cadena de suministro y OCI

- LB-01: locks y hashes antes de ejecución, instalación offline revisada, builds reproducibles, auditor estricto. Única disposición PM not_affected/component_not_present: pip 26.3 wheel SHA256 f3b60b20ffaadd4415ed7957212a38ac63fa4c5fa375bd0f4a797777940fad13, CVE-2025-47273, CVE-2026-59890, GHSA-xmj3-9gf7-h52w. Cinco registros/exit 1 crudos preservados; evaluador separado verifica identidad, descripción, componentes, cobertura y errores. No otros artefactos/avisos, ignores ni riesgo aceptado. [#10 decisión -31](https://github.com/codefusion-repo/project-os-v3/issues/10#issuecomment-7141157949).
LB-02: evidencia histórica de la implementación retirada, en #11 y Git; no constituye una dependencia activa.
La implementación anterior queda retirada por la decisión definitiva. La evidencia histórica permanece en Git.

## Roadmap de producción y criterios

Estado vivo en [coordinador #8](https://github.com/codefusion-repo/project-os-v3/issues/8); esta tabla orienta desde la base consolidada, no duplica checklist ni autoriza acción. P0 ordena dependencias; P1 no excluye del objetivo.

La [decisión del PM del 30-11-2026](https://github.com/codefusion-repo/project-os-v3/issues/8#issuecomment-7270181339) fija el orden operativo vigente: #62 → #87 (prioridad a instalación y mantenimiento) → actualización central única del nuevo main revisado con CI PASS y aceptación pendiente #82/#87 → #17 → #72 → #80 → #81 → #64 → #8. #73 permanece cerrado.

| Unidad | Estado de referencia | Requisito de producción |
|---|---|---|
| [LB-01 #10](https://github.com/codefusion-repo/project-os-v3/issues/10) | completed | Cadena segura y mantenimiento hash-verificado |
| [LB-02 #11](https://github.com/codefusion-repo/project-os-v3/issues/11) | completed | Histórico: OCI retirado por decisión posterior |
| [LB-03 #12](https://github.com/codefusion-repo/project-os-v3/issues/12) | completed | Setup integrado, WSL2 real en CI, rollback descartable; [cierre -55](https://github.com/codefusion-repo/project-os-v3/issues/12#issuecomment-7151195379) |
| [#21](https://github.com/codefusion-repo/project-os-v3/issues/21) | unidad de documentación antes de LB-04 | Dos documentos centrales, continuidad y CI |
| [LB-04 #13](https://github.com/codefusion-repo/project-os-v3/issues/13) | parcial P0 | Lifecycle idempotente y observable: preparación, start/stop/status, autoarranque solo opt-in; readiness TLS/HTTP antes de túnel y dispatch, fallo worker/túnel detiene y preserva estado, restart acotado sin replay incierto, revocación, quiescencia y rollback |
| [LB-05 #14](https://github.com/codefusion-repo/project-os-v3/issues/14) | completado (aceptación operativa) | WSL dedicado existente, HTTPS/OAuth/systemd, 200/401/403, replay y rollback; sin certificación OCI o de infraestructura adicional |
| [LB-06 #15](https://github.com/codefusion-repo/project-os-v3/issues/15) | completado | GitHub real read-only tipado, sesión nativa HTTPS, grants por principal/repo, revocación, batching y evidencia |
| [LB-07 #16](https://github.com/codefusion-repo/project-os-v3/issues/16) | completado | Cambios Git tipados sobre repos autorizados, HEAD/digest, ejecución local WSL, operaciones tipadas, sin backend alternativo, exclusividad y reconciliación |
| [LB-08 #17](https://github.com/codefusion-repo/project-os-v3/issues/17) | pendiente P1 | Android QA Attach y entrega de APK exacto, según arquitectura ratificada abajo |
| [LB-09 #18](https://github.com/codefusion-repo/project-os-v3/issues/18) | pendiente P1 | Router y Codex opt-in con disponibilidad/cuota verificadas, handoff y exclusividad, no doble ejecución |

Los despliegues web multiproveedor [#80](https://github.com/codefusion-repo/project-os-v3/issues/80) y la publicación Google Play [#81](https://github.com/codefusion-repo/project-os-v3/issues/81) son unidades de roadmap abiertas: reutilizarán el enrolamiento y los mecanismos existentes, pero no se acreditan como capacidades operativas por instalar Vercel, preparar un SDK Android o producir un APK QA.

### Android QA Attach — arquitectura ratificada

Windows (Android Studio y emulador existente gestionado por el PM) ↔ ADB ↔ WSL2 (Local Bridge / Android QA Provider) ↔ MCP autenticado ↔ Browser Chat. [LB-ARCH-20261124-29](https://github.com/codefusion-repo/project-os-v3/issues/8), [criterios #17](https://github.com/codefusion-repo/project-os-v3/issues/17). Reutilizar solo el emulador expresamente autorizado ya iniciado por el PM; no instalar otro en WSL2, iniciar/administrar otro ni cambiar Windows sin autorización separada. Validar transporte sin exponer ADB indiscriminadamente, identidad estable, conexión operativa y boot completo antes de instalar o ejecutar QA. Offline, unauthorized, boot incompleto, timeout o ambigüedad bloquean; no seleccionar otro dispositivo automáticamente.

El provider WSL2 usa operaciones tipadas para build/selección, instalación y smoke tests; no ADB shell libre, dispositivos personales ni cleanup de recursos ajenos. Vincular APK, revisión, job, SHA-256, package/version/signature y resultados; verificar digest antes de instalar y recuperar/entregar exactamente el APK probado por canal autorizado, sin rebuild ni sustitución. Pruebas reales y negativas en emulador descartable autorizado, no confundir inventario o build con QA. #17 depende de #14 y #16; #18 depende de #14 y #16, de #17 solo cuando Android forme parte del perfil de routing. No se habilita ninguna capacidad en este documento.

Antes de finalizar producción: completar criterios de cada unidad, boundary de host y credenciales según perfil aprobado (independencia estricta o transición exclusiva staging del mismo operador, sin afirmar independencia no demostrada), auditorías frescas, evidencia positiva/negativa real, seguridad de CI y pinning de acciones, rollback, review y cierre autorizado por unidad. No cerrar #8 al integrar una unidad; release/deploy son acciones separadas. Licensing requiere decisión del maintainer. [Ruleset 28036856](https://github.com/codefusion-repo/project-os-v3/rules/28036856) y 14 checks requeridos (App 15368, strict, PR obligatorio, sin force push, eliminación ni bypass) ratificados en [#8](https://github.com/codefusion-repo/project-os-v3/issues/8); verificar condiciones reales antes de cada merge. La operación review_for_close solicitada por el PM, incluso mediante botón, resuelve PASS con cierre y BLOCKED con comentario; el mismo agente puede implementar y revisar. El contrato de operación solicitada de [PROJECT_OS.md](../PROJECT_OS.md) sustituye la formulación histórica DOC-09, sin confirmaciones adicionales ni ampliación de recursos. DOC-17/18/19 ratificados en #21: resolver automáticamente ambas ramas del outcome autorizado, conservar fuente, alcance y restricciones al reanudar y distinguir regresión textual de aceptación conductual independiente, conforme a la metodología central. El ruleset exigía cero approvals; GO operativo no es enforcement nativo ni aprobación humana independiente. No reutilizar autorización histórica. Si la unidad exige CI post-merge, verificar checks sobre el SHA integrado, no los del PR. #8 coordina las unidades de producción, no se cierra al integrar hitos.

## Aceptación del kit, continuidad y dogfood

Validar estructura, links, 5/9/14/2, CLI no interactiva y TUI administrativa con prompt_toolkit obligatorio, deduplicación de skills, versión central e integridad, PM multilínea, edición/cancelación, aislamiento/privacidad, configuración v2 y migraciones, guardado atómico, instalación y adopción. CI y pruebas unitarias/fixtures no prueban que otro agente haya seguido instrucciones. Un cold start independiente recibe solo repo/locator y recupera AGENTS.md, versión, metodología, workflow, skills, template, issue/PR, decisiones, autorización vigente y restricciones, HEAD/checks, blockers y siguiente paso sin chat anterior. La aceptación conductual de GO/NO GO y reanudación se verifica aparte mediante el protocolo de tests/test_closeout_contract.py en entorno aislado autorizado. Validar terminal y browser según capacidades reales; no afirmar coordinación multirrepo ni adopción real sin evidencia.

Dogfood en proyecto real autorizado: instalación separada, adopción versionada, tarea hasta draft PR, review con blocker y corrección en mismo PR, cambio de agente, selector, prototipo, incertidumbre secundaria no bloqueante y acción sensible correctamente detenida. Usar [dogfood](../templates/dogfood.md) con tiempo, tokens/créditos si medibles, tool calls, intervención PM, locators, falsos bloqueos, pruebas, retrabajo y calidad de handoff. Comparar tareas/modelo/alcance equivalentes; no inferir ahorro ni causalidad sin datos. Pruebas automatizadas e integración funcional MVP no sustituyen dogfood o producción. El cambio de agente y la aceptación conductual del kit son escenarios de evaluación del producto, no gates por issue ni requisito de review_for_close.

## Fuentes de decisiones y preservación histórica

La consolidación recupera estos documentos en el SHA de base, conservados íntegros en Git, no instrucciones activas:
- [Especificación MVP](https://github.com/codefusion-repo/project-os-v3/blob/75a392b63ed21a364fc8195ad5dbdd062532df2c/docs/V3_SPEC.md): propósito, arquitectura, selector, aceptación, benchmark, adopción y multirrepo.
- [Addendum](https://github.com/codefusion-repo/project-os-v3/blob/75a392b63ed21a364fc8195ad5dbdd062532df2c/docs/V3_ADDENDUM.md): wizard-first, templates, prompt único, skills y trazabilidad; decisiones posteriores prevalecen.
- [Encargo MVP](https://github.com/codefusion-repo/project-os-v3/blob/75a392b63ed21a364fc8195ad5dbdd062532df2c/docs/IMPLEMENTATION_TASK.md): alcance y entrega histórica.
- [Adopción](https://github.com/codefusion-repo/project-os-v3/blob/75a392b63ed21a364fc8195ad5dbdd062532df2c/docs/ADOPTION.md): configuración, protección, versiones, migración y workspace.
- [Validación](https://github.com/codefusion-repo/project-os-v3/blob/75a392b63ed21a364fc8195ad5dbdd062532df2c/docs/VALIDATION.md): pruebas y límites históricos, no resultados del HEAD nuevo.

Fuentes de evolución: [PR #1](https://github.com/codefusion-repo/project-os-v3/pull/1) (MVP, wizard, prompt acotado, repos equivalentes; [review multirrepo](https://github.com/codefusion-repo/project-os-v3/pull/1#issuecomment-6867239743)); [#2](https://github.com/codefusion-repo/project-os-v3/issues/2)/[PR #3](https://github.com/codefusion-repo/project-os-v3/pull/3) (closeout y publicación autorizada); [#4](https://github.com/codefusion-repo/project-os-v3/issues/4)/[PR #5](https://github.com/codefusion-repo/project-os-v3/pull/5) (main y operación review_for_close); [#6](https://github.com/codefusion-repo/project-os-v3/issues/6)/[PR #7](https://github.com/codefusion-repo/project-os-v3/pull/7) (primer proyecto y PATH); [#8](https://github.com/codefusion-repo/project-os-v3/issues/8)/[PR #9](https://github.com/codefusion-repo/project-os-v3/pull/9) (Bridge, decisiones y producción); [PR #19](https://github.com/codefusion-repo/project-os-v3/pull/19) (reconciliación histórica R37); [PR #20](https://github.com/codefusion-repo/project-os-v3/pull/20) (setup, invariancia, arquitectura, política R49 y WSL). Referencias directas de decisiones del kit: [wizard y edición](https://github.com/codefusion-repo/project-os-v3/pull/1#issuecomment-6863426549), [adopción y SHA canónico](https://github.com/codefusion-repo/project-os-v3/pull/1#issuecomment-6867041227), [prompt acotado](https://github.com/codefusion-repo/project-os-v3/pull/1#issuecomment-6867116377), [templates y validación independiente histórica](https://github.com/codefusion-repo/project-os-v3/pull/1#issuecomment-6867231165), [aislamiento de prompts](https://github.com/codefusion-repo/project-os-v3/pull/1#issuecomment-6868056756), [checkouts separados](https://github.com/codefusion-repo/project-os-v3/pull/1#issuecomment-6868394386), [operación única review_for_close](https://github.com/codefusion-repo/project-os-v3/pull/5#issuecomment-6869554981). Los comentarios y revisiones originales permanecen en sus unidades; no copiar registros de ejecución ni convertir permisos históricos en actuales. Consultar estado vivo para toda acción.


### Ejecución local confiable preferente — decisión LB-07

La ejecución local habitual utiliza el entorno WSL dedicado configurado por el operador. Browser y Codex son complementarios; GitHub Connector realiza operaciones remotas, MCP aporta contexto agrupado y Jobs locales.

### Aceptación funcional LB-07

Validar el recorrido funcional, autorización, reconciliación y reutilización de recursos aplicables. Reutilizar evidencia vigente, sin certificaciones adicionales.


### Android Build v1 — QA default and explicit Production

[Ratified Android Build v1](https://github.com/codefusion-repo/project-os-v3/issues/16#issuecomment-7227042738) and [current delivery decision](https://github.com/codefusion-repo/project-os-v3/issues/16#issuecomment-7228057104). QA produces one standalone release APK for arm64-v8a and x86_64 with an automatically provisioned persistent project-specific QA signing identity. Google Drive is the primary private delivery channel within LB-07, with an authenticated link and evidence in the producing private PR. This supersedes GitHub ZIP delivery (decision 7227684635); no JIT runner or producer delivery workflow is required. GitHub CI, test artifacts and maintenance evidence remain unchanged. Resend notifications with a link, not an attachment, remain deferred until after LB-09. No Metro, emulator prerequisite, public release or binary committed to Git. Production remains explicit opt-in AAB with official private signing, not required or activated for LB-07.

QA: conservar APK release único arm64-v8a+x86_64, firma persistente por proyecto, digest y Drive privado con enlace en PR. Usar Jobs y herramientas existentes del entorno local.

**Automatic QA delivery (ratified 28 November 2026).** [PM decision](https://github.com/codefusion-repo/project-os-v3/issues/16#issuecomment-7235648851) supersedes manual initial delivery for new supervised QA requests. Submit `submit_workspace_execute(project, expected_sha, profile, request_key, pr=<producing private PR>)` once (no text edits); the existing PR/grant preflight binds the target at admission. Successful build and signature atomically queue delivery in the same job. The existing worker uploads under `Project OS QA/<authorized project alias>/<APK>` using a durable reserved folder ID per repository and verifies parent, owner-only permissions, remote ID and bytes. Poll delivery status and publish the link in the producing private PR. Build/signature and delivery outcomes remain separate; failures preserve the signed APK and explicit reconciliation uses the same job. Historical jobs retain their original destination and link; no relocation or duplicate upload. No new credential, worker, OAuth or production distribution.


### Continuidad LB-09

[Decisión PM](https://github.com/codefusion-repo/project-os-v3/issues/8#issuecomment-7236764316): LB-05 y LB-07 cerrados en su alcance vigente; prioridad #18 → #60 → #17. Codex CLI local reutiliza el entorno local configurado, el checkout, las credenciales locales existentes y Jobs. El proveedor requiere enrolamiento explícito del perfil `codex-implement`. No se agregan contenedores, credenciales, daemon permanente ni motor paralelo. La capacidad se consulta mediante el protocolo oficial de Codex cuando esté soportado, sin deducir cuota del texto.

La [decisión vigente del PM](https://github.com/codefusion-repo/project-os-v3/issues/8#issuecomment-7240221947) prioriza #62 antes de #17. Infisical Cloud Free es opcional y reutiliza el Bridge supervisado, los grants por proyecto y los Jobs del entorno local. La configuración pública se consume en perfiles registrados y las credenciales privadas se limitan al paso de prueba autorizado. Los proyectos productivos y Doppler quedan fuera del enrolamiento. La aceptación de permisos y revocación reales corresponde al dogfood autorizado. Consulta el [contrato de enrolamiento](../local-bridge/README.md#infisical-cloud).

Para #62, un Job autorizado descubre nombres opcionales por metadata explícita en Infisical dentro de su perfil y carpeta aprobados. El binding de autoridad y los nombres legacy requeridos siguen fijados; un perfil aprobado puede tener cero nombres legacy y consumir únicamente los nombres dinámicos de su carpeta autorizada. El [dogfood previo](https://github.com/codefusion-repo/project-os-v3/issues/62#issuecomment-7264779446) acredita lectura, enrolamiento y escritura pública legacy con idempotencia y negativas. La aceptación operativa de nombres nuevos, la revocación real y el alcance efectivo de creación en Free siguen sujetos a verificación autorizada.

El candidato de #62 añade una política privada reutilizable para reservar proyectos por organización y repositorio verificado. `create` prepara la reserva y sus carpetas. `enroll` activa un binding de nombres dinámicos tras verificar el acceso del lector. Los grants existentes determinan qué perfiles registrados pueden incorporarse. La creación con el rol Member y la revocación en Cloud quedan pendientes de evidencia operativa autorizada. [Contrato de enrolamiento](../local-bridge/README.md#enroll-another-registered-repository)

**Decisión transversal #82.** La instalación mantiene herramientas y proveedores disponibles independientemente del registro de proyectos. La identidad del repositorio selecciona recursos reales cuando corresponde; no vuelve a configurar credenciales ni toolchains. Las rutas antiguas de ejecución se conservan como entradas compatibles: los toolchains idénticos se reutilizan automáticamente, la configuración central puede declarar un único entorno por perfil y los grants siguen delimitando las operaciones. Firmas, destinos de artefactos, carpetas y permisos de proveedor son autorizaciones sobre recursos reales. La versión de metodología se toma de la instalación central; los pins históricos no seleccionan otra versión. La actualización del wizard integral de #64 seguirá este mismo contrato: descubrir y persistir durante enrolamiento únicamente requisitos nativos reutilizables, recuperar contexto automáticamente, evitar duplicar permisos sin protección efectiva y preguntar solo por datos indispensables no recuperables o destinos ambiguos. Sin crear otro registro ni una infraestructura de reconciliación. En #82 no se implementa el wizard anticipadamente.

### Enrolamiento unificado (#64)

La TUI administra entorno, integraciones y proyectos; Browser Chat dirige el desarrollo con la metodología central. Descubrimiento acotado por carpeta, adopción local revisable, asociación multirrepositorio y enlaces del Bridge reutilizan las preferencias privadas y la identidad GitHub verificada. Los perfiles sugeridos por manifiestos requieren selección explícita. La autoridad de instalación, el estado del proveedor y el acceso a un recurso se observan por separado.

El menú de recursos deriva los grants de las operaciones seleccionadas y usa el registro, los perfiles, el binding Infisical, el enrolamiento Drive y los scopes de Resend existentes. La autorización de lectura del monitor se comprueba en el momento de consultar. Ver [recorrido supervisado](../local-bridge/README.md#enrolamiento-desde-project-os-v3) y [aceptación WSL](../local-bridge/WSL-VALIDATION.md#aceptación-operativa-del-enrolamiento-unificado). El attach operativo de dispositivos y la distribución con testers dependen de [#17](https://github.com/codefusion-repo/project-os-v3/issues/17) y [#72](https://github.com/codefusion-repo/project-os-v3/issues/72). La entrega privada existente continúa usando la carpeta Drive del propietario.

En Infisical, la reconciliación conserva la observación histórica del journal. La admisión de una continuación revalida la autoridad exacta, el entorno, el script y el binding. La recuperación sin journal exige evidencia durable verificable por el propietario local. [Contrato de recuperación WSL](../local-bridge/REMOTE-WSL.md#recover-a-historical-enrollment).
