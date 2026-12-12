import heapq
import re
from operator import attrgetter
from typing import Any, Callable, Dict, List, Optional, Set, TextIO, Tuple

from .utils import unescape_str

try:
    from . import _native
except ImportError:
    _native = None


def native_available() -> bool:
    return _native is not None


NAME_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
BUILTIN_TYPES = frozenset(("str", "int", "float", "bool", "null", "hex"))


def validate_name(name: str, context: str):
    if NAME_PATTERN.match(name) is None:
        raise ValueError(f"Invalid {context} name '{name}': use only [A-Za-z0-9_-]")


_FLAT_TOKEN = re.compile(r"\[([^\[\]]*)\]")
_DELIMITER = re.compile(r'[\[\]"\\]')
_WHITESPACE = re.compile(r"\s")
_QUOTE_PREFIX = re.compile(r"\s*(?:\S+\s+)?")


class _TokenError(ValueError):
    def __init__(self, message: str, tokens: List[str], partial: Optional[str]):
        super().__init__(message)
        self.tokens = tokens
        self.partial = partial


class lexer:
    @staticmethod
    def tokenize(
        line: str, strict: bool = False, keep_empty: bool = False
    ) -> List[str]:
        if "\\" not in line and '"' not in line:
            tokens = _FLAT_TOKEN.findall(line)
            # Every bracket must belong to a flat pair. Otherwise use the
            # nesting-aware scanner, including for malformed input.
            if len(tokens) == line.count("[") == line.count("]"):
                return [
                    token for token in map(str.strip, tokens) if token or keep_empty
                ]

        result = []
        level = 0
        start = 0
        escaped = -1
        quote = False
        for match in _DELIMITER.finditer(line):
            pos = match.start()
            if pos == escaped:
                continue
            char = match[0]
            if char == "\\":
                if level:
                    escaped = pos + 1
            elif char == '"':
                # Only a whole token or the first value after a key may
                # start a quoted string. Quotes in unquoted prose are literal.
                if level and (quote or _QUOTE_PREFIX.fullmatch(line, start, pos)):
                    quote = not quote
            elif not quote:
                if char == "[":
                    if level == 0:
                        start = pos + 1
                    level += 1
                elif level == 0:
                    if strict:
                        raise _TokenError(
                            "Invalid data: unmatched closing bracket", result, None
                        )
                else:
                    level -= 1
                    if level == 0:
                        token = line[start:pos].strip()
                        if token or keep_empty:
                            result.append(token)

        if strict and level:
            detail = "quoted string" if quote else "bracket"
            raise _TokenError(
                f"Invalid data: unterminated {detail}", result, line[start:].strip()
            )
        return result

    @staticmethod
    def token_split(token: str, delimiter: Optional[str]) -> Tuple[str, str]:
        tokens = token.split(delimiter, maxsplit=1)
        if len(tokens) == 0:
            return "", ""
        if len(tokens) == 1:
            return unescape_str(tokens[0].strip()), ""
        return unescape_str(tokens[0].strip()), tokens[1].strip()

    @staticmethod
    def token_split_default(token: str) -> Tuple[str, str]:
        return lexer.token_split(token, None)

    @staticmethod
    def token_split_schema(token: str) -> Tuple[str, str]:
        return lexer.token_split(token, ":")


class SbsvData(dict):
    __slots__ = ("schema_name", "id")

    schema_name: str
    id: int

    def __init__(
        self,
        schema_name: str,
        data: Optional[Dict[str, Any]] = None,
        id: int = -1,
    ):
        if data:
            self.update(data)
        self.schema_name = schema_name
        self.id = id

    @property
    def data(self) -> "SbsvData":
        return self

    def __str__(self) -> str:
        return (
            f"[schema {self.schema_name}] [id {self.id}] "
            f"[data {dict.__repr__(self)}]"
        )

    def __repr__(self) -> str:
        return f"SbsvData({self.__str__()})"

    def get_id(self) -> int:
        return self.id

    def set_id(self, id: int):
        self.id = id

    def get_name(self) -> str:
        return self.schema_name


