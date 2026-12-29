# Luchtar QA para ventanas Android

Este auxiliar independiente sirve para probar una aplicación ya instalada, incluida una entrega de Google Play. No modifica su APK, permisos ni datos. Desde cualquier chat autorizado usa [el contrato de Android instalado](../../local-bridge/README.md#probar-una-app-instalada-en-android). Flutter y Flame no requieren cambios en el juego.

## Preparar un dispositivo

Usa Android 14 (API 34) o posterior, el usuario principal, un equipo de confianza y el teléfono inscrito en **Integraciones → ADB**. Instala el auxiliar solo con permiso del propietario. La habilitación de accesibilidad da acceso sensible a las ventanas. No habilites un APK cuya procedencia no hayas verificado.

1. En el entorno de Luchtar con JDK, Android SDK 35 y Build Tools, crea una carpeta privada fuera de Git. Ejecuta desde la raíz del kit `python3 -IB tools/android-window/build.py --out "$PRIVATE/LuchtarQA.apk"`. Omitir `--out` prueba solo la compilación.
2. La herramienta comprueba firma y paquete y devuelve el tamaño y SHA-256. Conserva en privado la clave local de actualización y los recibos de los APK del auxiliar en `~/.local/state/luchtar/window-signing`. No usa la clave de Google Play. Comprueba en el equipo del operador los bytes y la huella antes de instalar.
3. Con un único teléfono USB confirmado y el turno de Android libre, el operador instala el auxiliar desde su equipo con `adb -d install --user 0 -R LuchtarQA.apk`. El indicador `-R` rechaza reemplazos. Si ya está instalado, confirma la versión existente antes de plantear otra instalación.
4. En Ajustes → Accesibilidad habilita **Luchtar QA**. Si Android lo impide, detente. No anules las protecciones del dispositivo. Vuelve a la aplicación autorizada y solicita una observación desde el Bridge. Deshabilita el servicio desde Ajustes cuando ya no se necesite.

## Qué se comparte

El proveedor solo acepta lectura del usuario shell con permiso de diagnóstico. No recibe órdenes de entrada, no tiene Internet, no persiste imágenes ni procesa eventos de accesibilidad. Usa [takeScreenshotOfWindow](https://developer.android.com/reference/android/accessibilityservice/AccessibilityService#takeScreenshotOfWindow(int,%20java.util.concurrent.Executor,%20android.accessibilityservice.AccessibilityService.TakeScreenshotCallback)) y devuelve un PNG acotado a 128 KiB. Reduce la resolución conservando la proporción. Las coordenadas de los gestos corresponden a la ventana original.

El Bridge comprueba el paquete, la actividad, el instalador, el conjunto de APK, la versión y el auxiliar. Los toques y deslizamientos pasan por una validación de ventana, región, foco y plazo. El texto sintético necesita un nombre de un solo uso y un editor enfocado. Toda entrada requiere confirmar el efecto en una imagen nueva. No hay vídeo continuo ni lectura del escritorio del teléfono.

## Diagnóstico

| Resultado | Acción segura |
| --- | --- |
| `ANDROID_API_34_REQUIRED` | Usa un dispositivo compatible autorizado. |
| `ANDROID_PROVIDER_MISSING`, `ANDROID_PROVIDER_UNVERIFIED`, `ANDROID_PROVIDER_CHANGED` | Comprueba la instalación y la huella del auxiliar generado localmente. No aceptes un APK distinto. |
| `ANDROID_PROVIDER_UNAVAILABLE`, `ANDROID_ACCESSIBILITY_DISABLED` | Comprueba el servicio de Luchtar QA y la autorización local. |
| `ANDROID_LOCKED`, `ANDROID_FOCUS`, `ANDROID_WINDOW`, `ANDROID_OVERLAY` | Espera a que el propietario vuelva a la ventana autorizada. No pulses sobre avisos del sistema. |
| `ANDROID_SECURE`, `ANDROID_SENSITIVE` | Detén la sesión. No retires protecciones ni intentes otra captura de esa superficie. |
| `ANDROID_SOURCE_MISMATCH`, `ANDROID_VERSION_CHANGED`, `ANDROID_APK_CHANGED`, `ANDROID_INSTALLATION_CHANGED` | Confirma qué compilación está autorizada antes de abrir otra sesión. |
| `ANDROID_RATE_LIMIT` | Espacia las observaciones. No repitas acciones. |
| `ANDROID_INPUT_DENIED`, `ANDROID_TEXT_UNAVAILABLE` | Revisa el permiso explícito del escenario y el nombre del texto aprobado. |
| `ANDROID_INPUT_UNCONFIRMED` | El efecto se desconoce. Detén la secuencia y reconcilia visualmente antes de decidir otra acción. |
