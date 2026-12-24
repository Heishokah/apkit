"""Compila templates/webview-base/base.apk una sola vez (javac + d8 + aapt2 + zipalign, sin Gradle).

Referencia: JDK 17 y Build-Tools 34.0.0, con el Android SDK (ANDROID_HOME) y platforms;android-34.
    sdkmanager "build-tools;34.0.0" "platforms;android-34"
Uso: python build_template.py [--allow-other-versions]

El icono por defecto (res/mipmap-nodpi/ic_launcher.png) se genera aquí con la biblioteca estándar
(zlib + struct); no hay binarios inventados en el repositorio.
"""
import io, os, re, shutil, struct, subprocess, sys, time, zipfile, zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC, WORK, OUT = HERE / "src", HERE / "build", HERE / "base.apk"
MIN_SDK, TARGET_SDK = 21, 34  # target 34: con 35+ Android ignora el color de la barra de estado
REFERENCE_BUILD_TOOLS, REFERENCE_JDK = "34.0.0", 17
TOOL_NAMES = ("aapt2", "d8", "zipalign")  # siempre de la misma carpeta
OTHER_VERSIONS_FLAG = "--allow-other-versions"


def version_key(path):
    """(números, etapa, n): final > ext > rc > beta > alpha; los nombres desconocidos quedan al final."""
    match = re.fullmatch(r"(?:android-)?(\d+(?:\.\d+)*)(?:[-_ ]?(alpha|beta|rc|ext)[-_ ]?(\d+))?", path.name, re.I)
    if not match:
        return ([], -1, 0)
    stage = match[2].lower() if match[2] else None
    rank = {None: 4, "ext": 3, "rc": 2, "beta": 1, "alpha": 0}[stage]
    return ([int(n) for n in match[1].split(".")], rank, int(match[3] or 0))


def sdk_root():
    for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        if os.environ.get(var) and Path(os.environ[var]).is_dir():
            return Path(os.environ[var])
    sys.exit("Define ANDROID_HOME con la carpeta del Android SDK.")


def find_build_tools(root, names=("aapt2", "d8")):
    """Rutas de names, todas de una sola carpeta: la más alta <= TARGET_SDK que las tenga; si no, la más alta."""
    def tool(folder, name):
        return next((str(folder / (name + ext)) for ext in (".exe", ".bat", ".cmd", "")
                     if (folder / (name + ext)).is_file()), None)

    folders = sorted((f for f in (root / "build-tools").glob("*") if f.is_dir()), key=version_key, reverse=True)
    complete = [f for f in folders if all(tool(f, n) for n in names)]
    preferred = [f for f in complete if version_key(f)[0][:1] and version_key(f)[0][0] <= TARGET_SDK]
    if complete:
        chosen = (preferred or complete)[0]
        return [tool(chosen, n) for n in names]
    detail = "; ".join(f"{f.name}: falta {', '.join(n for n in names if not tool(f, n))}" for f in folders)
    sys.exit(f"Ninguna carpeta de build-tools tiene a la vez {' y '.join(names)} "
             f"({detail or 'no hay carpetas'}). Instala: sdkmanager \"build-tools;34.0.0\"")


def find_javac():
    """JAVA_HOME tiene prioridad sobre el PATH (evita caer en un JDK 8 que aparezca primero)."""
    home = os.environ.get("JAVA_HOME")
    candidates = [Path(home) / "bin" / "javac"] if home else []
    if shutil.which("javac"):
        candidates.append(Path(shutil.which("javac")))
    for cand in candidates:
        for path in (Path(str(cand) + ".exe"), cand):
            if path.is_file():
                return str(path)
    sys.exit("No encuentro javac: instala un JDK (no solo el JRE).")


def javac_major(javac):
    """javac 1.8.0_x -> 8; javac 17.0.x -> 17 (JDK 8 imprime la versión por stderr)."""
    result = subprocess.run([javac, "-version"], capture_output=True, text=True)
    match = re.search(r"javac\s+(?:1\.)?(\d+)", result.stdout + result.stderr)
    return int(match[1]) if match else 0


