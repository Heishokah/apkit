"""Compila templates/pdf-base/base.apk (javac + d8 + aapt2 + zipalign, sin Gradle).

Uso: python templates/pdf-base/build_template.py [--allow-other-versions]
Referencia: JDK 17 y Build-Tools 34.0.0.
Reutiliza las utilidades de templates/webview-base/build_template.py (SDK, JDK e icono PNG).
"""
import importlib.util
import shutil
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC, WORK, OUT = HERE / "src", HERE / "build", HERE / "base.apk"

COMMON = HERE.parent / "webview-base" / "build_template.py"
if not COMMON.is_file():
    sys.exit(f"Falta {COMMON}: pdf-base reutiliza sus utilidades de compilación.")
_spec = importlib.util.spec_from_file_location("webview_build", COMMON)
common = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(common)


def check_contents(names):
    missing = {"AndroidManifest.xml", "resources.arsc", "classes.dex", "assets/document.pdf",
               "assets/pdf_config.json"} - names
    if missing:
        raise ValueError("Al APK le faltan: " + ", ".join(sorted(missing)))


def build(allow_other=False):
    root = common.sdk_root()
    javac, jar = common.find_javac(), common.find_android_jar(root)
    aapt2, d8, zipalign = common.choose_toolchain(root, javac, allow_other)
    shutil.rmtree(WORK, ignore_errors=True)
    (WORK / "classes").mkdir(parents=True)
    (WORK / "dex").mkdir()
    res = WORK / "res"
    shutil.copytree(SRC / "res", res)
    common.default_icon(res / "mipmap-nodpi" / "ic_launcher.png")

    target = ["--release", "8"] if common.javac_major(javac) >= 9 else ["-source", "8", "-target", "8"]
    common.run([javac, *target, "-proc:none", "-encoding", "UTF-8", "-classpath", jar, "-d", WORK / "classes",
                *SRC.rglob("*.java")])
    # Un solo .jar evita superar el límite de línea de comandos de cmd.exe con d8.bat.
    with zipfile.ZipFile(WORK / "classes.jar", "w") as zf:
        for path in (WORK / "classes").rglob("*.class"):
            zf.write(path, path.relative_to(WORK / "classes").as_posix())
    common.run([d8, "--min-api", common.MIN_SDK, "--lib", jar, "--output", WORK / "dex", WORK / "classes.jar"])
    common.run([aapt2, "compile", "--dir", res, "-o", WORK / "res.zip"])
    common.run([aapt2, "link", "-o", WORK / "linked.apk", "-I", jar, "--manifest", SRC / "AndroidManifest.xml",
                "-A", SRC / "assets", "-0", "pdf", "--min-sdk-version", common.MIN_SDK,
                "--target-sdk-version", common.TARGET_SDK, "--version-code", "1", "--version-name", "1.0",
                WORK / "res.zip"])

    try:  # OUT no se toca hasta validar y alinear
        common.rewrite_apk(WORK / "linked.apk", OUT, {"classes.dex": (WORK / "dex" / "classes.dex").read_bytes()},
                           check_contents, zipalign)
    except (ValueError, zipfile.BadZipFile) as exc:
        sys.exit(f"No se generó base.apk: {exc}")
    print(f"\nListo: {OUT} ({OUT.stat().st_size // 1024} KB). Reinicia apkit y abre /api/health.")


def main(argv=None):
    try:
        common.run_cli(build, argv)
    finally:
        shutil.rmtree(WORK, ignore_errors=True)


if __name__ == "__main__":
    main()
