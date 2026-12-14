# Luchtar · contratos de distribución y CLI

[Instalación y uso](../README.md) · [Seguridad](../local-bridge/SECURITY.md) · [Aceptación y recuperación](../local-bridge/WSL-VALIDATION.md)

## Superficies y estado

| Superficie | Responsabilidad |
|---|---|
| Windows | `luchtar` selecciona una Ubuntu dedicada, coordina la preparación y abre la TUI. Solo la autoridad Windows puede confirmar las propuestas administrativas. |
| Ubuntu | El usuario operativo conserva herramientas, sesiones y proyectos en Linux. La TUI administra una distribución por ruta gestionada. La lista de proyectos es una preferencia privada. |
| ChatGPT | GitHub Connector opera sobre GitHub con permisos propios. [Local Bridge](../local-bridge/README.md) ejecuta Jobs en Ubuntu. Codex es una CLI opcional que comparte el mismo terminal y usuario. |

En el WSL dedicado usa una cuenta operativa por proveedor y selecciona el destino por su identificador nativo. Las credenciales de servicio permanecen separadas de las sesiones del operador.

El instalador interno `install.sh` exige un push exitoso de la revisión del clon en main y coteja el verificador con los bytes del objeto oficial por HTTPS antes de ejecutarlo. Windows deriva automáticamente el digest de la entrada administrativa del SHA oficial durante el registro, lo vincula a los bytes del launcher y lo conserva para la apertura sin red. La preparación WSL usa el mismo coordinador de distribución desde su staging acreditado. No hay hashes de código que mantener manualmente. Cada publicación exige el HEAD exacto del main protegido de `codefusion-repo/project-os-v3`, CI de push con los cuatro checks y receipt vigente con el digest del wheel. Alta y actualización autónoma usan evidencia pública. El mantenimiento de Bridge usa la sesión GitHub nativa y coteja el wheel construido.

- `~/.local/share/luchtar` contiene el checkout privado. `refs/project-os/installed-v1` vincula la instalación y su reflog registra CI y digest. `refs/project-os/integrated-main-v1` identifica la línea integrada. La UI elige el entorno privado del digest de `tools/requirements-ui.lock`.
- El comando público es `luchtar` en Windows y Ubuntu (`~/.local/bin/luchtar`), publicado desde `tools/launcher.py` bajo el bloqueo de instalación. La entrada administrativa protegida `/usr/local/sbin/luchtar` se usa por ruta absoluta desde Windows. En una actualización desde `project-os` se conserva ese único ejecutable acreditado para que los runtimes anteriores de Bridge sigan pudiendo recuperarse; al abrir la revisión compatible se publica `luchtar` como enlace relativo verificado a ese archivo, sin sobrescribir otros destinos. No se duplican ejecutables ni se renombran refs, paquetes o datos privados.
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
