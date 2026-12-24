"""Análisis ligero de un único archivo .java (sin compilarlo)."""
import re

_NOISE = re.compile(r'"""[\s\S]*?"""|//[^\n]*|/\*[\s\S]*?(?:\*/|\Z)|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'')
_PACKAGE = re.compile(r"\bpackage\s+([\w$]+(?:\s*\.\s*[\w$]+)*)\s*;")
_FORBIDDEN = re.compile(r"(?<![\w$.])(androidx\s*\.|android\s*\.\s*support\s*\.)")
_TYPE = re.compile(r"(?<![\w$.])(class|interface|enum)\s+([^\W\d][\w$]*|\$[\w$]*)")
ACTIVITY_BASES = {"Activity", "ListActivity", "PreferenceActivity", "TabActivity", "ExpandableListActivity",
                  "NativeActivity", "AliasActivity"}
ACTIVITY_BASES |= {"android.app." + name for name in ACTIVITY_BASES}
JAVA_KEYWORDS = set("abstract assert boolean break byte case catch char class const continue default do double "
                    "else enum extends false final finally float for goto if implements import instanceof int "
                    "interface long native new null package private protected public return short static strictfp "
                    "super switch synchronized this throw throws transient true try void volatile while".split())


# Los text blocks requieren Java 15 y se compila con --release 8: no necesitan más tratamiento aquí.
def strip_java(code):
    """Sustituye comentarios y literales por espacios, conservando las posiciones."""
    return _NOISE.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), code)


def _top_level_types(bare):
    """[(nombre, modificadores, superclase)] de los tipos de primer nivel."""
    # Deja solo lo que está fuera de llaves; cada cuerpo se reduce a "{}".
    outside, depth = [], 0
    for char in bare:
        if char == "}":
            depth = max(0, depth - 1)
        if depth == 0:
            outside.append(char)
        if char == "{":
            depth += 1
    text = "".join(outside)
    types = []
    for match in _TYPE.finditer(text):
        start = max(text.rfind(c, 0, match.start()) for c in ";}") + 1
        end = text.find("{", match.end())
        header = text[match.end():end if end >= 0 else len(text)]
        previous = None
        while header != previous:  # quita genéricos, incluso anidados
            previous, header = header, re.sub(r"<[^<>]*>", "", header)
        parent = re.search(r"\bextends\s+([\w$]+(?:\s*\.\s*[\w$]+)*)", header)
        types.append((match[2], set(text[start:match.start()].split()),
                      re.sub(r"\s", "", parent[1]) if parent and match[1] == "class" else None))
    return types


def analyze(data: bytes):
    """Devuelve dict: errors, code (sin BOM), package (o None), public_class, activity."""
    result = {"errors": [], "code": "", "package": None, "public_class": None, "activity": None}
    try:
        code = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        result["errors"].append("El archivo Java no está en UTF-8. Guárdalo como UTF-8.")
        return result
    bare = strip_java(code)
    result["code"] = code
    if _FORBIDDEN.search(bare):
        result["errors"].append("Este motor no incluye AndroidX ni android.support (requieren Gradle). "
                                "Usa las clases del SDK, por ejemplo android.app.Activity.")
    package = _PACKAGE.search(bare)
    if package:
        result["package"] = re.sub(r"\s", "", package[1])
    types = _top_level_types(bare)
    if not types:
        result["errors"].append("No se encontró ninguna declaración de clase Java.")
        return result
    result["public_class"] = next((name for name, mods, _ in types if "public" in mods), None)

    activities = set()
    for _ in types:  # herencia entre clases del mismo archivo
        activities |= {name for name, _, parent in types if parent in ACTIVITY_BASES or parent in activities}
    candidates = [(name, mods) for name, mods, _ in types if name in activities and "abstract" not in mods]
    result["activity"] = next((name for name, mods in candidates if "public" in mods), None)
    if not candidates:
        result["errors"].append("Ninguna clase extiende android.app.Activity: la app no tendría pantalla de inicio.")
    elif not result["activity"]:
        result["errors"].append("La clase que extiende Activity debe ser public para que Android pueda abrirla.")
    return result


def with_package(code, package):
    """Inserta 'package x;' antes del primer elemento real, en su misma línea (no desplaza números)."""
    first = re.search(r"\S", strip_java(code))
    position = first.start() if first else 0
    return f"{code[:position]}package {package}; {code[position:]}"
