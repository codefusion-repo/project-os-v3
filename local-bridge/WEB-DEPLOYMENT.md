# Despliegue web con herramientas nativas

Antes de un push o despliegue identifica cuenta, proyecto, directorio, rama productiva, automatizaciones Git y permisos. Una preview puede ser pública. Revisa contenido, protección, cuotas y costes. Requiere autorización específica para producción, facturación, permisos o DNS. Usa la ayuda de la versión instalada y sustituye los identificadores de ejemplo.

## Sesiones y destinos

Selecciona la cuenta dedicada en **Integraciones**. Comprueba [versión y procedencia](WSL-VALIDATION.md#versiones-de-proveedores) de la CLI y el permiso del recurso.

| Servicio | Verificación | Preview y activación |
|---|---|---|
| [Vercel](https://vercel.com/docs/cli) | `vercel whoami` y proyecto/equipo enlazado | `vercel deploy` sin `--prod`. Identifica el deployment antes de [promover](https://vercel.com/docs/cli/promote) o [restaurar](https://vercel.com/docs/cli/rollback). |
| [Netlify](https://docs.netlify.com/api-and-cli-guides/cli-guides/get-started-with-cli/) | `netlify api getCurrentUser`, `netlify status` y política del sitio | Si el PR ya genera Deploy Preview, comprueba contexto, PR y commit. Para un draft manual usa `netlify deploy --site ID --dir DIR`. Consulta la [API](https://docs.netlify.com/api-and-cli-guides/api-guides/get-started-with-api/) para restaurar un deploy por ID. `--prod` puede reconstruir. |
| [Firebase Hosting](https://firebase.google.com/docs/hosting/test-preview-deploy) | `firebase login:list`, `firebase projects:list --account CUENTA` y `firebase hosting:sites:list --project ID` | Revisa `firebase.json`, target y directorio. Usa `firebase hosting:channel:deploy CANAL --project ID --only TARGET`. Comprueba caducidad. `firebase hosting:clone SITIO:CANAL DESTINO:live` publica en vivo. Limita el alcance a Hosting. |
| [Cloudflare Workers](https://developers.cloudflare.com/workers/wrangler/commands/workers/) | `project-os cloudflare --verify` y cuenta del Worker | `versions upload` prepara la versión. `versions deploy` activa una existente. Consulta `versions list`, `versions view`, `deployments list` y `deployments status` antes de un [rollback](https://developers.cloudflare.com/workers/versions-and-deployments/rollbacks/). |

Firebase comprueba la cuenta OAuth explícita. Desconectar verifica su retirada y conserva las credenciales ADC independientes. Para Cloudflare guarda un API token mínimo en el campo oculto, con ID para tokens de cuenta. Desconectar retira la copia local.

## Netlify mediante Infisical

**Configurar** usa OAuth nativo. En WSL sin keychain, `NETLIFY_USE_LEGACY_AUTH_STORAGE=1 netlify api getCurrentUser` selecciona el mismo almacenamiento de archivo para esa invocación.

Solo con una referencia PAT existente, **PAT en Infisical** permite verificar, reconectar la Machine Identity o retirar el localizador. Retirarlo deshabilita este canal y conserva la sesión OAuth y el secreto remoto. Gestiona rotación y revocación en el proveedor.

```sh
project-os netlify --verify
project-os netlify api listSites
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
project-os cloudflare versions upload --config=publish.json --no-bundle
project-os cloudflare deploy --config=publish.json --no-bundle
```

El launcher exige Wrangler 4 estable, intérprete verificado y soporte de configuración explícita, `--no-bundle`, `--env-file` y, para deploy, `--no-autoconfig`. Admite `--env`, `--dry-run`, `--outdir`, `--outfile`, `--message` y `--tag` una vez tras el comando. Pasa un [archivo de entorno vacío](https://developers.cloudflare.com/workers/wrangler/system-environment-variables/). Conserva las variables declaradas en Wrangler y el entorno seleccionado. Revalida la configuración antes de ejecutar con el token y entorno restringido. Mantén estables configuración y artefactos. Wrangler aún inspecciona módulos y assets.

## Evidencia y recuperación

Registra destino, ID, URL, contexto, commit o digest, estado y prueba HTTP de contenido. Conserva datos privados fuera del frontend, Git y logs. Ante timeout consulta el efecto por ID antes de repetir. Un rebuild exige comprobar el nuevo artefacto. Restaurar código deja bases de datos, migraciones y recursos bajo sus propios procedimientos.

Consulta condiciones vigentes de [Vercel](https://vercel.com/docs/plans/hobby), [Cloudflare](https://developers.cloudflare.com/workers/platform/limits/), [Netlify](https://docs.netlify.com/manage/accounts-and-billing/billing/billing-for-credit-based-plans/how-credits-work/) y [Firebase](https://firebase.google.com/docs/projects/billing/firebase-pricing-plans).
