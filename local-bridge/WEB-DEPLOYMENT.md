# Despliegue web mediante herramientas nativas

Project OS prepara el entorno y conserva Jobs/evidencia, no implementa un motor de deployment. Desde Browser usa conectores efectivos (Vercel) o el terminal general con la CLI oficial. La fuente puede ser una carpeta local autorizada o una revisión Git. Para cambios versionados respeta [PROJECT_OS.md](../PROJECT_OS.md). No se exige enrolamiento, grants por proyecto ni bindings del Bridge.

## Configuración

En Integraciones selecciona Vercel, Cloudflare, Netlify o Firebase y conecta cada cuenta. El perfil se elige por comando y la CLI usa su almacén de credenciales. Verificar consulta identidad o acceso de lectura a pedido; confirma equipo, sitio y permisos por operación. Para cada operación local usa `project-os-v3 accounts run PROVEEDOR PERFIL ...`; Wrangler consulta la identidad con `whoami --json` en ese perfil. Netlify consulta `getCurrentUser` tanto en OAuth de perfil como en el canal de instalación por PAT. [Perfiles de integración](WSL-VALIDATION.md#perfiles-de-integración).

| Proveedor | Paquete de setup | Requisito Node del release | Consulta nativa |
|---|---|---|---|
| Vercel | vercel (existente) | según release | `project-os-v3 accounts run vercel PERFIL --verify` |
| Cloudflare | wrangler@4.171.0 | >=22.12.0 | `project-os-v3 accounts run cloudflare PERFIL --verify` |
| Netlify | netlify-cli@27.23.0 | >=22.13.0 | project-os-v3 accounts run netlify ID --verify |
| Firebase | firebase-tools@15.38.1 | >=20.0.0 | `project-os-v3 accounts run firebase PERFIL --verify` |

El Node LTS 24 gestionado es compatible según los metadatos de releases; no reemplaces instalaciones ajenas ni toolchains mientras existan builds. Las versiones son pins de instalación inicial, no requisitos para ejecutar una CLI existente compatible. Verifica versiones, identidad, plan y permisos efectivos antes de operar. No uses tokens como argumentos ni publiques logs sensibles.

Wrangler con perfil requiere una CLI que admita `--env-file`. El selector pasa un archivo vacío explícito, por lo que Wrangler omite `.env`, `.env.local` y sus variantes para el entorno elegido, también para las variables de proyecto que dependan de esos archivos. Conserva el directorio operativo, el entorno elegido con `--env` y las variables declaradas en la configuración de Wrangler. [Variables de Wrangler](https://developers.cloudflare.com/workers/wrangler/system-environment-variables/).

## Netlify mediante Infisical

Para instalaciones con una referencia PAT existente, **Integraciones → Netlify → PAT en Infisical** permite verificar el PAT a pedido, reconectar la Machine Identity y retirar la referencia local. Universal Auth recupera el PAT asociado a esa referencia privada. Tras retirarla, el menú desaparece y el prefijo de instalación deja de operar. La conexión de perfiles nuevos usa OAuth nativo con almacenamiento de archivo, apto para WSL sin keychain. Consulta identidad, sitios y permisos desde el perfil elegido.

Desde Bash o un Job de Bridge en una carpeta autorizada:

```bash
project-os-v3 netlify --verify
project-os-v3 netlify api listSites
```

El prefijo explícito `project-os-v3 netlify` recupera únicamente ese secreto con Universal Auth e inyecta `NETLIFY_AUTH_TOKEN` en el proceso Netlify. No afecta a la CLI `netlify` normal ni al entorno global. Verificar usa una carpeta temporal sin configuración de proyecto y no muestra identidad ni valores. Un fallo de recuperación no ejecuta Netlify ni recurre a otra cuenta. Retirar referencia Infisical elimina solo el locator privado; no cierra la sesión nativa, elimina el secreto ni revoca el PAT. La revocación y rotación se gestionan en Netlify/Infisical. Configura el acceso mínimo necesario a ese secreto. Ejecuta comandos y builds únicamente sobre código confiable: los procesos descendientes de la CLI pueden heredar el token, y las salidas de comandos nativos pueden contener datos privados. El prefijo de instalación rechaza login/logout/switch, --auth y --debug. El comando accounts selecciona únicamente los perfiles conectados expresamente. No uses otras opciones que revelen secretos o sustituyan la cuenta/API; no publiques salidas sin sanitizar. Comprueba acceso desde Browser por separado; el estado local no acredita conexión remota.

## Operación

- Vercel: consulta proyecto/equipo y deployment ID con Connector o CLI. Usa preview con `project-os-v3 accounts run vercel PERFIL deploy` (sin `--prod`), comprueba estado/URL y protección; `project-os-v3 accounts run vercel PERFIL promote` y `project-os-v3 accounts run vercel PERFIL rollback` sobre deployment identificado, cuando la configuración lo permita. Comprueba si Git auto-deploy produce efectos al hacer push. [CLI](https://vercel.com/docs/cli) · [Promote](https://vercel.com/docs/cli/promote) · [Rollback](https://vercel.com/docs/cli/rollback).
- Cloudflare: `project-os-v3 accounts run cloudflare PERFIL whoami --json`, revisa cuenta/configuración y bindings del Worker; usa entorno de staging separado cuando se requiera aislamiento de recursos. `project-os-v3 accounts run cloudflare PERFIL versions upload` crea versión, no garantiza aislamiento de datos/servicios; `project-os-v3 accounts run cloudflare PERFIL versions deploy` activa una versión y `project-os-v3 accounts run cloudflare PERFIL rollback` restaura una versión permitida. No ejecutar `project-os-v3 accounts run cloudflare PERFIL deploy` sobre producción por defecto. [Comandos](https://developers.cloudflare.com/workers/wrangler/commands/workers/) · [Rollbacks](https://developers.cloudflare.com/workers/versions-and-deployments/rollbacks/).
- Netlify: con `project-os-v3 accounts run netlify PERFIL status` identifica sitio/equipo y directorio de salida. Luego `project-os-v3 accounts run netlify PERFIL deploy --site <site-id> --dir <dir>` crea draft; no usar `--prod` para preview. Para publicar/restaurar un deploy existente consulta la operación oficial soportada por el sitio y verifica ID/estado. `--prod` puede construir/subir nuevamente: no presentarlo como promoción exacta. [CLI](https://docs.netlify.com/api-and-cli-guides/cli-guides/get-started-with-cli/) · [API](https://docs.netlify.com/api-and-cli-guides/api-guides/get-started-with-api/).
- Firebase: `project-os-v3 accounts run firebase PERFIL projects:list`, `project-os-v3 accounts run firebase PERFIL hosting:sites:list --project <project-id>`; revisa firebase.json, sitio/target y directorio. `project-os-v3 accounts run firebase PERFIL hosting:channel:deploy <channel> --project <project-id> --only <target>` despliega preview de Hosting con target configurado; comprueba URL/caducidad y proyecto. `project-os-v3 accounts run firebase PERFIL hosting:clone <source-site>:<channel> <target-site>:live` copia una versión a live; es producción si apunta al sitio productivo. Usa rollback oficial a versión anterior o clone de una versión identificada cuando esté disponible. No desplegar Functions ni App Hosting por inferencia. [CLI](https://firebase.google.com/docs/cli) · [Canales y versiones](https://firebase.google.com/docs/hosting/manage-hosting-resources).

Estos comandos son referencias operativas, no ejecución acreditada. Consulta ayuda de la versión instalada y configuración efectiva antes de usarlos. Los marcadores de destino no son comandos listos para ejecutar. Preview no implica privacidad; verifica acceso y evita datos sensibles. Antes de producción se requiere intención y destino autorizados, evidencia de revisión/artefacto y configuración, no otro motor de permisos. Si el proveedor necesita rebuild, registra una operación nueva y valida lo construido. Rollback de código no revierte bases de datos, migraciones ni recursos.

## Evidencia, fallos y costos

Registra ID/URL/estado de deploy, entorno, identidad de destino (privada si corresponde), SHA o digest pertinente, smoke test y salida sanitizada. Para Jobs locales sigue [contrato Bridge](README.md). Tras timeout o error ambiguo consulta el proveedor por destino, ID/revisión y estado antes de repetir; la clave de Job no vuelve idempotente un efecto cloud. No reinstales ni reconstruyas un artefacto aprobado por un fallo de entrega. Mantén separados secretos de build y runtime y no los incluyas en frontend, Git o logs.

Comprueba términos, plan y cuotas vigentes antes de elegir: [Vercel Hobby](https://vercel.com/docs/plans/hobby) no comercial; [Cloudflare Workers](https://developers.cloudflare.com/workers/platform/limits/) candidato comercial sujeto a límites; [Netlify](https://docs.netlify.com/manage/accounts-and-billing/billing/billing-for-credit-based-plans/how-credits-work/) créditos según plan; [Firebase](https://firebase.google.com/docs/projects/billing/firebase-pricing-plans) Hosting Spark cuando aplique, App Hosting requiere Blaze. No habilitar facturación ni cambiar permisos/DNS sin autorización.

La [aceptación operativa](https://github.com/codefusion-repo/project-os-v3/issues/80#issuecomment-7457008764) acredita cuatro ciclos reales de preview, publicación y restauración sobre destinos dedicados de QA, con límites documentados sobre permisos, planes y cuotas. No equivale a acceso a cualquier recurso, certificación de todos los planes ni garantía permanente de gratuidad. CI de setup no acredita cuentas, plan, recursos ni despliegues reales. Reutiliza evidencia vigente y valida el efecto concreto autorizado.
