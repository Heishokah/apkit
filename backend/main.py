"""apkit: conversión a APK con la biblioteca estándar. Uso: python backend/main.py"""
from __future__ import annotations

import base64, hashlib, hmac, io, json, math, os, posixpath, re, shutil, signal, socket, subprocess, threading, time, uuid, zipfile, zlib
import struct, sys
from collections import deque
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parent))
from java_source import JAVA_KEYWORDS, analyze as analyze_java, with_package  # noqa: E402
from pdf_outline import extract_bookmarks  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend" / "index.html"
DATA = Path(os.environ.get("APKIT_DATA") or ROOT / "data").resolve()
JOBS_DIR = DATA / "jobs"
DEFAULT_KEYSTORE = DATA / "debug.keystore"
# resolve(): las herramientas se ejecutan con cwd en la carpeta del trabajo.
KEYSTORE = Path(os.environ.get("APKIT_KEYSTORE") or DEFAULT_KEYSTORE).resolve()
KEY_ALIAS = os.environ.get("APKIT_KEY_ALIAS") or "androiddebugkey"
KEYSTORE_PASS = os.environ.get("APKIT_KEYSTORE_PASS") or "android"
KEY_PASS = os.environ.get("APKIT_KEY_PASS") or "android"
TEMPLATE_APK = Path(os.environ.get("APKIT_TEMPLATE") or ROOT / "templates/webview-base/base.apk").resolve()
PDF_TEMPLATE_APK = Path(os.environ.get("APKIT_PDF_TEMPLATE") or ROOT / "templates/pdf-base/base.apk").resolve()
MIN_SDK, TARGET_SDK = 21, 34
DEFAULT_STATUS_COLOR = "#4D4D8F"
VERSION = "0.25"


def _env_int(name, default, minimum, maximum):
    raw = os.environ.get(name) or str(default)
    if not re.fullmatch(r"[0-9]{1,10}", raw) or not minimum <= int(raw) <= maximum:
        raise SystemExit(f"{name} debe ser un entero entre {minimum} y {maximum}.")
    return int(raw)


MAX_UPLOAD = _env_int("APKIT_MAX_UPLOAD", 20 * 1024 * 1024, 1024, 20 * 1024 * 1024)
JOB_TTL = _env_int("APKIT_JOB_TTL", 1800, 1, 604800)
STEP_TIMEOUT = _env_int("APKIT_STEP_TIMEOUT", 240, 10, 3600)
HOST = os.environ.get("APKIT_HOST") or "0.0.0.0"
PORT = _env_int("APKIT_PORT", 8000, 1, 65535)
BUILD_SLOTS = threading.Semaphore(_env_int("APKIT_MAX_BUILDS", 2, 1, 16))
MAX_PENDING_BUILDS = 8
LOCK = threading.Lock()
ACCESS_TOKEN = os.environ.get("APKIT_TOKEN", "").strip()
MAX_REQUEST_BODY_BYTES = 4 * math.ceil(MAX_UPLOAD / 3) + 2 * 1024 * 1024  # margen: icono y metadatos
MAX_AUTH_BODY_BYTES = 4096
MAX_HTTP_CONNECTIONS = 16
MAX_ACTIVE_UPLOADS = 4
UPLOAD_SLOTS = threading.Semaphore(MAX_ACTIVE_UPLOADS)
AUTH_WINDOW, AUTH_MAX_FAILURES = 60, 5
AUTH_FAILURES = {}
AUTH_MAX_TRACKED = 1024
AUTH_OVERFLOW = []  # fallos de IPs que ya no caben en AUTH_FAILURES (cupo compartido)
AUTH_OVERFLOW_MAX = 20
LOCAL_IP = "127.0.0.1"
UPLOAD_READ_TIMEOUT = 60
MAX_PENDING_SOURCE_BYTES = 80 * 1024 * 1024
PENDING_BYTES = 0  # protegido por LOCK
MAX_JOBS_DISK_BYTES = 1024 * 1024 * 1024
DISK_CHECK_SECONDS = 2.0
ADMIT_LOCK = threading.Lock()  # serializa "medir disco y escribir el fuente"
DISK_LOCK = threading.Lock()  # un solo trabajo detenido por exceso de disco a la vez
MAX_LOG_LINES, MAX_LOG_BYTES, MAX_LOG_LINE_CHARS = 2000, 1_000_000, 4096
LOG_MARKER = "[...] (logs anteriores truncados)"
CONTROL_RE = re.compile(r"[\x00-\x08\x0a-\x1f\x7f-\x9f\u2028\u2029]+")
LARGE_FILE_BYTES = 5 * 1024 * 1024
STR_FIELDS = ("kind", "filename", "code", "file_b64", "package_name", "version", "app_name",
              "orientation", "status_bar_color", "icon", "pdf_mode")
KEY_LOCK = threading.Lock()
JOBS: dict = {}

PACKAGE_RE = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+")
VERSION_RE = re.compile(r"\d{1,3}(\.\d{1,3}){0,2}", re.ASCII)
EXTENSIONS = {"html": (".html", ".htm", ".zip"), "java": (".java",), "pdf": (".pdf",)}
DEFAULT_NAMES = {"html": "index.html", "java": "MainActivity.java", "pdf": "documento.pdf"}
ORIENTATIONS = {"portrait": "portrait", "landscape": "landscape", "auto": "unspecified"}
PERMISSIONS = {p: "android.permission." + p for p in
               ("INTERNET", "READ_MEDIA_IMAGES", "CAMERA", "ACCESS_FINE_LOCATION", "RECORD_AUDIO")}
# Permisos que acompañan a otro, y hardware que no debe volverse obligatorio.
COMPANIONS = {"ACCESS_FINE_LOCATION": ("android.permission.ACCESS_COARSE_LOCATION",),
              "RECORD_AUDIO": ("android.permission.MODIFY_AUDIO_SETTINGS",)}
FEATURES = {"CAMERA": ("android.hardware.camera", "android.hardware.camera.autofocus"),
            "RECORD_AUDIO": ("android.hardware.microphone",)}
WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"{p}{n}" for p in ("COM", "LPT") for n in range(1, 10))}
JAVA_TOOLS = ("java", "javac", "keytool", "jarsigner")
SDK_TOOLS = ("aapt2", "d8", "zipalign", "apksigner")  # siempre de la misma carpeta build-tools
TOOL_EXTENSIONS = (".exe", ".bat", ".cmd", "")
SECRET_FLAGS = ("--ks-pass", "--key-pass", "-storepass", "-keypass", "-storepass:env", "-keypass:env")
REQUIRED_TOOLS = ("java", "keytool", "apktool", "zipalign", "apksigner")  # HTML y PDF
JAVA_ENGINE_TOOLS = ("java", "keytool", "javac", "aapt2", "d8", "zipalign", "apksigner")
STAGES = ["Validando", "Inyectando en plantilla", "Reempaquetando", "Alineando y firmando", "APK listo"]


class JobError(Exception):
    pass


class HTTPError(Exception):
    def __init__(self, status, detail):
        self.status, self.detail = status, detail


def _version_key(path: Path):
    """(números, etapa, n): final > ext > rc > beta > alpha; los nombres desconocidos quedan al final."""
    match = re.fullmatch(r"(?:android-)?(\d+(?:\.\d+)*)(?:[-_ ]?(alpha|beta|rc|ext)[-_ ]?(\d+))?", path.name, re.I)
    if not match:
        return ([], -1, 0)
    stage = match[2].lower() if match[2] else None
    rank = {None: 4, "ext": 3, "rc": 2, "beta": 1, "alpha": 0}[stage]
    return ([int(n) for n in match[1].split(".")], rank, int(match[3] or 0))


def _dex_key(path: Path):
    """classes.dex, classes2.dex, ... classes10.dex."""
    match = re.fullmatch(r"classes(\d*)\.dex", path.name)
    return int(match[1] or 0) if match else float("inf")


def sdk_root():
    return os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")


def sdk_tool(folder, name):
    return next((str(folder / (name + ext)) for ext in TOOL_EXTENSIONS if (folder / (name + ext)).is_file()), None)


def build_tools_folders():
    """Carpetas de build-tools que tienen al menos una herramienta."""
    sdk = sdk_root()
    if not sdk:
        return []
    return [f for f in Path(sdk, "build-tools").glob("*") if f.is_dir() and any(sdk_tool(f, t) for t in SDK_TOOLS)]


def missing_tools(folder):
    return [t for t in SDK_TOOLS if not sdk_tool(folder, t)]


def build_tools_dir():
    """Carpeta única para SDK_TOOLS; None significa "usar el PATH". Nunca se mezclan las dos fuentes.

    1) la más alta <= TARGET_SDK con las 4; 2) si no, la más alta con las 4;
    3) si no hay ninguna completa y el PATH tiene las 4, el PATH;
    4) si no, la carpeta parcial más completa (lo que falte queda como ausente).
    """
    folders = build_tools_folders()

    def preference(folder):
        key = _version_key(folder)
        return (bool(key[0]) and key[0][0] <= TARGET_SDK, key)

    complete = [f for f in folders if not missing_tools(f)]
    if complete:
        return max(complete, key=preference)
    if all(shutil.which(t) for t in SDK_TOOLS):
        return None
    return max(folders, key=lambda f: (-len(missing_tools(f)), preference(f)), default=None)


def find_tool(name):
    java_home = os.environ.get("JAVA_HOME")
    if java_home and name in JAVA_TOOLS:  # antes que el PATH: evita caer en Java 8
        for ext in (".exe", ""):
            candidate = Path(java_home, "bin", name + ext)
            if candidate.is_file():
                return str(candidate)
    if name in SDK_TOOLS:
        folder = build_tools_dir()
        if folder:
            return sdk_tool(folder, name)  # sin completar desde el PATH
    return shutil.which(name)


