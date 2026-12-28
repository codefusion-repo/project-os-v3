# Componentes y licencias de terceros

Luchtar licencia su código y documentación propios bajo [Apache-2.0](LICENSE). No relicencia software de terceros. El wheel del Bridge contiene el paquete propio; las dependencias se instalan como distribuciones independientes desde sus fuentes oficiales y no se incorporan al wheel del proyecto. Los locks generados fijan versiones y hashes; cada distribución conserva sus archivos de licencia y avisos. Para actualizarlos sigue el [flujo de dependencias](CONTRIBUTING.md#actualizar-dependencias).

## Dependencias observadas

Inventario de familias de licencia a partir de los metadatos de las distribuciones instaladas para la revisión de adopción (ver issue #126). Cuando el metadato solo contiene un clasificador general, se debe consultar el texto del paquete concreto; esta tabla no sustituye sus condiciones.

| Componente(s) | Licencia declarada |
|---|---|
| annotated-types, anyio, attrs, jsonschema, jsonschema-specifications, mcp, mcp-types, pip, pydantic, pydantic-core, PyJWT, referencing, rpds-py, setuptools, truststore, typing-inspection, h11 | MIT |
| click, httpcore, httpcore2, httpx, httpx2, idna, pycparser, sse-starlette, starlette, uvicorn, prompt-toolkit, wcwidth | BSD (consultar variante del paquete) |
| cffi | MIT-0 |
| cryptography | Apache-2.0 OR BSD-3-Clause (incluye componentes con avisos propios) |
| opentelemetry-api, python-multipart | Apache-2.0 |
| certifi | MPL-2.0 |
| typing-extensions | PSF-2.0 |

Versiones y hashes exactos: [runtime](local-bridge/requirements-linux-py312.lock), [bootstrap](local-bridge/requirements-bootstrap.lock), [build](local-bridge/requirements-build.lock), [auditoría](local-bridge/requirements-audit.lock). Las herramientas de auditoría y build no forman parte del wheel propio. El [lock UI](tools/requirements-ui.lock) fija prompt-toolkit y su dependencia transitiva. Consulta los archivos de licencia de cada paquete instalado para redistribuirlo, incluidos los componentes nativos de wheels y sus avisos.

## Memoria local

Los pesos y el vocabulario opcionales de [Potion multilingüe de MinishLab](https://huggingface.co/minishlab/potion-multilingual-128M/tree/73908c3438cf03b6a01bcb9611d62b23d0726f08) se obtienen por separado bajo la licencia MIT declarada por el proveedor. La [evaluación](local-bridge/scripts/benchmark_memory.py) usa [tiktoken](https://github.com/openai/tiktoken) (MIT) en desarrollo. Ninguno de estos recursos se redistribuye en el wheel de Luchtar.

El reordenador local usa el tokenizador y el modelo ONNX cuantizado de [Horizon Labs](https://huggingface.co/Horizon-Labs/multilingual-reranker-small/tree/71cee4be46041e0d204350b57189e5903fe735e1), distribuidos por separado bajo Apache-2.0. Las bibliotecas de ejecución y sus dependencias nuevas declaran las siguientes licencias.

| Componentes | Licencia declarada |
|---|---|
| onnxruntime, filelock, PyYAML | MIT |
| tokenizers, huggingface-hub, hf-xet, flatbuffers | Apache-2.0 |
| fsspec, protobuf | BSD-3-Clause |
| NumPy | BSD-3-Clause y componentes con avisos adicionales en el wheel |
| packaging | Apache-2.0 OR BSD-2-Clause |
| tqdm | MPL-2.0 AND MIT |

## Herramientas e integraciones externas

Git, Python, WSL, GitHub Actions, Codex, WorkOS, Infisical, Resend, Vercel, Wrangler, Netlify CLI, Firebase CLI, SDKs y demás herramientas opcionales se obtienen de sus proveedores y conservan sus propias licencias y términos. La instalación no concede licencias sobre estos servicios ni sustituye la aceptación nativa de sus términos. Consulta [producto](docs/PRODUCT.md) y [Bridge](local-bridge/README.md).

Si se incorpora contenido de terceros al repositorio o se crea una distribución que agrupa dependencias, identificar antes su procedencia, titulares, texto de licencia y avisos requeridos, y actualizar este inventario y NOTICE cuando corresponda.
