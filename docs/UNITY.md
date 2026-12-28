# Unity 6 en Jobs de Luchtar

## Preparación

En **Herramientas de compilación → Unity CLI**, consulta la versión, verifica la CLI y usa **Verificar proyecto** con la raíz que contiene `Assets`, `Packages` y `ProjectSettings`. En un monorepo identifica una raíz explícita. El diagnóstico no abre escenas. Comprueba la licencia, la versión exacta de `ProjectVersion.txt`, la sesión y los módulos locales. La presencia del ejecutable no acredita un build.

**Configurar** reutiliza la CLI externa. Para una instalación nueva revisa la versión, la URL del CDN de Unity, el SHA-256 y el prefijo privado antes de aceptar. La descarga es solo de la CLI de Linux. Sin la CLI, la licencia y los módulos quedan sin comprobar. El Editor, sus módulos y la activación corresponden al operador. No se activa interoperabilidad Windows. Si el Editor no funciona en WSL, usa un host Linux compatible o la ruta nativa de tu proyecto y vuelve a verificar allí. No abras el proyecto con otra versión para desbloquearlo.

La actualización y la retirada usan el recibo de herramientas y requieren inactividad. Si falla la preparación conserva la instalación anterior. Para revertir, usa **Desinstalar** solo sobre la CLI administrada. No retires el Editor, licencias, instalaciones externas o datos del juego. Si hay un Editor abierto, deja su sesión intacta.

## Comandos del Job

Ejecuta desde la raíz del kit. Usa una revisión Git autorizada, limpia y con paquetes fijados en el manifiesto y el lock. No ejecutes importadores, plugins ni scripts de un proyecto sin revisar su procedencia y los servicios que utilizan. Reserva un directorio privado por Job y una salida nueva por variante.

```sh
python3 -IB tools/unity_qa.py check "$PROJECT"
python3 -IB tools/unity_qa.py build "$PROJECT" --target Linux --profile qa --output "$JOB/qa"
python3 -IB tools/unity_qa.py build "$PROJECT" --target Linux --profile development --output "$JOB/dev"
python3 -IB tools/unity_qa.py build "$PROJECT" --target Linux --profile release --output "$JOB/release"
```

El Editor compila las escenas habilitadas en orden, con los ajustes de esa revisión, en un directorio temporal. Solo QA añade `Assets/LuchtarQA`, el símbolo de ese build y el sufijo de identidad. La entrada de Editor se agrega a la copia descartable. El original conserva escenas, ajustes, dependencias y cachés. Con una cancelación forzosa puede quedar una salida incompleta. Antes de retirarla verifica que pertenece al Job terminado. No reutilices una salida previa.