class SbsvDataType:
    name: str
    name_with_tag: str
    type: str
    nullable: bool
    converter: Callable[[str], Any]
    is_list: bool

    def __init__(
        self,
        name_with_tag: str,
        type: str,
        custom_types: Optional[Dict[str, Callable[[str], Any]]] = None,
    ):
        self.nullable = name_with_tag.endswith("?")
        if self.nullable:
            name_with_tag = name_with_tag[:-1]
        self.name_with_tag = name_with_tag
        if "$" in self.name_with_tag:
            tokens = self.name_with_tag.split("$")
            for token in tokens:
                validate_name(token, "schema field")
            self.name = tokens[0]
        else:
            validate_name(name_with_tag, "schema field")
            self.name = name_with_tag
        self.type = type
        sub_type = self.list_sub_type(type)
        self.is_list = sub_type is not None
        if sub_type is None:
            self.converter = self.add_converter(type, custom_types or {})
        else:
            convert = SbsvDataType(sub_type, sub_type, custom_types).convert
            self.converter = lambda x: [
                convert(v) for v in lexer.tokenize(x, strict=True)
            ]

    @staticmethod
    def to_bool(value: str) -> bool:
        value = value.strip().lower()
        if value in ["t", "true", "y", "yes", "1"]:
            return True
        elif value in ["f", "false", "n", "no", "0"]:
            return False
        raise ValueError(f"Invalid boolean value: {value}")

    @staticmethod
    def to_null(value: str) -> None:
        if value.strip().lower() == "null":
            return None
        raise ValueError(f"Invalid null value: {value}")

    @staticmethod
    def list_sub_type(type: str) -> Optional[str]:
        if not type.startswith("list"):
            return None
        if not type.startswith("list[") or not type.endswith("]"):
            raise ValueError(f"Invalid list type: {type}")
        sub_type = type[5:-1]
        if sub_type == "":
            raise ValueError(f"Invalid list type: {type}")
        return sub_type

    def add_converter(
        self, type: str, custom_types: Dict[str, Callable[[str], Any]]
    ) -> Callable[[str], Any]:
        # Primitive types
        if type == "int":
            return int
        if type == "float":
            return float
        if type == "str":
            return str
        if type == "bool":
            return SbsvDataType.to_bool
        if type == "null":
            return SbsvDataType.to_null
        if type == "hex":
            return lambda value: int(value, 16)
        # Custom types
        if type in custom_types:
            return custom_types[type]
        # Unsupported types
        raise ValueError(f"Unsupported type: {type}")

    def convert(self, value: str) -> Any:
        if value == "" and self.nullable:
            return None
        if not self.is_list and (value.startswith('"') or "\\" in value):
            value = unescape_str(value)
        return self.converter(value)


