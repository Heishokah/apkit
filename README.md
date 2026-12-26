# apkit v0.25

**apkit** es una aplicación web local autocontenida que convierte proyectos web, documentos PDF y actividades Java en archivos **`.apk` de depuración firmados e instalables** directamente en tu equipo, sin depender de CI externo, Gradle ni AndroidX.

- **Backend:** Python (exclusivamente biblioteca estándar).
- **Frontend:** HTML, CSS y JavaScript planos (con vista previa local y paleta `#7D7DFF` / `#4D4D8F` en tema claro y oscuro).
- **Plantillas Android:** sin Gradle, sin AndroidX y sin `android.support.*` (`minSdk 21`, `targetSdk 34`).

---

## Motores disponibles

1. **HTML / Web (`.html`, `.htm`, `.zip`)**
   - Empaqueta un archivo HTML o un proyecto `.zip` (con `index.html` en la raíz o dentro de una única carpeta) en la plantilla `templates/webview-base/base.apk`.
   - Sirve los recursos desde el origen virtual `https://appassets.androidplatform.net/` con soporte para rutas relativas, `<video>` a pantalla completa, botón Atrás en Android 13+, selección de archivos y permisos configurables.
   - Mantiene `MIXED_CONTENT_NEVER_ALLOW` (los recursos externos deben usar `https://`).

2. **Java (`.java`)**
   - Compila un único archivo `.java` que extienda `android.app.Activity` usando `aapt2`, `javac -proc:none`, `d8` (vía `classes.jar`), `zipalign` y `apksigner`.
   - No incluye AndroidX ni `android.support.*`. Aplica el color de la barra de estado configurado, aunque el contraste de sus iconos debe ajustarlo el propio código Java.

3. **PDF (`.pdf`)**
   - Empaqueta el documento en la plantilla `templates/pdf-base/base.apk` con un visor nativo basado en `android.graphics.pdf.PdfRenderer`.
   - Dos modos: **Lector** (`reader`) y **Secciones** (`sections`), extrayendo marcadores en `assets/pdf_config.json` (si no hay marcadores legibles, muestra un índice de miniaturas).
   - Incluye zoom con pellizco, desplazamiento con inercia, diálogo *Ir a…* y modo oscuro sincronizado con el sistema (si se cambia manualmente dentro de la app, se guarda y respeta esa preferencia).

---

## Requisitos

- **Python 3.12+** (la limpieza usa `shutil.rmtree(..., onexc=...)`; solo biblioteca estándar, sin paquetes `pip`).
- **JDK 17** y **Build-Tools `34.0.0`** son la combinación de referencia. El servidor admite otras (JDK 8+); los generadores de plantillas exigen la de referencia salvo `--allow-other-versions`.
  - Herramientas: `java`, `javac`, `keytool`.
- **Android SDK** (`ANDROID_HOME` o `ANDROID_SDK_ROOT` definido):
  - `build-tools;34.0.0` (`aapt2`, `d8`, `zipalign`, `apksigner`). Las cuatro salen de **una sola carpeta**: la más alta `<= 34` que esté completa; si no hay, la completa más alta; si ninguna lo está, el `PATH` cuando tiene las cuatro. Nunca se completa una carpeta parcial con el `PATH`; el arranque indica qué falta.
  - `platforms;android-34` (o `android-33`; se requiere API 33+ y se prefiere hasta 34 para conservar el color de la barra de estado).
- **Apktool** (v3.x) en el `PATH` (necesario para los motores **HTML** y **PDF**).

Ejemplo de instalación con `sdkmanager`:

```bat
sdkmanager "build-tools;34.0.0" "platforms;android-34"
```

---

## Estructura del proyecto

```text
apkit/
├── backend/
│   ├── main.py              # Servidor HTTP, validación, compilación y firma
│   ├── java_source.py       # Análisis y saneamiento de archivos .java
│   ├── pdf_outline.py       # Extractor ligero de marcadores PDF
│   └── tests/
│       ├── test_backend.py  # Backend, release.py y reescritura de la plantilla
│       └── test_frontend.py # Lógica de index.html en Node (se omite sin Node)
├── frontend/
│   └── index.html           # Interfaz web en un solo archivo
├── templates/
│   ├── webview-base/        # Plantilla WebView y build_template.py
│   └── pdf-base/            # Plantilla PDF y build_template.py
├── release.py               # Empaqueta y verifica dist/apkit_v0.25.zip
├── data/                    # Generado en local (ignorado por Git: keystore y jobs)
├── .gitignore
└── README.md
```

