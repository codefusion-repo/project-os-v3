# Despliegue web mediante herramientas nativas

Project OS prepara el entorno y conserva Jobs/evidencia, no implementa un motor de deployment. Desde Browser usa conectores efectivos (Vercel) o el terminal general con la CLI oficial. La fuente puede ser una carpeta local autorizada o una revisión Git. Para cambios versionados respeta [PROJECT_OS.md](../PROJECT_OS.md). No se exige enrolamiento, grants por proyecto ni bindings del Bridge.

## Configuración

En Integraciones configura la cuenta dedicada de Vercel, Cloudflare, Netlify o Firebase. **Verificar** consulta identidad o acceso a pedido. Indica explícitamente el equipo, cuenta, sitio, Worker o proyecto en la CLI o la configuración revisada. Netlify consulta `getCurrentUser` para OAuth y para el PAT existente con sus respectivos canales. [Configuración nativa en WSL](WSL-VALIDATION.md#configuración-y-recuperación-de-sesiones-nativas).

| Proveedor | Paquete de setup | Requisito Node del release | Consulta nativa |
|---|---|---|---|
| Vercel | vercel | según release | `vercel whoami` |
| Cloudflare | wrangler (canal estable 4.x) | según release | `project-os-v3 cloudflare --verify` |
| Netlify | netlify-cli | según release | `netlify api getCurrentUser` |
| Firebase | firebase-tools | según release | `firebase login:list` y `firebase projects:list --account <cuenta>` |

El Node LTS 24 gestionado se comprueba contra engines.node de la release seleccionada. Conserva instalaciones ajenas y toolchains en uso. En Consultar versiones se resuelve el candidato oficial con SHA-512; no se fija la release en el catálogo. Para la publicación precompilada de Cloudflare se exige Wrangler 4 estable con las capacidades de aislamiento requeridas. Verifica versiones, identidad, plan y permisos efectivos antes de operar. Evita pasar tokens como argumentos o publicar logs sensibles.

El canal de publicación requiere una CLI que admita `--env-file`. El selector pasa un archivo vacío explícito, por lo que Wrangler omite `.env`, `.env.local` y sus variantes para el entorno elegido, también para las variables de proyecto que dependan de esos archivos. Conserva el directorio operativo, el entorno elegido con `--env` y las variables declaradas en la configuración de Wrangler. [Variables de Wrangler](https://developers.cloudflare.com/workers/wrangler/system-environment-variables/).

## Netlify mediante Infisical

Para instalaciones con una referencia PAT existente, **Integraciones → Netlify → PAT en Infisical** permite verificar el PAT a pedido, reconectar la Machine Identity y retirar la referencia local. Universal Auth recupera el PAT asociado a esa referencia privada después de confirmar que Netlify y su intérprete proceden del prefijo gestionado o del sistema. El proceso recibe un entorno restringido. Tras retirarla, el menú desaparece y el prefijo de instalación deja de operar. Configurar usa OAuth nativo con almacenamiento de archivo. En un WSL sin keychain usa `NETLIFY_USE_LEGACY_AUTH_STORAGE=1` al invocar la CLI para elegir el mismo almacén que la TUI.

Desde Bash o un Job de Bridge en una carpeta autorizada:

```bash
project-os-v3 netlify --verify
project-os-v3 netlify api listSites
```

El prefijo explícito `project-os-v3 netlify` recupera únicamente ese secreto con Universal Auth e inyecta `NETLIFY_AUTH_TOKEN` en el proceso Netlify. No afecta a la CLI `netlify` normal ni al entorno global. Verificar usa una carpeta temporal sin configuración de proyecto y no muestra identidad ni valores. Un fallo de recuperación no ejecuta Netlify ni recurre a otra cuenta. Retirar referencia Infisical elimina solo el locator privado; no cierra la sesión nativa, elimina el secreto ni revoca el PAT. La revocación y rotación se gestionan en Netlify/Infisical. Configura el acceso mínimo necesario a ese secreto. Ejecuta comandos y builds únicamente sobre código confiable: los procesos descendientes de la CLI pueden heredar el token, y las salidas de comandos nativos pueden contener datos privados. El prefijo de instalación rechaza login/logout/switch, --auth y --debug. No uses otras opciones que revelen secretos o sustituyan la cuenta/API; no publiques salidas sin sanitizar. Comprueba acceso desde Browser por separado; el estado local no acredita conexión remota.

## Operación

- Vercel: consulta proyecto/equipo y deployment ID con Connector o CLI. Usa preview con `vercel deploy` (sin `--prod`), comprueba estado/URL y protección; `vercel promote` y `vercel rollback` sobre deployment identificado, cuando la configuración lo permita. Comprueba si Git auto-deploy produce efectos al hacer push. [CLI](https://vercel.com/docs/cli) · [Promote](https://vercel.com/docs/cli/promote) · [Rollback](https://vercel.com/docs/cli/rollback).
- Cloudflare usa el recorrido de [publicación precompilada](#publicación-precompilada-de-cloudflare) para `deploy` y `versions upload`. El selector también admite `versions list`, `versions view`, `deployments list`, `deployments status`, `versions deploy` y `rollback`. `versions deploy` activa una versión existente y `rollback` restaura una versión permitida. [Comandos](https://developers.cloudflare.com/workers/wrangler/commands/workers/) · [Rollbacks](https://developers.cloudflare.com/workers/versions-and-deployments/rollbacks/).
- Netlify: con `netlify status` identifica sitio/equipo y directorio de salida. Luego `netlify deploy --site <site-id> --dir <dir>` crea draft; no usar `--prod` para preview. Para publicar/restaurar un deploy existente consulta la operación oficial soportada por el sitio y verifica ID/estado. `--prod` puede construir/subir nuevamente: no presentarlo como promoción exacta. [CLI](https://docs.netlify.com/api-and-cli-guides/cli-guides/get-started-with-cli/) · [API](https://docs.netlify.com/api-and-cli-guides/api-guides/get-started-with-api/).
- Firebase: `firebase projects:list`, `firebase hosting:sites:list --project <project-id>`; revisa firebase.json, sitio/target y directorio. `firebase hosting:channel:deploy <channel> --project <project-id> --only <target>` despliega preview de Hosting con target configurado; comprueba URL/caducidad y proyecto. `firebase hosting:clone <source-site>:<channel> <target-site>:live` copia una versión a live; es producción si apunta al sitio productivo. Usa rollback oficial a versión anterior o clone de una versión identificada cuando esté disponible. No desplegar Functions ni App Hosting por inferencia. [CLI](https://firebase.google.com/docs/cli) · [Canales y versiones](https://firebase.google.com/docs/hosting/manage-hosting-resources).

Estos comandos son referencias operativas, no ejecución acreditada. Consulta ayuda de la versión instalada y configuración efectiva antes de usarlos. Los marcadores de destino no son comandos listos para ejecutar. Preview no implica privacidad; verifica acceso y evita datos sensibles. Antes de producción se requiere intención y destino autorizados, evidencia de revisión/artefacto y configuración, no otro motor de permisos. Si el proveedor necesita rebuild, registra una operación nueva y valida lo construido. Rollback de código no revierte bases de datos, migraciones ni recursos.

## Publicación precompilada de Cloudflare

Prepara el Worker y los assets con el build del proyecto sin credenciales de Cloudflare. Para un Worker que usa el build de Wrangler, este ejemplo produce una salida local con la configuración de desarrollo:

```bash
(
  build_home=$(mktemp -d)
  trap 'rm -rf -- "$build_home"' EXIT
  env -i PATH="$PATH" HOME="$build_home" XDG_CONFIG_HOME="$build_home/.config" \
    wrangler deploy --config=wrangler.json --env-file=/dev/null --dry-run --outdir=dist/worker
)
```

Revisa la salida, incluidos módulos y sourcemaps, y usa un JSON de publicación del proyecto. El comando de publicación aísla la sesión de Wrangler y solo entrega el API token local validado a la operación autorizada. Declara `main` para el Worker, `assets.directory` para los archivos estáticos, o ambos. Conserva los bindings, la cuenta, las rutas y la fecha de compatibilidad que correspondan al destino. Wrangler resuelve las rutas de configuración con su semántica nativa. Ejecuta desde el directorio operativo del proyecto.

```bash
project-os-v3 cloudflare versions upload --config=publish.json --no-bundle
project-os-v3 cloudflare deploy --config=publish.json --no-bundle
```

Elige `versions upload` para cargar una versión sin activarla. `deploy` también la activa y aplica la configuración de despliegue. El comando admite las opciones largas `--env`, `--dry-run`, `--outdir`, `--outfile`, `--message` y `--tag` una vez cada una después del comando. Define la entrada y los assets en el JSON. La configuración admite JSON estricto sin claves duplicadas. Excluye `build.command`, Containers, Sites y Pages del nivel superior y de las secciones `env`. Si usas Cap'n Proto, apunta a un esquema compilado con `unsafe.capnp.compiled_schema`.

El comando comprueba la configuración explícita y resuelve Wrangler y su intérprete desde el prefijo gestionado o el sistema antes de leer el API token. Vuelve a comparar los bytes de la configuración antes de lanzar Wrangler con un entorno restringido. Mantén la configuración y los artefactos estables hasta terminar el comando. La comparación reduce sustituciones accidentales y asume que el proyecto y los procesos del mismo usuario WSL son confiables. Wrangler conserva los prompts nativos y todavía inspecciona el formato del Worker, los módulos, los sourcemaps y los assets durante la publicación. Se comprueban la familia estable 4 y las opciones de configuración explícita, no-bundle y env-file, además de no-autoconfig para deploy antes de entregar el token. La presencia de opciones no acredita por sí sola un nuevo ciclo de despliegue real; verifica el comportamiento de cada release antes de producción.

## Evidencia, fallos y costos

Registra ID/URL/estado de deploy, entorno, identidad de destino (privada si corresponde), SHA o digest pertinente, smoke test y salida sanitizada. Para Jobs locales sigue [contrato Bridge](README.md). Tras timeout o error ambiguo consulta el proveedor por destino, ID/revisión y estado antes de repetir; la clave de Job no vuelve idempotente un efecto cloud. No reinstales ni reconstruyas un artefacto aprobado por un fallo de entrega. Mantén separados secretos de build y runtime y no los incluyas en frontend, Git o logs.

Comprueba términos, plan y cuotas vigentes antes de elegir: [Vercel Hobby](https://vercel.com/docs/plans/hobby) no comercial; [Cloudflare Workers](https://developers.cloudflare.com/workers/platform/limits/) candidato comercial sujeto a límites; [Netlify](https://docs.netlify.com/manage/accounts-and-billing/billing/billing-for-credit-based-plans/how-credits-work/) créditos según plan; [Firebase](https://firebase.google.com/docs/projects/billing/firebase-pricing-plans) Hosting Spark cuando aplique, App Hosting requiere Blaze. No habilitar facturación ni cambiar permisos/DNS sin autorización.

La [aceptación operativa](https://github.com/codefusion-repo/project-os-v3/issues/80#issuecomment-7457008764) acredita cuatro ciclos reales de preview, publicación y restauración sobre destinos dedicados de QA, con límites documentados sobre permisos, planes y cuotas. No equivale a acceso a cualquier recurso, certificación de todos los planes ni garantía permanente de gratuidad. CI de setup no acredita cuentas, plan, recursos ni despliegues reales. Reutiliza evidencia vigente y valida el efecto concreto autorizado.