Para Android usa `--target Android --profile qa` con una salida distinta. La compilación usa `aapt` y `apksigner` del SDK del Editor. Para volver a verificar Android por separado, define `ANDROID_HOME` con las Build Tools instaladas. El recibo de Android incluye el paquete, el código de versión y el SHA-256 del firmante que requiere el [ciclo de instalación del Job](../local-bridge/README.md#instalar-y-retirar-una-variante-qa). Solo se genera un APK de desarrollo depurable, con identificador terminado en `.qa` y sin el keystore personalizado del proyecto. Comprueba identificador completo, firma de prueba, ABI, servicios aislados, permisos, revisión y digest antes de instalar. No se sustituyen paquetes automáticamente. El adaptador no separa por sí solo endpoints o cuentas reales. Si el proyecto depende de ellos, prepara su configuración de pruebas antes del build.

## Canal visual de #17

El productor privado usa `project_os_bridge.unity.serve_unity(mailbox, apply_gesture, active)` sobre el descriptor de `visual_exchange` del Job. La captura procede del framebuffer de la aplicación a demanda. No hay servidor de escucha del adaptador. No equivale a vídeo continuo ni incluye audio. Espera a que la escena esté lista antes de comparar imágenes.

- En Linux crea `DirectoryMailbox` con una ruta nueva privada y pasa `LUCHTAR_QA_DIR` solo al proceso hijo. Espera su archivo `ready`. El escenario comprueba el PID y el foco antes de cada gesto. No automatices el escritorio global.
- En Android, `AndroidMailbox(run_as)` requiere un ejecutor privado que entregue bytes, cite cada argumento por separado y limite `run-as` al paquete QA, su proceso y el transporte reservado. El Job debe verificar la confianza, el perfil, el arranque y la identidad antes de operar, incluso tras una reconexión. No expongas ese ejecutor al chat. El dispositivo debe admitir `mv -nT` en el directorio privado de QA. El buzón escribe la orden completa en un archivo temporal del mismo directorio y rechaza el envío si ya hay una orden pendiente. El ejecutor debe propagar los errores del comando.
- El llamador mantiene la reserva exclusiva y comprueba con `active` la autorización y el destino vigentes. El identificador de sesión detecta cambios de instancia. No es una frontera de seguridad entre procesos del mismo usuario. Tras un resultado incierto abandona la referencia y reconcilia el estado. No repitas un gesto.
- `pause` detiene el tiempo escalado, `slow` usa un cuarto de la escala original, `step` avanza de 1 a 60 actualizaciones con delta de 1/60 s y queda en pausa. `resume` restaura los valores propios. El tick cuenta actualizaciones con delta positivo. Los 60 Hz describen el avance controlado. No son FPS medidos ni pasos de física. Tiempo real, audio, animaciones sin escala y simulaciones propias requieren comprobación aparte.
- Cerrar el canal solicita restauración si conserva autoridad. La pérdida de foco, suspensión o vencimiento tras 30 s sin solicitudes invalidan la sesión. Una pausa previa del juego impide reclamar el reloj. Al cancelar sin canal, el Player recupera el control al procesar el vencimiento o perder foco.

## Exclusión y verificación

Reserva `LUCHTAR_QA` para el perfil de QA. Si el proyecto declara el símbolo en ajustes, archivos de respuesta del compilador como `Assets/csc.rsp` o definiciones de versión de un ensamblado, la preparación se detiene antes de abrir el Editor. Retira la definición persistente y repite el build desde una revisión limpia.

La vía de producción cubierta es Linux Mono. Comprueba la composición del Player, la ausencia de marcadores de la integración, el contenido del ZIP frente a cada archivo y el SHA-256. No distribuyas si no puedes inspeccionar el backend o los recursos. No se certifican contenedores opacos, código personalizado equivalente ni publicación Android. El build de QA tampoco autoriza una publicación.

En desarrollo sin QA y en producción, el empaquetado y `verify` inspeccionan también los recursos de `StreamingAssets`. Rechazan los contenedores detectados que no pueden inspeccionar, incluidos gzip y ZIP aunque se renombren. Un recibo con digest coincidente no exime de la inspección. Si aparece un contenedor, retíralo o prepara los recursos en un formato inspeccionable.

Conserva el recibo del Job en un canal independiente de confianza. Verifica de nuevo los bytes exactos antes de su consumo. No aceptes un recibo proporcionado junto a un ZIP de procedencia desconocida.

```sh
python3 -IB tools/unity_qa.py verify "$ZIP" --evidence "$TRUSTED_RECEIPT" --revision "$SHA" --profile release --target Linux
```

## MCP opcional y pruebas

Un cliente compatible puede lanzar `python3 -IB tools/unity_qa.py mcp "$PROJECT"` por stdio. El lanzador selecciona `unity-status` por su nombre exacto. Llama a esa herramienta con `project_path` igual a la ruta absoluta del proyecto y confirma que la única instancia coincide en ruta y PID y está en estado `ready`. No uses la presencia de una herramienta como prueba de conexión.

Sin Pipeline conectado, Unity CLI 1.4.0 añade el diagnóstico `unity-cli-status`. La llamada a `unity-status` informa de error y devuelve cero instancias. Conserva el diagnóstico y usa la ruta batch. Al cerrar el cliente termina el servidor MCP. El lanzador no instala paquetes ni registra clientes.

Para probar ambos estados con el entorno del Bridge, elige un proyecto descartable sin Editor abierto. Ejecuta el primer comando y luego abre ese proyecto con Pipeline, espera a que esté listo y usa el PID de esa instancia en el segundo. Las pruebas no abren ni cierran el Editor.

```sh
LUCHTAR_TEST_UNITY_PROJECT="$PROJECT" local-bridge/.venv/bin/python -IB -m unittest discover -s local-bridge/tests -p test_unity_mcp.py -k disconnected
LUCHTAR_TEST_UNITY_PROJECT="$PROJECT" LUCHTAR_TEST_UNITY_PID="$EDITOR_PID" local-bridge/.venv/bin/python -IB -m unittest discover -s local-bridge/tests -p test_unity_mcp.py -k connected_reports_only
```

Validación con Unity CLI 1.4.0 y Editor 6000.7.1f1 en Linux/WSL. En una escena descartable con un objeto móvil y fondo sensible al clic, comprobar el mismo tick e imagen al pausar, un avance de doce ticks, gesto con cambio de fondo, cámara lenta y restauración. Repetir con pérdida de foco y caducidad. Abrir desarrollo y producción con un buzón de prueba vacío y comprobar que no se activa. Contrastar los tres Players y sus paquetes.
