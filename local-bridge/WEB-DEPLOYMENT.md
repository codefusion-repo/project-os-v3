# Despliegue web con herramientas nativas

Antes de un push o despliegue identifica cuenta, proyecto, directorio, rama productiva, automatizaciones Git y permisos. Una preview puede ser pública. Revisa contenido, protección, cuotas y costes. Requiere autorización específica para producción, facturación, permisos o DNS. Usa la ayuda de la versión instalada y sustituye los identificadores de ejemplo.

## Sesiones y destinos

Selecciona la cuenta dedicada en **Integraciones**. Comprueba [versión y procedencia](WSL-VALIDATION.md#versiones-de-proveedores) de la CLI y el permiso del recurso.

| Servicio | Verificación | Preview y activación |
|---|---|---|
| [Vercel](https://vercel.com/docs/cli) | [Usuario, equipo y proyecto por operación](#vercel-por-usuario-equipo-y-proyecto) | `vercel deploy` sin `--prod`. Identifica el deployment antes de [promover](https://vercel.com/docs/cli/promote) o [restaurar](https://vercel.com/docs/cli/rollback). |
| [Netlify](https://docs.netlify.com/api-and-cli-guides/cli-guides/get-started-with-cli/) | `netlify api getCurrentUser`, `netlify status` y política del sitio | Si el PR ya genera Deploy Preview, comprueba contexto, PR y commit. Para un draft manual usa `netlify deploy --site ID --dir DIR`. Consulta la [API](https://docs.netlify.com/api-and-cli-guides/api-guides/get-started-with-api/) para restaurar un deploy por ID. `--prod` puede reconstruir. |
| [Firebase Hosting](https://firebase.google.com/docs/hosting/test-preview-deploy) | [Comprobación por cuenta, proyecto y sitio](#firebase-por-cuenta-y-proyecto) | Verifica el destino antes de autorizar la preview y comprueba su caducidad. Una clonación hacia `live` publica en producción. |
| [Cloudflare Workers](https://developers.cloudflare.com/workers/wrangler/commands/workers/) | `luchtar cloudflare --verify` y cuenta del Worker | `versions upload` prepara la versión. `versions deploy` activa una existente. Consulta `versions list`, `versions view`, `deployments list` y `deployments status` antes de un [rollback](https://developers.cloudflare.com/workers/versions-and-deployments/rollbacks/). |

Para Cloudflare guarda un API token mínimo en el campo oculto, con ID para tokens de cuenta. Desconectar retira la copia local.

## Vercel por usuario, equipo y proyecto

Desde el directorio de la fuente autorizada, pasa los IDs nativos obtenidos en [Integraciones → Vercel](../docs/PRODUCT.md#vercel-cli). El usuario corresponde a la persona autenticada. El equipo (`team_…`) es el propietario del proyecto (`prj_…`). Aunque dos proyectos tengan el mismo nombre, cada uno tiene su propio ID.

Para la sesión predeterminada omite `--account` o usa `--account default`.

```sh
luchtar vercel --user "$USUARIO_ID" --team "$EQUIPO_ID" --project "$PROYECTO_ID" --verify || exit $?
```

Para un perfil adicional, cada Job indica su alias y el usuario esperado. Si el perfil falta, cambió o es inseguro, detente. Nunca reintentes sin el alias. Dos Jobs pueden verificar perfiles distintos en paralelo.

```sh
luchtar vercel --account "$PERFIL" --user "$USUARIO_ID" --team "$EQUIPO_ID" --project "$PROYECTO_ID" --verify || exit $?
```

Con [`vercel api`](https://vercel.com/docs/cli/api) de CLI 69.4.0, Luchtar consulta el [usuario](https://vercel.com/docs/rest-api/user/get-the-user) antes y después de leer el [proyecto](https://vercel.com/docs/rest-api/projects/find-a-project-by-id-or-name) por ID con `--scope` del equipo. Compara `user.id`, `id` y `accountId`. Las consultas se ejecutan fuera de la fuente sin heredar tokens, destino ni URL de API del entorno. La TUI también consulta los equipos y proyectos visibles con paginación.

Se admite una carpeta sin vincular. Si existe `.vercel/project.json` en el directorio actual o un ancestro, `orgId` y `projectId` deben coincidir. Un conflicto, un vínculo ilegible o un cambio de destino durante la lectura detiene la operación. La comprobación se detiene también ante `.now` o el mapa de monorepo `.vercel/repo.json`, que requiere resolver las rutas por separado. Conserva los archivos y revisa la fuente elegida.

`VERCEL_PROJECT_VERIFIED` y exit 0 confirman la lectura en ese momento. Exit 2 indica argumentos inválidos y exit 1 una comprobación fallida. Detente ante cualquier error. La TUI comprueba su directorio de inicio. Repite la verificación en cada Job y si cambia la fuente, la sesión o el destino.

La selección dura una invocación. Para repetir la lectura con la CLI nativa en un perfil adicional, usa los mismos valores verificados y [`--global-config`](https://vercel.com/docs/cli/global-options). Este ejemplo comprueba la identidad fuera de la fuente. Mantén privada la respuesta.

```sh
directorio="$HOME/.config/project-os/vercel/$PERFIL/$USUARIO_ID"
(cd / && env -i HOME="$HOME" PATH="$PATH" CI=1 VERCEL_TOKEN_STORAGE=file VERCEL_AUTH_CONFIG_DIR="$directorio" \
  vercel api /v2/user --raw --non-interactive --global-config "$directorio") || exit $?
```

Para la predeterminada conserva el contexto XDG original y omite las dos variables de perfil y `--global-config`. La comprobación no concede escritura ni despliega. Para una preview autorizada por separado, confirma permisos, plan y automatizaciones. Mantén el mismo contexto de cuenta, incluido el directorio y ambas variables si usas un perfil adicional. Excluye tokens y URL de API heredados. En esa única invocación de `vercel deploy` fija [`--scope "$EQUIPO_ID"`, `VERCEL_ORG_ID="$EQUIPO_ID"` y `VERCEL_PROJECT_ID="$PROYECTO_ID"`](https://vercel.com/docs/cli/global-options). Evita `--project` contradictorio, `vercel switch` y `vercel link`. Verifica el deployment y su destino antes de cualquier acción posterior.

## Firebase por cuenta y proyecto

Conecta la [sesión OAuth de Firebase CLI](../docs/PRODUCT.md#firebase-cli) antes de ejecutar el Job. Indica el correo y el ID de proyecto, con 6 a 30 caracteres en minúsculas, en cada operación. Para una lectura ajena a Hosting basta esta comprobación.

```sh
luchtar firebase --account "$CUENTA" --project "$PROYECTO" --verify
```

El Job recibe `FIREBASE_PROJECT_VERIFIED` si la lista consultada con esa sesión contiene exactamente el ID pedido. La consulta corre fuera del proyecto y descarta el token de entorno y ADC. Si `.firebaserc` usa ese ID como alias para otro proyecto, la comprobación falla antes de consultar Firebase.

Para Hosting, ejecuta la comprobación desde el mismo directorio del Job, con la revisión y el `firebase.json` que usará la futura operación nativa. Indica siempre el sitio esperado. Si `firebase.json` declara `"site"`, usa solo `--site`. Si declara `"target"`, agrega `--target` y exige que `.firebaserc` vincule ese target a un único sitio para el proyecto.

```sh
luchtar firebase --account "$CUENTA" --project "$PROYECTO" --verify --site "$SITIO" --target "$TARGET" || exit $?
```

La salida `HOSTING_CONFIG_VERIFIED` confirma esa selección local. Cualquier discrepancia bloquea el Job antes de la publicación. El verificador admite los archivos locales por defecto en JSON estricto y un destino explícito por comprobación. Confirma aparte en Firebase Console que el sitio pertenece a ese proyecto y que la cuenta tiene el permiso requerido. En firebase-tools 16.0.1 los comandos `hosting:sites:get` y `hosting:sites:list` pueden intentar habilitar la API. La comprobación de Luchtar solo consulta la lista de proyectos.

En una preview autorizada usa la CLI nativa con `--account "$CUENTA" --project "$PROYECTO" --only "$TARGET"`, o el sitio en `--only` cuando el sitio está declarado directamente. Usa los mismos archivos y directorio y una sesión sin overrides de credenciales. Repite la comprobación si cambian la revisión, la configuración o la cuenta. Revisa el directorio publicado, los hooks, los rewrites y la caducidad antes de autorizar la preview.

## Netlify mediante Infisical

**Configurar** usa OAuth nativo. En WSL sin keychain, `NETLIFY_USE_LEGACY_AUTH_STORAGE=1 netlify api getCurrentUser` selecciona el mismo almacenamiento de archivo para esa invocación.

Solo con una referencia PAT existente, **PAT en Infisical** permite verificar, reconectar la Machine Identity o retirar el localizador. Retirarlo deshabilita este canal y conserva la sesión OAuth y el secreto remoto. Gestiona rotación y revocación en el proveedor.

```sh
luchtar netlify --verify
luchtar netlify api listSites
```

El launcher valida CLI e intérprete del sistema o prefijo gestionado antes de recuperar ese único secreto por Universal Auth. Entrega `NETLIFY_AUTH_TOKEN` al proceso con entorno restringido. Sus descendientes pueden heredarlo. Usa código confiable y protege la salida. La verificación usa una carpeta temporal y omite identidad y valores. Ante fallo se detiene sin cambiar de cuenta. Rechaza login, logout, switch, `--auth` y `--debug`. Evita opciones que sustituyan cuenta o API o revelen secretos.

## Publicación precompilada de Cloudflare

Construye sin credenciales de Cloudflare. Ejemplo de build local con Wrangler en el directorio del proyecto:

```bash
(
  build_home=$(mktemp -d)
  trap 'rm -rf -- "$build_home"' EXIT
  env -i PATH="$PATH" HOME="$build_home" XDG_CONFIG_HOME="$build_home/.config"     wrangler deploy --config=wrangler.json --env-file=/dev/null --dry-run --outdir=dist/worker
)
```

Revisa módulos, sourcemaps y assets. En `publish.json` declara `main`, `assets.directory` o ambos. Mantén cuenta, rutas, bindings y fecha de compatibilidad del destino. Usa JSON estricto sin claves duplicadas. Excluye `build.command`, Containers, Sites y Pages también en `env`. Para Cap'n Proto usa `unsafe.capnp.compiled_schema`.

Elige una operación. La segunda también activa el Worker y aplica configuración.

```bash
luchtar cloudflare versions upload --config=publish.json --no-bundle
luchtar cloudflare deploy --config=publish.json --no-bundle
```

El launcher exige Wrangler 4 estable, intérprete verificado y soporte de configuración explícita, `--no-bundle`, `--env-file` y, para deploy, `--no-autoconfig`. Admite `--env`, `--dry-run`, `--outdir`, `--outfile`, `--message` y `--tag` una vez tras el comando. Pasa un [archivo de entorno vacío](https://developers.cloudflare.com/workers/wrangler/system-environment-variables/). Conserva las variables declaradas en Wrangler y el entorno seleccionado. Revalida la configuración antes de ejecutar con el token y entorno restringido. Mantén estables configuración y artefactos. Wrangler aún inspecciona módulos y assets.

## Evidencia y recuperación

Registra destino, ID, URL, contexto, commit o digest, estado y prueba HTTP de contenido. Conserva datos privados fuera del frontend, Git y logs. Ante timeout consulta el efecto por ID antes de repetir. Un rebuild exige comprobar el nuevo artefacto. Restaurar código deja bases de datos, migraciones y recursos bajo sus propios procedimientos.

Consulta condiciones vigentes de [Vercel](https://vercel.com/docs/plans/hobby), [Cloudflare](https://developers.cloudflare.com/workers/platform/limits/), [Netlify](https://docs.netlify.com/manage/accounts-and-billing/billing/billing-for-credit-based-plans/how-credits-work/) y [Firebase](https://firebase.google.com/docs/projects/billing/firebase-pricing-plans).
