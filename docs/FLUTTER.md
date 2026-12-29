# Flutter y Flame en Jobs de Luchtar

Para una app Flutter o Flame **ya instalada en Android**, usa [QA externa de ventana](../local-bridge/README.md#probar-una-app-instalada-en-android). `tools/flutter_qa.py android` consulta la instalación por el canal privado del Job. Añade `--serve 180` para una sesión visual. Los APK de Play y los APK locales instalados se prueban sin modificar la app, resolver dependencias, añadir un SDK o habilitar el reloj de Flame.

Para pruebas con plazos cortos usa [decisiones locales](../local-bridge/README.md#decidir-en-el-job-con-android-instalado) con el auxiliar 1.1 y un conjunto acotado de controles. El Job decide a partir de la ventana visible. No modifica el juego ni ralentiza su reloj.

El flujo siguiente prepara aplicaciones Web independientes de una revisión Git limpia. Se ha probado con Flutter 3.50.3, Dart 3.14.3, Flame 1.38.1 y 1.38.2 y Chromium 158 en Linux/WSL. Flutter aporta Dart. Flame se resuelve por proyecto y solo si figura como dependencia directa. Una aplicación normal conserva sus dependencias.

## Seleccionar la aplicación

En **Herramientas de compilación → Flutter / Dart → Verificar proyecto**, elige la carpeta de la app. También se reconoce una única app en el nivel siguiente. En un monorepo con varias apps indica la raíz exacta. El diagnóstico lee las restricciones, las versiones resueltas y la entrada. No ejecuta la aplicación ni resuelve paquetes. Requiere el SDK con la configuración de paquetes de `flutter_tools`, un manifiesto y un archivo de bloqueo. El build confirma aparte que los paquetes están disponibles.

Desde la raíz del kit, en un Job autorizado, usa una carpeta privada nueva fuera del proyecto. Elige el archivo de `lib` con `--entry main_demo.dart` si hay varias entradas. En Web las variantes se distinguen por su entrada. Si el destino depende de un sabor nativo o de otros parámetros del proyecto, resuélvelos por su flujo propio antes de seguir.

## Elegir los perfiles Web

Usa un archivo JSON autorizado independiente del artefacto (`$POLICY`). Cada perfil fija la entrada y el manifiesto completo, incluidos iconos, colores y demás campos cuando existan. Ejemplo mínimo para dos entradas distintas en el mismo proyecto

```json
{
  "qa": {"entry":"main_demo.dart","manifest":{"name":"Shop QA","id":"/shop-qa","start_url":"./?qa"}},
  "release": {"entry":"main.dart","manifest":{"name":"Shop","id":"/shop","start_url":"."}}
}
```

Ambos perfiles pueden usar `main.dart`. Sus identidades deben diferir incluso al resolver rutas y quitar fragmentos. Si falta `id` se usa `start_url`. Sirve la app en la raíz del origen con un enlace a `manifest.json`. QA recibe su manifiesto en la copia temporal. El manifiesto de producción se compara sin modificarlo. Una entrada explícita que contradiga el perfil detiene el build.

```sh
python3 -IB tools/flutter_qa.py check "$APP" --entry main_demo.dart
python3 -IB tools/flutter_qa.py build "$APP" --policy "$POLICY" --profile qa --output "$JOB/qa"
python3 -IB tools/flutter_qa.py build "$APP" --policy "$POLICY" --profile release --output "$JOB/release"
```

Comprueba la procedencia del código, las dependencias, los servicios y los datos antes de compilar. Usa cuentas sintéticas y una configuración sin acceso a producción. El proceso exporta la revisión seleccionada a un directorio temporal por build, resuelve con `--offline --enforce-lockfile` y comprueba que el lock permanece intacto. Si falta un paquete, prepara la caché del SDK mediante el flujo autorizado del proyecto. No se admiten enlaces, workspaces de Pub ni overrides. El SDK y su caché se reutilizan. Cada variante tiene su propia carpeta de compilación.

## Incorporar Flame con autorización

Para un ejemplo usa una carpeta nueva, `flutter create --platforms web --empty --no-pub orbit_demo` y, dentro de la app, `flutter pub get --offline`. Para una app existente revisa el estado de Git y las dependencias resueltas antes de modificarla. Ejecuta desde el kit

```sh
python3 -IB tools/flutter_qa.py flame-add "$APP" --version 1.38.2
```

La vista previa muestra el destino y resuelve la versión exacta en una carpeta temporal con la caché local de Pub. Revisa los cambios transitivos. Para cancelar, interrumpe la vista previa o termina aquí. Solo si autorizaste la incorporación ejecuta

```sh
python3 -IB tools/flutter_qa.py flame-add "$APP" --version 1.38.2 --apply
git -C "$APP" diff -- pubspec.yaml pubspec.lock
```

Una resolución fallida conserva ambos archivos. Repetir la misma versión resuelta no escribe y una versión distinta requiere revisar la restricción existente. El proceso comprueba los originales antes de sustituirlos y restaura el manifiesto si falla el segundo reemplazo. Tras un corte abrupto, revisa ambos archivos. Para retirar la incorporación, revierte solo su diff en esos dos archivos. Conserva las dependencias anteriores y el SDK compartido.

## Ejecutar QA

Sirve únicamente el subdirectorio `web` en loopback con un origen y contexto de navegador privados por Job. Aísla cookies, almacenamiento, caché y service workers. La entrada temporal llama al `main()` sin argumentos de la app y activa su árbol semántico. Espera a que aparezca el control del escenario, busca por rol y nombre accesible, interactúa y comprueba la pantalla resultante. Las vistas dibujadas a mano pueden requerir una captura del único lienzo autorizado. El escenario mantiene sus propios selectores, gestos y aserciones.

El productor del Job usa `project_os_bridge.flutter.serve_flutter(capture, apply_gesture, active, flame=command)` con el [canal visual existente](../local-bridge/README.md#depuración-visual-por-pasos). Para una app sin juego omite `flame`. Cada callback comprueba la página, origen, foco, autorización y sesión vigentes. `capture` devuelve bytes PNG y `apply_gesture` consume una sola vez el gesto validado por el canal. El ejecutor del escenario controla el navegador y cierra su contexto al terminar o cancelar.

Para Flame, lee `session` desde la carpeta privada de QA. El identificador correlaciona instancias, no es una credencial. Usa el mismo documento durante toda la sesión. Con una página síncrona de Playwright, el callback del escenario puede evaluar la función de la entrada QA.

```python
def command(action, ticks):
    if not active():
        return "stale"
    return page.evaluate(
        "([id, action, ticks]) => window.luchtarQA?.(id, action, ticks) ?? 'stale'",
        [session, action, ticks],
    )
```

Espera a que el juego esté montado. El adaptador reclama un único juego activo. Rechaza varias instancias, una pausa previa y órdenes de otra sesión. Una sustitución del juego, un cambio de ciclo de vida o 30 segundos sin control invalidan la sesión. Pausa antes de avanzar de 1 a 60 pasos. Cada paso solicita al motor 1/60 s. El contador indica pasos manuales confirmados. No mide FPS, tiempo continuo ni pasos de física. No se ofrece velocidad reducida. Verifica movimiento y entrada mediante capturas. Ante una respuesta incierta, descarta la referencia y reconcilia el estado sin repetir el gesto.

Una solicitud que combina toque y avance debe partir de una pausa confirmada. Si aparece otro juego mientras QA mantiene la pausa, se libera solo la instancia propia aún montada. Para reproducir la regresión copia [main.dart](../tests/flutter/main.dart) y [orbit.dart](../tests/flutter/orbit.dart) en el `lib` del ejemplo descartable, guarda la revisión en Git y prepara QA con `main.dart`. Con la página montada y enfocada a 420 × 320, llama a `checkPauseOwner(page, session)` de [owner.mjs](../tests/flutter/owner.mjs) desde Playwright. Usa el identificador sin espacios ni salto final.

## Producción y retirada

La compilación de producción parte de la entrada original en otra exportación. El verificador contrasta dependencias del compilador y mapa de fuentes de dart2js con el JavaScript generado. Retira el mapa local antes de calcular el SHA-256 del árbol de archivos. Comprueba también los nombres y bytes de los recursos y rechaza los marcadores del adaptador y varios formatos de archivo comprimido. Conserva el recibo emitido por el Job en un canal independiente y verifica los mismos bytes antes de usarlos.

El Job genera `evidence.json` junto a `web`. Para producción el firmante autorizado debe comprobar la procedencia y firmar esos bytes exactos con `openssl dgst -sha256` en su propio entorno. Obtén la clave pública esperada de una fuente independiente del build y del recibo. No incluyas la clave privada en el proyecto ni en el Job. El verificador exige una firma separada de producción y compara el digest, el identificador, la entrada, el perfil, la plataforma y la revisión esperada.

```sh
python3 -IB tools/flutter_qa.py verify "$JOB/release/web" --profile release \
  --policy "$POLICY" --revision "$SHA" --evidence "$TRUSTED_RECEIPT" \
  --signature "$SIG" --public-key "$PUBKEY"
```

Ejecuta además el build en otro contexto y comprueba que ni `window.luchtarSemantics` ni `window.luchtarQA` están presentes. La firma acredita el recibo Web. La publicación y la firma nativa son operaciones separadas. Quedan fuera de esta verificación otros adaptadores, contenedores opacos arbitrarios, compilación Wasm y artefactos nativos de Android o iOS.

Al finalizar, cierra solo el navegador y el servidor del Job. Retira sus salidas privadas una vez conservada la evidencia. Si un proceso terminó por fuerza, reconcilia su directorio antes de limpiarlo. La retirada de un ejemplo descartable no requiere cambiar Flutter ni desinstalar dependencias de otros proyectos.
