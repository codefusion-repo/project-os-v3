# Despliegue web mediante herramientas nativas

Project OS prepara el entorno y conserva Jobs/evidencia, no implementa un motor de deployment. Desde Browser usa conectores efectivos (Vercel) o el terminal general con la CLI oficial. La fuente puede ser una carpeta local autorizada o una revisión Git. Para cambios versionados respeta [PROJECT_OS.md](../PROJECT_OS.md). No se exige enrolamiento, grants por proyecto ni bindings del Bridge.

## Configuración

En Integraciones selecciona Vercel, Cloudflare, Netlify o Firebase. Configurar reutiliza la sesión y binario compatibles o solicita instalación/autenticación nativas. Verificar consulta estado; Reconectar vuelve a autenticar; Desconectar invoca logout con consentimiento. Una sesión verificada no garantiza acceso a un destino. Wrangler usa whoami --json (el modo texto puede devolver éxito sin sesión). Netlify usa getCurrentUser mediante su CLI (status depende de vinculación de sitio y puede devolver éxito sin login). Firebase Reconectar solicita --reauth; logout sin correo desconecta todas las cuentas guardadas por su CLI, según consentimiento mostrado. El terminal puede usar una CLI instalada sin pasar por la TUI. El setup utiliza el prefijo npm privado existente y no almacena credenciales cloud propias.

| Proveedor | Paquete de setup | Requisito Node del release | Consulta nativa |
|---|---|---|---|
| Vercel | vercel (existente) | según release | vercel whoami |
| Cloudflare | wrangler@4.171.0 | >=22.12.0 | wrangler whoami --json |
| Netlify | netlify-cli@27.23.0 | >=22.13.0 | netlify api getCurrentUser |
| Firebase | firebase-tools@15.38.1 | >=20.0.0 | firebase projects:list --non-interactive |

El Node LTS 24 gestionado es compatible según los metadatos de releases; no reemplaces instalaciones ajenas ni toolchains mientras existan builds. Las versiones son pins de instalación inicial, no requisitos para ejecutar una CLI existente compatible. Verifica versiones, identidad, plan y permisos efectivos antes de operar. Las consultas administrativas de estas tres nuevas CLI excluyen overrides de tokens y destinos listados en el código; las sesiones/credenciales nativas restantes no equivalen a aislamiento ni revocación global. No uses tokens como argumentos ni publiques logs sensibles.

## Netlify headless: alternativa opcional con Infisical

Netlify CLI 27.23.0 puede guardar OAuth en un keychain no disponible desde WSL headless. La sesión nativa sigue independiente (Reconectar invoca `netlify login --new`); no se fuerza almacenamiento legacy ni se instala otro keyring. Si ya existe una Machine Identity de Infisical configurada, crea un secreto compartido `NETLIFY_AUTH_TOKEN` en la raíz del entorno autorizado. En Integraciones → Netlify → Configurar alternativa Infisical introduce el Project ID y slug del entorno. La consulta real de identidad debe aprobar antes de conservar la referencia. El valor no se guarda localmente ni se muestra. La TUI distingue la sesión CLI local de la referencia, y Verificar consulta la identidad mediante el mismo código utilizado en el terminal.

Desde Bash o un Job de Bridge en una carpeta autorizada:

```bash
project-os-v3 netlify --verify
project-os-v3 netlify api listSites
```

El prefijo explícito `project-os-v3 netlify` recupera únicamente ese secreto con Universal Auth e inyecta `NETLIFY_AUTH_TOKEN` en el proceso Netlify. No afecta a la CLI `netlify` normal ni al entorno global. Verificar usa una carpeta temporal sin configuración de proyecto y no muestra identidad ni valores. Un fallo de recuperación no ejecuta Netlify ni recurre a otra cuenta. Retirar referencia Infisical elimina solo el locator privado; no cierra la sesión nativa, elimina el secreto ni revoca el PAT. La revocación y rotación se gestionan en Netlify/Infisical. Configura el acceso mínimo necesario a ese secreto. Ejecuta comandos y builds únicamente sobre código confiable: los procesos descendientes de la CLI pueden heredar el token, y las salidas de comandos nativos pueden contener datos privados. El prefijo rechaza login/logout/switch, --auth y --debug; usa la CLI nativa sin el prefijo para administrar su sesión. No uses otras opciones que revelen secretos o sustituyan la cuenta/API; no publiques salidas sin sanitizar. Comprueba acceso desde Browser por separado; el estado local no acredita conexión remota.

