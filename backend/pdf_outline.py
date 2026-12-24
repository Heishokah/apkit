"""Marcadores (/Outlines) de PDF sencillos, solo con la biblioteca estándar.

Alcance deliberadamente limitado: objetos sin comprimir (sin /ObjStm), sin cifrado y destinos
explícitos [página /XYZ ...]. Ante cualquier otra cosa devuelve [] y la app usa miniaturas.

Limitación: los objetos se localizan buscando "N 0 obj" en todo el archivo; esa secuencia dentro de
un stream sin comprimir podría pisar el offset del objeto real.

Si se omite un nodo /Page o /Pages corrupto, el contador de páginas no avanza por las que contenía y
los marcadores siguientes pueden quedar desplazados. No se compensa con /Count: en un árbol dañado
ese valor tampoco es fiable.
"""
import re

_OBJ = re.compile(rb"(?<![0-9])(\d{1,10})[ \t\r\n]+\d{1,5}[ \t\r\n]+obj(?![A-Za-z])")
_WS = re.compile(rb"(?:[\x00\t\n\x0c\r ]|%[^\r\n]*)*")
_REF = re.compile(rb"(\d{1,10})[\x00\t\n\x0c\r ]+\d{1,5}[\x00\t\n\x0c\r ]+R(?![A-Za-z])")
_TOKEN = re.compile(rb"[^\x00\t\n\x0c\r ()<>\[\]{}/%]*")
_ESCAPES = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f"}
MAX_ITEMS = 500


class Ref(int):
    pass


class Name(str):
    pass


def _parse(data, pos, depth=0):
    """Devuelve (valor, posición siguiente)."""
    if depth > 30:
        raise ValueError("anidamiento excesivo")
    pos = _WS.match(data, pos).end()
    head = data[pos:pos + 2]
    if head == b"<<":
        result, pos = {}, pos + 2
        while True:
            pos = _WS.match(data, pos).end()
            if data[pos:pos + 2] == b">>":
                return result, pos + 2
            key, pos = _parse(data, pos, depth + 1)
            if not isinstance(key, Name):
                raise ValueError("clave no válida")
            result[key], pos = _parse(data, pos, depth + 1)
    if head[:1] == b"[":
        result, pos = [], pos + 1
        while True:
            pos = _WS.match(data, pos).end()
            if data[pos:pos + 1] == b"]":
                return result, pos + 1
            item, pos = _parse(data, pos, depth + 1)
            result.append(item)
    if head[:1] == b"(":
        out, level, pos = bytearray(), 1, pos + 1
        while pos < len(data):
            char = data[pos:pos + 1]
            pos += 1
            if char == b"\\":
                octal = re.compile(rb"[0-7]{1,3}").match(data, pos)
                if octal:
                    out.append(int(octal[0], 8) & 255)
                    pos = octal.end()
                    continue
                char = data[pos:pos + 1]
                pos += 1
                if char not in (b"\r", b"\n"):
                    out += _ESCAPES.get(char, char)
                continue
            level += {b"(": 1, b")": -1}.get(char, 0)
            if not level:
                return bytes(out), pos
            out += char
        raise ValueError("cadena sin cerrar")
    if head[:1] == b"<":
        end = data.index(b">", pos)
        digits = re.sub(rb"\s", b"", data[pos + 1:end]).decode("ascii")
        return bytes.fromhex(digits + "0" * (len(digits) % 2)), end + 1
    if head[:1] == b"/":
        match = _TOKEN.match(data, pos + 1)
        return Name(match[0].decode("latin-1")), match.end()
    ref = _REF.match(data, pos)
    if ref:
        return Ref(ref[1]), ref.end()
    match = _TOKEN.match(data, pos)
    if not match[0]:
        raise ValueError("token no válido")
    return match[0].decode("latin-1"), match.end()


def _text(raw):
    if raw.startswith((b"\xfe\xff", b"\xff\xfe")):
        return raw.decode("utf-16", errors="replace")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", errors="replace")
    return raw.decode("latin-1")


def extract_bookmarks(data: bytes):
    """[{"title": str, "page": int (desde 1)}] o [] si no se puede leer con seguridad."""
    if b"/Encrypt" in data or b"/ObjStm" in data:
        return []
    try:
        return _extract(data)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
        return []


def _extract(data):
    offsets = {}
    for match in _OBJ.finditer(data):
        offsets[int(match[1])] = match.end()  # una revisión incremental posterior gana
        if len(offsets) > 100_000:
            return []
    cache = {}

    def get(value):
        if not isinstance(value, Ref):
            return value
        if value not in cache:
            try:
                cache[value] = _parse(data, offsets[value])[0]
            except (ValueError, KeyError):
                cache[value] = None  # p. ej. texto dentro de un stream que parece un objeto
        return cache[value]

    catalog = None
    for number in offsets:
        if data[offsets[number]:offsets[number] + 400].find(b"/Catalog") >= 0:
            candidate = get(Ref(number))
            if isinstance(candidate, dict) and candidate.get("Type") == "Catalog":
                catalog = candidate
    if not catalog:
        return []

    pages, stack, seen = {}, [catalog.get("Pages")], set()
    count = 0
    while stack and len(seen) < 20_000:
        ref = stack.pop()
        if not isinstance(ref, Ref) or ref in seen:
            continue
        seen.add(ref)
        node = get(ref)
        if not isinstance(node, dict):
            continue  # nodo nulo o corrupto: se conservan los demás marcadores
        if node.get("Type") == "Page":
            count += 1
            pages[ref] = count
        else:
            kids = get(node.get("Kids"))
            if isinstance(kids, list):
                stack.extend(reversed(kids))

    result, visited = [], set()
    outlines = get(catalog.get("Outlines"))
    if not isinstance(outlines, dict):
        return []
    pending = [(outlines.get("First"), 0)]
    while pending and len(result) < MAX_ITEMS:
        ref, level = pending.pop()
        if not isinstance(ref, Ref) or ref in visited or level > 8:
            continue
        visited.add(ref)
        item = get(ref)
        if not isinstance(item, dict):
            continue
        dest = get(item.get("Dest"))
        action = get(item.get("A"))
        if dest is None and isinstance(action, dict) and action.get("S") == "GoTo":
            dest = get(action.get("D"))
        title = get(item.get("Title"))
        if isinstance(title, bytes) and isinstance(dest, list) and dest and dest[0] in pages:
            label = " ".join(_text(title).replace("\x00", "").split())[:120]
            if label:
                result.append({"title": "· " * level + label, "page": pages[dest[0]]})
        # LIFO: primero los hijos, después el hermano siguiente (orden del documento).
        pending.append((item.get("Next"), level))
        pending.append((item.get("First"), level + 1))
    return result