def sdk_report():
    """Líneas informativas para el arranque."""
    folder = build_tools_dir()
    on_path = {t: path for t in SDK_TOOLS if (path := shutil.which(t))}
    if folder:
        lines = [f"Build-Tools: {folder}"]
        missing = missing_tools(folder)
        if missing:
            lines.append(f"AVISO: ninguna carpeta de Build-Tools está completa; faltan {', '.join(missing)}. "
                         "No se completa con el PATH.")
            lines += [f"AVISO: {t} está en {on_path[t]}, pero no se usa." for t in missing if t in on_path]
        else:
            other = [t for t, path in on_path.items() if Path(path).resolve().parent != folder.resolve()]
            if other:
                lines.append(f"AVISO: el PATH tiene otra versión de {', '.join(other)}; se usa la carpeta del SDK.")
        return lines
    lines = ["Build-Tools: se usa el PATH."]
    lines += [f"AVISO: {f} está incompleta; faltan {', '.join(missing_tools(f))}." for f in build_tools_folders()]
    absent = [t for t in SDK_TOOLS if t not in on_path]
    if absent:
        lines.append(f"AVISO: no se encuentran {', '.join(absent)}.")
    if len({Path(p).resolve().parent for p in on_path.values()}) > 1:
        lines.append("AVISO: las herramientas salen de carpetas distintas: " +
                     ", ".join(f"{t} ({p})" for t, p in on_path.items()))
    return lines


def android_platforms():
    """[(versión, carpeta)] de las plataformas instaladas, de menor a mayor."""
    sdk = sdk_root()
    if not sdk:
        return []
    found = [(_version_key(folder), folder) for folder in Path(sdk, "platforms").glob("android-*")
             if (folder / "android.jar").is_file()]
    return sorted(item for item in found if item[0][0])


def find_android_jar():
    """android.jar de la API 33 (OnBackInvoked) a TARGET_SDK; aapt2 34 puede fallar con las 35+."""
    usable = [folder for key, folder in android_platforms() if 33 <= key[0][0] <= TARGET_SDK]
    return str(usable[-1] / "android.jar") if usable else None


def health_report():
    tools = {t: find_tool(t) for t in dict.fromkeys(REQUIRED_TOOLS + JAVA_ENGINE_TOOLS)}
    tools["android.jar"] = find_android_jar()
    common = [t for t in REQUIRED_TOOLS if not tools[t]]
    html = common + ([] if TEMPLATE_APK.is_file() else ["plantilla templates/webview-base/base.apk"])
    pdf = common + ([] if PDF_TEMPLATE_APK.is_file() else ["plantilla templates/pdf-base/base.apk"])
    java = [t for t in JAVA_ENGINE_TOOLS if not tools[t]]
    if not tools["android.jar"]:
        platforms = android_platforms()
        hint = f"; hallada: {platforms[-1][1].name}" if platforms else ""
        java.append(f"android.jar (se requiere API 33–{TARGET_SDK}{hint})")
    by_engine = {"html": html, "pdf": pdf, "java": java}
    # "ready" y "missing" siguen describiendo el motor HTML, como en versiones anteriores.
    return {"ready": not html, "tools": tools, "template": TEMPLATE_APK.is_file(), "missing": list(html),
            "max_upload": MAX_UPLOAD, "job_ttl": JOB_TTL,
            "engines": {"html": not html, "java": not java, "pdf": not pdf},
            "missing_by_engine": by_engine,
            "templates": {"webview": TEMPLATE_APK.is_file(), "pdf": PDF_TEMPLATE_APK.is_file()},
            "features": {"icon": "PNG", "status_bar_color": "solo si la plantilla define statusBarColor en colors.xml"}}


# De más a menos probable como LAN doméstica; cualquier otra IPv4 utilizable va al final.
LAN_PREFERENCE = tuple(map(IPv4Network, ("192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12")))
VIRTUALBOX_HOST_IP = "192.168.56.1"  # adaptador "solo anfitrión": el teléfono no llega a él


def usable_ipv4(text):
    """IPv4Address que otro equipo podría usar, o None."""
    try:
        ip = IPv4Address(text.strip())
    except ValueError:
        return None
    if (ip.is_loopback or ip.is_unspecified or ip.is_link_local or ip.is_multicast
            or ip.is_reserved or ip.packed[0] == 0 or str(ip) == VIRTUALBOX_HOST_IP):
        return None
    return ip


def lan_ip():
    """IP de la red local, o None. APKIT_LAN_IP manda si es válida. Un connect UDP no envía paquetes."""
    forced = usable_ipv4(os.environ.get("APKIT_LAN_IP", ""))
    if forced:
        return str(forced)
    candidates = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            candidates.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        candidates += socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        pass
    usable = [ip for ip in map(usable_ipv4, candidates) if ip]

    def rank(ip):
        return next((n for n, net in enumerate(LAN_PREFERENCE) if ip in net), len(LAN_PREFERENCE))

    return str(min(usable, key=rank)) if usable else None  # min() respeta el orden en empates


def share_ip(bound):
    """IP que se puede dar a otro equipo según la dirección de escucha, o None."""
    if bound == "0.0.0.0":
        return lan_ip()
    return None if IPv4Address(bound).is_loopback else bound


def startup_urls(bound, port):
    lines = [f"apkit {VERSION} en http://{'127.0.0.1' if bound == '0.0.0.0' else bound}:{port}"]
    if bound == "0.0.0.0":
        forced = os.environ.get("APKIT_LAN_IP", "").strip()
        if forced and not usable_ipv4(forced):
            lines.append("AVISO: APKIT_LAN_IP no es una IPv4 utilizable; se ignora.")
        ip = lan_ip()
        lines.append(f"Desde tu teléfono (misma Wi-Fi): http://{ip}:{port}" if ip else
                     "AVISO: no se detectó una IP de red local utilizable; define APKIT_LAN_IP para el teléfono.")
    return lines


def zip_members(data: bytes):
    """Devuelve [(info, ruta_relativa)] ya saneadas, sin la carpeta raíz única."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
    except (zipfile.BadZipFile, NotImplementedError, ValueError):
        raise JobError("El archivo .zip no es válido.")
    if any((i.external_attr >> 16) & 0o170000 == 0o120000 for i in infos):
        raise JobError("El ZIP contiene enlaces simbólicos, que no están permitidos.")
    infos = [i for i in infos if not i.is_dir()]
    if len(infos) > 5000 or sum(i.file_size for i in infos) > MAX_UPLOAD * 5:
        raise JobError("El ZIP descomprimido es demasiado grande.")
    members = []
    for info in infos:
        name = info.filename.replace("\\", "/")
        path = PurePosixPath(name)
        # zipfile corta filename en el primer \x00; orig_filename conserva el nombre real.
        if (not path.parts or path.is_absolute() or ":" in name or "\x00" in info.orig_filename
                or info.flag_bits & 1
                or any(part.split(".")[0].rstrip(" ").upper() in WINDOWS_RESERVED for part in path.parts)
                or any(part.endswith((".", " ")) for part in path.parts)):  # incluye ".."
            raise JobError(f"El ZIP contiene una ruta no permitida o cifrada: {info.filename}")
        if path.parts[0] != "__MACOSX":
            members.append((info, path))
    # Sin distinguir mayúsculas: en Windows "A.js" y "a.js" serían el mismo archivo.
    seen = set()
    for _, path in members:
        key = str(path).casefold()
        if key in seen:
            raise JobError(f"El ZIP contiene rutas duplicadas: {path}")
        seen.add(key)
    for _, path in members:
        if any(str(parent).casefold() in seen for parent in path.parents if parent.parts):
            raise JobError(f"El ZIP usa una misma ruta como archivo y carpeta: {path}")
    if not any(str(p) == "index.html" for _, p in members):
        roots = {p.parts[0] for _, p in members}
        if len(roots) == 1:
            members = [(i, PurePosixPath(*p.parts[1:])) for i, p in members if len(p.parts) > 1]
    if not any(str(p) == "index.html" for _, p in members):
        raise JobError("El ZIP debe contener index.html en la raíz o dentro de una única carpeta.")
    return members


def read_zip(data: bytes, dest: Path | None = None):
    """Descomprime por bloques contando bytes reales. Sin dest solo verifica."""
    members = zip_members(data)
    total = 0
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            for info, path in members:
                target = dest.joinpath(*path.parts) if dest else None
                if target:
                    target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as source, (target.open("wb") if target else io.BytesIO()) as out:
                    while chunk := source.read(65536):
                        total += len(chunk)
                        if total > MAX_UPLOAD * 5:
                            raise JobError("El ZIP descomprimido es demasiado grande.")
                        if target:
                            out.write(chunk)
    except JobError:
        raise
    except Exception as exc:  # CRC falso, compresión no soportada, datos truncados...
        raise JobError(f"No se pudo descomprimir el ZIP (dañado o con cabeceras falsas): {type(exc).__name__}.")


# Grupo 1: cadenas, que se conservan ("/*" dentro de ellas no abre comentario).
CSS_COMMENT_RE = re.compile(r"""("(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?)|/\*.*?(?:\*/|\Z)""", re.S)
CSS_ESCAPE_RE = re.compile(r"\\(?:([0-9a-fA-F]{1,6})(?:\r\n|[ \t\r\n\f])?|([\s\S]))")