## Operación

- Vercel: consulta proyecto/equipo y deployment ID con Connector o CLI. Usa preview con `vercel deploy` (sin `--prod`), comprueba estado/URL y protección; `vercel promote` y `vercel rollback` sobre deployment identificado, cuando la configuración lo permita. Comprueba si Git auto-deploy produce efectos al hacer push. [CLI](https://vercel.com/docs/cli) · [Promote](https://vercel.com/docs/cli/promote) · [Rollback](https://vercel.com/docs/cli/rollback).
- Cloudflare: `wrangler whoami`, revisa cuenta/configuración y bindings del Worker; usa entorno de staging separado cuando se requiera aislamiento de recursos. `wrangler versions upload` crea versión, no garantiza aislamiento de datos/servicios; `wrangler versions deploy` activa una versión y `wrangler rollback` restaura una versión permitida. No ejecutar `wrangler deploy` sobre producción por defecto. [Comandos](https://developers.cloudflare.com/workers/wrangler/commands/workers/) · [Rollbacks](https://developers.cloudflare.com/workers/versions-and-deployments/rollbacks/).
- Netlify: `netlify status`, identifica sitio/equipo y directorio de salida. `netlify deploy --site <site-id> --dir <dir>` crea draft; no usar `--prod` para preview. Para publicar/restaurar un deploy existente consulta la operación oficial soportada por el sitio y verifica ID/estado. `--prod` puede construir/subir nuevamente: no presentarlo como promoción exacta. [CLI](https://docs.netlify.com/api-and-cli-guides/cli-guides/get-started-with-cli/) · [API](https://docs.netlify.com/api-and-cli-guides/api-guides/get-started-with-api/).
- Firebase: `firebase projects:list`, `firebase hosting:sites:list --project <project-id>`; revisa firebase.json, sitio/target y directorio. `firebase hosting:channel:deploy <channel> --project <project-id> --only <target>` despliega preview de Hosting con target configurado; comprueba URL/caducidad y proyecto. `firebase hosting:clone <source-site>:<channel> <target-site>:live` copia una versión a live; es producción si apunta al sitio productivo. Usa rollback oficial a versión anterior o clone de una versión identificada cuando esté disponible. No desplegar Functions ni App Hosting por inferencia. [CLI](https://firebase.google.com/docs/cli) · [Canales y versiones](https://firebase.google.com/docs/hosting/manage-hosting-resources).

Estos comandos son referencias operativas, no ejecución acreditada. Consulta ayuda de la versión instalada y configuración efectiva antes de usarlos. Los marcadores de destino no son comandos listos para ejecutar. Preview no implica privacidad; verifica acceso y evita datos sensibles. Antes de producción se requiere intención y destino autorizados, evidencia de revisión/artefacto y configuración, no otro motor de permisos. Si el proveedor necesita rebuild, registra una operación nueva y valida lo construido. Rollback de código no revierte bases de datos, migraciones ni recursos.

## Evidencia, fallos y costos

Registra ID/URL/estado de deploy, entorno, identidad de destino (privada si corresponde), SHA o digest pertinente, smoke test y salida sanitizada. Para Jobs locales sigue [contrato Bridge](README.md). Tras timeout o error ambiguo consulta el proveedor por destino, ID/revisión y estado antes de repetir; la clave de Job no vuelve idempotente un efecto cloud. No reinstales ni reconstruyas un artefacto aprobado por un fallo de entrega. Mantén separados secretos de build y runtime y no los incluyas en frontend, Git o logs.

Comprueba términos, plan y cuotas vigentes antes de elegir: [Vercel Hobby](https://vercel.com/docs/plans/hobby) no comercial; [Cloudflare Workers](https://developers.cloudflare.com/workers/platform/limits/) candidato comercial sujeto a límites; [Netlify](https://docs.netlify.com/manage/accounts-and-billing/billing/billing-for-credit-based-plans/how-credits-work/) créditos según plan; [Firebase](https://firebase.google.com/docs/projects/billing/firebase-pricing-plans) Hosting Spark cuando aplique, App Hosting requiere Blaze. No habilitar facturación ni cambiar permisos/DNS sin autorización.

La aceptación de #80 requiere recurso mínimo autorizado y prueba real de preview, estado, smoke, publicación/restauración permitidas, denegaciones y reconciliación por proveedor. CI de setup no acredita cuentas, plan, recursos ni despliegues reales.