---

## Preparación inicial

### 1. Compilar las plantillas base

`templates/webview-base/base.apk` y `templates/pdf-base/base.apk` se generan una vez, y de nuevo si cambia el código Java o el manifiesto. Cada generador usa `aapt2`, `d8` y `zipalign` de **una sola carpeta**, alinea con `zipalign -f -p 4`, comprueba que `resources.arsc` empiece en un múltiplo de 4 y solo entonces sustituye `base.apk`.

```powershell
python templates\webview-base\build_template.py
python templates\pdf-base\build_template.py
```

Antes de compilar imprimen las herramientas elegidas. Ejemplo (las rutas y el número de parche dependen de tu equipo):

```text
JDK: javac 17.0.12 (C:\Program Files\Java\jdk-17)
Build-Tools: 34.0.0 (C:\Users\tu-usuario\AppData\Local\Android\Sdk\build-tools\34.0.0)
```

Sin JDK 17 o sin Build-Tools `34.0.0` completa terminan con un error. `--allow-other-versions` permite continuar con otra combinación (nunca mezclando carpetas) y deja un `AVISO` en la consola.

### 2. Iniciar el servidor

```bat
python backend\main.py
```

Por defecto escucha en `0.0.0.0:8000`. Solo se admite **IPv4** (`127.0.0.1`, `0.0.0.0` o una IP IPv4); `::1` y `::` se rechazan.

- `python backend\main.py --local` escucha solo en `127.0.0.1`.
- `python backend\main.py --port 8765` cambia el puerto.
- Solo puede haber una instancia por carpeta `APKIT_DATA`.

Abre:

- En el PC: `http://127.0.0.1:8000`
- En el teléfono (misma red Wi-Fi): `http://<IP_LAN_DEL_PC>:8000`

La consola imprime ambos enlaces por separado. La IP de red local se elige de forma heurística (se descartan loopback, `169.254.x.x`, multicast y el adaptador «solo anfitrión» de VirtualBox, y se prefiere `192.168.x.x`, luego `10.x` y `172.16–31.x`). Con VPN o varios adaptadores puede no ser la correcta: fíjala con `APKIT_LAN_IP`. Si no hay ninguna utilizable, no se ofrece enlace para el teléfono.

Sin `APKIT_TOKEN`, cualquiera que alcance el puerto puede usar el servidor. Para usarlo solo en este equipo, emplea `--local`; para la red local, define `APKIT_TOKEN` y limita el puerto en el firewall. No lo expongas a Internet.

La interfaz no carga recursos externos (usa las fuentes del sistema), así que funciona sin conexión.

### 3. Verificar estado (`/api/health`)

Abre `http://127.0.0.1:8000/api/health` y comprueba que:

- `"ready": true` y `"missing": []`.
- `"engines"` devuelva `"html": true`, `"java": true` y `"pdf": true`.
- `"tools"` muestre únicamente booleanos (`true`/`false`), sin exponer rutas absolutas del equipo.

---

## Variables de entorno opcionales

| Variable | Por defecto | Descripción |
|---|---|---|
| `APKIT_HOST` | `0.0.0.0` | Interfaz de escucha del servidor |
| `APKIT_PORT` | `8000` | Puerto HTTP |
| `APKIT_LAN_IP` | *(automática)* | IPv4 que se anuncia para el teléfono cuando se escucha en `0.0.0.0` |
| `APKIT_DATA` | `data/` | Carpeta de trabajos temporales y keystore |
| `APKIT_TOKEN` | *(vacío)* | Token que exige la API (ver abajo) |
| `APKIT_MAX_UPLOAD` | `20971520` (20 MiB, también es el máximo) | Tamaño máximo de archivo subido |
| `APKIT_JOB_TTL` | `1800` (30 min) | Tiempo de vida de los APK terminados |
| `APKIT_MAX_BUILDS` | `2` | Compilaciones simultáneas |
| `APKIT_STEP_TIMEOUT` | `240` | Tiempo límite por comando externo (s) |
| `APKIT_KEYSTORE` | `data/debug.keystore` | Ruta al keystore de firma |
| `APKIT_KEY_ALIAS` | `androiddebugkey` | Alias de la clave |
| `APKIT_KEYSTORE_PASS` | `android` | Contraseña del keystore |
| `APKIT_KEY_PASS` | `android` | Contraseña de la clave |
| `APKIT_TEMPLATE` | `templates/webview-base/base.apk` | Ruta alternativa a la plantilla WebView |
| `APKIT_PDF_TEMPLATE` | `templates/pdf-base/base.apk` | Ruta alternativa a la plantilla PDF |