def css_unescape(match):
    """Decodifica solo caracteres que no cambian la estructura (ni comillas, ni barra inversa, ni paréntesis)."""
    code = int(match[1], 16) if match[1] else ord(match[2])
    char = chr(code) if code < 128 else ""
    return char if char and (char.isalnum() or char in "@:/._-") else match[0]


# Las cadenas y los escapes sueltos se consumen enteros: un "url(" dentro de ellos es solo texto.
CSS_REF_RE = re.compile(
    r"""\burl\(\s*(?:"((?:\\.|[^"\\\n])*)"|'((?:\\.|[^'\\\n])*)'|([^)"'\s]+))?"""
    r"""|@import\s*(?:"((?:\\.|[^"\\\n])*)"|'((?:\\.|[^'\\\n])*)')"""
    r"""|\\.|"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?""", re.I | re.S)
DIAG_FILE_CHARS, DIAG_TOTAL_CHARS = 1_000_000, 8_000_000
DIAG_PARTIAL = "Diagnóstico parcial: parte del contenido HTML/CSS es demasiado grande o no se pudo analizar."
EXTERNAL_WARNING = "Hay recursos externos (https:// o //servidor/): la app necesitará el permiso INTERNET."
# <link rel> que solo describen o anticipan: no descargan el href.
LINK_WITHOUT_DOWNLOAD = {"canonical", "alternate", "author", "license", "me", "dns-prefetch", "preconnect"}


def css_refs(css):
    clean = CSS_COMMENT_RE.sub(lambda m: m[1] or " ", css)
    # Después de quitar comentarios, para que un "\\2f*" no abra uno.
    for match in CSS_REF_RE.finditer(CSS_ESCAPE_RE.sub(css_unescape, clean)):
        if match[0][0] not in "\\\"'":  # url( o @import, no una cadena
            yield next((g for g in match.groups() if g), "")


def srcset_urls(value):
    """Las URL data: llevan comas: no se puede partir sin más."""
    while value := value.lstrip(" \t\r\n\f,"):
        url = re.match(r"\S*", value)[0] or value
        value = value[len(url):]
        if url.endswith(","):
            url = url.rstrip(",")
        else:
            value = value.partition(",")[2]
        yield url


class ResourceParser(HTMLParser):
    """Recursos que la página carga sola (los enlaces <a href> no cuentan)."""

    def __init__(self):
        super().__init__()
        self.refs, self.base, self.style = [], None, None

    def handle_starttag(self, tag, attrs):
        rel = set((dict(attrs).get("rel") or "").lower().split())
        fetched = not rel & LINK_WITHOUT_DOWNLOAD or bool(rel & {"stylesheet", "icon"})
        for name, value in attrs:
            if value is None:
                continue
            if name in ("src", "poster") or (name == "data" and tag == "object") \
                    or (name == "href" and tag == "link" and fetched):
                self.refs.append(value)
            elif name == "srcset":
                self.refs += srcset_urls(value)
            elif name == "style":
                self.refs += css_refs(value)
            elif name == "href" and tag == "base" and self.base is None:
                self.base = value
        if tag == "style":
            self.style = []

    def handle_data(self, data):
        if self.style is not None:
            self.style.append(data)

    def handle_endtag(self, tag):
        if tag == "style" and self.style is not None:
            self.refs += css_refs("".join(self.style))
            self.style = None


def html_refs(text):
    """(referencias, href de <base> o None)."""
    parser = ResourceParser()
    parser.feed(text)
    parser.close()
    parser.handle_endtag("style")  # <style> sin cerrar
    return [r.strip() for r in parser.refs], parser.base


def is_local_ref(ref):
    return not (not ref or ref.startswith(("#", "?", "//")) or "${" in ref or "{{" in ref
                or re.match(r"[a-z][a-z0-9+.-]*:", ref, re.I))


def resolve_ref(folder, ref):
    """Ruta dentro de www/, como la resolvería el WebView (".." no sube de la raíz)."""
    path = unquote(re.split(r"[?#]", ref, maxsplit=1)[0])
    parts = [] if path.startswith("/") else [p for p in folder.split("/") if p]
    for part in path.split("/"):
        if part == "..":
            del parts[-1:]
        elif part not in ("", "."):
            parts.append(part)
    return "/".join(parts)


def mixed_content_warning(refs):
    mixed = list(dict.fromkeys(r for r in refs
                               if r.lower().startswith("http://") or re.match(r"//[A-Za-z0-9\[]", r)))
    if not mixed:
        return []
    return ["Contenido mixto: la app bloquea recursos http://, y en //servidor/ conviene escribir https://: "
            + ", ".join(r[:80] for r in mixed[:3]) + (f" (y {len(mixed) - 3} más)" if len(mixed) > 3 else "")]


def external_warning(refs):
    # //servidor/ hereda https del origen de la app: también sale a internet.
    external = any(r.lower().startswith("https://") or re.match(r"//[A-Za-z0-9\[]", r) for r in refs)
    return [EXTERNAL_WARNING] if external else []


def diagnose_html(text):
    """Avisos de un .html suelto."""
    refs, base = html_refs(text[:DIAG_FILE_CHARS])
    warnings = external_warning(refs) + mixed_content_warning(refs)
    if base is not None:
        warnings.append(f"Se detectó <base href=\"{base[:80]}\">: puede cambiar cómo se resuelven las rutas.")
    local = list(dict.fromkeys(r for r in refs if is_local_ref(r)))
    if local:
        warnings.append("El .html suelto usa rutas locales que no se incluirán ("
                        + ", ".join(r[:80] for r in local[:3]) + "); sube un .zip con esos archivos.")
    if len(text) > DIAG_FILE_CHARS:
        warnings.append(DIAG_PARTIAL)
    return warnings


def diagnose_zip(data):
    """Avisos de un .zip ya verificado por read_zip()."""
    members = zip_members(data)
    names = {str(path): info for info, path in members}
    warnings, refs, missing, total, skipped = [], [], {}, 0, False
    index = names["index.html"].filename
    if "/" in index.replace("\\", "/"):
        warnings.append(f"index.html está anidado; se usa {index} y su carpeta pasa a ser la raíz.")
    others = [info.filename for name, info in names.items()
              if name != "index.html" and name.rsplit("/", 1)[-1].casefold() == "index.html"]
    if others:
        warnings.append(f"Hay varios index.html; se usa {index} (además: {', '.join(others[:3])}).")
    large = [name for name, info in names.items() if info.file_size > LARGE_FILE_BYTES]
    if large:
        warnings.append("Archivos de más de 5 MB: " + ", ".join(large[:3]) + ".")

    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for name, info in names.items():
            lower = name.lower()
            if not lower.endswith((".html", ".htm", ".css")):
                continue
            if total >= DIAG_TOTAL_CHARS:
                skipped = True
                break
            with zf.open(info) as source:
                raw = source.read(DIAG_FILE_CHARS + 1)
            skipped |= len(raw) > DIAG_FILE_CHARS
            text = raw[:DIAG_FILE_CHARS].decode("utf-8-sig", errors="replace")
            total += len(text)
            base = None
            if lower.endswith(".css"):
                found = [r.strip() for r in css_refs(text)]
            else:
                try:
                    found, base = html_refs(text)
                except Exception:  # el diagnóstico nunca bloquea la compilación
                    skipped = True
                    continue
            refs += found
            if base is not None:  # con <base> las rutas ya no son relativas al archivo
                warnings.append(f"{name} usa <base href=\"{base[:80]}\">: no se comprueban sus rutas locales.")
                continue
            folder = posixpath.dirname(name)
            for ref in found:
                if not is_local_ref(ref):
                    continue
                target = resolve_ref(folder, ref)
                if target and target not in names and f"{target}/index.html" not in names:
                    missing.setdefault((name, ref), target)
    warnings += external_warning(refs) + mixed_content_warning(refs)
    warnings += [f"Falta un archivo local: {ref[:80]} (usado en {name})." for name, ref in list(missing)[:10]]
    if skipped:
        warnings.append(DIAG_PARTIAL)
    return warnings


def validate_source(kind, filename, data, package):
    errors, warnings, extra = [], [], {}
    if not PACKAGE_RE.fullmatch(package or ""):
        errors.append("El paquete debe seguir el formato com.dominio.app (minúsculas, números, puntos y guion bajo).")
    name = filename.lower()
    if kind not in EXTENSIONS:
        errors.append("Formato no soportado.")
    elif not name.endswith(EXTENSIONS[kind]):
        errors.append(f"La extensión no coincide con el formato: se esperaba {', '.join(EXTENSIONS[kind])}.")
    elif name.endswith(".zip"):
        try:
            read_zip(data)
            warnings += diagnose_zip(data)
        except JobError as exc:
            errors.append(str(exc))
    elif kind == "html":
        text = data.decode("utf-8", errors="replace")
        if not re.search(r"<(html|body|div|h1|p)\b", text, re.I):
            warnings.append("No se detectaron etiquetas HTML principales.")
        try:
            warnings += diagnose_html(text)
        except Exception:
            warnings.append("No se pudo analizar el HTML en detalle.")
        if len(data) > LARGE_FILE_BYTES:
            warnings.append("El archivo supera los 5 MB.")
    elif kind == "java":
        info = analyze_java(data)
        errors += info["errors"]
        declared = info["package"]
        if not declared:
            warnings.append("Falta la declaración package; se usará el paquete configurado.")
        elif not PACKAGE_RE.fullmatch(declared):
            errors.append(f"El package de Java no es válido: {declared}")
        else:
            extra["package_detected"] = declared
        effective = declared or package or ""
        if set(effective.split(".")) & JAVA_KEYWORDS:
            errors.append(f"El paquete usa una palabra reservada de Java: {effective}")
        if info["activity"]:
            extra["class_detected"] = info["activity"]
    elif not data.startswith(b"%PDF-"):
        errors.append("El archivo no parece un PDF válido.")
    elif b"/Encrypt" in data:
        warnings.append("El PDF declara cifrado: si pide contraseña, la app no podrá abrirlo.")
    return {"ok": not errors, "errors": errors, "warnings": warnings, **extra}


