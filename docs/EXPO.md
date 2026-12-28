# QA de Expo y React Native en Android

Desde **Herramientas de compilación → Node.js → Verificar proyecto**, indica la app o la carpeta que contiene una sola app. El mismo diagnóstico se ejecuta desde la raíz de Luchtar.

```sh
python3 -IB tools/expo_qa.py check "$APP"
```

El diagnóstico lee las versiones resueltas y los perfiles locales. No ejecuta JavaScript. Usa una app independiente con npm y un solo `package-lock.json`. Una configuración dinámica se evalúa únicamente en la copia de compilación autorizada. Expo Go, Metro y una comprobación con Node no acreditan el APK ni el recorrido en Android.

## Preparar una variante

Revisa el código y los scripts de la revisión seleccionada. La copia de Git aísla archivos y salidas, pero los scripts conservan los permisos del usuario que los ejecuta. Usa un entorno de compilación de confianza, servicios sintéticos y una carpeta privada nueva por Job. No conectes cuentas o servicios de producción a QA.

Define `$POLICY` fuera del proyecto y del resultado. Sustituye los marcadores de firma por los SHA-256 en minúsculas de los certificados esperados, obtenidos por una vía independiente. Los nombres de perfil corresponden a `build` en `eas.json` si existe. Sin EAS, la política puede proporcionar las variables públicas en `env`.

```json
{
  "qa": {
    "profile": "preview", "package": "org.example.demo.qa",
    "env": {"APP_VARIANT": "qa", "EXPO_PUBLIC_STAGE": "demo-qa"},
    "script": "apk", "apk": "android/app/build/outputs/apk/release/app-release.apk",
    "signer": "<sha256-qa>", "updates": null
  },
  "release": {
    "profile": "production", "package": "org.example.demo",
    "env": {"APP_VARIANT": "release", "EXPO_PUBLIC_STAGE": "demo-release"},
    "script": "apk", "apk": "android/app/build/outputs/apk/release/app-release.apk",
    "signer": "<sha256-produccion>", "updates": null
  },
  "qaMarkers": ["demo-qa", "internal-test-endpoint"]
}
```

Elige un script npm que compile sin instalar ni publicar. El script recibe `LUCHTAR_SIGNING_FILE` si se indica `--signing-file`. Limita el acceso a la identidad del perfil seleccionado. No guardes secretos en la política, la app, el recibo ni los argumentos del Job. Usa los parámetros y el método de firma propios del proyecto. El script decide si debe generar Android en la copia. Conserva cualquier personalización nativa existente.

```sh
CLI=tools/expo_qa.py
TOOLS="$ANDROID_HOME/build-tools/36.0.0"
python3 -IB "$CLI" build "$APP" --stage qa --policy "$POLICY" --tools "$TOOLS" \
  --signing-file "$QA_FILE" --output "$JOB/qa"
python3 -IB "$CLI" build "$APP" --stage release --policy "$POLICY" --tools "$TOOLS" \
  --signing-file "$RELEASE_FILE" --output "$JOB/release"
```

Cada build exporta una revisión limpia. Ejecuta `npm ci --offline --ignore-scripts`, contrasta React Native con la versión exacta de Expo y consulta `expo config --type public --json` con la CLI local. El SDK de Android y los paquetes en caché deben estar disponibles. Gradle puede necesitar descargar dependencias. La salida de Gradle, el directorio temporal y el HOME del proceso se separan por build. Con configuración estática, solo la copia QA recibe el identificador Android seleccionado. En una configuración dinámica lo debe resolver la propia app. Los perfiles heredados, los clientes de desarrollo y los entornos remotos se rechazan.

## Ejecutar el escenario

Usa el APK de QA verificado en el destino autorizado de [Android](../local-bridge/README.md). El ejecutor externo mantiene el código de prueba fuera del proyecto. El proveedor del Job aporta una sesión compatible con Appium, con espera implícita desactivada. Su callback `active` comprueba autorización, dispositivo, perfil, APK instalado, vigencia y foco antes de cada acción. Solo la app autorizada puede aportar imágenes. No uses capturas generales de un teléfono personal.

```python
from project_os_bridge.expo import ExpoSession

app = ExpoSession(driver, verified_qa_receipt, active)
app.write(("accessibility id", "Alias"), "x")
app.tap(("accessibility id", "Continue"))
app.wait(("accessibility id", "Too short"))
app.write(("accessibility id", "Alias"), "demo")
app.tap(("accessibility id", "Continue"))
app.wait(("accessibility id", "Done"))
app.serve(capture_app, apply_gesture)
```