def javac_version(javac):
    result = subprocess.run([javac, "-version"], capture_output=True, text=True)
    return (result.stdout + result.stderr).strip()


def choose_toolchain(root, javac, allow_other=False):
    """(aapt2, d8, zipalign) para el CLI: JDK 17 y Build-Tools 34.0.0 salvo que se pida lo contrario."""
    reference = root / "build-tools" / REFERENCE_BUILD_TOOLS
    found = [next((str(reference / (n + ext)) for ext in (".exe", ".bat", ".cmd", "")
                   if (reference / (n + ext)).is_file()), None) for n in TOOL_NAMES]
    tools = found if all(found) else None
    major = javac_major(javac)
    problems = []
    if not tools:
        missing = ", ".join(n for n, path in zip(TOOL_NAMES, found) if not path)
        problems.append(f"Build-Tools {REFERENCE_BUILD_TOOLS} no está completa (falta {missing})")
    if major != REFERENCE_JDK:
        problems.append(f"se requiere JDK {REFERENCE_JDK} y javac es de la versión {major or 'desconocida'}")
    if problems and not allow_other:
        sys.exit("ERROR: " + "; ".join(problems) + f'. Instala sdkmanager "build-tools;{REFERENCE_BUILD_TOOLS}" '
                 f"y un JDK {REFERENCE_JDK}, o usa {OTHER_VERSIONS_FLAG}.")
    tools = tools or find_build_tools(root, TOOL_NAMES)  # otra carpeta, pero una sola
    print(f"JDK: {javac_version(javac)} ({Path(javac).resolve().parent.parent})")
    print(f"Build-Tools: {Path(tools[0]).parent.name} ({Path(tools[0]).parent})")
    if problems:
        print(f"AVISO ({OTHER_VERSIONS_FLAG}): combinación distinta de la de referencia: {'; '.join(problems)}.")
    return tools


def run_cli(build, argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv not in ([], [OTHER_VERSIONS_FLAG]):
        sys.exit(f"Uso: python build_template.py [{OTHER_VERSIONS_FLAG}]")
    build(bool(argv))


def find_android_jar(root):
    for folder in sorted((root / "platforms").glob("android-*"), key=version_key, reverse=True):
        api = version_key(folder)[0][:1]
        # 33+ por OnBackInvokedCallback; nunca por encima de TARGET_SDK.
        if (folder / "android.jar").is_file() and [33] <= api <= [TARGET_SDK]:
            return str(folder / "android.jar")
    sys.exit('Falta la plataforma Android 33 o 34. Ejecuta: sdkmanager "platforms;android-34"')


def run(cmd):
    cmd = [str(c) for c in cmd]
    print("$", " ".join(cmd))
    args = cmd
    if os.name == "nt" and cmd[0].lower().endswith((".bat", ".cmd")):
        args = f'cmd.exe /d /s /c "{subprocess.list2cmdline(cmd)}"'
    env = os.environ.copy()
    if env.get("JAVA_HOME"):  # d8.bat llama a "java": que sea el de JAVA_HOME
        env["PATH"] = str(Path(env["JAVA_HOME"], "bin")) + os.pathsep + env.get("PATH", "")
    if subprocess.run(args, env=env).returncode:
        sys.exit(f"Falló: {Path(cmd[0]).name}")


def write_png(path, size, pixel):
    """PNG RGBA de 8 bits con zlib + struct; pixel(x, y) devuelve (r, g, b)."""
    def chunk(tag, body):
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)

    raw = bytearray()
    for y in range(size):
        raw.append(0)  # filtro 0 por fila
        for x in range(size):
            raw += bytes(pixel(x, y)) + b"\xff"
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


def default_icon(path, size=192):
    """Marco índigo claro sobre fondo índigo profundo (colores de apkit)."""
    bg, fg = (0x4D, 0x4D, 0x8F), (0x7D, 0x7D, 0xFF)
    outer, inner = size // 4, 3 * size // 8

    def pixel(x, y):
        in_outer = outer <= x < size - outer and outer <= y < size - outer
        in_inner = inner <= x < size - inner and inner <= y < size - inner
        return fg if in_outer and not in_inner else bg

    write_png(path, size, pixel)