def xml_attr(value):
    return escape(value, {'"': "&quot;"})


def version_code(version):
    major, minor, patch = ([int(n) for n in version.split(".")] + [0, 0])[:3]
    return max(1, major * 1_000_000 + minor * 1000 + patch)


def set_attr(tag, attr, value):
    """Sustituye o inserta un atributo en una etiqueta de apertura."""
    tag = re.sub(rf'\s+{attr}="[^"]*"', "", tag)
    end = "/>" if tag.endswith("/>") else ">"
    return f'{tag[:-len(end)].rstrip()} {attr}="{value}"{end}'


TAG_REST = r'(?=[\s/>])(?:[^>"]|"[^"]*")*>'


USES_TAG_RE = re.compile(r'\s*<(uses-permission|uses-feature)(?=[\s/>])(?:[^>"\']|"[^"]*"|\'[^\']*\')*?'
                         r'(?:/>|>\s*</\1\s*>)')
COLOR_RE = re.compile(r'(<color\b[^<>]*?\bname\s*=\s*(["\'])(?:statusBarColor|colorPrimaryDark)\2[^<>]*(?<!/)>)'
                      r'[^<]*(</color\s*>)')


def patch_colors(xml, color):
    """Devuelve (xml, número de colores sustituidos)."""
    return COLOR_RE.subn(lambda m: m[1] + color + m[3], xml)


def patch_manifest(xml, package, app_name, version, orientation, permissions, icon=False):
    match = re.search(r'<manifest\b[^>]*\spackage=\"([^\"]+)\"', xml)
    if not match:
        raise JobError("AndroidManifest.xml de la plantilla no declara el atributo package.")
    old = match[1]
    # Las clases relativas siguen compiladas en el paquete original.
    xml = re.sub(r'<(application|activity|activity-alias|service|receiver|provider)' + TAG_REST,
                 lambda m: re.sub(r'(android:(?:name|targetActivity)=\")(\.?)([A-Za-z_][\w$]*(?=\")|(?<=\.)[\w.$]+)',
                                  lambda a: f"{a[1]}{old}.{a[3]}", m[0]), xml)
    xml = re.sub(r'android:authorities=\"[^\"]*\"', lambda m: m[0].replace(old, package), xml)

    managed = set(PERMISSIONS.values()).union(*COMPANIONS.values(), *FEATURES.values())

    def drop_managed(m):
        name = re.search(r'\bandroid:name\s*=\s*(["\'])(.*?)\1', m[0])
        return "" if name and name[2] in managed else m[0]

    xml = USES_TAG_RE.sub(drop_managed, xml)
    wanted, features = [], []
    for p in dict.fromkeys(permissions):
        if p in PERMISSIONS:
            wanted += [PERMISSIONS[p], *COMPANIONS.get(p, ())]
            features += FEATURES.get(p, ())
    lines = "".join(f'\n    <uses-permission android:name="{name}" />' for name in wanted)
    lines += "".join(f'\n    <uses-feature android:name="{name}" android:required="false" />' for name in features)

    def manifest_tag(m):
        tag = set_attr(m[0], "package", package)
        tag = set_attr(tag, "android:versionName", xml_attr(version))
        return set_attr(tag, "android:versionCode", version_code(version)) + lines

    xml = re.sub(r"<manifest" + TAG_REST, manifest_tag, xml, count=1)
    label = xml_attr("\\" + app_name if app_name.startswith(("@", "?")) else app_name)

    def application_tag(m):
        tag = set_attr(m[0], "android:label", label)
        if icon:
            tag = set_attr(tag, "android:icon", "@mipmap/apkit_icon")
            tag = set_attr(tag, "android:roundIcon", "@mipmap/apkit_icon")
        return tag

    xml = re.sub(r"<application" + TAG_REST, application_tag, xml, count=1)
    return re.sub(r"<activity(?=\s|>)" + r'(?:[^>"]|"[^"]*")*>',
                  lambda m: set_attr(m[0], "android:screenOrientation", ORIENTATIONS[orientation]), xml)


def patch_apktool_yml(text, version):
    text = re.sub(r"(?m)^versionInfo:.*\n(?:[ \t]+.*\n?)*", "", text)
    return (f"{text.rstrip()}\nversionInfo:\n  versionCode: {version_code(version)}\n"
            f"  versionName: {version}\n")


def ensure_no_compress(text, extension="pdf"):
    """Añade la extensión a la lista doNotCompress de apktool.yml, sin comillas."""
    inline = re.search(r"(?m)^doNotCompress:[ \t]*\[([^\]\n]*)\][ \t]*(?:#.*)?$\n?", text)
    if inline and inline[1].strip():
        values = [v.strip() for v in inline[1].split(",") if v.strip()]
        if extension in [v.strip("'\"") for v in values]:
            return text
        block = "".join(f"- {v}\n" for v in [*values, extension])
        return f"{text[:inline.start()]}doNotCompress:\n{block}{text[inline.end():]}"
    header = re.search(r"(?m)^doNotCompress:[ \t]*(?:\[[ \t]*\])?[ \t]*(?:#.*)?$\n?", text)
    if not header:
        return f"{text.rstrip()}\ndoNotCompress:\n- {extension}\n"
    items = re.match(r"(?:[ \t]*-[ \t]+.*(?:\n|\Z))*", text[header.end():])[0]
    if re.search(rf"(?m)^[ \t]*-[ \t]+['\"]?{re.escape(extension)}['\"]?[ \t]*$", items):
        return text
    indent = re.match(r"[ \t]*", items)[0]
    return f"{text[:header.start()]}doNotCompress:\n{indent}- {extension}\n{text[header.end():]}"


def write_png(path, size, pixel):
    """PNG RGBA de 8 bits con zlib + struct; pixel(x, y) devuelve (r, g, b)."""
    def chunk(tag, body):
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))

    raw = bytearray()
    for y in range(size):
        raw.append(0)  # filtro 0 por fila
        for x in range(size):
            raw += bytes(pixel(x, y)) + b"\xff"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b""))


def default_icon(path, size=192):
    """El mismo icono que generan las plantillas: marco índigo claro sobre índigo profundo."""
    outer, inner = size // 4, 3 * size // 8

    def pixel(x, y):
        in_outer = outer <= x < size - outer and outer <= y < size - outer
        in_inner = inner <= x < size - inner and inner <= y < size - inner
        return (0x7D, 0x7D, 0xFF) if in_outer and not in_inner else (0x4D, 0x4D, 0x8F)

    write_png(path, size, pixel)


def is_link(path):
    return os.path.islink(path) or getattr(os.path, "isjunction", lambda _: False)(path)


def dir_size(path):
    """Bytes ocupados sin seguir symlinks ni junctions."""
    total, stack = 0, [path]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    try:
                        if is_link(entry.path):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


def prune_dir(folder, keep=None):
    """Borra el contenido de folder salvo keep; lo que no se pueda borrar lo reintenta la limpieza."""
    try:
        children = list(folder.iterdir())
    except OSError:
        return
    for child in children:
        if child == keep:
            continue
        try:
            if is_link(child):
                try:
                    child.unlink()
                except OSError:
                    os.rmdir(child)  # junction de Windows: se quita sin tocar su destino
            elif child.is_dir():
                shutil.rmtree(child, onexc=lambda *_: None)
            else:
                child.unlink()
        except OSError:
            pass


def check_disk(job):
    """True si hay exceso de disco y a este trabajo le toca detenerse (el que más ocupa)."""
    if dir_size(JOBS_DIR) <= MAX_JOBS_DISK_BYTES:
        return False
    cleanup_expired()
    if dir_size(JOBS_DIR) <= MAX_JOBS_DISK_BYTES:
        return False
    with DISK_LOCK:
        if not job.over_disk:
            with LOCK:
                others = [j for j in JOBS.values() if j.status == "running" and j is not job]
            if any(j.over_disk for j in others):
                return False
            mine = dir_size(job.dir)
            if any(dir_size(j.dir) > mine for j in others):
                return False
            job.over_disk = True
    return True


def release_bytes(size):
    global PENDING_BYTES
    with LOCK:
        PENDING_BYTES -= size


class Lease:
    """Cupo de subida y bytes reservados de una petición protegida."""

    def __init__(self):
        self.slot, self.reserved = None, 0

    def take_slot(self):
        slots = UPLOAD_SLOTS
        if not slots.acquire(blocking=False):
            raise HTTPError(429, "Demasiadas subidas simultáneas.")
        self.slot = slots

    def resize(self, size):
        global PENDING_BYTES
        with LOCK:
            if size > self.reserved and PENDING_BYTES - self.reserved + size > MAX_PENDING_SOURCE_BYTES:
                raise HTTPError(429, "Demasiados datos pendientes, reintenta más tarde.")
            PENDING_BYTES += size - self.reserved
            self.reserved = size

    def release_slot(self):
        if self.slot:
            self.slot.release()
            self.slot = None

    def close(self):
        self.release_slot()
        self.resize(0)


