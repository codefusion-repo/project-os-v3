# Despliegue web con herramientas nativas

Antes de un push o despliegue identifica cuenta, proyecto, directorio, rama productiva, automatizaciones Git y permisos. Una preview puede ser pública. Revisa contenido, protección, cuotas y costes. Requiere autorización específica para producción, facturación, permisos o DNS. Usa la ayuda de la versión instalada y sustituye los identificadores de ejemplo.

## Sesiones y destinos

Prepara la cuenta dedicada en **Integraciones**. Comprueba [versión y procedencia](WSL-VALIDATION.md#versiones-de-proveedores) de la CLI y el permiso del recurso.

| Servicio | Verificación | Preview y activación |
|---|---|---|
| [Vercel](https://vercel.com/docs/cli) | [Usuario, equipo y proyecto por operación](#vercel-por-usuario-equipo-y-proyecto) | `vercel deploy` sin `--prod`. Identifica el deployment antes de [promover](https://vercel.com/docs/cli/promote) o [restaurar](https://vercel.com/docs/cli/rollback). |
| [Netlify](https://docs.netlify.com/api-and-cli-guides/cli-guides/get-started-with-cli/) | `netlify api getCurrentUser`, `netlify status` y política del sitio | Si el PR ya genera Deploy Preview, comprueba contexto, PR y commit. Para un draft manual usa `netlify deploy --site ID --dir DIR`. Consulta la [API](https://docs.netlify.com/api-and-cli-guides/api-guides/get-started-with-api/) para restaurar un deploy por ID. `--prod` puede reconstruir. |
| [Firebase Hosting](https://firebase.google.com/docs/hosting/test-preview-deploy) | [Comprobación por cuenta, proyecto y sitio](#firebase-por-cuenta-y-proyecto) | Verifica el destino antes de autorizar la preview y comprueba su caducidad. Una clonación hacia `live` publica en producción. |
| [Cloudflare Workers](https://developers.cloudflare.com/workers/wrangler/commands/workers/) | [Verificación por cuenta y Worker](#publicación-precompilada-de-cloudflare) | `versions upload` prepara la versión. `versions deploy` activa una existente. Consulta `versions list`, `versions view`, `deployments list` y `deployments status` antes de un [rollback](https://developers.cloudflare.com/workers/versions-and-deployments/rollbacks/). |

## Vercel por usuario, equipo y proyecto

La [TUI de Vercel](../docs/PRODUCT.md#vercel-cli) administra sesiones. Cada lectura de Luchtar protege el perfil consultado y la CLI de Luchtar mantiene esa protección durante toda la verificación. Los procesos externos de Vercel no toman ese bloqueo. Evita reconectar su perfil mientras estén en curso.

ChatGPT elige la cuenta, el usuario, el equipo y el proyecto por operación según el encargo y la fuente autorizada. Si quedan varias posibilidades, consulta al PM antes de operar. Un nombre compartido entre proyectos o una sesión predeterminada disponible no resuelven la ambigüedad.

Para descubrir los IDs desde un Job de lectura, limita las consultas al alcance autorizado. Mantén privados los alias e IDs. Filtra las respuestas en memoria y evita registrar JSON nativo, rutas o credenciales.

1. `luchtar integrations` indica la herramienta y los comandos disponibles. Para enumerar cuentas reutiliza `cuentas = vercel_accounts(info)` de [provider_setup.py](../tools/provider_setup.py) de la instalación verificada, con una lista vacía para los avisos. Inspecciona solo metadatos de los directorios privados `PERFIL/USUARIO_ID`. Las claves son los alias y `cuentas[alias][0].name` es el ID registrado para un perfil adicional. La entrada `default` representa la sesión nativa, que puede estar desconectada. Nunca abras archivos de autenticación.
2. Usa `vercel_user(cuentas[alias])` para leer `/v2/user` y validar la identidad. Indexa por la clave exacta. Si falta el alias, es inseguro o falla la consulta, detente. Para las consultas de [`vercel api`](https://vercel.com/docs/cli/api) usa `--raw --non-interactive` desde `/` con el entorno aislado descrito abajo.
3. Si faltan IDs, usa `vercel_read("/v2/teams", cuentas[alias], paginate=True)` para consultar los [equipos](https://vercel.com/docs/rest-api/teams/list-all-teams). Para el equipo elegido consulta los [proyectos](https://vercel.com/docs/rest-api/projects/retrieve-a-list-of-projects) con `vercel_read("/v10/projects", cuentas[alias], team=equipo_id, paginate=True)`. Comprueba el equipo (`team_…`), el proyecto (`prj_…`) y su propietario (`accountId`). Contrasta los IDs con el vínculo local cuando exista. No guardes una selección global.

Desde el directorio de la fuente autorizada, verifica el destino elegido en cada Job. Para la sesión predeterminada omite `--account` o usa `--account default`.

```sh
luchtar vercel --user "$USUARIO_ID" --team "$EQUIPO_ID" --project "$PROYECTO_ID" --verify || exit $?
```

Para un perfil adicional, cada Job indica su alias y el usuario esperado. Si el perfil falta, cambió o es inseguro, detente. Nunca reintentes sin el alias. Dos Jobs pueden verificar perfiles distintos en paralelo.

```sh
luchtar vercel --account "$PERFIL" --user "$USUARIO_ID" --team "$EQUIPO_ID" --project "$PROYECTO_ID" --verify || exit $?
```

Con [`vercel api`](https://vercel.com/docs/cli/api) de CLI 69.4.0, Luchtar consulta el [usuario](https://vercel.com/docs/rest-api/user/get-the-user) antes y después de leer el [proyecto](https://vercel.com/docs/rest-api/projects/find-a-project-by-id-or-name) por ID con `--scope` del equipo. Compara `user.id`, `id` y `accountId`. Las consultas se ejecutan fuera de la fuente sin heredar tokens, destino ni URL de API del entorno.

Se admite una carpeta sin vincular. Si existe `.vercel/project.json` en el directorio actual o un ancestro, `orgId` y `projectId` deben coincidir. Un conflicto, un vínculo ilegible o un cambio de destino durante la lectura detiene la operación. La comprobación se detiene también ante `.now` o el mapa de monorepo `.vercel/repo.json`, que requiere resolver las rutas por separado. Conserva los archivos y revisa la fuente elegida.

`VERCEL_PROJECT_VERIFIED` y exit 0 confirman la lectura en ese momento. Exit 2 indica argumentos inválidos y exit 1 una comprobación fallida. Detente ante cualquier error. Repite la verificación en cada Job y si cambia la fuente, la sesión o el destino.

Para las lecturas nativas usa un entorno limpio con `HOME`, `PATH` de confianza y `CI=1`. Para un perfil adicional usa el directorio validado de esa sesión en [`--global-config`](https://vercel.com/docs/cli/global-options) y en `VERCEL_AUTH_CONFIG_DIR`, con `VERCEL_TOKEN_STORAGE=file`. Para la predeterminada conserva el contexto XDG original y omite las dos variables de perfil y `--global-config`.

La comprobación no concede escritura ni despliega. Para una preview autorizada por separado, confirma permisos, plan y automatizaciones. Mantén el mismo contexto de cuenta, incluido el directorio y ambas variables si usas un perfil adicional. Excluye tokens y URL de API heredados. En esa única invocación de `vercel deploy` fija [`--scope "$EQUIPO_ID"`, `VERCEL_ORG_ID="$EQUIPO_ID"` y `VERCEL_PROJECT_ID="$PROYECTO_ID"`](https://vercel.com/docs/cli/global-options). Evita `--project` contradictorio, `vercel switch` y `vercel link`. Verifica el deployment y su destino antes de cualquier acción posterior.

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

### Comprobar una cuenta, un equipo y un sitio

Consulta las [cuentas registradas en la TUI](../docs/PRODUCT.md#netlify-cli). Resuelve el origen y los IDs desde el encargo y el proyecto. Si hace falta, usa el inventario local y después una sola de las dos rutas de lectura. Mantén la salida con IDs y nombres en privado.

```sh
luchtar netlify --accounts
luchtar netlify --oauth "$USUARIO_ID" --sites
luchtar netlify --service --sites
```

La respuesta de `--sites` identifica el usuario verificado y los sitios visibles con su ID y equipo. Si hay ambigüedad pide el identificador al PM. No deduzcas el equipo por el nombre del sitio. Desde la carpeta del proyecto, ejecuta **solo** la comprobación del origen elegido.

```sh
luchtar netlify --oauth "$USUARIO_ID" --team "$EQUIPO_ID" --site "$SITIO_ID" --verify
luchtar netlify --service "$USUARIO_ID" --team "$EQUIPO_ID" --site "$SITIO_ID" --verify
```

Cada consulta usa Netlify CLI en un HOME temporal con un único token. El Job confirma el usuario y comprueba `id` y `account_id` mediante `getSite`. Si hay un vínculo `.netlify/state.json` en la carpeta o un ancestro, exige que `siteId` coincida y que el archivo se mantenga estable. La verificación no vincula, desvincula ni despliega. `NETLIFY_SITE_VERIFIED oauth` o `NETLIFY_SITE_VERIFIED service` y salida 0 acreditan lectura. Ante salida 1 revisa acceso, IDs y vínculo. La salida 2 indica argumentos inválidos.

### Uso del PAT

`--service` usa la referencia local a `NETLIFY_AUTH_TOKEN` mediante Universal Auth. Si falta o falla, detén el Job sin probar OAuth. `luchtar netlify --verify` comprueba solo la identidad de servicio. `luchtar integrations --verify Netlify` comprueba la sesión OAuth activa en la CLI.

Para una acción nativa autorizada por separado, `luchtar netlify <comando nativo>` mantiene el canal de servicio y la carpeta de trabajo. El token puede llegar a los descendientes del proceso. Usa código confiable, protege la salida y comprueba permisos y destino antes de cualquier escritura. Gestiona el login fuera del comando de servicio.

## Publicación precompilada de Cloudflare

### Seleccionar el destino

Consulta las [filas de Cloudflare](../docs/PRODUCT.md#cloudflare-workers) con `luchtar cloudflare --accounts`. Mantén privados los IDs. Con una sola fila basta `luchtar cloudflare --verify` para comprobar el token. Para el Worker, usa el ID de cuenta y el nombre efectivo. Si eliges la fila original, antepone `--default` a `--account`. Una cuenta que falta nunca recurre al token original.

```bash
destino=(--account "$CUENTA_ID" --worker "$WORKER")
luchtar cloudflare "${destino[@]}" --verify
```

La verificación hace un [GET de despliegues](https://developers.cloudflare.com/api/workers/deployments/methods/list/). Espera `CLOUDFLARE_WORKER_VERIFIED` y salida 0. Distingue token rechazado, consulta restringida y destino ausente. Un fallo de red queda sin confirmar. No solicita privilegios generales, carga código ni activa versiones.

Con [entornos de Wrangler](https://developers.cloudflare.com/workers/wrangler/environments/), usa el `name` declarado en el entorno o el nombre base con el sufijo del entorno. Ejemplo para `app` con `env.test` y sin nombre propio en esa sección.

```bash
luchtar cloudflare --account "$CUENTA_ID" --worker app-test --verify --env=test --config=wrangler.toml
```

Para verificar u operar versiones, `--config` selecciona el archivo que se coteja. Si lo omites se busca la configuración Wrangler más cercana en la carpeta o sus ancestros. Se admite TOML y JSON estricto, incluso en archivos con extensión JSONC si no contienen comentarios ni comas finales. Ante ambigüedad, `legacy_env=false` o discrepancias de cuenta, nombre o entorno, detente. Para un entorno explícito se necesita su sección. Wrangler recibe el nombre efectivo y el ID de cuenta en un directorio temporal para operar versiones.

### Compilar y publicar

Construye sin credenciales de Cloudflare. Ejemplo de build local con Wrangler en el directorio del proyecto:

```bash
(
  build_home=$(mktemp -d)
  trap 'rm -rf -- "$build_home"' EXIT
  env -i PATH="$PATH" HOME="$build_home" XDG_CONFIG_HOME="$build_home/.config"     wrangler deploy --config=wrangler.json --env-file=/dev/null --dry-run --outdir=dist/worker
)
```

Revisa módulos, sourcemaps y assets. En `publish.json` declara `name`, `account_id` y `main`, `assets.directory` o ambos. Mantén cuenta, rutas, bindings y fecha de compatibilidad del destino. Usa JSON estricto sin claves duplicadas. Excluye `build.command`, Containers, Sites y Pages también en `env`. Para Cap'n Proto usa `unsafe.capnp.compiled_schema`.

Indica el destino también en los comandos que antes usaban el único token. Con autorización para cargar, prepara una versión sin activarla. Si usas un entorno, añade el mismo `--env` a cada paso.

```bash
luchtar cloudflare "${destino[@]}" versions upload --config=publish.json --no-bundle
luchtar cloudflare "${destino[@]}" versions list --config=publish.json --json
```

La activación requiere autorización aparte. Usa `versions deploy "$VERSION_ID@100%" --config=publish.json` con el mismo prefijo de destino. La alternativa `deploy --config=publish.json --no-bundle` carga y activa en una sola operación. Para una simulación sin entregar el token añade `--dry-run`.

El launcher exige Wrangler 4 estable, intérprete verificado y soporte de configuración explícita, `--no-bundle`, `--env-file` y, para deploy, `--no-autoconfig`. Admite `--env`, `--dry-run`, `--outdir`, `--outfile`, `--message` y `--tag` una vez tras el comando. Pasa un [archivo de entorno vacío](https://developers.cloudflare.com/workers/wrangler/system-environment-variables/). Conserva las variables declaradas en Wrangler y el entorno seleccionado. Revalida la configuración antes de ejecutar con el token y entorno restringido. Mantén estables configuración y artefactos. Wrangler aún inspecciona módulos y assets.

## Evidencia y recuperación

Registra destino, ID, URL, contexto, commit o digest, estado y prueba HTTP de contenido. Conserva datos privados fuera del frontend, Git y logs. Ante timeout consulta el efecto por ID antes de repetir. Un rebuild exige comprobar el nuevo artefacto. Restaurar código deja bases de datos, migraciones y recursos bajo sus propios procedimientos.

Consulta condiciones vigentes de [Vercel](https://vercel.com/docs/plans/hobby), [Cloudflare](https://developers.cloudflare.com/workers/platform/limits/), [Netlify](https://docs.netlify.com/manage/accounts-and-billing/billing/billing-for-credit-based-plans/how-credits-work/) y [Firebase](https://firebase.google.com/docs/projects/billing/firebase-pricing-plans).