def read_entry(data, info):
    """Contenido de una entrada según el directorio central, sin fiarse del nombre de la cabecera local.

    En Windows, aapt2 puede dejar "assets/www\\index.html" en la cabecera local y "/" en el directorio
    central; ZipFile.read() rechaza esa diferencia.
    """
    name = info.orig_filename
    header = data[info.header_offset:info.header_offset + 30]
    if len(header) != 30:
        raise ValueError(f"Cabecera local truncada: {name}")
    fields = struct.unpack("<4sHHHHHIIIHH", header)
    if fields[0] != b"PK\x03\x04":
        raise ValueError(f"Firma local no válida: {name}")
    if 0xFFFFFFFF in (info.compress_size, info.file_size, fields[7], fields[8]):
        raise ValueError(f"ZIP64 no admitido: {name}")
    if info.flag_bits & 1:
        raise ValueError(f"Entrada cifrada: {name}")
    start = info.header_offset + 30 + fields[9] + fields[10]
    if start + info.compress_size > len(data):
        raise ValueError(f"Datos fuera del archivo: {name}")
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise ValueError(f"Compresión no admitida: {name}")
    payload = data[start:start + info.compress_size]
    if info.compress_type == zipfile.ZIP_DEFLATED:
        try:
            payload = zlib.decompress(payload, -zlib.MAX_WBITS)
        except zlib.error as exc:
            raise ValueError(f"Datos comprimidos dañados: {name} ({exc})") from None
    if len(payload) != info.file_size or zlib.crc32(payload) & 0xFFFFFFFF != info.CRC:
        raise ValueError(f"Tamaño o CRC incorrecto: {name}")
    return payload


def verify_apk(path):
    """CRC de todo y nombre local idéntico al central."""
    data = Path(path).read_bytes()
    with zipfile.ZipFile(path) as zf:
        for info in zf.infolist():
            size = struct.unpack_from("<H", data, info.header_offset + 26)[0]
            local = data[info.header_offset + 30:info.header_offset + 30 + size]
            if local != info.orig_filename.encode("utf-8" if info.flag_bits & 0x800 else "cp437"):
                raise ValueError(f"Nombre local distinto del central: {info.orig_filename}")
        if zf.testzip():
            raise ValueError(f"CRC incorrecto: {zf.testzip()}")