class Job:
    def __init__(self, kind):
        self.id, self.kind = uuid.uuid4().hex, kind
        self.status, self.stage, self.logs = "queued", 0, deque()
        self.log_bytes, self.truncated = 0, False
        self.reserved_bytes, self.deleting, self.over_disk = 0, False, False
        self.error = self.apk = self.sha256 = self.finished = None
        self.dir = JOBS_DIR / self.id
        self.source_name = DEFAULT_NAMES.get(kind, "")
        self.active_downloads = 0

    def set(self, **values):
        with LOCK:
            self.__dict__.update(values)

    def log(self, message):
        line = f"[{time.strftime('%H:%M:%S')}] {str(message)[:MAX_LOG_LINE_CHARS]}"
        line = CONTROL_RE.sub(" ", line)[:MAX_LOG_LINE_CHARS].encode("utf-8", "replace").decode()
        with LOCK:
            self.logs.append(line)
            self.log_bytes += len(line.encode())
            # Al truncar, el marcador también ocupa una línea y bytes del presupuesto.
            while (len(self.logs) + self.truncated > MAX_LOG_LINES
                   or self.log_bytes + self.truncated * len(LOG_MARKER.encode()) > MAX_LOG_BYTES):
                self.log_bytes -= len(self.logs.popleft().encode())
                self.truncated = True

    def log_lines(self):
        return ([LOG_MARKER] if self.truncated else []) + list(self.logs)

    def public(self):
        with LOCK:
            return self.snapshot()

    def snapshot(self):
        """Como public(), pero el llamador ya debe tener LOCK (no es reentrante)."""
        return {"id": self.id, "kind": self.kind, "status": self.status, "stage": self.stage,
                "stage_name": STAGES[min(self.stage, 4)], "logs": self.log_lines(), "error": self.error,
                "sha256": self.sha256, "filename": self.apk.name if self.apk else None,
                "expires_at": self.finished + JOB_TTL if self.finished else None}


def kill_tree(proc):
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def mask_command(cmd):
    shown, hide = [], False
    for part in cmd:
        flag = part.split("=", 1)[0]
        if hide:
            shown.append("****")
        elif flag in SECRET_FLAGS and "=" in part:
            shown.append(flag + "=****")
        else:
            shown.append(part)
        hide = not hide and part in SECRET_FLAGS
    return " ".join(shown)


def tool_env(extra=None):
    """Los .bat de apktool y apksigner llaman a "java": JAVA_HOME va primero en su PATH."""
    env = {**os.environ, **(extra or {})}
    if env.get("JAVA_HOME"):
        env["PATH"] = str(Path(env["JAVA_HOME"], "bin")) + os.pathsep + env.get("PATH", "")
    return env


def run_command(cmd, job, env=None):
    cmd = [str(c) for c in cmd]
    job.log("$ " + mask_command(cmd))
    args = cmd
    if os.name == "nt" and cmd[0].lower().endswith((".bat", ".cmd")):
        # /s con comillas exteriores conserva las rutas con espacios.
        args = f'cmd.exe /d /s /c "{subprocess.list2cmdline(cmd)}"'
    proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace", cwd=job.dir,
                            start_new_session=os.name != "nt", env=tool_env(env))
    timer = threading.Timer(STEP_TIMEOUT, kill_tree, [proc])
    timer.start()
    done = threading.Event()

    def watch_disk():
        while not done.wait(DISK_CHECK_SECONDS):
            if check_disk(job):
                kill_tree(proc)
                return

    watcher = threading.Thread(target=watch_disk, daemon=True)
    watcher.start()
    try:
        with proc.stdout:
            complete = True
            # readline acotado: una línea enorme nunca se acumula entera; el resto se descarta.
            while chunk := proc.stdout.readline(MAX_LOG_LINE_CHARS):
                if complete and chunk.strip():
                    job.log(chunk.rstrip())
                complete = chunk.endswith("\n")
        code = proc.wait()
    finally:
        done.set()
        watcher.join()
        timer.cancel()
    if job.over_disk or check_disk(job):
        raise JobError("Se superó el espacio en disco para compilaciones; el trabajo se detuvo.")
    if code:
        raise JobError(f"{Path(cmd[0]).name} terminó con código {code}. Revisa los logs.")


def require_output(path, tool):
    """apktool.BAT y otros envoltorios pueden devolver 0 sin haber generado nada."""
    if not path.is_file() or path.stat().st_size == 0:
        raise JobError(f"{tool} no generó {path.name}. Revisa los logs.")


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        while chunk := source.read(1_048_576):
            digest.update(chunk)
    return digest.hexdigest()


def sign_apk(job, tools, unsigned, cfg):
    """zipalign, firma, verificación y publicación del APK."""
    job.set(stage=3)
    aligned = job.dir / "aligned.apk"
    run_command([tools["zipalign"], "-f", "-p", "4", unsigned, aligned], job)
    secrets = {"APKIT_SIGN_KSPASS": KEYSTORE_PASS, "APKIT_SIGN_KEYPASS": KEY_PASS}
    with KEY_LOCK:
        if not KEYSTORE.exists():
            if KEYSTORE != DEFAULT_KEYSTORE.resolve():
                raise JobError("APKIT_KEYSTORE apunta a un archivo que no existe.")
            if KEYSTORE_PASS != KEY_PASS:
                raise JobError("Para generar el keystore, APKIT_KEYSTORE_PASS y APKIT_KEY_PASS deben coincidir.")
            run_command([tools["keytool"], "-genkeypair", "-keystore", KEYSTORE,
                         "-storepass:env", "APKIT_SIGN_KSPASS", "-keypass:env", "APKIT_SIGN_KEYPASS",
                         "-alias", KEY_ALIAS, "-keyalg", "RSA", "-keysize", "2048",
                         "-validity", "10000", "-dname", "CN=Android Debug,O=Android,C=US"], job, secrets)
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", cfg["app_name"]).strip("-") or "app"
    final = job.dir / f"{slug}-debug.apk"
    # env: las contraseñas no aparecen en la línea de comandos ni las altera cmd.exe.
    run_command([tools["apksigner"], "sign", "--ks", KEYSTORE, "--ks-key-alias", KEY_ALIAS,
                 "--ks-pass", "env:APKIT_SIGN_KSPASS", "--key-pass", "env:APKIT_SIGN_KEYPASS",
                 "--out", final, aligned], job, secrets)
    run_command([tools["apksigner"], "verify", "--print-certs", final], job)
    if not final.is_file() or final.stat().st_size == 0:
        raise JobError("apksigner no generó el APK firmado. Revisa los logs.")
    job.set(apk=final, sha256=sha256_file(final), stage=4)


def decode_template(job, tools, template):
    job.set(stage=1)
    src = job.dir / "src"
    run_command([tools["apktool"], "d", "-f", "-o", src, template], job)
    return src


def finish_template(job, tools, src, cfg, no_compress=None):
    """Icono, color, manifiesto y versión; recompila con apktool y firma."""
    if cfg["icon"]:
        icon_dir = src / "res" / "mipmap-nodpi"
        icon_dir.mkdir(parents=True, exist_ok=True)
        (icon_dir / "apkit_icon.png").write_bytes(cfg["icon"])
    colors = src / "res" / "values" / "colors.xml"
    found = 0
    if cfg["status_bar_color"] and colors.is_file():
        new, found = patch_colors(colors.read_text(encoding="utf-8"), cfg["status_bar_color"])
        if found > 0:
            colors.write_text(new, encoding="utf-8")
    if cfg["status_bar_color"] and not found:
        job.log("Aviso: la plantilla no admite color de barra de estado; no se aplicó.")

    manifest = src / "AndroidManifest.xml"
    manifest.write_text(patch_manifest(manifest.read_text(encoding="utf-8"), cfg["package_name"], cfg["app_name"],
                                       cfg["version"], cfg["orientation"], cfg["permissions"],
                                       bool(cfg["icon"])), encoding="utf-8")
    yml = src / "apktool.yml"
    text = patch_apktool_yml(yml.read_text(encoding="utf-8"), cfg["version"])
    if no_compress:
        text = ensure_no_compress(text, no_compress)
    yml.write_text(text, encoding="utf-8")

    job.set(stage=2)
    unsigned = job.dir / "unsigned.apk"
    run_command([tools["apktool"], "b", "-f", "-o", unsigned, src], job)
    require_output(unsigned, "apktool")
    sign_apk(job, tools, unsigned, cfg)


def build_webview(job, filename, data, cfg):
    tools = health_report()["tools"]
    src = decode_template(job, tools, TEMPLATE_APK)
    www = src / "assets" / "www"
    shutil.rmtree(www, ignore_errors=True)
    www.mkdir(parents=True)
    if filename.lower().endswith(".zip"):
        read_zip(data, www)
    else:
        (www / "index.html").write_bytes(data)

    finish_template(job, tools, src, cfg)


def build_pdf(job, filename, data, cfg):
    tools = health_report()["tools"]
    src = decode_template(job, tools, PDF_TEMPLATE_APK)
    assets = src / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    (assets / "document.pdf").write_bytes(data)
    bookmarks = []
    if cfg["pdf_mode"] == "sections":
        bookmarks = extract_bookmarks(data)
        job.log(f"Marcadores del PDF: {len(bookmarks)}." if bookmarks else
                "Aviso: no se pudieron leer marcadores (no existen, o el PDF los guarda comprimidos o cifrados). "
                "La app mostrará un índice de miniaturas.")
    (assets / "pdf_config.json").write_text(
        json.dumps({"mode": cfg["pdf_mode"], "bookmarks": bookmarks}, ensure_ascii=False), encoding="utf-8")
    if "INTERNET" in cfg["permissions"]:
        job.log("Aviso: el lector PDF no usa Internet; puedes desmarcar ese permiso.")
    finish_template(job, tools, src, cfg, no_compress="pdf")


