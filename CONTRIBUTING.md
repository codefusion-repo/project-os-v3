# Contribuir a Luchtar

Gracias por contribuir. Lee [AGENTS.md](AGENTS.md), [PROJECT_OS.md](PROJECT_OS.md) y [código de conducta](CODE_OF_CONDUCT.md). La metodología define el trabajo verificable; no concede permisos sobre sistemas ni cuentas.

## Desarrollo local

Clona o bifurca el repositorio público, trabaja desde una revisión integrada y utiliza una rama de trabajo. Para las pruebas del selector se necesita Python y prompt-toolkit; para Bridge, Ubuntu WSL2 dedicado y Python 3.12. No instales el entorno de producción sobre una cuenta con credenciales personales.

```sh
git clone https://github.com/codefusion-repo/project-os-v3.git
cd project-os-v3
python3 -m venv .venv
.venv/bin/python -m pip install --only-binary=:all: --require-hashes -r tools/requirements-ui.lock
.venv/bin/python -m unittest discover -s tests -v
```

El entorno de pruebas anterior no es una instalación operativa de Luchtar. Usa un entorno de desarrollo separado de la instalación central. Para el Bridge sigue [el contrato MCP](local-bridge/README.md), [validación WSL](local-bridge/WSL-VALIDATION.md) y [CI existente](.github/workflows/selector-ci.yml). No ejecutes pruebas destructivas en una instalación activa. Los tests de Bridge en CI se ejecutan contra el wheel instalado.

## Actualizar dependencias

Las declaraciones directas y sus mínimos compatibles viven en `local-bridge/pyproject.toml`. Los cinco locks de instalación son salidas del resolvedor, no entradas que se editan a mano. Se mantienen separados runtime, build, bootstrap, auditor y UI para no instalar herramientas de desarrollo en producción. El auditor reutiliza el lock de bootstrap para pip.

Usa [uv](https://docs.astral.sh/uv/pip/compile/) como herramienta de desarrollo, no como dependencia de Luchtar. Trabaja en Linux x86_64 con CPython 3.12 del sistema, una instalación de uv obtenida de su origen oficial y una rama limpia. Para actualizar un paquete en todas las clausuras que lo usen, ejecuta este único bloque Bash desde la raíz (cambia solo `package`). Las versiones compatibles ya fijadas se prefieren; el paquete solicitado y los cambios transitivos necesarios se resuelven automáticamente.

```bash
(
  set -euo pipefail
  package=mcp
  compile() {
    env -i PATH="$PATH" HOME="$HOME" uv --no-config pip compile \
      --python /usr/bin/python3.12 --python-platform x86_64-unknown-linux-gnu \
      --no-python-downloads --default-index https://pypi.org/simple \
      --only-binary :all: --generate-hashes --no-header --no-annotate \
      --upgrade-package "$package" "$@"
  }
  compile --group local-bridge/pyproject.toml:bootstrap -o local-bridge/requirements-bootstrap.lock
  compile local-bridge/pyproject.toml -o local-bridge/requirements-linux-py312.lock
  /usr/bin/python3.12 -c 'import tomllib; print(*tomllib.load(open("local-bridge/pyproject.toml","rb"))["build-system"]["requires"], sep="\n")' |
    compile - -o local-bridge/requirements-build.lock
  compile --group local-bridge/pyproject.toml:audit \
    --constraint local-bridge/requirements-bootstrap.lock --no-emit-package pip \
    -o local-bridge/requirements-audit.lock
  compile --group local-bridge/pyproject.toml:ui -o tools/requirements-ui.lock
)
```

Revisa el diff de los locks (incluidos los hashes de artefactos admitidos) y los avisos de terceros afectados. Publica los archivos generados en el mismo PR y exige el CI de instalación y auditoría. No resuelvas ni regeneres locks durante el alta o actualización de usuarios. Pip verifica los hashes versionados y CI coteja la clausura instalada y audita las versiones; no hay inventarios de versiones paralelos. El wheel propio conserva su digest generado por CI.

El caso histórico de pip 26.3 conserva su decisión de aplicabilidad vinculada al artefacto exacto, sin extenderla a versiones posteriores. Una nueva versión debe superar la auditoría del bootstrap y sus componentes vendorizados, y cualquier hallazgo distinto requiere evaluación explícita.

## Propuestas y pull requests

Busca primero [issues existentes](https://github.com/codefusion-repo/project-os-v3/issues). Describe el problema, alcance y criterios verificables. Abre un PR desde tu fork o rama autorizada, vincula el issue cuando exista, incluye diff acotado, comandos y resultados reales, riesgos y documentación afectada. Conserva cambios ajenos. Los mantenedores revisan el diff, checks y los gates de integración; no se acepta un PR solo por tener CI verde. Consulta [gobernanza](GOVERNANCE.md).

No publiques credenciales, rutas privadas, logs sin sanitizar, configuraciones reales ni evidencia de terceros. Reporta vulnerabilidades por [SECURITY.md](SECURITY.md).

## Términos de contribución

Según la sección 5 de [Apache-2.0](LICENSE), las contribuciones intencionalmente enviadas para inclusión se reciben bajo esa licencia salvo declaración expresa en contrario. Envía solo material que tengas derecho a aportar, identifica contenido de terceros y conserva sus avisos. No se exige cesión de copyright ni CLA adicional. Los activos de marca se rigen por la [política de identidad](TRADEMARKS.md).