---

## Acceso con token

```bat
set APKIT_TOKEN=una-frase-larga-sin-espacios
python backend\main.py
```

La web muestra una barra para introducirlo; el servidor responde con una cookie `HttpOnly` (el token no se guarda en el navegador ni viaja en URLs). Usa al menos 16 caracteres ASCII, sin espacios, `;`, `,`, comillas ni `\`. En el teléfono, abre primero la web e introduce el token; después ya funcionan los enlaces de descarga.

> **Advertencia:** `apkit` usa HTTP sin TLS. El token, la cookie, tu código y los APK viajan **sin cifrar** por la red local. Úsalo solo en redes de confianza, o con `--local`.

---

## Límites y fronteras

| Qué | Límite | Alcance |
|---|---|---|
| Archivo subido (`MAX_UPLOAD`) | 20 MiB | Después de decodificar Base64 |
| Fuentes pendientes | 80 MiB reservados | Cuenta bytes reservados, **no** el pico de RAM de Python, que puede ser varias veces mayor mientras se lee una subida |
| Disco (`MAX_JOBS_DISK_BYTES`) | 1 GiB | Solo `JOBS_DIR` (`data/jobs`); no incluye temporales de Java/Apktool fuera de ella |
| Diagnóstico HTML/CSS | 1 MB por archivo, 8 MB en total | Si se supera, se avisa de que es parcial |
| Trabajos pendientes | 8 | En cola o compilando |
| Intentos de acceso | 5 fallos por IP y minuto; 1024 IP registradas | Con el registro lleno, las IP nuevas comparten 20 fallos por minuto; `127.0.0.1` queda fuera de ese cupo |

- `GET /api/status` (protegido) devuelve trabajos por estado, bytes pendientes y disco usado, sin rutas.
- Un trabajo correcto conserva solo el APK. Los intermedios de un trabajo **con error** se quedan hasta que caduca (`APKIT_JOB_TTL`), salvo que se detuviera por falta de disco.

---

## Comportamiento de las apps generadas

- **Barra de estado:** se usan iconos negros o blancos según cuál contraste más con el color. Android 5.0–5.1 (API 21–22) no admite iconos oscuros: en esas versiones, un color claro se **oscurece** hasta que los iconos blancos se lean, así que no coincidirá con el elegido ni con la vista previa.
- **Vídeo y audio incluidos en la app (WebView):** los archivos locales se sirven completos, sin peticiones HTTP `Range`. Avanzar, retroceder o reproducir archivos grandes puede fallar o ir lento, según la versión de Android System WebView.

---

## Solución de problemas

| Respuesta | Causa habitual | Qué hacer |
|---|---|---|
| `401` | Falta el token o caducó la sesión | Introdúcelo en la barra de acceso |
| `403` | `Origin` distinto del servidor | Abre la web desde la misma dirección a la que envía |
| `408` | La subida tardó más de 60 s | Acércate al router o sube un archivo menor |
| `411` / `415` | Cliente sin `Content-Length` o sin `Content-Type: application/json` | Corrige el cliente |
| `413` | El cuerpo o el archivo superan el límite | Reduce el proyecto |
| `429` | Demasiados intentos, subidas o trabajos | Espera y reintenta. Tras 5 fallos de acceso por IP hay que esperar un minuto |
| `503` | Demasiadas conexiones a la vez | Reintenta |
| `507` | `data/jobs` llegó a 1 GiB | Espera a que caduquen los trabajos |

- **Windows: el teléfono no conecta.** Permite `python.exe` en el Firewall (redes privadas), desactiva o pausa Cloudflare WARP y otras VPN, y comprueba que la Wi-Fi no aísla a los invitados.
- **`onBackPressed()` en Java:** en Android 13+ no se invoca, porque se compila con `enableOnBackInvokedCallback="true"`. Usa `getOnBackInvokedDispatcher()`.
- **`release.py` rechaza `webview-base/base.apk` («Discrepancia en assets/www/index.html»):** el APK se generó con una versión anterior de `build_template.py`. En Windows, ejecuta `python templates\webview-base\build_template.py` y vuelve a empaquetar.
- **Firma:** si borras `data/debug.keystore`, se crea otro y Android no actualizará las apps ya instaladas: desinstálalas primero.

---

## Empaquetar

```bat
python release.py
```

Crea `dist/apkit_v0.25.zip` solo si todas las verificaciones pasan; si fallan, conserva el ZIP válido anterior. Comprueba CRC, cabeceras, colisiones de nombres, que `resources.arsc` esté alineado en ambos `base.apk` y que las rutas sean exactamente las de `EXPECTED_FILES` (al añadir o quitar un archivo del proyecto hay que actualizar esa lista).

`python release.py --allow-unaligned` convierte solo el fallo de alineación en un aviso, para generar un ZIP de trabajo. No lo distribuyas.

No compartas `data/` (contiene el keystore y los trabajos). Si usas Git y el keystore llegó a añadirse, retíralo con `git rm --cached data/debug.keystore`. `release.py` no detecta un `base.apk` anterior al código Java: regenera las plantillas antes de empaquetar.

---

## Pruebas físicas pendientes

Nada de esta lista se da por verificado para v0.25.

**Windows 11** (PowerShell, desde la carpeta del proyecto)

```powershell
python templates\webview-base\build_template.py
python templates\pdf-base\build_template.py
$bt = "$env:ANDROID_HOME\build-tools\34.0.0"
foreach ($t in "webview-base", "pdf-base") {
    & "$bt\zipalign.exe" -c -v 4 "templates\$t\base.apk"
    if ($LASTEXITCODE) { throw "base.apk de $t sin alinear" }
}
python -c "import release, pathlib; [release.check_alignment(pathlib.Path('templates', t, 'base.apk').read_bytes()) or print(t, 'resources.arsc mod 4 = 0') for t in ('webview-base', 'pdf-base')]"
Get-FileHash templates\webview-base\base.apk, templates\pdf-base\base.apk -Algorithm SHA256
python -m unittest discover -s backend/tests -v
python release.py
```

- [ ] Los comandos anteriores terminan sin errores.
- [ ] Compilación real con los tres motores (HTML, Java, PDF).
- [ ] Teclado y lector de pantalla (NVDA) en el selector de formato y en la vista previa.

**Teléfono Android**
- [ ] PDF: doble toque, pellizco y desplazamiento.
- [ ] PDF: «Automático», «Invertir páginas» y «Papel original», también en una pantalla de 320 dp.
- [ ] Rotación conservando página, zoom y modo de color.
- [ ] Doble toque rápido en «Descargar APK»: una sola descarga.
- [ ] TalkBack: el selector de formato anuncia cada botón y cuál está pulsado.
- [ ] `onBackPressed()` / gesto Atrás.
- [ ] Acceso con token por LAN y descarga con cookie desde Chrome Android.
- [ ] Vídeo incluido en una app WebView: reproducir, avanzar y retroceder (sin soporte `Range`).
- [ ] Barra de estado con `#A0A0A0`, `#7D7DFF`, `#FFFF00` y, en API 21–22, con un color claro.

---

## Pruebas automatizadas

```bat
python -m unittest discover -s backend/tests -v
```

La suite cubre validación de manifiestos, colores, `apktool.yml`, orden de versiones y `.dex`, seguridad de archivos `.zip`, análisis Java, extracción de marcadores PDF, límites de cola/cabeceras HTTP, desconexiones, limpieza de trabajos con descargas activas, ocultación de rutas en `/api/health`, presupuestos de memoria, disco y logs, diagnóstico HTML, el límite de intentos de acceso, `release.py`, la reescritura, alineación y versiones de las plantillas y la lógica del frontend (con un DOM simulado, sin navegador).

---

## Seguridad y buenas prácticas

- **Límites de red:** los logs de compilación (`GET /api/builds/<id>`) conservan las rutas de las herramientas para facilitar la depuración en tu PC; usa `apkit` únicamente en redes de confianza.