def javac_target(javac):
    """--release existe desde JDK 9."""
    result = subprocess.run([javac, "-version"], capture_output=True, text=True, errors="replace",
                            env=tool_env(), timeout=60)
    match = re.search(r"javac\s+(?:1\.)?(\d+)", result.stdout + result.stderr)
    if match and int(match[1]) < 9:
        return ["-source", "8", "-target", "8"]
    return ["--release", "8"]


def java_project(job, data, cfg):
    """Escribe java_src/ y devuelve (carpeta, archivo .java, paquete)."""
    info = analyze_java(data)
    package = info["package"] or cfg["package_name"]
    if info["errors"] or not PACKAGE_RE.fullmatch(package) or set(package.split(".")) & JAVA_KEYWORDS:
        raise JobError(" ".join(info["errors"]) or f"Paquete Java no válido: {package}")
    code = info["code"]
    if not info["package"]:
        code = with_package(code, package)
        job.log(f"Aviso: se añadió 'package {package};' al código.")
    elif package != cfg["package_name"]:
        job.log(f"Aviso: el código declara el paquete {package}; se usa ese en lugar de {cfg['package_name']}.")

    project = job.dir / "java_src"
    source = project.joinpath("java", *package.split("."), info["public_class"] + ".java")
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(code, encoding="utf-8", newline="")

    values = project / "res" / "values"
    values.mkdir(parents=True, exist_ok=True)
    color = cfg["status_bar_color"] or DEFAULT_STATUS_COLOR
    (values / "colors.xml").write_text(
        f'<?xml version="1.0" encoding="utf-8"?>\n<resources>\n    <color name="status_bar_color">{color}</color>\n'
        '</resources>\n', encoding="utf-8")
    (values / "styles.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n<resources>\n'
        '    <style name="AppTheme" parent="@android:style/Theme.Material.Light.NoActionBar">\n'
        '        <item name="android:statusBarColor">@color/status_bar_color</item>\n'
        '    </style>\n</resources>\n', encoding="utf-8")
    icon = project / "res" / "mipmap-nodpi" / "ic_launcher.png"
    if cfg["icon"]:
        icon.parent.mkdir(parents=True, exist_ok=True)
        icon.write_bytes(cfg["icon"])
    else:
        default_icon(icon)

    manifest = f"""<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="{package}">
    <application android:label="app" android:icon="@mipmap/ic_launcher" android:roundIcon="@mipmap/ic_launcher"
        android:allowBackup="false" android:enableOnBackInvokedCallback="true" android:theme="@style/AppTheme">
        <activity android:name="{package}.{info['activity']}" android:exported="true">
            <intent-filter>
                <action android:name="android.intent.action.MAIN" />
                <category android:name="android.intent.category.LAUNCHER" />
            </intent-filter>
        </activity>
    </application>
</manifest>
"""
    manifest = patch_manifest(manifest, package, cfg["app_name"], cfg["version"], cfg["orientation"],
                              cfg["permissions"])
    (project / "AndroidManifest.xml").write_text(manifest, encoding="utf-8")
    if source.stem != Path(job.source_name).stem:
        job.log(f"El archivo se compila como {source.name} (nombre de la clase pública).")
    return project, source, package


def build_java(job, filename, data, cfg):
    """Compila el .java del usuario. Define status_bar_color en colors.xml, pero no inyecta código
    que ajuste el contraste de los iconos de la barra de estado."""
    tools = health_report()["tools"]
    jar = tools["android.jar"]
    job.set(stage=1)
    job.source_name = filename
    project, source, _ = java_project(job, data, cfg)
    job.log("Nota: el color de la barra de estado se aplica, pero el contraste de sus iconos "
            "debe ajustarlo tu código Java.")
    compiled, linked = job.dir / "res.zip", job.dir / "linked.apk"
    gen, classes, dex = job.dir / "gen", job.dir / "classes", job.dir / "dex"
    for folder in (gen, classes, dex):
        folder.mkdir(exist_ok=True)

    job.set(stage=2)
    run_command([tools["aapt2"], "compile", "--dir", project / "res", "-o", compiled], job)
    require_output(compiled, "aapt2")
    run_command([tools["aapt2"], "link", "-o", linked, "-I", jar, "--manifest", project / "AndroidManifest.xml",
                 "--java", gen, "--min-sdk-version", MIN_SDK, "--target-sdk-version", TARGET_SDK,
                 "--version-code", version_code(cfg["version"]), "--version-name", cfg["version"], compiled], job)
    require_output(linked, "aapt2")
    # -proc:none: nunca se ejecutan procesadores de anotaciones al compilar código ajeno.
    run_command([tools["javac"], "-proc:none", *javac_target(tools["javac"]), "-encoding", "UTF-8",
                 "-classpath", jar, "-d", classes, source, *sorted(gen.rglob("R.java"))], job)
    compiled_classes = sorted(classes.rglob("*.class"))
    if not compiled_classes:
        raise JobError("javac no generó clases. Revisa los logs.")
    # d8 recibe un .jar: muchas clases sueltas superarían el límite de cmd.exe con d8.bat.
    bundle = job.dir / "classes.jar"
    with zipfile.ZipFile(bundle, "w") as zf:
        for path in compiled_classes:
            zf.write(path, path.relative_to(classes).as_posix())
    run_command([tools["d8"], "--min-api", MIN_SDK, "--lib", jar, "--output", dex, bundle], job)
    dex_files = sorted(dex.glob("classes*.dex"), key=_dex_key)
    if not dex_files:
        raise JobError("d8 no generó classes.dex. Revisa los logs.")
    unsigned = job.dir / "unsigned.apk"
    shutil.copyfile(linked, unsigned)
    with zipfile.ZipFile(unsigned, "a", zipfile.ZIP_DEFLATED) as zf:
        for path in dex_files:
            zf.write(path, path.name)
    require_output(unsigned, "El empaquetado")
    sign_apk(job, tools, unsigned, cfg)


def run_job(job, filename, data, cfg):
    """data: bytes, o la ruta del fuente ya escrito en la carpeta del trabajo."""
    try:
        with BUILD_SLOTS:
            job.set(status="running")
            try:
                if isinstance(data, Path):
                    source = data
                    data = source.read_bytes()
                    source.unlink()
                job.log(f"Validando {filename} ({job.kind})")
                report = validate_source(job.kind, filename, data, cfg["package_name"])
                for warning in report["warnings"]:
                    job.log("Aviso: " + warning)
                if report["errors"]:
                    raise JobError(" ".join(report["errors"]))
                builders = {"html": build_webview, "pdf": build_pdf, "java": build_java}
                if job.kind not in builders:
                    raise JobError(f"Formato no soportado: {job.kind}.")
                missing = health_report()["missing_by_engine"][job.kind]
                if missing:
                    raise JobError("Faltan componentes en el servidor: " + ", ".join(missing) + ".")
                builders[job.kind](job, filename, data, cfg)
                prune_dir(job.dir, keep=job.apk)
                job.log("APK firmado y listo para descargar")
                job.set(status="done", finished=time.time())
            except Exception as exc:  # un fallo no debe dejar el trabajo colgado
                if job.over_disk:
                    prune_dir(job.dir)
                    exc = JobError("Se superó el espacio en disco para compilaciones; el trabajo se detuvo.")
                message = str(exc) if isinstance(exc, JobError) else "Error interno del motor."
                job.log(f"ERROR: {message}" if isinstance(exc, JobError) else f"ERROR interno: {exc!r}")
                job.set(status="error", error=message, finished=time.time())
    finally:
        release_bytes(job.reserved_bytes)
        job.reserved_bytes = 0


def check_token():
    if ACCESS_TOKEN and not re.fullmatch(r'[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]+', ACCESS_TOKEN):
        raise SystemExit('APKIT_TOKEN solo admite ASCII visible, sin espacios, ";", ",", comillas ni barra invertida.')
    if ACCESS_TOKEN and len(ACCESS_TOKEN) < 16:
        print("AVISO: APKIT_TOKEN tiene menos de 16 caracteres.", file=sys.stderr)


def same_token(value):
    return hmac.compare_digest(value.encode("utf-8"), ACCESS_TOKEN.encode("utf-8"))


def decode_b64(text, limit, message):
    if len(text) % 4 or not re.fullmatch(r"[A-Za-z0-9+/]*={0,2}", text):
        raise HTTPError(400, message)
    if len(text) // 4 * 3 - (len(text) - len(text.rstrip("="))) > limit:
        raise HTTPError(413, "El contenido supera el límite permitido.")
    try:
        return base64.b64decode(text, validate=True)
    except ValueError:
        raise HTTPError(400, message) from None


def valid_png(data):
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return False
    pos, seen = 8, []
    while pos + 12 <= len(data):
        size, tag = struct.unpack_from(">I4s", data, pos)
        end = pos + 12 + size
        if end > len(data) or not tag.isalpha() or zlib.crc32(data[pos + 4:end - 4]) != struct.unpack_from(">I", data, end - 4)[0]:
            return False
        if not seen:
            if tag != b"IHDR" or size != 13:
                return False
            w, h, depth, color, comp, filt, lace = struct.unpack_from(">IIBBBBB", data, pos + 8)
            depths = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
            if not (1 <= w <= 2048 and 1 <= h <= 2048 and depth in depths.get(color, ()) and comp == filt == 0 and lace < 2):
                return False
        elif tag == b"IHDR":
            return False
        seen.append(tag)
        pos = end
        if tag == b"IEND":
            return size == 0 and pos == len(data) and b"IDAT" in seen and (color != 3 or b"PLTE" in seen)
    return False


