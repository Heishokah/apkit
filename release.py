"""Crea dist/apkit_v{VERSION}.zip con lista blanca, inventario exacto y autoverificación.

Uso: python release.py [--allow-unaligned]
--allow-unaligned empaqueta aunque resources.arsc de un base.apk no esté alineado a 4 bytes
(solo para un ZIP de trabajo, antes de regenerar las plantillas en Windows 11).
"""
import ast, io, os, struct, sys, zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PATTERNS = [".gitignore", "LICENSE.md", "README.md", "SECURITY.md", "requirements.txt", "release.py", "backend/*.py",
            "backend/tests/*.py", "frontend/index.html"]
for _t in ("webview-base", "pdf-base"):
    PATTERNS += [f"templates/{_t}/{n}" for n in ("base.apk", "build_template.py", "src/**/*")]
BANNED_PARTS = {"data", "__pycache__", "build", ".git"}
BANNED_SUFFIXES = (".pyc", ".pyo", ".pyd", ".keystore", ".jks", ".idsig")
REQUIRED = ["backend/main.py", "frontend/index.html", "requirements.txt", "README.md",
            "templates/webview-base/base.apk", "templates/pdf-base/base.apk"]
# Inventario exacto del release: si cambia el proyecto, se actualiza aquí a propósito.
EXPECTED_FILES = frozenset({
    ".gitignore",
    "LICENSE.md",
    "README.md",
    "SECURITY.md",
    "backend/__init__.py",
    "backend/java_source.py",
    "backend/main.py",
    "backend/pdf_outline.py",
    "backend/tests/__init__.py",
    "backend/tests/test_backend.py",
    "backend/tests/test_frontend.py",
    "frontend/index.html",
    "release.py",
    "requirements.txt",
    "templates/pdf-base/base.apk",
    "templates/pdf-base/build_template.py",
    "templates/pdf-base/src/AndroidManifest.xml",
    "templates/pdf-base/src/assets/document.pdf",
    "templates/pdf-base/src/assets/pdf_config.json",
    "templates/pdf-base/src/java/com/apkit/pdf/PdfActivity.java",
    "templates/pdf-base/src/res/values/colors.xml",
    "templates/pdf-base/src/res/values/styles.xml",
    "templates/webview-base/base.apk",
    "templates/webview-base/build_template.py",
    "templates/webview-base/src/AndroidManifest.xml",
    "templates/webview-base/src/assets/www/index.html",
    "templates/webview-base/src/java/com/apkit/base/MainActivity.java",
    "templates/webview-base/src/res/values/colors.xml",
    "templates/webview-base/src/res/values/styles.xml",
})


def read_version():
    tree = ast.parse((ROOT / "backend/main.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "VERSION" for t in node.targets):
            return ast.literal_eval(node.value)
    raise ValueError("No se encontró VERSION.")


def banned(name):
    return bool(BANNED_PARTS & set(name.split("/"))) or name.lower().endswith(BANNED_SUFFIXES)


def check_zip(data):
    """CRC, duplicados y cabeceras locales frente al directorio central."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        seen = set()
        for info in archive.infolist():
            name = info.filename
            if name.casefold() in seen:
                raise ValueError(f"Entrada duplicada o colisión: {name}")
            seen.add(name.casefold())
            head = data[info.header_offset:info.header_offset + 30]
            if len(head) != 30 or head[:4] != b"PK\x03\x04":
                raise ValueError(f"Cabecera local inválida: {name}")
            flags, method = struct.unpack_from("<HH", head, 6)
            size = struct.unpack_from("<H", head, 26)[0]
            local = data[info.header_offset + 30:info.header_offset + 30 + size]
            central = info.orig_filename.encode("utf-8" if info.flag_bits & 0x800 else "cp437")
            if local != central or method != info.compress_type or (flags ^ info.flag_bits) & 0x809:
                raise ValueError(f"Discrepancia en {name}: local={local!r} flags={flags:#x}; "
                                 f"central={central!r} flags={info.flag_bits:#x}")
        bad = archive.testzip()
        if bad:
            raise ValueError(f"CRC incorrecto: {bad}")


def check_alignment(data):
    """resources.arsc sin comprimir y con sus datos en un múltiplo de 4 (requisito de Android 11+)."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if "resources.arsc" not in archive.namelist():
            raise ValueError("falta resources.arsc")
        info = archive.getinfo("resources.arsc")
    name_len, extra_len = struct.unpack_from("<HH", data, info.header_offset + 26)
    offset = info.header_offset + 30 + name_len + extra_len
    if info.compress_type != zipfile.ZIP_STORED:
        raise ValueError("resources.arsc está comprimido")
    if offset % 4:
        raise ValueError(f"resources.arsc empieza en el byte {offset} (mod 4 = {offset % 4})")


def check_inventory(names):
    extra, missing = sorted(set(names) - EXPECTED_FILES), sorted(EXPECTED_FILES - set(names))
    if extra or missing:
        detail = [f"sobra {n}" for n in extra] + [f"falta {n}" for n in missing]
        raise ValueError("El inventario no coincide con EXPECTED_FILES: " + "; ".join(detail))


def build(allow_unaligned=False):
    prefix = f"apkit_v{read_version()}/"
    final = ROOT / "dist" / f"{prefix[:-1]}.zip"
    temp = final.with_suffix(".tmp")
    final.parent.mkdir(exist_ok=True)
    files = {}
    for pattern in PATTERNS:
        for path in ROOT.glob(pattern):
            name = path.relative_to(ROOT).as_posix()
            linked = any(p.is_symlink() for p in [path, *path.parents] if ROOT in p.parents)
            if path.is_file() and not linked and not banned(name):
                files[name] = path
    try:
        missing = [n for n in REQUIRED if n not in files]
        if missing:
            raise ValueError(f"Faltan: {', '.join(missing)}")
        with zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED) as archive:
            for name in sorted(files):
                archive.write(files[name], prefix + name)
        data = temp.read_bytes()
        check_zip(data)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if any(banned(n.removeprefix(prefix)) for n in archive.namelist()):
                raise ValueError("Hay entradas prohibidas.")
            for name in REQUIRED[-2:]:
                apk = archive.read(prefix + name)
                try:
                    check_zip(apk)
                except (ValueError, zipfile.BadZipFile) as exc:
                    raise ValueError(f"{name}: {exc}") from None
                try:
                    check_alignment(apk)
                except ValueError as exc:
                    hint = (f"{name}: {exc}. Regenéralo en Windows 11 con "
                            f"python {name.rsplit('/', 1)[0]}/build_template.py")
                    if not allow_unaligned:
                        raise ValueError(hint) from None
                    print(f"AVISO (--allow-unaligned): {hint}", file=sys.stderr)
        check_inventory(files)
        os.replace(temp, final)
    finally:
        temp.unlink(missing_ok=True)
    return final


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["--allow-unaligned"]):
        sys.exit("Uso: python release.py [--allow-unaligned]")
    try:
        print(build(allow_unaligned=bool(sys.argv[1:])))
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        sys.exit(f"ERROR: {exc}")