class SchemaBody:
    original: str
    schema: List[SbsvDataType]

    def __init__(
        self,
        schema_body: Optional[str] = None,
        tokens: Optional[List[str]] = None,
        custom_types: Optional[Dict[str, Callable[[str], Any]]] = None,
    ):
        if tokens is None:
            if schema_body is None:
                raise ValueError("schema_body or tokens is required")
            tokens = lexer.tokenize(schema_body, strict=True)
        self.original = (
            schema_body if schema_body is not None else SchemaBody.format_tokens(tokens)
        )
        if custom_types is None:
            custom_types = {}
        self.schema = [self.parse_schema_token(token, custom_types) for token in tokens]

    @staticmethod
    def format_tokens(tokens: List[str]) -> str:
        return " ".join([f"[{token}]" for token in tokens])

    @staticmethod
    def parse_schema_token(
        token: str, custom_types: Dict[str, Callable[[str], Any]]
    ) -> SbsvDataType:
        key, value = lexer.token_split_schema(token)
        if key == "":
            raise ValueError(f"Invalid schema token [{token}]: empty name")
        if value == "":
            raise ValueError(f"Invalid schema token [{token}]: missing type annotation")
        return SbsvDataType(key, value, custom_types)

    def parse(self, tokens: List[str]) -> Dict[str, Any]:
        result = {}
        self.parse_into(tokens, 0, result)
        return result

    def parse_into(self, tokens: List[str], offset: int, result: Dict[str, Any]):
        if len(tokens) - offset < len(self.schema):
            raise ValueError(
                "Invalid data: expected at least "
                f"{len(self.schema)} fields, got {len(tokens) - offset} "
                f"in {self.format_tokens(tokens[offset:])}"
            )

        start = offset
        for field in self.schema:
            while start < len(tokens):
                elem = tokens[start]
                start += 1
                if not elem:
                    continue
                parts = elem.split(None, 1)
                key = parts[0] if parts else ""
                if key.startswith('"') or "\\" in key:
                    key = unescape_str(key)
                if not key:
                    raise ValueError(f"Invalid data token [{elem}]: empty name")
                if field.name != key:
                    continue
                value = parts[1].strip() if len(parts) > 1 else ""
                if not value and not field.nullable:
                    raise ValueError(
                        f"Invalid data token [{elem}]: empty value for "
                        f"non-nullable key '{field.name}'"
                    )
                try:
                    result[field.name_with_tag] = field.convert(value)
                except Exception as e:
                    raise ValueError(
                        f"Invalid value for key '{field.name}' "
                        f"as type '{field.type}': {value!r}"
                    ) from e
                break
            else:
                raise ValueError(
                    f"Invalid data: missing key '{field.name}' "
                    f"in {self.format_tokens(tokens[offset:])}"
                )


class Schema:
    original: str
    name: str
    schema: List[SbsvDataType]
    body: SchemaBody
    data: List[SbsvData]

    def __init__(
        self,
        s: str,
        custom_types: Optional[Dict[str, Callable[[str], Any]]] = None,
    ):
        self.original = s
        self.data = []
        tokens = lexer.tokenize(s, strict=True)
        if len(tokens) == 0:
            raise ValueError(f"Invalid schema {s}: too short")
        validate_name(tokens[0], "schema")
        parts = [tokens[0]]
        while len(parts) < len(tokens):
            token = tokens[len(parts)]
            if ":" in token:
                break
            key, value = lexer.token_split_default(token)
            if value:
                raise ValueError(
                    f"Invalid schema token [{token}]: missing type annotation"
                )
            validate_name(key, "sub-schema")
            parts.append(key)
        self.name = "$".join(parts)
        self.body = SchemaBody(tokens=tokens[len(parts) :], custom_types=custom_types)
        self.schema = self.body.schema
        if self.schema and self.schema[0].nullable:
            raise ValueError(
                f"Invalid schema {s}: first body field "
                f"'{self.schema[0].name_with_tag}' cannot be nullable"
            )

    @staticmethod
    def need_parsing(s: str) -> bool:
        return s.startswith("[") and s.endswith("]")

    @staticmethod
    def split_header(tokens: List[str], start: int) -> Tuple[Optional[str], int]:
        end = start
        while end < len(tokens) and tokens[end] and not _WHITESPACE.search(tokens[end]):
            end += 1
        body = end
        if body < len(tokens) and not tokens[body]:
            while body < len(tokens) and not tokens[body]:
                body += 1
            if body < len(tokens) and not _WHITESPACE.search(tokens[body]):
                # A blank between names cannot create a valid schema path.
                return None, body
        if end == start:
            return None, body
        if end == start + 1:
            return tokens[start], body
        return "$".join(tokens[start:end]), body