def check_types(body):
    for key in STR_FIELDS:
        value = body.get(key)
        if value is None:
            continue
        try:
            value.encode("utf-8")
        except (AttributeError, UnicodeError):
            raise HTTPError(400, f"{key} debe ser un texto válido.") from None


def read_input(body, lease=None):
    check_types(body)
    kind = body.get("kind")
    if kind not in EXTENSIONS:
        raise HTTPError(400, "Formato no soportado.")
    # pop: las cadenas grandes se sueltan en cuanto están decodificadas.
    encoded, code = body.pop("file_b64", None), body.pop("code", None)
    if encoded is not None:
        data = decode_b64(encoded, MAX_UPLOAD, "file_b64 no es base64 válido.")
    else:
        data = (code or "").encode("utf-8")
    del encoded, code
    if len(data) > MAX_UPLOAD:
        raise HTTPError(413, f"El archivo supera el límite de {MAX_UPLOAD / 1048576:g} MB.")
    if not data:
        raise HTTPError(400, "Falta el contenido: sube un archivo o escribe código.")
    name = str(body.get("filename") or DEFAULT_NAMES[kind]).replace("\\", "/").split("/")[-1][:120]
    if lease:
        lease.resize(len(data))
    return kind, name, data


def create_build(body, lease=None):
    if lease is None:  # llamada directa: no vaciar el diccionario del llamador
        body, lease = dict(body), Lease()
    try:
        return queue_build(body, lease)
    finally:
        lease.close()


def queue_build(body, lease):
    kind, name, data = read_input(body, lease)
    lease.release_slot()
    package = str(body.get("package_name", "")).strip()
    version = str(body.get("version") or "1.0.0").strip()
    orientation = body.get("orientation", "portrait")
    color = str(body.get("status_bar_color") or "").strip()
    permissions = body.get("permissions", ["INTERNET"])
    if isinstance(permissions, str):
        permissions = permissions.split(",")
    if not isinstance(permissions, list) or not all(isinstance(p, str) for p in permissions):
        raise HTTPError(400, "permissions debe ser una lista de textos o un texto.")
    permissions = list(dict.fromkeys(p.strip() for p in permissions if p.strip()))
    if any(p not in PERMISSIONS for p in permissions):
        raise HTTPError(400, "Permiso desconocido.")
    if not PACKAGE_RE.fullmatch(package):
        raise HTTPError(400, "Nombre de paquete no válido (ej.: com.dominio.app, en minúsculas).")
    if not VERSION_RE.fullmatch(version):
        raise HTTPError(400, "Versión no válida (ej.: 1.0.0).")
    if orientation not in ORIENTATIONS:
        raise HTTPError(400, "Orientación no válida.")
    if color and not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        raise HTTPError(400, "Color no válido.")
    icon = decode_b64((body.get("icon") or "").split(",")[-1], 1048576, "Icono no válido.")
    if icon and (len(icon) > 1048576 or not valid_png(icon)):
        raise HTTPError(400, "El icono debe ser un PNG válido de hasta 1 MB y 2048×2048.")
    app_name = re.sub(r"\s*[\x00-\x1f\x7f-\x9f\u2028\u2029]+\s*", " ", str(body.get("app_name") or ""))
    cfg = {"package_name": package, "version": version, "orientation": orientation,
           "app_name": re.sub(r"\s+", " ", app_name).strip()[:28].rstrip() or "Mi App",
           "permissions": permissions, "status_bar_color": color,
           "icon": icon, "pdf_mode": "sections" if body.get("pdf_mode") == "sections" else "reader"}
    job = Job(kind)
    with ADMIT_LOCK:
        with LOCK:
            if sum(j.status in ("queued", "running") for j in JOBS.values()) >= MAX_PENDING_BUILDS:
                raise HTTPError(429, "Demasiadas compilaciones pendientes.")
        needed = len(data) + len(icon)
        if dir_size(JOBS_DIR) + needed > MAX_JOBS_DISK_BYTES:
            cleanup_expired()
            if dir_size(JOBS_DIR) + needed > MAX_JOBS_DISK_BYTES:
                raise HTTPError(507, "No hay espacio para otra compilación; espera a que caduquen las anteriores.")
        try:
            job.dir.mkdir(parents=True, exist_ok=True)
            source = job.dir / "source.bin"
            source.write_bytes(data)
            del data
            job.reserved_bytes = lease.reserved
            with LOCK:
                JOBS[job.id] = job
            threading.Thread(target=run_job, args=(job, name, source, cfg), daemon=True).start()
            lease.reserved = 0  # desde aquí libera run_job()
        except BaseException:
            job.reserved_bytes = 0
            with LOCK:
                JOBS.pop(job.id, None)
            shutil.rmtree(job.dir, onexc=lambda *_: None)
            raise
    return {"id": job.id, "status": "queued"}


def cleanup_expired():
    now = time.time()
    with LOCK:
        old = [j for j in JOBS.values()
               if j.finished and now - j.finished > JOB_TTL and j.active_downloads == 0 and not j.deleting]
        for job in old:
            job.deleting = True
    freed = 0
    for job in old:
        before, left = dir_size(job.dir), True
        try:
            if os.path.lexists(job.dir):
                shutil.rmtree(job.dir, onexc=lambda *_: None)
            left = os.path.lexists(job.dir)
            freed += max(0, before - (dir_size(job.dir) if left else 0))
        finally:
            with LOCK:
                if left:
                    job.deleting = False  # se reintentará
                else:
                    JOBS.pop(job.id, None)
    if freed:
        print(f"Limpieza: {freed} bytes liberados.", flush=True)


def cleanup_orphans():
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    isjunction = getattr(os.path, "isjunction", lambda _: False)
    for path in JOBS_DIR.iterdir():
        if path.is_symlink() or isjunction(path) or not path.is_dir():
            continue
        if re.fullmatch(r"[0-9a-fA-F]{32}", path.name) and path.name not in JOBS:
            shutil.rmtree(path, onexc=lambda *_: None)


