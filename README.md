# apkit

Convierte un proyecto web, un PDF o una `Activity` en Java en un **APK de depuración firmado**, desde tu navegador y en tu propio equipo. Sin CI externo, Gradle ni AndroidX.

**Versión 0.25** · Backend en Python (solo biblioteca estándar) · Interfaz en HTML, CSS y JavaScript sin dependencias

## Índice

- [Qué puedes compilar](#qué-puedes-compilar)
- [Características](#características)
- [Requisitos](#requisitos)
- [Inicio rápido](#inicio-rápido)
- [Configuración](#configuración)
- [Seguridad y red](#seguridad-y-red)
- [Cómo funciona](#cómo-funciona)
- [Las apps generadas y sus limitaciones](#las-apps-generadas-y-sus-limitaciones)
- [Solución de problemas](#solución-de-problemas)
- [Desarrollo](#desarrollo)

## Qué puedes compilar

| Motor | Entrada | Resultado |
|---|---|---|
| HTML / Web | `.html`, `.htm`, `.zip` | App con WebView que sirve tus archivos desde `https://appassets.androidplatform.net/` |
| Java | Un único `.java` | Tu propia `Activity`, compilada con las herramientas del SDK |
| PDF | `.pdf` | Lector sin conexión basado en `PdfRenderer` |

En un `.zip`, `index.html` debe estar en la raíz o dentro de una única carpeta. El archivo Java debe estar en UTF-8, tener una clase `public` que extienda `Activity` (u otra subclase del SDK, como `ListActivity`) y no usar `androidx` ni `android.support`.

## Características

- Nombre, paquete, versión, orientación, icono y color de la barra de estado configurables.
- Vista previa de icono, pantalla de inicio y app.
- Permisos opcionales: `INTERNET`, `READ_MEDIA_IMAGES`, `CAMERA`, `ACCESS_FINE_LOCATION` y `RECORD_AUDIO`.
- Aviso informativo cuando tu HTML o CSS carga recursos externos y necesitará `INTERNET`. No bloquea la compilación.
- **Lector PDF:** modos Lector y Secciones (marcadores o miniaturas), zoom con pellizco, «Ir a…», recuerdo de la página y modos de color «Automático», «Invertir páginas» y «Papel original».
- **WebView:** JavaScript y almacenamiento DOM, vídeo a pantalla completa, selección de archivos y botón Atrás.
- Interfaz sin recursos externos: funciona sin conexión.
- Límites de memoria, disco, concurrencia e intentos de acceso.
- Pruebas automatizadas de backend y frontend.

## Requisitos

| Componente | Detalle |
|---|---|
| Python | 3.12 o superior. No requiere paquetes `pip` |
| JDK | 17 es la referencia (`java`, `javac`, `keytool`) |
| Android SDK | Build-Tools `34.0.0` (`aapt2`, `d8`, `zipalign`, `apksigner`) |
| Plataforma Android | API 33 o 34, necesaria para el motor Java y para recompilar plantillas |
| Apktool | En el `PATH`; necesario para los motores HTML y PDF |
| Node.js | Opcional, para las pruebas de frontend |

```powershell
sdkmanager "build-tools;34.0.0" "platforms;android-34"
```

**Cómo se buscan las herramientas**

- El SDK se toma de `ANDROID_HOME` o `ANDROID_SDK_ROOT`.
- `java`, `javac` y `keytool` se buscan primero en `JAVA_HOME` y después en el `PATH`.
- Las cuatro herramientas de Build-Tools salen de una sola carpeta: la más alta `<= 34` que esté completa o, si no hay, la más alta completa. Si ninguna lo está, se usa el `PATH` cuando contiene las cuatro.

Al arrancar, el servidor indica qué carpeta usa y qué falta.

## Inicio rápido

```powershell
git clone https://github.com/Heishokah/apkit.git
cd apkit
python backend/main.py
```

La consola muestra dos direcciones:

- `http://127.0.0.1:8000` para este equipo.
- `http://<IP_LAN>:8000` para un teléfono en la misma red.

Para usarlo **solo en este equipo**:

```powershell
python backend/main.py --local
```

Para cambiar el puerto, añade `--port 8765`.

En Linux o macOS los comandos son los mismos (usa `python3` si corresponde). Las instrucciones se han pensado principalmente para Windows.

### Comprobar el entorno

Abre `http://127.0.0.1:8000/api/health`. En `engines` verás qué motores están disponibles y en `missing_by_engine`, qué falta para cada uno. Los campos `ready` y `missing` se refieren solo al motor HTML.

## Configuración

| Variable | Por defecto | Efecto |
|---|---|---|
| `APKIT_HOST` | `0.0.0.0` | Dirección IPv4 de escucha (`--local` tiene prioridad) |
| `APKIT_PORT` | `8000` | Puerto HTTP (`--port` tiene prioridad) |
| `APKIT_LAN_IP` | automática | IPv4 que se anuncia para el teléfono al escuchar en `0.0.0.0` |
| `APKIT_TOKEN` | vacío | Token de acceso a la API |
| `APKIT_DATA` | `data/` | Carpeta de trabajos y keystore |
| `APKIT_MAX_UPLOAD` | `20971520` | Tamaño máximo por archivo, en bytes (20 MiB es el tope) |
| `APKIT_JOB_TTL` | `1800` | Segundos que se conserva un trabajo terminado |
| `APKIT_MAX_BUILDS` | `2` | Compilaciones simultáneas (1 a 16) |
| `APKIT_STEP_TIMEOUT` | `240` | Segundos máximos por comando externo |
| `APKIT_KEYSTORE` | `data/debug.keystore` | Keystore de firma |
| `APKIT_KEY_ALIAS` | `androiddebugkey` | Alias de la clave |
| `APKIT_KEYSTORE_PASS` | `android` | Contraseña del keystore |
| `APKIT_KEY_PASS` | `android` | Contraseña de la clave |
| `APKIT_TEMPLATE` | `templates/webview-base/base.apk` | Plantilla WebView alternativa |
| `APKIT_PDF_TEMPLATE` | `templates/pdf-base/base.apk` | Plantilla PDF alternativa |
| `ANDROID_HOME`, `ANDROID_SDK_ROOT` | sin definir | Ubicación del Android SDK |
| `JAVA_HOME` | sin definir | Ubicación del JDK |

## Seguridad y red

> **apkit no está pensado para exponerse a Internet.** Usa HTTP sin TLS: el token, la cookie, tu código y los APK viajan sin cifrar.

- **Un solo equipo:** usa `--local`.
- **Red local:** define `APKIT_TOKEN`, limita el puerto en el firewall y úsalo solo en redes de confianza. Sin token, cualquiera que alcance el puerto puede usar el servidor.

```powershell
$env:APKIT_TOKEN = "cambia-esto-por-una-frase-larga"
python backend/main.py
```

En Linux o macOS: `APKIT_TOKEN="..." python3 backend/main.py`.

El token debe tener al menos 16 caracteres ASCII, sin espacios, comillas, `,`, `;` ni `\`. La interfaz lo cambia por una cookie `HttpOnly`; no aparece en las URL. En el teléfono, introdúcelo en la web antes de descargar.

### IP de la red local

Solo se admite IPv4. La IP se elige por heurística: se prefiere `192.168.x.x`, después `10.x.x.x` y `172.16–31.x.x`, y se descartan direcciones no utilizables y `192.168.56.1` (VirtualBox). Con VPN o varios adaptadores puede equivocarse:

```powershell
$env:APKIT_LAN_IP = "192.168.1.50"
```

## Cómo funciona

Los motores HTML y PDF parten de un APK precompilado (`base.apk`): apkit lo abre con Apktool, inserta tu contenido y tus ajustes, lo reconstruye, lo alinea y lo firma. El motor Java compila tu archivo con `aapt2`, `javac`, `d8`, `zipalign` y `apksigner`.

Los APK se firman con una clave de depuración que se crea en `data/`. Sirven para instalar y probar, no para publicar en una tienda.

```text
apkit/
├── backend/
│   ├── main.py              # Servidor, validación, compilación y firma
│   ├── java_source.py       # Análisis de archivos .java
│   ├── pdf_outline.py       # Lectura de marcadores PDF
│   ├── __init__.py
│   └── tests/
├── frontend/
│   └── index.html           # Interfaz web completa
├── templates/
│   ├── webview-base/        # base.apk, fuentes y build_template.py
│   └── pdf-base/            # base.apk, fuentes y build_template.py
├── release.py               # Empaquetado verificado
├── requirements.txt         # Sin dependencias externas
├── .gitattributes
├── .gitignore
└── README.md
```

### API

| Método y ruta | Uso |
|---|---|
| `GET /` | Interfaz web |
| `GET /api/health` | Estado de motores y herramientas |
| `GET /api/status` | Trabajos, bytes pendientes y disco usado (protegida) |
| `POST /api/auth`, `POST /api/logout` | Iniciar y cerrar sesión |
| `POST /api/validate` | Validar sin compilar (protegida) |
| `POST /api/builds` | Crear una compilación (protegida) |
| `GET /api/builds/<id>` | Estado y logs (protegida) |
| `GET`, `HEAD /api/builds/<id>/download` | Descargar el APK (protegida) |

«Protegida» significa que exige sesión cuando hay `APKIT_TOKEN`. Las peticiones `POST` usan `application/json`.

### Límites

| Recurso | Límite |
|---|---|
| Archivo subido | 20 MiB |
| Fuentes pendientes | 80 MiB reservados |
| Trabajos en cola o compilando | 8 |
| Disco para trabajos | 1 GiB |
| Intentos de acceso fallidos | 5 por IP y minuto |

El límite de fuentes pendientes no equivale al consumo máximo de memoria, que puede ser mayor durante una subida.

## Las apps generadas y sus limitaciones

- **Versiones de Android:** `minSdk 21` (Android 5.0) y `targetSdk 34`.
- **Barra de estado:** en HTML y PDF, los iconos son negros o blancos según el mayor contraste WCAG. Android 5.0–5.1 no admite iconos oscuros, así que un color claro se **oscurece** y no coincidirá con el elegido.
- **Java:** se aplica el color de la barra, pero el contraste de sus iconos depende de tu código. En Android 13+ no se invoca `onBackPressed()`; usa `getOnBackInvokedDispatcher()`.
- **Vídeo y audio locales (WebView):** no hay soporte HTTP `Range`/`206`. Avanzar, retroceder o reproducir archivos grandes puede fallar o ir lento.
- **Descargas (WebView):** la app no gestiona descargas; los enlaces `<a download>` a archivos locales no funcionan.
- **Recursos `http://` (WebView):** el contenido mixto está bloqueado. Usa `https://`.
- **Marcadores PDF:** si están comprimidos o cifrados no se leen, y la app muestra miniaturas.
- **PDF con contraseña:** el lector no puede abrirlos.

## Solución de problemas

| Síntoma | Causa habitual | Solución |
|---|---|---|
| Falta una herramienta | SDK, JDK o Apktool sin detectar | Revisa `/api/health` y las variables de entorno |
| El teléfono no conecta | Firewall, VPN, IP errónea o red aislada | Permite Python en redes privadas, pausa la VPN o usa `APKIT_LAN_IP` |
| `400` | Datos o archivo no válidos | Lee el mensaje de error |
| `401` | Falta el token o la sesión | Introduce el token |
| `403` | El origen no coincide | Abre la web con la misma dirección a la que envía |
| `404` / `410` | Trabajo caducado o APK borrado | Vuelve a compilar |
| `408` | La subida tardó demasiado | Mejora la conexión o reduce el archivo |
| `409` | El APK aún no está listo | Espera a que termine |
| `413` | Archivo o solicitud demasiado grandes | Reduce el proyecto |
| `429` | Demasiados intentos, subidas o trabajos | Espera y reintenta |
| `503` | Demasiadas conexiones | Reintenta |
| `507` | Sin espacio para trabajos | Espera a que caduquen |
| Android no actualiza la app | Cambió la clave de firma | Desinstala la versión anterior |

No compartas la carpeta `data/`: contiene tu keystore.

## Desarrollo

### Recompilar las plantillas

Solo es necesario si cambias sus fuentes, recursos o manifiestos:

```powershell
python templates/webview-base/build_template.py
python templates/pdf-base/build_template.py
```

Exigen JDK 17 y Build-Tools `34.0.0`; `--allow-other-versions` permite otra combinación.

### Pruebas

```powershell
python -m unittest discover -s backend/tests -v
```

Las pruebas que necesitan Node.js o un JDK se omiten si no están disponibles.

### Empaquetar

```powershell
python release.py
```

Genera `dist/apkit_v0.25.zip` tras verificar integridad, inventario y alineación. No detecta plantillas desactualizadas: recompílalas antes si cambiaste Java. `--allow-unaligned` es solo para paquetes de trabajo que no vayas a distribuir.

## Licencia y seguridad

Distribuido bajo la licencia [MIT](LICENSE.md). Para reportar vulnerabilidades, consulta [SECURITY.md](SECURITY.md).