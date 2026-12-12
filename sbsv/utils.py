import re

ESCAPE_MAP = {
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\f": "\\f",
    "\r": "\\r",
    '"': '\\"',
    "\\": "\\\\",
    "[": "\\[",
    "]": "\\]",
}

UNESCAPE_MAP = {escaped[1]: raw for raw, escaped in ESCAPE_MAP.items()}
_ESCAPE_TABLE = str.maketrans({k: v for k, v in ESCAPE_MAP.items() if k not in "[]"})
_BRACKETS = re.compile(r"[][]")
_ESCAPES = re.compile(r'\\.?|"', re.DOTALL)


def get_schema_id(*args) -> str:
    return "$".join(args)


def get_schema_name_list(schema: str) -> list:
    return schema.split("$")


def escape_str(s: str, quote: bool = False) -> str:
    escaped = s.translate(_ESCAPE_TABLE)
    if quote:
        return '"' + escaped + '"'
    if "[" not in escaped and "]" not in escaped:
        return escaped

    # Unmatched closers always precede any openers left on the stack.
    unmatched = []
    stack = []
    for match in _BRACKETS.finditer(escaped):
        if match[0] == "[":
            stack.append(match.start())
        elif stack:
            stack.pop()
        else:
            unmatched.append(match.start())
    if not unmatched and not stack:
        return escaped
    unmatched.extend(stack)
    parts = []
    start = 0
    for pos in unmatched:
        parts.append(escaped[start:pos])
        parts.append("\\")
        start = pos
    parts.append(escaped[start:])
    return "".join(parts)


def _decode_quoted(match) -> str:
    token = match[0]
    if token == '"':
        raise ValueError("Invalid quoted string: unescaped quote")
    if token == "\\":
        raise ValueError("Invalid quoted string: trailing escape")
    if token[1] not in UNESCAPE_MAP:
        raise ValueError(f"Invalid escape sequence: {token}")
    return UNESCAPE_MAP[token[1]]


def _decode_unquoted(match) -> str:
    token = match[0]
    return UNESCAPE_MAP.get(token[1:], token)


def unescape_str(s: str) -> str:
    stripped = s.strip()
    if stripped.startswith('"'):
        if len(stripped) < 2 or not stripped.endswith('"'):
            raise ValueError("Invalid quoted string: unterminated quote")
        inner = stripped[1:-1]
        if "\\" not in inner and '"' not in inner:
            return inner
        return _ESCAPES.sub(_decode_quoted, inner)
    if "\\" not in s:
        return s
    return _ESCAPES.sub(_decode_unquoted, s)