def lock_instance():
    """Bloquea DATA; el archivo se conserva, solo se libera el descriptor."""
    DATA.mkdir(parents=True, exist_ok=True)
    handle = open(DATA / ".apkit.lock", "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise RuntimeError("Ya hay otra instancia de apkit usando este APKIT_DATA.") from None
    return handle


class Handler(BaseHTTPRequestHandler):
    timeout = 60

    def version_string(self):
        return f"apkit/{VERSION}"

    def end_headers(self):  # también cubre la descarga y los errores de http.server
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        super().end_headers()

    def check_origin(self):
        origin = self.headers.get("Origin")
        if origin is None:
            return
        try:
            url = urlsplit(origin)
            host = urlsplit("//" + self.headers.get("Host", ""))
            ok = (url.scheme == "http" and url.username is None and not url.path and "?" not in origin and "#" not in origin
                  and url.hostname is not None and (url.hostname, url.port or 80) == (host.hostname, host.port or 80))
        except ValueError:
            ok = False
        if not ok:
            self.close_connection = True
            raise HTTPError(403, "Origen no permitido.")

    def is_authorized(self):
        if not ACCESS_TOKEN:
            return True
        found = [self.headers.get("X-APKit-Token", "")]
        scheme, _, value = self.headers.get("Authorization", "").partition(" ")
        if scheme.lower() == "bearer":
            found.append(value.strip())
        # Análisis manual: una cookie ajena malformada no puede causar errores.
        for header in self.headers.get_all("Cookie", []):
            for part in header.split(";"):
                name, _, value = part.strip().partition("=")
                if name == "apkit_token":
                    found.append(value)
        return any([same_token(v) for v in found if v])

    def send(self, status, payload, mime="application/json", cookie=None):
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            if cookie is not None:
                self.send_header("Set-Cookie", cookie)
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(raw)
        except OSError:
            self.close_connection = True

    def do_HEAD(self):
        if not re.fullmatch(r"/api/builds/[0-9a-f]{32}/download", self.path.split("?")[0]):
            return self.send(404, {"detail": "Ruta no encontrada."})
        self.do_GET()

    def status_report(self):
        cleanup_expired()
        with LOCK:
            states = [j.status for j in JOBS.values()]
            pending = PENDING_BYTES
        return {"counts": {s: states.count(s) for s in ("queued", "running", "done", "error")},
                "pending_limit": MAX_PENDING_BUILDS, "pending_bytes": pending,
                "pending_bytes_limit": MAX_PENDING_SOURCE_BYTES, "disk_bytes": dir_size(JOBS_DIR),
                "disk_limit": MAX_JOBS_DISK_BYTES}

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/":
            if not FRONTEND.exists():
                return self.send(404, {"detail": "Falta frontend/index.html."})
            return self.send(200, FRONTEND.read_bytes(), "text/html; charset=utf-8")
        if path == "/api/health":
            report = health_report()
            # Al cliente solo le interesa si cada herramienta existe, no su ruta en este equipo.
            report["tools"] = {name: bool(tool_path) for name, tool_path in report["tools"].items()}
            report["version"] = VERSION
            report["auth_required"] = bool(ACCESS_TOKEN)
            return self.send(200, report)
        if path == "/api/status":
            if not self.is_authorized():
                return self.send(401, {"detail": "Se requiere autenticación."})
            return self.send(200, self.status_report())
        match = re.fullmatch(r"/api/builds/([0-9a-f]{32})(/download)?", path)
        if not match:
            return self.send(404, {"detail": "Ruta no encontrada."})
        if not self.is_authorized():
            return self.send(401, {"detail": "Se requiere autenticación."})
        cleanup_expired()
        info = stream = None
        # Todo se lee (y el APK se abre) bajo el mismo LOCK que usa la limpieza.
        with LOCK:
            job = JOBS.get(match[1])
            if job and not job.deleting:  # caducado y en pleno borrado: ya no existe
                info, apk = job.snapshot(), job.apk
                ready = info["status"] == "done" and apk is not None and apk.is_file()
                if ready and match[2]:
                    stream = apk.open("rb")
                    job.active_downloads += 1
        if info is None:
            return self.send(404, {"detail": "Compilación no encontrada o caducada."})
        if not match[2]:
            ip = share_ip(self.server.server_address[0]) if ready else None
            port = self.server.server_address[1]
            info["apk_available"] = ready
            info["download_url"] = f"http://{ip}:{port}/api/builds/{info['id']}/download" if ready and ip else None
            return self.send(200, info)
        if stream is None:
            if info["status"] == "done":
                return self.send(410, {"detail": "El APK ya no existe en el servidor. Vuelve a compilar."})
            return self.send(409, {"detail": "El APK aún no está listo."})
        try:
            with stream:
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.android.package-archive")
                self.send_header("Content-Length", str(os.fstat(stream.fileno()).st_size))
                self.send_header("Content-Disposition", f'attachment; filename="{apk.name}"')
                if self.close_connection:
                    self.send_header("Connection", "close")
                self.end_headers()
                if self.command != "HEAD":
                    shutil.copyfileobj(stream, self.wfile)
        except OSError:
            self.close_connection = True
        finally:  # fuera del with: el descriptor ya está cerrado cuando la limpieza puede borrar
            with LOCK:
                job.active_downloads -= 1

    def read_exact(self, length):
        """Lee hasta length bytes con un plazo total, no solo por cada recv."""
        deadline = time.monotonic() + UPLOAD_READ_TIMEOUT
        conn = getattr(self, "connection", None)
        timed = hasattr(conn, "gettimeout") and hasattr(conn, "settimeout")
        original = conn.gettimeout() if timed else None
        # read1 hace como mucho una lectura del socket; read() esperaría a llenar el bloque.
        read = self.rfile.read1 if isinstance(self.rfile, io.BufferedIOBase) else self.rfile.read
        chunks, received = [], 0
        try:
            while received < length:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                if timed:
                    conn.settimeout(max(0.1, min(original or remaining, remaining)))
                chunk = read(min(65536, length - received))
                if not chunk:
                    break
                chunks.append(chunk)
                received += len(chunk)
        except TimeoutError:
            self.close_connection = True
            raise HTTPError(408, "La subida tardó demasiado.") from None
        finally:
            if timed:
                try:
                    conn.settimeout(original)
                except OSError:  # socket ya cerrado (WinError 10038): no tapar el 408/400
                    pass
        return b"".join(chunks)

    def read_body(self, limit, limited=True, lease=None):
        """Con limited, el cupo y la reserva quedan en lease: los libera quien lo creó."""
        if "Transfer-Encoding" in self.headers:
            raise HTTPError(400, "Transfer-Encoding no admitido.")
        values = self.headers.get_all("Content-Length", [])
        if not values:
            raise HTTPError(411, "Falta Content-Length.")
        text = values[0]
        if len(values) > 1 or not (text.isascii() and text.isdigit()):
            raise HTTPError(400, "Content-Length no válido.")
        stripped = text.lstrip("0") or "0"
        if len(text) > 20 and len(stripped) <= 10:  # relleno de ceros absurdo
            raise HTTPError(400, "Content-Length no válido.")
        if len(stripped) > 10 or int(stripped) > limit:
            raise HTTPError(413, "La solicitud supera el límite permitido.")
        length = int(stripped)
        if limited:
            lease.take_slot()
            lease.resize(length)
        raw = self.read_exact(length)
        complete = len(raw) == length
        try:
            body = json.loads(raw)
        except (ValueError, RecursionError):
            body = None
        del raw
        if not complete or not isinstance(body, dict):
            raise HTTPError(400, "JSON no válido.")
        return body

    def login(self, body):
        ip, now = self.client_address[0], time.monotonic()
        token = body.get("token")
        with LOCK:
            # Purga en cada intento: como máximo AUTH_MAX_TRACKED entradas de 5 marcas.
            for key, stamps in list(AUTH_FAILURES.items()):
                alive = [t for t in stamps if now - t < AUTH_WINDOW]
                if alive:
                    AUTH_FAILURES[key] = alive
                else:
                    del AUTH_FAILURES[key]
            AUTH_OVERFLOW[:] = [t for t in AUTH_OVERFLOW if now - t < AUTH_WINDOW]
            recent = AUTH_FAILURES.get(ip, [])
            if len(recent) >= AUTH_MAX_FAILURES:
                raise HTTPError(429, "Demasiados intentos.")
            # Una IP nueva no desplaza a nadie. Un hueco queda reservado para el PC (LOCAL_IP),
            # que así conserva su límite propio y nunca depende del cupo compartido.
            others = len(AUTH_FAILURES) - (LOCAL_IP in AUTH_FAILURES)
            overflow = ip != LOCAL_IP and not recent and others >= AUTH_MAX_TRACKED - 1
            if overflow and len(AUTH_OVERFLOW) >= AUTH_OVERFLOW_MAX:
                raise HTTPError(429, "Demasiados intentos.")
            try:
                ok = isinstance(token, str) and (not ACCESS_TOKEN or same_token(token))
            except UnicodeError:
                ok = False
            if not ok:
                if overflow:
                    AUTH_OVERFLOW.append(now)
                else:
                    AUTH_FAILURES[ip] = recent + [now]
        if not isinstance(token, str):
            raise HTTPError(400, "token debe ser un texto.")
        if not ok:
            raise HTTPError(401, "Credenciales no válidas.")
        cookie = f"apkit_token={ACCESS_TOKEN}; HttpOnly; SameSite=Strict; Path=/" if ACCESS_TOKEN else None
        self.send(200, {"ok": True}, cookie=cookie)

    def do_POST(self):
        self.close_connection = True  # ningún rechazo deja un cuerpo pendiente en la conexión
        try:
            path = self.path.split("?")[0]
            if path not in ("/api/builds", "/api/validate", "/api/auth", "/api/logout"):
                raise HTTPError(404, "Ruta no encontrada.")
            media_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if media_type != "application/json":
                raise HTTPError(415, "Se esperaba application/json.")
            self.check_origin()
            protected = path in ("/api/builds", "/api/validate")
            if protected and not self.is_authorized():
                raise HTTPError(401, "Se requiere autenticación.")
            lease = Lease()
            try:
                body = self.read_body(MAX_REQUEST_BODY_BYTES if protected else MAX_AUTH_BODY_BYTES,
                                      limited=protected, lease=lease)
                if path == "/api/builds":
                    cleanup_expired()
                    status, reply = 202, create_build(body, lease)
                elif path == "/api/validate":
                    kind, name, data = read_input(body, lease)
                    lease.release_slot()
                    status, reply = 200, validate_source(kind, name, data, (body.get("package_name") or "").strip())
                    del data
            finally:
                lease.close()
            if path == "/api/auth":
                return self.login(body)
            if path == "/api/logout":
                return self.send(200, {"ok": True},
                                 cookie="apkit_token=; Max-Age=0; HttpOnly; SameSite=Strict; Path=/")
            self.send(status, reply)
        except HTTPError as exc:
            self.send(exc.status, {"detail": exc.detail})
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError):
            self.close_connection = True  # el cliente se fue: no hay a quién responder
            return
        except Exception as exc:
            self.log_error("%r", exc)
            self.send(500, {"detail": "Error interno del servidor."})


class BoundedHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    lock_handle = None

    def __init__(self, *args, **kwargs):
        self.slots = threading.Semaphore(MAX_HTTP_CONNECTIONS)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            body = '{"detail":"Servidor ocupado, reintenta."}'.encode()
            try:
                request.settimeout(1.0)
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Type: application/json\r\n"
                                b"Connection: close\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            threading.Thread(target=self.process_request_thread, args=(request, client_address),
                             daemon=self.daemon_threads).start()
        except BaseException:
            self.slots.release()
            self.shutdown_request(request)
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def server_close(self):
        try:
            super().server_close()
        finally:
            if self.lock_handle:
                self.lock_handle.close()

    def service_actions(self):
        cleanup_expired()


def check_limits():
    if MAX_PENDING_SOURCE_BYTES < MAX_REQUEST_BODY_BYTES:
        raise SystemExit("MAX_PENDING_SOURCE_BYTES debe cubrir al menos un cuerpo de tamaño máximo.")


def create_server(host=HOST, port=PORT):
    if ":" in host:
        raise SystemExit(f"Host no admitido: {host}. apkit v{VERSION} solo admite IPv4 "
                         "(127.0.0.1, 0.0.0.0 o una IP IPv4).")
    check_limits()
    check_token()
    handle = lock_instance()
    try:
        cleanup_orphans()
        server = BoundedHTTPServer((host, port), Handler)
    except BaseException:
        handle.close()
        raise
    server.lock_handle = handle
    return server


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--local", action="store_true")
    parser.add_argument("--port", type=int, choices=range(1, 65536), default=PORT, metavar="PUERTO")
    args = parser.parse_args()
    host = "127.0.0.1" if args.local else HOST
    with create_server(host, args.port) as server:
        bound = server.server_address[0]
        print(*startup_urls(bound, server.server_address[1]), sep="\n")
        print(*sdk_report(), sep="\n")
        if not ACCESS_TOKEN and not bound.startswith("127."):
            print("AVISO: sin autenticación en la red local. Define APKIT_TOKEN o usa --local para restringir el acceso.")
        server.serve_forever()