def resources_offset(data):
    """Byte donde empiezan los datos de resources.arsc, según su cabecera local."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        info = zf.getinfo("resources.arsc")
    name_len, extra_len = struct.unpack_from("<HH", data, info.header_offset + 26)
    if info.compress_type != zipfile.ZIP_STORED:
        raise ValueError("resources.arsc está comprimido")
    return info.header_offset + 30 + name_len + extra_len


def check_alignment(path):
    try:
        offset = resources_offset(Path(path).read_bytes())
    except KeyError:
        raise ValueError("Falta resources.arsc") from None
    if offset % 4:
        raise ValueError(f"resources.arsc no está alineado: byte {offset} (mod 4 = {offset % 4})")


def rewrite_apk(source, dest, extra=None, check=None, zipalign=None):
    """Reescribe source con rutas "/" y añade extra {nombre: bytes}. dest solo cambia si todo pasa.

    check(nombres) puede lanzar ValueError para rechazar el resultado. No conserva flags ni extra antiguos.
    Con zipalign (ruta), el resultado se alinea y se comprueba antes de sustituir dest.
    """
    data = Path(source).read_bytes()
    with zipfile.ZipFile(source) as zf:
        infos = zf.infolist()
    entries, seen = [], set()

    def add(name, payload, compress_type, date_time, external_attr):
        name = name.replace("\\", "/")
        if name.casefold() in seen:
            raise ValueError(f"Entrada duplicada tras normalizar: {name}")
        seen.add(name.casefold())
        entries.append((name, payload, compress_type, date_time, external_attr))

    for info in infos:
        add(info.orig_filename, read_entry(data, info), info.compress_type, info.date_time, info.external_attr)
    for name, payload in (extra or {}).items():
        add(name, payload, zipfile.ZIP_DEFLATED, time.localtime()[:6], 0o600 << 16)

    temp, aligned = Path(str(dest) + ".tmp"), Path(str(dest) + ".aligned")
    try:
        with zipfile.ZipFile(temp, "w") as out:
            for name, payload, compress_type, date_time, external_attr in entries:
                clean = zipfile.ZipInfo(name, date_time)
                clean.compress_type, clean.external_attr = compress_type, external_attr
                out.writestr(clean, payload)
                clean.external_attr = external_attr  # writestr sustituye un 0
        verify_apk(temp)
        if check:
            check({entry[0] for entry in entries})
        final = temp
        if zipalign:
            run([zipalign, "-f", "-p", "4", temp, aligned])  # run() termina el proceso si falla
            run([zipalign, "-c", "-v", "4", aligned])
            verify_apk(aligned)
            check_alignment(aligned)
            final = aligned
        os.replace(final, dest)
    finally:
        temp.unlink(missing_ok=True)
        aligned.unlink(missing_ok=True)


def check_contents(names):
    needed = {"AndroidManifest.xml", "resources.arsc", "classes.dex", "assets/www/index.html"}
    if needed - names or not any("ic_launcher" in n for n in names):
        raise ValueError("Al APK le faltan: " + ", ".join(sorted(needed - names)) + " (o el icono por defecto)")


def build(allow_other=False):
    root = sdk_root()
    javac, jar = find_javac(), find_android_jar(root)
    aapt2, d8, zipalign = choose_toolchain(root, javac, allow_other)
    shutil.rmtree(WORK, ignore_errors=True)
    (WORK / "classes").mkdir(parents=True)
    (WORK / "dex").mkdir()

    # Recursos de trabajo: src/res + icono generado (src/ no se modifica).
    res = WORK / "res"
    shutil.copytree(SRC / "res", res)
    default_icon(res / "mipmap-nodpi" / "ic_launcher.png")

    if javac_major(javac) >= 9:
        target = ["--release", "8"]
    else:  # JDK 8 no conoce --release
        target = ["-source", "8", "-target", "8"]
    run([javac, *target, "-proc:none", "-encoding", "UTF-8", "-classpath", jar, "-d", WORK / "classes",
         *SRC.rglob("*.java")])
    # Un solo .jar evita superar el límite de línea de comandos de cmd.exe con d8.bat.
    with zipfile.ZipFile(WORK / "classes.jar", "w") as zf:
        for path in (WORK / "classes").rglob("*.class"):
            zf.write(path, path.relative_to(WORK / "classes").as_posix())
    run([d8, "--min-api", MIN_SDK, "--lib", jar, "--output", WORK / "dex", WORK / "classes.jar"])
    run([aapt2, "compile", "--dir", res, "-o", WORK / "res.zip"])
    run([aapt2, "link", "-o", WORK / "linked.apk", "-I", jar, "--manifest", SRC / "AndroidManifest.xml",
         "-A", SRC / "assets", "--min-sdk-version", MIN_SDK, "--target-sdk-version", TARGET_SDK,
         "--version-code", "1", "--version-name", "1.0", WORK / "res.zip"])

    try:  # OUT no se toca hasta validar
        rewrite_apk(WORK / "linked.apk", OUT, {"classes.dex": (WORK / "dex" / "classes.dex").read_bytes()},
                    check_contents, zipalign)
    except (ValueError, zipfile.BadZipFile) as exc:
        sys.exit(f"No se generó base.apk: {exc}")
    print(f"\nListo: {OUT} ({OUT.stat().st_size // 1024} KB). Reinicia apkit y abre /api/health.")


def main(argv=None):
    try:
        run_cli(build, argv)
    finally:
        shutil.rmtree(WORK, ignore_errors=True)  # limpia temporales también si algo falla


if __name__ == "__main__":
    main()