class IgnorePrefix:
    original: str
    tokens: List[Tuple[str, Optional[SbsvDataType]]]
    save_ignored: bool

    def __init__(
        self,
        prefix: str,
        save_ignored: bool = False,
        custom_types: Optional[Dict[str, Callable[[str], Any]]] = None,
    ):
        self.original = prefix
        tokens = lexer.tokenize(prefix, strict=True)
        if len(tokens) == 0:
            raise ValueError(f"Invalid ignore prefix {prefix}: too short")
        self.tokens = list()
        self.save_ignored = save_ignored
        if custom_types is None:
            custom_types = dict()
        for token in tokens:
            if not token.startswith("$"):
                self.tokens.append((token, None))
                continue
            key, value = lexer.token_split_schema(token)
            validate_name(key[1:], "ignored prefix")
            if value == "":
                value = "str"
            schema_type = SbsvDataType(key[1:], value, custom_types)
            schema_type.name_with_tag = key
            schema_type.name = key
            self.tokens.append((key, schema_type))

    def parse_into(self, tokens: List[str], row: SbsvData):
        if len(tokens) < len(self.tokens):
            raise ValueError(
                "Invalid data: expected at least "
                f"{len(self.tokens)} ignored prefix fields, got {len(tokens)} "
                f"in {SchemaBody.format_tokens(tokens)}"
            )
        for i, (expected, schema_type) in enumerate(self.tokens):
            actual = tokens[i]
            if schema_type is None:
                if actual != expected:
                    raise ValueError(
                        f"Invalid ignored prefix token [{actual}]: "
                        f"expected [{expected}]"
                    )
                continue
            if self.save_ignored:
                try:
                    row[expected] = schema_type.convert(actual)
                except Exception as e:
                    raise ValueError(
                        f"Invalid ignored prefix value for key '{schema_type.name}' "
                        f"as type '{schema_type.type}': {actual!r}"
                    ) from e


class body_parser:
    body: SchemaBody
    custom_types: Dict[str, Callable[[str], Any]]

    def __init__(
        self,
        schema_body: str,
        custom_types: Optional[Dict[str, Callable[[str], Any]]] = None,
    ):
        self.custom_types = custom_types.copy() if custom_types else {}
        self.body = SchemaBody(schema_body, custom_types=self.custom_types)

    def loads(self, s: str) -> Dict[str, Any]:
        return self.parse_tokens(lexer.tokenize(s, strict=True))

    def parse_tokens(self, tokens: List[str]) -> Dict[str, Any]:
        return self.body.parse(tokens)

    def add_custom_type(self, type_name: str, type_function: Callable[[str], Any]):
        self.custom_types[type_name] = type_function
        return self


