# Luchtar QA para ventanas Android

Este auxiliar independiente sirve para observar una aplicación ya instalada, incluida una entrega de Google Play. No modifica su APK, permisos ni datos. Desde cualquier chat autorizado usa [el contrato de Android instalado](../../local-bridge/README.md#probar-una-app-instalada-en-android). Flutter y Flame no requieren cambios en el juego.

## Preparar un dispositivo

Usa Android 14 (API 34) o posterior con el usuario principal, el teléfono inscrito en **Integraciones → ADB** o un único emulador. Necesitas el Bridge activo y acceso Browser habilitado para la cola. Para la primera instalación, el equipo necesita JDK, Android SDK 35 y Build Tools. El dispositivo debe ser de confianza.

1. En la TUI selecciona **QA Android → Instalar o verificar Luchtar QA**. Elige el destino solo con permiso del propietario. La operación utiliza el turno de Android y no graba la pantalla.
2. Si el paquete ya existe, se comprueba la huella frente al recibo local. Si falta, el Bridge compila el auxiliar desde el kit central verificado, lo firma localmente, valida el APK y lo instala sin reemplazo. Acepta el aviso de instalación si aparece. Una desconexión no confirma el resultado. Comprueba el estado antes de repetir.
3. Conserva la clave local y los recibos en `~/.local/state/luchtar/window-signing`. No se usa la clave de Google Play. Si la huella es desconocida o el dispositivo tiene una versión anterior, conserva la instalación y revisa la procedencia antes de actualizar.
4. En **Ajustes → Accesibilidad** habilita **Luchtar QA**. El servicio tiene acceso sensible a las ventanas. Si Android lo impide, detente. Deshabilita el servicio cuando ya no se necesite. Abre la app autorizada y pide al agente que guíe la prueba.

## Actualizar el auxiliar existente

Para compilar sin instalar usa `python3 -IB tools/android-window/build.py` en la raíz del kit. Con `--out "$PRIVATE/LuchtarQA.apk"` se firma un APK nuevo en un directorio privado fuera de Git y se informan el tamaño y el SHA-256.

Solo con permiso explícito del propietario, genera el APK desde la revisión verificada con la misma identidad local. Conserva el archivo privado como `<sha256>.apk` junto a su recibo de compilación en el directorio de firma. Confirma el paquete, la firma, la huella anterior y la nueva. La versión 1.3 añade únicamente `FOREGROUND_SERVICE` y `FOREGROUND_SERVICE_MEDIA_PROJECTION` para grabar con consentimiento. Requiere autorización explícita para esa actualización y un Bridge compatible. Para la operación de actualización usa un Job separado con un comando inocuo, el teléfono registrado y sin canal visual.

```json
{
  "android_qa": {
    "usb_id": "auto",
    "package": "dev.luchtar.window",
    "actions": {"installed": {
      "action": "update_helper", "previous": "<huella anterior>", "candidate": "<huella nueva>"
    }}
  }
}
```

El Bridge exige recibos locales para ambos APK, contrasta la instalación anterior y vuelve a comprobar los bytes al terminar. Android verifica la firma al reemplazar el auxiliar. El Bridge no desinstala el paquete ni concede permisos mediante ADB. Si el resultado es incierto, verifica el estado instalado antes de cualquier otro intento. Si Android desactivó el servicio, el propietario debe habilitarlo de nuevo.

## Qué se comparte

El proveedor solo acepta lectura del usuario shell con permiso de diagnóstico. No recibe órdenes de entrada, no tiene Internet, no persiste imágenes ni procesa eventos de accesibilidad. Usa [takeScreenshotOfWindow](https://developer.android.com/reference/android/accessibilityservice/AccessibilityService#takeScreenshotOfWindow(int,%20java.util.concurrent.Executor,%20android.accessibilityservice.AccessibilityService.TakeScreenshotCallback)) y devuelve un PNG acotado a 128 KiB. Reduce la resolución conservando la proporción.
El Bridge comprueba el paquete, la actividad, el instalador, el conjunto de APK, la versión y el auxiliar. La persona abre la app y realiza los pasos. El modo `observe` sigue usando la misma lectura puntual de `frame/<paquete>` que las versiones 1.1 y 1.2.

Para [grabar una sesión asistida](../../local-bridge/README.md#grabar-una-sesión-asistida), la versión 1.3 abre el diálogo de [MediaProjection](https://developer.android.com/media/grow/media-projection). Elige únicamente la app solicitada, nunca la pantalla completa. Si el sistema no ofrece esa opción, cancela. El servicio en primer plano graba sin audio en un descriptor temporal sin nombre. Solo el lector de shell vinculado a esa sesión recibe el MP4. El Bridge recoge los logs de la app en el equipo local. El auxiliar no pide acceso al micrófono, a Internet ni a logcat.

## Diagnóstico

| Resultado | Acción segura |
| --- | --- |
| `ANDROID_API_34_REQUIRED` | Usa un dispositivo compatible autorizado. |
| `ANDROID_PROVIDER_MISSING`, `ANDROID_PROVIDER_UNVERIFIED`, `ANDROID_PROVIDER_CHANGED` | Comprueba la instalación y la huella del auxiliar generado localmente. No aceptes un APK distinto. |
| `ANDROID_PROVIDER_UNAVAILABLE`, `ANDROID_ACCESSIBILITY_DISABLED` | Comprueba el servicio de Luchtar QA y la autorización local. |
| `ANDROID_LOCKED`, `ANDROID_FOCUS`, `ANDROID_WINDOW`, `ANDROID_OVERLAY` | Espera a que el propietario vuelva a la ventana autorizada. No pulses sobre avisos del sistema. |
| `ANDROID_SECURE`, `ANDROID_SENSITIVE` | Detén la sesión. No retires protecciones ni intentes otra captura de esa superficie. |
| `ANDROID_SOURCE_MISMATCH`, `ANDROID_VERSION_CHANGED`, `ANDROID_APK_CHANGED`, `ANDROID_INSTALLATION_CHANGED` | Confirma qué compilación está autorizada antes de abrir otra sesión. |
| `ANDROID_RATE_LIMIT` | Espacia las observaciones. |
| `ANDROID_RECORDER_REQUIRED`, `ANDROID_RECORD_UNAVAILABLE` | Comprueba la versión 1.3, la firma y el servicio de accesibilidad. |
| `ANDROID_CONSENT_DENIED`, `ANDROID_RECORD_TIMEOUT` | La sesión no empezó. No vuelvas a solicitar permiso sin coordinarlo con la persona. |
| `ANDROID_RECORD_INTERRUPTED`, `ANDROID_RECORD_INCOMPLETE` | Comprueba el foco, el desbloqueo, el permiso y la conexión durante todo el clip. |
| `ANDROID_RECORD_UID`, `ANDROID_LOG_INCOMPLETE`, `ANDROID_LOG_FORMAT` | Verifica la identidad de la app y el soporte de logcat. Nunca amplíes la lectura a otros paquetes. |
| `ANDROID_INPUT_DENIED` | Solicita solo imágenes. La persona maneja la app. |
