# Luchtar · contratos de distribución y CLI

[Instalación y uso](../README.md) · [Seguridad](../local-bridge/SECURITY.md) · [Aceptación y recuperación](../local-bridge/WSL-VALIDATION.md)

## Superficies y estado

| Superficie | Responsabilidad |
|---|---|
| Windows | `luchtar` selecciona una Ubuntu dedicada, coordina la preparación y abre la TUI. Solo la autoridad Windows puede confirmar las propuestas administrativas. |
| Ubuntu | El usuario operativo conserva herramientas, sesiones y proyectos en Linux. La TUI administra una distribución por ruta gestionada. La lista de proyectos es una preferencia privada. |
| ChatGPT | GitHub Connector opera sobre GitHub con permisos propios. [Local Bridge](../local-bridge/README.md) ejecuta Jobs en Ubuntu. Codex es una CLI opcional que comparte el mismo terminal y usuario. |

En el WSL dedicado usa una cuenta operativa por proveedor y selecciona el destino por su identificador nativo. Las credenciales de servicio permanecen separadas de las sesiones del operador.

El instalador interno `install.sh` acredita la procedencia del verificador del clon antes de ejecutarlo. Windows resuelve main una vez durante el registro, obtiene las fuentes oficiales por SHA y vincula esa revisión al digest administrativo y al launcher en el registro existente. El alta WSL comprueba que main aún coincide con el registro antes de preparar Ubuntu, consulta una vez el resultado del workflow de push exacto y vincula SHA e ID de CI en el staging temporal protegido durante la misma invocación, incluido su reinicio. La instalación UI usa esa acreditación (o consulta CI para su revisión seleccionada en una operación autónoma), valida bytes, permisos y dependencias con hashes locales, y comprueba main por Git antes de publicar. El pipeline y las protecciones del repositorio garantizan los checks obligatorios; el instalador UI no audita las reglas ni exige el receipt de Bridge. El alta limpia de Windows consume tres consultas REST identificadas (main al registrar, main antes de preparar y CI), más descargas Raw y transporte Git. Las renovaciones y recuperaciones pueden requerir otras consultas. El alta de Bridge pide consentimiento para la revisión instalada y acredita una sola vez, desde el coordinador, el workflow integrado exitoso, su receipt de wheel y main vigente (tres REST), antes de cotejar main por Git y el digest del wheel construido. El pipeline y las protecciones mantienen los checks obligatorios; la TUI no repite la acreditación. El instalador admite el digest explícito anterior y exige que coincida con la evidencia oficial; el reintento conserva la identidad SHA/digest del journal. La previsualización de mantenimiento de Bridge identifica un candidato con tres REST públicos (main, workflow y receipt), sin sesión GitHub ni autorización de ejecución. El ejecutor mantiene la acreditación completa con la sesión GitHub nativa, coteja el SHA, run y digest de la solicitud y conserva las guardas Git, permisos y quiescencia antes de actuar. La previsualización puede fallar por cuota pública; no sustituye la evidencia del ejecutor ni activa un fallback anónimo para el mantenimiento.

- `~/.local/share/luchtar` contiene el checkout privado. `refs/project-os/installed-v1` vincula la instalación y su reflog registra CI; en el mantenimiento Bridge incluye el digest del wheel. `refs/project-os/integrated-main-v1` identifica la línea integrada. La UI elige el entorno privado del digest de `tools/requirements-ui.lock`.
- El comando público es `luchtar` en Windows y Ubuntu (`~/.local/bin/luchtar`), publicado desde `tools/launcher.py` bajo el bloqueo de instalación. La entrada administrativa protegida `/usr/local/sbin/luchtar` se usa por ruta absoluta desde Windows. En una actualización desde `project-os` se conserva ese único ejecutable acreditado para que los runtimes anteriores de Bridge sigan pudiendo recuperarse; al abrir la revisión compatible se publica `luchtar` como enlace relativo verificado a ese archivo, sin sobrescribir otros destinos. No se duplican ejecutables ni se renombran refs, paquetes o datos privados.
- La apertura verifica los bytes del launcher y del selector en sus fronteras de ejecución. El selector acredita el checkout limpio una vez por grupo de módulos, coteja cada fuente con el mismo SHA y vuelve a comprobar la identidad mutable (origen, refs, historia y journal) sin repetir el escaneo de limpieza antes de entregar el grupo. Los proveedores reutilizan el código del helper verificado, no el estado mutable del checkout: cada nueva operación vuelve a comprobar su revisión y limpieza.
- Se exigen origen, refs, permisos y bytes del blob acreditado. Si hay enlaces o contenido ajeno en la ruta gestionada, se conserva el archivo. La [recuperación local](../local-bridge/WSL-VALIDATION.md#mantenimiento-y-recuperación) usa Python del sistema aun sin UI ni wheel.
- `local-bridge/.venv` contiene el runtime. Su receipt determina la revisión metodológica incluso si el checkout quedó más avanzado tras un rollback. La instancia `~/.project-os-bridge`, los proveedores en `~/.local/share/project-os-v3/providers` y los repositorios de trabajo tienen ciclos independientes.
- La primera release pública establece el contrato soportado. Los cambios persistentes posteriores requieren migraciones solo cuando el formato cambie, y pruebas de actualización y recuperación que preserven datos, sesiones, Jobs, artefactos e historial.

## Descubrimiento de integraciones

En Ubuntu, `luchtar integrations` devuelve metadatos locales. Un receipt con campos repetidos no acredita el runtime.

`luchtar integrations --verify PROVEEDOR` ejecuta el verificador anunciado por el inventario. Puede consultar al proveedor. Para Local Bridge solo observa la unidad y el mantenimiento. Para Google Drive no realiza entregas. Verifica por separado el permiso del recurso.

```sh
luchtar infisical --verify machine
luchtar infisical --verify user
luchtar infisical --machine run --projectId ID --env ENTORNO --path RUTA -- PROGRAMA
```

`machine` comprueba Universal Auth con un token efímero, `user` consulta la sesión humana. El alta y la verificación usan HTTPS directo con la CA del sistema y sin redirecciones. `--machine run` resuelve la CLI y su intérprete en rutas nativas verificadas. Solo la CLI de exportación recibe el token. El JSON pasa por una tubería privada acotada. Claves ocultas, duplicadas o reservadas, credenciales inválidas y errores de exportación impiden ejecutar el programa.

Autoriza el programa y sus descendientes para los secretos seleccionados. Reciben un HOME temporal y el PATH del programa, sin variables reservadas de arranque. Protege también sus salidas. Para `luchtar cloudflare` y `luchtar netlify` consulta [despliegue web](../local-bridge/WEB-DEPLOYMENT.md).

## Selector opcional de Project OS

El selector prepara un prompt privado a partir de los objetos Git verificados de la metodología central. No ejecuta el encargo. Ejemplo desde la carpeta del proyecto con el repositorio y el número de issue correspondientes.

```sh
luchtar --list
luchtar --repo owner/repo --workflow implement --locator 42
```

Consulta `luchtar --help` para preferencias, adopción y salida. Solo para implementar o revisar el propio kit, combina `--kit-base SHA` con `--repo codefusion-repo/project-os-v3` y `--workflow implement` o `--workflow review_for_close`. La base autorizada debe pertenecer a la línea integrada verificada.
