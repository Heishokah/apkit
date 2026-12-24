# apkit v0.25

**apkit** es una aplicación web local autocontenida que convierte proyectos web, archivos PDF y actividades Java en paquetes **`.apk` de depuración firmados e instalables**, compilados directamente en tu equipo sin depender de CI externo, Gradle ni AndroidX.

---

## Tabla de contenidos

- [Motores y características](#motores-y-características)
- [Requisitos y aplicaciones necesarias](#requisitos-y-aplicaciones-necesarias)
- [Estructura del proyecto](#estructura-del-proyecto)
- [Puesta en marcha](#puesta-en-marcha)
- [Seguridad, autenticación y red local](#seguridad-autenticación-y-red-local)
- [API HTTP y códigos de estado](#api-http-y-códigos-de-estado)
- [Límites y presupuestos operativos](#límites-y-presupuestos-operativos)
- [Limitaciones conocidas y decisiones de diseño](#limitaciones-conocidas-y-decisiones-de-diseño)
- [Empaquetado de release](#empaquetado-de-release)
- [Pruebas automatizadas](#pruebas-automatizadas)

---

## Motores y características

La interfaz web guía el proceso paso a paso mediante un selector accesible (`role="group"` con botones `aria-pressed`) para tres formatos de entrada:

### 1. HTML / Web (`.html` o `.zip`)
- Empaqueta una página HTML única o un proyecto web en `.zip` dentro de un **WebView** nativo (`templates/webview-base/base.apk`, `assets/www/index.html`).
- Permite personalizar el nombre de la aplicación, el nombre del paquete, el color de la barra de estado (valor por defecto `#4D4D8F`), los permisos (como `INTERNET`) y el icono PNG; si no se proporciona uno, el generador de plantillas crea el icono por defecto (`res/mipmap-nodpi/ic_launcher.png`).
- Soporta reproducción de vídeo en WebView mediante peticiones HTTP `Range` (avanzar y retroceder).
- Ejecuta un **diagnóstico estático de recursos externos** (con las mismas reglas en navegador y servidor) que revisa `https://` y URLs relativas al protocolo (`//servidor/`) en `src`, `poster`, `object[data]`, `srcset` (tolerando comas internas de CDN), `link[href]` descargables, `style` en línea y bloques `<style>` (`url(...)` y `@import`). Ignora comentarios HTML/CSS, bloques `<script>`, enlaces de navegación `<a href>` y relaciones `<link>` no descargables (`canonical`, `alternate`, `author`, `license`, `me`, `dns-prefetch`, `preconnect`).
- Avisa sobre contenido mixto, referencias locales rotas y ausencia del permiso `INTERNET` cuando hay recursos externos.

### 2. Java (`.java`)
- Compila actividades Java estándar directamente con `javac` y `d8` usando el `android.jar` del SDK, sin Gradle ni librerías externas.
- Detecta el paquete declarado y la clase principal (`MainActivity` o equivalente), ignorando comentarios y literales de cadena durante el análisis.
- Rechaza importaciones de `androidx` y bibliotecas heredadas `android.support`.

### 3. PDF (`.pdf`)
- Genera un lector offline nativo (`templates/pdf-base/base.apk`, almacenando el documento sin comprimir en `assets/document.pdf` junto con `assets/pdf_config.json`).
- Extrae marcadores e índice de navegación desde el PDF (`backend/pdf_outline.py`).
- Incluye gestos de doble toque, pellizco y desplazamiento, conservación de página/zoom/modo de color al rotar y tres modos de color: **Automático**, **Invertir páginas** y **Papel original**.

---

## Requisitos y aplicaciones necesarias

El servidor de Python no requiere instalar paquetes con `pip`, pero sí necesita un entorno local con el SDK de Android y un JDK configurados.

### Herramientas obligatorias

| Aplicación / componente | Versión | Uso |
|---|---|---|
| **Python** | **3.12 o superior** | Ejecución del backend, generadores de plantillas, pruebas y empaquetado (`release.py`). Solo usa la biblioteca estándar (requiere 3.12+ por `shutil.rmtree(..., onexc=...)`). |
| **JDK** (`java`, `javac`, `keytool`) | **JDK 17** *(referencia)* / **8+** *(servidor)* | Compilación de código Java y gestión/firma del keystore local. Los generadores de plantillas exigen JDK 17 salvo pasar `--allow-other-versions`. |
| **Android SDK Build-Tools** | **`34.0.0`** | Provee `aapt2`, `d8`, `zipalign` y `apksigner`. |
| **Android SDK Platform** | **`platforms;android-34`** | Provee `android.jar` para compilar contra la API 34 (`MIN_SDK = 21`, `TARGET_SDK = 34`). |
| **Apktool** | Disponible en el sistema / `PATH` | Desempaquetado, parcheo de manifiesto (`apktool.yml`) y reconstrucción de los APK en el flujo del backend. |

### Herramientas opcionales

| Aplicación | Uso |
|---|---|
| **Node.js** | Solo necesario para ejecutar las pruebas automatizadas del frontend (`backend/tests/test_frontend.py`) y validar la sintaxis JavaScript. No se requiere para usar apkit. |

### Instalación de componentes del Android SDK

Con `sdkmanager` (parte de Android Command-line Tools o incluido con Android Studio):

```powershell
sdkmanager "build-tools;34.0.0" "platforms;android-34"
```

### Variables de entorno relevantes

| Variable | Obligatoria | Descripción |
|---|---|---|
| `ANDROID_HOME` o `ANDROID_SDK_ROOT` | Sí | Ruta raíz del Android SDK (donde están `build-tools/` y `platforms/`). |
| `JAVA_HOME` | Recomendada | Ruta del JDK. Si está definida, tiene prioridad sobre el `PATH`. |
| `APKIT_TOKEN` | No | Token de acceso para proteger el uso del servidor (especialmente en red local). |
| `APKIT_JOB_TTL` | No | Tiempo de conservación de los trabajos compilados antes de la limpieza automática. |
| `APKIT_PDF_TEMPLATE` | No | Ruta alternativa a la plantilla PDF (por defecto `templates/pdf-base/base.apk`). |
| `APKIT_DATA` | No | Directorio alternativo para datos locales, trabajos y keystore (por defecto `data/`). |

### Regla de selección de Build-Tools

- **En el servidor:** las cuatro herramientas (`aapt2`, `d8`, `zipalign`, `apksigner`) salen siempre de **una sola carpeta completa**. Se elige la versión más alta `<= 34` que esté completa; si no existe, la completa más alta disponible; si ninguna carpeta lo está, se recurre al `PATH` únicamente cuando contiene las cuatro. Nunca se completa una carpeta parcial mezclándola con el `PATH`.
- **En los generadores de plantillas (`build_template.py`):** se exige **JDK 17** y **`build-tools;34.0.0` completa** (`aapt2`, `d8`, `zipalign`). Para usar otra combinación (sin mezclar carpetas), es obligatorio añadir `--allow-other-versions`.

---

## Estructura del proyecto

```text
apkit/
├── backend/
│   ├── __init__.py
│   ├── java_source.py           # Análisis de fuentes Java (paquete, clase principal, validaciones)
│   ├── main.py                  # Servidor HTTP local, cola de trabajos, validación y compilación
│   ├── pdf_outline.py           # Extracción de marcadores e índice desde PDF
│   └── tests/
│       ├── __init__.py
│       ├── test_backend.py      # Pruebas de backend, seguridad, presupuestos, alineación y release
│       └── test_frontend.py     # Pruebas de lógica frontend (Node.js) y marcado accesible
├── frontend/
│   └── index.html               # Interfaz web autocontenida (HTML, CSS y JS)
├── templates/
│   ├── webview-base/
│   │   ├── base.apk             # Plantilla base alineada para HTML/Web y Java
│   │   ├── build_template.py    # Generador de la plantilla WebView
│   │   └── src/                 # AndroidManifest.xml, MainActivity.java, assets y res
│   └── pdf-base/
│       ├── base.apk             # Plantilla base alineada para PDF
│       ├── build_template.py    # Generador de la plantilla PDF
│       └── src/                 # AndroidManifest.xml, PdfActivity.java, assets y res
├── release.py                   # Empaquetado y autoverificación de dist/apkit_v0.25.zip
├── requirements.txt             # Sin dependencias externas (solo biblioteca estándar)
├── .gitignore
├── README.md
├── data/                        # Generado en ejecución e ignorado por Git (debug.keystore y jobs)
└── dist/                        # Generado por release.py (apkit_v0.25.zip)
```

---

## Puesta en marcha

### 1. Compilar las plantillas base (opcional si ya existen `base.apk` actualizados)

Las plantillas `templates/webview-base/base.apk` y `templates/pdf-base/base.apk` solo deben regenerarse cuando cambie el código Java, el manifiesto o los recursos dentro de `templates/`. Cada script alinea con `zipalign -f -p 4`, comprueba que `resources.arsc` empiece en un múltiplo de 4 y solo entonces reemplaza el archivo final:

```powershell
python templates\webview-base\build_template.py
python templates\pdf-base\build_template.py
```

Antes de compilar, imprimen el toolchain exacto seleccionado. Por ejemplo:

```text
JDK: javac 17.0.12 (C:\Program Files\Java\jdk-17)
Build-Tools: 34.0.0 (C:\Users\usuario\AppData\Local\Android\Sdk\build-tools\34.0.0)
```

Para permitir otra versión de JDK o Build-Tools (manteniendo siempre las herramientas de una misma carpeta):

```powershell
python templates\webview-base\build_template.py --allow-other-versions
python templates\pdf-base\build_template.py --allow-other-versions
```

### 2. Iniciar el servidor

Desde la raíz del proyecto:

```powershell
python backend/main.py
```

Abre en tu navegador la dirección local indicada por la consola y consulta `/api/health` si quieres comprobar qué motores y componentes detectó el entorno (sin exponer rutas internas del sistema).

---

## Seguridad, autenticación y red local

- **Control de acceso por token:** si se define `APKIT_TOKEN`, la interfaz solicita el token mediante `POST /api/auth` y emite una cookie de sesión **`HttpOnly`** con validación de `Origin` (también en `POST /api/logout`).
- **Descargas seguras:** el token nunca se añade a la URL de descarga. Cada botón (principal e historial) envía primero un `HEAD` para comprobar validez y disponibilidad; después dispara la descarga mediante un enlace nativo con la cookie de sesión y protege contra dobles toques durante **1500 ms** por ID de trabajo.
- **Límite contra fuerza bruta:** se permiten hasta **5 fallos por IP cada 60 segundos**; los inicios de sesión válidos no consumen cupo. El mapa registra hasta **1024 IPs** simultáneas, reserva un hueco propio para `127.0.0.1` y deriva los fallos de IPs nuevas adicionales a un depósito compartido acotado a **20 fallos/minuto**.
- **Privacidad en respuestas de diagnóstico:** tanto `/api/health` como `/api/status` omiten rutas absolutas del disco, y los logs enmascaran contraseñas de firma.
- **Keystore local:** `data/` contiene `debug.keystore` y los artefactos compilados. **No compartas ni subas `data/` a repositorios públicos.** Si en algún momento se añadió al índice de Git, retíralo con:

```powershell
git rm --cached data/debug.keystore
```

---

## API HTTP y códigos de estado

### Rutas principales

| Método y ruta | Acceso | Función |
|---|---|---|
| `GET /api/health` | Público | Estado de los motores y disponibilidad de herramientas (sin rutas locales). |
| `GET /api/status` | Protegido | Cantidad de trabajos por estado, bytes pendientes y espacio ocupado en `data/jobs`. |
| `POST /api/auth` | Público (valida `Origin`) | Inicia sesión con `{ "token": "..." }` y establece la cookie `HttpOnly`. |
| `POST /api/logout` | Valida `Origin` | Cierra la sesión actual. |
| `POST /api/validate` | Protegido | Valida opciones y proyecto; devuelve errores bloqueantes y advertencias. |
| `POST /api/builds` | Protegido | Encola una compilación y devuelve `202` con el ID del trabajo. |
| `GET /api/builds/<id>` | Protegido | Consulta el estado y resultado del trabajo. |
| `HEAD` / `GET /api/builds/<id>/download` | Protegido | Verifica disponibilidad o descarga el `.apk` generado. |

### Códigos HTTP relevantes

| Código | Significado | Acción sugerida |
|---|---|---|
| `400` / `401` / `403` | Petición/JSON inválido, sin sesión o cabecera `Origin` no permitida | Corrige los datos enviados o vuelve a autenticarte. |
| `404` / `410` | Trabajo inexistente o APK ya expirado/eliminado | Vuelve a compilar el proyecto. |
| `408` | La subida tardó más de **60 s** | Reduce el tamaño del proyecto o mejora la conexión local. |
| `409` | El trabajo aún no está listo para descargarse | Espera a que termine la compilación. |
| `411` / `415` | Falta `Content-Length` o `Content-Type: application/json` | Ajusta las cabeceras del cliente. |
| `413` | El cuerpo o el archivo superan el tamaño permitido | Reduce el peso del proyecto o de los assets. |
| `429` | Límite de intentos de acceso, subidas o trabajos alcanzado | Espera (tras 5 fallos de acceso por IP, espera 60 s) y reintenta. |
| `503` | Demasiadas conexiones simultáneas | Reintenta en unos instantes. |
| `507` | `data/jobs` alcanzó el tope de **1 GiB** | Espera a que caduquen trabajos antiguos. |

---

## Límites y presupuestos operativos

| Recurso | Límite | Alcance / comportamiento |
|---|---|---|
| Tiempo de lectura de subida | **60 s** | Devuelve `408` si la carga no progresa dentro de la ventana. |
| Bytes pendientes en cola | **80 MiB** | Limita la suma de fuentes en espera para proteger la memoria. |
| Disco (`data/jobs`) | **1 GiB** | Contabiliza solo `data/jobs`; no incluye temporales de Java o Apktool fuera de esa carpeta. |
| Trabajos pendientes | **8** | Máximo en cola o compilándose simultáneamente. |
| Diagnóstico HTML/CSS | **1 MB** por archivo / **8 MB** en total | Al superarse o encontrar contenido binario no decodificable, informa diagnóstico parcial. |
| Intentos de acceso fallidos | **5 / IP / 60 s** | Tope de **1024 IPs** registradas + cupo compartido de **20 fallos / 60 s** para desbordamiento (`127.0.0.1` excluida). |
| Antirrebote de descarga | **1500 ms** | Por ID de trabajo, evita descargas duplicadas por toques seguidos. |

Los trabajos completados con éxito conservan únicamente el `.apk` final. Los intermedios de un trabajo **con error** se mantienen hasta su expiración (`APKIT_JOB_TTL`), salvo que se haya detenido por falta de espacio en disco.

---

## Limitaciones conocidas y decisiones de diseño

- **Solo firma de depuración (debug):** los APK se firman con el keystore local de depuración (`data/debug.keystore`). Están pensados para instalación directa y pruebas, no como paquetes de producción para tiendas oficiales.
- **Sin Gradle, AndroidX ni bibliotecas externas:** el motor Java solo compila código compatible con el SDK estándar (`android.jar`). Los proyectos que importen `androidx` o `android.support` son rechazados.
- **API objetivo fija en 34 (`MIN_SDK = 21`, `TARGET_SDK = 34`):** apunta a Android 5.0+ con `targetSdkVersion 34` de forma intencional porque en target 35+ Android ignora el color personalizado de la barra de estado.
- **Ejecución local e IPv4:** pensado como servidor local/LAN sobre IPv4; no incluye TLS/HTTPS nativo ni está diseñado para exponerse directamente a internet público sin un proxy inverso adecuado.
- **Advertencia de `INTERNET` no bloqueante:** si un proyecto HTML/Web contiene referencias `https://` o `//servidor/` con el permiso `INTERNET` desmarcado, apkit muestra un aviso pero **permite compilar igualmente** (los recursos remotos no se cargarán dentro de la app).
- **Falso positivo menor en cadenas CSS:** una cadena literal dentro de CSS que contenga texto como `content: "url(https://...)"` puede activar el aviso preventivo de `INTERNET`, porque el parser conserva el interior de las comillas para evitar que `/*` dentro de una cadena abra un comentario falso.
- **Efecto de ráfagas en el depósito de desbordamiento:** si se saturan las 1024 IPs registradas por intentos fallidos en menos de 60 segundos, las IPs externas nuevas comparten 20 fallos/minuto y pueden recibir `429` temporalmente hasta que expire la ventana. El acceso local desde `127.0.0.1` conserva su cupo independiente.
- **Sin recompilación automática de plantillas en `release.py`:** el empaquetador comprueba estructura, CRC y alineación de los `base.apk`, pero no detecta si son anteriores a cambios en los fuentes Java/XML de `templates/`; vuelve a ejecutar `build_template.py` antes de empaquetar cuando modifiques una plantilla.
- **Requisitos de alineación para Android 11+:** ambos `base.apk` deben mantener `resources.arsc` sin comprimir (`ZIP_STORED`) y alineado a 4 bytes. El backend también aplica `zipalign` antes de firmar el APK final.

---

## Empaquetado de release

Para generar el archivo distribuible `dist/apkit_v0.25.zip`:

```powershell
python release.py
```

El script crea un archivo temporal, valida integridad CRC, cabeceras locales y centrales, colisiones de nombres (incluidas mayúsculas/minúsculas), exclusión de `data/`, keystores y cachés, alineación de 4 bytes de `resources.arsc` en ambos `base.apk` e inventario exacto de **27 archivos** (`EXPECTED_FILES`). Solo sustituye el ZIP anterior si todas las verificaciones pasan; si se añade o elimina algún archivo del proyecto, hay que actualizar `EXPECTED_FILES` en `release.py`.

Para generar un paquete de trabajo omitiendo únicamente el bloqueo de alineación (no apto para distribución):

```powershell
python release.py --allow-unaligned
```

---

## Pruebas automatizadas

Para ejecutar la suite completa desde la raíz del proyecto:

```powershell
python -m unittest discover -s backend/tests -v
```

La suite valida manifiestos, colores, `apktool.yml`, orden de versiones y `.dex`, seguridad de archivos `.zip`, análisis Java, extracción de marcadores PDF, límites HTTP y de cola, desconexiones, limpieza con descargas activas, ocultación de rutas en `/api/health`, presupuestos de memoria/disco/logs, diagnóstico HTML/CSS, límites de intentos de acceso, `release.py`, reescritura/alineación/selección de herramientas de las plantillas, marcado accesible del selector y lógica del frontend.

Notas de entorno al ejecutar las pruebas:
- Si **Node.js** no está instalado, las pruebas de lógica frontend (`FrontendTests`, basadas en un DOM simulado) se omiten automáticamente; el test de marcado accesible (`FormatGroupMarkupTests`) sí se ejecuta con Python.
- En entornos sin permisos para crear enlaces simbólicos o con sistemas de archivos que no distinguen mayúsculas/minúsculas, se omiten las pruebas que dependen de esas capacidades del sistema operativo.