class parser:
    schema: Dict[str, Schema]
    schema_prefixes: Set[str]
    ignore_unknown: bool
    ignored_prefix: Optional[IgnorePrefix]
    schema_roots: Set[str]
    custom_types: Dict[str, Callable[[str], Any]]
    data: List[SbsvData]
    groups: Dict[str, Tuple[Schema, Schema, List[Tuple[int, int]]]]
    group_start: Dict[str, int]
    group_end: Dict[str, str]
    result: dict

    def __init__(
        self,
        ignore_unknown: bool = True,
        use_native: bool = True,
        *,
        strict_native: bool = False,
    ):
        if strict_native and not use_native:
            raise ValueError("strict_native=True requires use_native=True")
        if strict_native and _native is None:
            raise RuntimeError("strict_native=True requires the native extension")
        self.strict_native = strict_native
        self.reset_fallback_stats()
        self.schema = dict()
        self.schema_prefixes = set()
        self.ignore_unknown = ignore_unknown
        self.use_native = use_native
        self.schema_roots = set()
        self.ignored_prefix = None
        self.custom_types = dict()
        self.data = list()
        self.result = dict()
        self.groups = dict()
        self.group_start = dict()
        self.group_end = dict()
        self._native_backend = None

    # New parser with the same configuration and independent result state.
    def clone(self) -> "parser":
        result = parser(
            self.ignore_unknown, self.use_native, strict_native=self.strict_native
        )
        for type_name, converter in self.custom_types.items():
            result.add_custom_type(type_name, converter)
        if self.ignored_prefix is not None:
            result.ignore_prefix(
                self.ignored_prefix.original,
                self.ignored_prefix.save_ignored,
            )
        for schema in self.schema.values():
            result.add_schema(schema.original)
        for group_name, (start_schema, end_schema, _) in self.groups.items():
            result.add_group(group_name, start_schema.name, end_schema.name)
        return result

    @staticmethod
    def _build_parse_error_message(
        original_error: Exception,
        line_number: Optional[int] = None,
        schema_name: Optional[str] = None,
        line: Optional[str] = None,
    ) -> str:
        error_message = str(original_error)
        context = list()
        if line_number is not None:
            context.append(f"line={line_number}")
        if schema_name is not None:
            context.append(f"schema={schema_name}")
        if line is not None:
            context.append(f"input={line!r}")
        if len(context) == 0:
            return error_message
        return f"Parse error ({', '.join(context)}): {error_message}"

    def get_global_id(self) -> int:
        return len(self.data)

    def match_schema(
        self, name: Optional[str], line_number: Optional[int] = None
    ) -> Optional[Schema]:
        schema = self.schema.get(name) if name is not None else None
        if schema is None and not self.ignore_unknown:
            schema_name = name if name is not None else "<missing>"
            raise ValueError(f"Unknown schema '{schema_name}'")
        return schema

    def _raise_if_schema_exists(self, method_name: str):
        if self.schema:
            raise ValueError(f"{method_name}() must be called before add_schema()")

    def add_schema(self, schema: str):
        sc = Schema(schema, custom_types=self.custom_types)
        name = sc.name
        if name in self.schema:
            raise ValueError(f"Schema '{name}' already exists")
        # A conflict is either a registered ancestor or a registered descendant.
        # Look up ancestors by component, not by comparing every pair of names.
        parts = name.split("$")
        prefixes = ["$".join(parts[:i]) for i in range(1, len(parts))]
        for prefix in prefixes:
            if prefix in self.schema:
                raise ValueError(
                    f"Schema '{name}' conflicts with existing schema '{prefix}'"
                )
        if name in self.schema_prefixes:
            existing = next(k for k in self.schema if k.startswith(name + "$"))
            raise ValueError(
                f"Schema '{name}' conflicts with existing schema '{existing}'"
            )

        self.schema[name] = sc
        self.schema_roots.add(parts[0])
        self.schema_prefixes.update(prefixes)
        self._native_backend = None
        return self

    def ignore_prefix(self, prefix: str, save_ignored: bool = False):
        self._raise_if_schema_exists("ignore_prefix")
        self.ignored_prefix = IgnorePrefix(prefix, save_ignored, self.custom_types)
        self._native_backend = None
        return self

    def add_custom_type(self, type_name: str, type_function: Callable[[str], Any]):
        self._raise_if_schema_exists("add_custom_type")
        validate_name(type_name, "custom type")
        if type_name in BUILTIN_TYPES:
            raise ValueError(f"Cannot replace built-in type '{type_name}'")
        if not callable(type_function):
            raise TypeError("custom type converter must be callable")
        self.custom_types[type_name] = type_function
        self._native_backend = None
        return self

    def add_group(self, group_name: str, start_schema: str, end_schema: str):
        if Schema.need_parsing(start_schema):
            start_schema = Schema(start_schema, custom_types=self.custom_types).name
        if Schema.need_parsing(end_schema):
            end_schema = Schema(end_schema, custom_types=self.custom_types).name

        self.groups[group_name] = (
            self.schema[start_schema],
            self.schema[end_schema],
            list(),
        )
        self.group_start[start_schema] = -1
        self.group_end[end_schema] = group_name

    def get_group_index(self, group_name: str) -> List[Tuple[int, int]]:
        return self.groups[group_name][2].copy()

    def iter_group(self, group_name: str):
        for start, end in self.groups[group_name][2]:
            yield self.data[start : end + 1]

    def post_process(self):
        for start_schema, _, indices in self.groups.values():
            start = self.group_start[start_schema.name]
            if start >= 0:
                indices.append((start, len(self.data) - 1))
        for name, schema in self.schema.items():
            target = self.result
            if "$" in name:
                *path, name = name.split("$")
                for part in path:
                    if part not in target:
                        target[part] = {}
                    target = target[part]
            target[name] = schema.data

    def reset_fallback_stats(self):
        self.fallback_count = 0
        self._last_fallback_line = None
        self._last_fallback_reason = None

    @property
    def fallback_stats(self) -> dict:
        return {
            "count": self.fallback_count,
            "last_line": self._last_fallback_line,
            "last_reason": self._last_fallback_reason,
        }

    def _reset_results(self):
        self.reset_fallback_stats()
        self.data = list()
        self.result = dict()
        for schema in self.schema.values():
            schema.data = list()
        for _, _, indices in self.groups.values():
            indices.clear()
        for schema_name in self.group_start:
            self.group_start[schema_name] = -1

    def append_row_to_data(self, sbsv_data: SbsvData):
        sbsv_data.id = len(self.data)
        self.data.append(sbsv_data)
        self.schema[sbsv_data.schema_name].data.append(sbsv_data)
        if self.groups:
            self._update_groups(sbsv_data)

    def _update_groups(self, row: SbsvData):
        name = row.schema_name
        if name in self.group_end:
            start_schema, _, indices = self.groups[self.group_end[name]]
            start = self.group_start[start_schema.name]
            if start >= 0:
                end = row.id - 1 if start_schema.name == name else row.id
                indices.append((start, end))
                self.group_start[start_schema.name] = -1
        if self.group_start.get(name) == -1:
            self.group_start[name] = row.id

    def _get_native_backend(self):
        if self._native_backend is None:
            native = _native
            if native is None:
                raise RuntimeError("native parser is unavailable")
            ignored_prefix = None
            save_ignored = False
            ignored = self.ignored_prefix
            if ignored is not None:
                ignored_prefix = ignored.original
                save_ignored = ignored.save_ignored
            self._native_backend = native.compile_parser(
                [schema.original for schema in self.schema.values()],
                self.custom_types,
                SbsvData,
                self.ignore_unknown,
                ignored_prefix,
                save_ignored,
            )
        return self._native_backend

    def _fallback_line(
        self, line: str, line_number: Optional[int], reason: str, row_id: int
    ) -> Optional[SbsvData]:
        self.fallback_count += 1
        self._last_fallback_line = line_number
        self._last_fallback_reason = reason
        row = self._parse_line_python(line, line_number)
        # Bulk parsing owns the global list, but a Python row has no native
        # schema index. Detached and incremental calls are indexed by their caller.
        if row is not None and row_id >= 0:
            row.id = row_id
            self.schema[row.schema_name].data.append(row)
        return row

    def _parse_line_python(
        self, line: str, line_number: Optional[int] = None
    ) -> Optional[SbsvData]:
        line = line.strip()
        if not line or line[0] == "#":
            return None
        ignored = self.ignored_prefix
        offset = len(ignored.tokens) if ignored else 0
        if self.ignore_unknown and not ignored and line[0] == "[":
            end = line.find("]", 1)
            if end >= 0 and line[1:end].strip() not in self.schema_roots:
                return None
        schema_name = None
        try:
            try:
                tokens = lexer.tokenize(line, strict=True, keep_empty=True)
            except _TokenError as error:
                # A broken body is ignorable only for an unknown schema.
                # An unfinished name could still complete a known sub-schema.
                tokens = error.tokens
                schema_name, body = Schema.split_header(tokens, offset)
                if (
                    self.ignore_unknown
                    and offset <= len(tokens)
                    and schema_name not in self.schema
                    and not (
                        body == len(tokens)
                        and error.partial is not None
                        and not _WHITESPACE.search(error.partial)
                        and schema_name in self.schema_prefixes
                    )
                ):
                    return None
                raise
            schema_name, body = Schema.split_header(tokens, offset)
            sc = self.match_schema(schema_name, line_number)
            if sc is None:
                return None
            row = SbsvData(sc.name)
            if ignored:
                ignored.parse_into(tokens, row)
            sc.body.parse_into(tokens, body, row)
            return row
        except ValueError as e:
            raise ValueError(
                parser._build_parse_error_message(e, line_number, schema_name, line)
            ) from e

    def parse_line_detached(
        self, line: str, line_number: Optional[int] = None
    ) -> Optional[SbsvData]:
        native = _native
        if self.use_native and native is not None:
            backend = self._native_backend or self._get_native_backend()
            return native.parse_line(
                backend,
                line,
                line_number,
                None if self.strict_native else self._fallback_line,
            )
        return self._parse_line_python(line, line_number)

    def parse_line(self, line: str, line_number: Optional[int] = None):
        sbsv_data = self.parse_line_detached(line, line_number)
        if sbsv_data is None:
            return
        self.append_row_to_data(sbsv_data)

    def load(self, fp: TextIO) -> dict:
        if self.use_native and _native is not None and hasattr(fp, "read"):
            content = fp.read()
            if isinstance(content, str):
                return self.loads(content)
        self._reset_results()
        for line_number, line in enumerate(fp, start=1):
            self.parse_line(line, line_number)
        self.post_process()
        return self.result

    def loads(self, s: str) -> dict:
        self._reset_results()
        if self.use_native and _native is not None:
            self.data = _native.parse_rows(
                self._get_native_backend(),
                s,
                tuple(schema.data for schema in self.schema.values()),
                None if self.strict_native else self._fallback_line,
            )
            if self.groups:
                for row in self.data:
                    self._update_groups(row)
        else:
            line_start = 0
            line_number = 1
            while line_start < len(s):
                line_end = s.find("\n", line_start)
                if line_end < 0:
                    line_end = len(s)
                row = self._parse_line_python(s[line_start:line_end], line_number)
                if row is not None:
                    self.append_row_to_data(row)
                line_start = line_end + 1
                line_number += 1
        self.post_process()
        return self.result

    def get_result(self) -> dict:
        return self.result

    def _resolve_schema(self, schema: str) -> Schema:
        if Schema.need_parsing(schema):
            schema = Schema(schema, custom_types=self.custom_types).name
        if schema not in self.schema:
            raise ValueError(f"Invalid schema {schema}")
        return self.schema[schema]

    def get_result_in_order(
        self, schemas: Optional[List[str]] = None
    ) -> List[SbsvData]:
        if schemas is None:
            return self.data
        rows = []
        for schema in schemas:
            data = self._resolve_schema(schema).data
            if data:
                rows.append(data)
        if not rows:
            return []
        if len(rows) == 1:
            return rows[0].copy()
        # Repeated selectors must repeat their rows, even if their combined
        # length happens to equal the length of the global list.
        covers_all = sum(map(len, rows)) == len(self.data)
        if covers_all and len(set(map(id, rows))) == len(rows):
            return self.data.copy()
        return list(heapq.merge(*rows, key=attrgetter("id")))

    def get_result_by_index(
        self, schema: str, index: Tuple[int, int]
    ) -> List[SbsvData]:
        data = self._resolve_schema(schema).data
        if index[0] > index[1]:
            return []

        # Lower bound: first row with id >= the inclusive start.
        lo, hi = 0, len(data)
        while lo < hi:
            mid = (lo + hi) // 2
            if data[mid].id < index[0]:
                lo = mid + 1
            else:
                hi = mid
        start = lo

        # Upper bound: first row with id > the inclusive end.
        hi = len(data)
        while lo < hi:
            mid = (lo + hi) // 2
            if data[mid].id <= index[1]:
                lo = mid + 1
            else:
                hi = mid
        return data[start:lo]