Elige `id` para un identificador expuesto por la app o `accessibility id` para una etiqueta accesible. Mantén los selectores y resultados esperados en el escenario. `serve` reutiliza el [canal visual del Job](../local-bridge/README.md#depuración-visual-por-pasos). Si la búsqueda de elementos o la consulta de visibilidad pierde la conexión, `EXPO_OBSERVATION_LOST` invalida la sesión. Una búsqueda sin coincidencias permite seguir esperando. Al perder foco o desconectar, descarta la sesión. Recupera la app y confirma el estado en una sesión nueva antes de decidir otra acción. Evita repetir operaciones inciertas.

## Verificar la entrega

Conserva `evidence.json` por una vía independiente del APK. Para [instalar y retirar QA desde el Job](../local-bridge/README.md#instalar-y-retirar-una-variante-qa) usa el recibo de la etapa `qa` con el perfil configurado. Si el recibo anterior carece de `version_code`, vuelve a verificar el mismo APK con la política aprobada. Comprueba que QA y producción proceden del mismo SHA antes de comparar resultados.

```sh
python3 -IB "$CLI" verify "$JOB/release/app.apk" --stage release --revision "$SHA" \
  --policy "$POLICY" --tools "$TOOLS" --evidence "$TRUSTED_RECEIPT"
```

Se comprueban el certificado con `apksigner`, el paquete y el manifiesto compilado con `aapt`, el inventario y los marcadores conocidos en nombres, DEX, bibliotecas, recursos y JS o Hermes. Se exige el digest del APK y del bundle. El texto de diagnóstico exacto de `expo-updates` 29 sobre `launchAssetFile` en un DEX no indica por sí mismo que se haya incluido `expo-dev-client`. Las referencias adicionales al cliente y los marcadores definidos por el proyecto siguen bloqueando la entrega. La inspección de bytes no demuestra por sí sola la ausencia de funciones de prueba arbitrarias. Revisa también la composición nativa y prueba en el destino que los controles internos no sean accesibles. Este flujo no autoriza distribución.

## Actualizaciones remotas

Para una prueba local sustituye `updates` por un objeto con `url` HTTPS, `channel` y `runtimeVersion`. Usa canales y versiones de ejecución diferentes. Instala `expo-updates` en la app y configura `updates.requestHeaders["expo-channel-name"]` con el canal esperado. Si hay un perfil EAS, su canal también debe coincidir. El proceso local no inyecta las cabeceras de EAS Build. Deja que el cliente establezca `expo-platform` y `expo-runtime-version`.

El verificador contrasta la configuración resuelta y los metadatos de la aplicación en el APK firmado. Para las referencias a cadenas exige un valor predeterminado y coherencia entre configuraciones. Si faltan datos o hay discrepancias, revisa el manifiesto combinado y los recursos del perfil antes de regenerar el APK. Conserva `updates: null` en la política de proyectos sin cliente ni destino remoto.

Junto al bundle y sus recursos prepara `update.json`. El campo `destination` debe coincidir con el objeto `updates` autorizado. Incluye cada archivo excepto el descriptor en `files`, con ruta relativa y SHA-256.

```json
{
  "platform": "android", "package": "org.example.demo",
  "destination": {"url": "https://example.invalid/app", "channel": "production", "runtimeVersion": "1-prod"},
  "bundle": "main.hbc", "files": {"main.hbc": "<sha256-bundle>"}
}
```

```sh
python3 -IB "$CLI" inspect-update "$UPDATE" --stage release --revision "$SHA" --policy "$POLICY"
python3 -IB "$CLI" verify-update "$UPDATE" --stage release --revision "$SHA" \
  --policy "$POLICY" --evidence "$TRUSTED_UPDATE_RECEIPT"
```

El primer comando emite un recibo candidato. Para el segundo usa la copia aprobada por el proceso independiente de procedencia. Para comprobar la entrega usa un servidor HTTPS descartable. Ofrece primero solo la actualización de QA. Confirma que producción conserva su bundle integrado sin descargar el de QA. Luego habilita el destino de producción y comprueba en cada cliente el canal solicitado, el runtime y la versión activada. Retira los destinos de prueba al terminar. No publiques en canales reales.

## Fallos y retirada

Ante un fallo revisa el perfil, las dependencias disponibles y los diagnósticos privados del script del proyecto. Una compilación rechazada no publica la carpeta de salida. Si se interrumpió por fuerza, reconcilia procesos y archivos privados antes de limpiar. Cierra únicamente la sesión y retira la variante QA de ese Job cuando corresponda. Conserva las evidencias necesarias y elimina solo sus directorios temporales. No borres la instalación original, los datos del usuario ni las cachés compartidas.

Referencias de Expo · [Variantes](https://docs.expo.dev/build-reference/variants/) · [Configuración](https://docs.expo.dev/workflow/configuration/) · [Canales y versiones de ejecución](https://docs.expo.dev/eas-update/deployment/).
