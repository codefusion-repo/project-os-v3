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

## Propuestas y pull requests

Busca primero [issues existentes](https://github.com/codefusion-repo/project-os-v3/issues). Describe el problema, alcance y criterios verificables. Abre un PR desde tu fork o rama autorizada, vincula el issue cuando exista, incluye diff acotado, comandos y resultados reales, riesgos y documentación afectada. Conserva cambios ajenos. Los mantenedores revisan el diff, checks y los gates de integración; no se acepta un PR solo por tener CI verde. Consulta [gobernanza](GOVERNANCE.md).

No publiques credenciales, rutas privadas, logs sin sanitizar, configuraciones reales ni evidencia de terceros. Reporta vulnerabilidades por [SECURITY.md](SECURITY.md).

## Términos de contribución

Según la sección 5 de [Apache-2.0](LICENSE), las contribuciones intencionalmente enviadas para inclusión se reciben bajo esa licencia salvo declaración expresa en contrario. Envía solo material que tengas derecho a aportar, identifica contenido de terceros y conserva sus avisos. No se exige cesión de copyright ni CLA adicional. Los activos de marca se rigen por la [política de identidad](TRADEMARKS.md).
