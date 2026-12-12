# SBSV: Square Brackets Separated Values
A flexible, schema-driven structured log data format.
Human-readable, easy to write (you can write it without any dependencies—simple `print()` works fine), and easy to parse.

## Install

```shell
python3 -m pip install sbsv
```

## Quick Start
Suppose you have log-like data like this:
```sbsv
[meta-data] [id 1] [format string]
[meta-data] [id 2] [format token]
[data] [string] [id 1] [actual some long string...]
[data] [token] [id 2] [actual [some] [multiple] [tokens]]
[stat] [rows 2]
```

```python
import sbsv

parser = sbsv.parser()
parser.add_schema("[meta-data] [id: int] [format: str]")
parser.add_schema("[data] [string] [id: int] [actual: str]")
parser.add_schema("[data] [token] [id: int] [actual: list[str]]")
parser.add_schema("[stat] [rows: int]")

with open("testfile.sbsv", "r") as f:
    result = parser.load(f)
```

`parser.load()` and `parser.loads()` return a nested dictionary keyed by schema
name (and sub-schema names), with lists of `SbsvData` rows at the leaves:
```python
{
    "meta-data": [{"id": 1, "format": "string"}, {"id": 2, "format": "token"}],
    "data": {
        "string": [{"id": 1, "actual": "some long string..."}],
        "token": [{"id": 2, "actual": ["some", "multiple", "tokens"]}],
    },
    "stat": [{"rows": 2}],
}
```

Each row (`SbsvData`) is a `dict` subclass with `schema_name` and `id`
attributes (`row["field"]` for field access; `row.data` is kept as a
compatibility alias for `row` itself).

## Native acceleration and C library

The Python package builds an optional CPython extension backed by
[libsbsv](https://github.com/hsh814/sbsv/tree/master/libsbsv). `parser.loads()`,
`parser.load()`, `parser.parse_line()`, and `parser.parse_line_detached()` use
it automatically while preserving the `SbsvData` result API. Schemas are
compiled once per parser, and the extension constructs `SbsvData` instances
directly instead of building an intermediate `(schema_name, dict)` result.
Built-in fields stay entirely in C; only values declared with a Python custom
type call their Python converter.

```python
sbsv.native_available()                 # True when the extension was built
parser = sbsv.parser()                  # uses native acceleration when available
parser = sbsv.parser(use_native=False)  # forces the pure Python parser
```

Notes on parser lifecycle and execution:
- Native `load()` reads the supplied text stream in one operation; use `use_native=False` when input must be consumed line by line.
- Native bulk parsing normally converts rows in batches to limit temporary memory. The input and returned Python rows still occupy memory; use `parse_line_detached()` for streaming without retaining rows.
- Each `load()` or `loads()` call replaces that parser's previous rows and group state.
- `parse_line()` is the incremental, append-oriented API; call `parser.post_process()` after the final line to populate `parser.get_result()` and close any open trailing group.
- `clone()` copies parser configuration (custom types, ignored prefix, schemas, and groups) with independent result and group state.
- `libsbsv` also provides a standalone C API for C and C++ projects. See [libsbsv/README.md](https://github.com/hsh814/sbsv/blob/master/libsbsv/README.md).

### Native fallback and diagnostics

If the native parser rejects a line, the default parser retries **only that
line** in Python and resumes native parsing on the next line. For example,
Python accepts non-ASCII decimal digits and strings with embedded NULs.
If Python also rejects the line, parsing fails with its original line number.
Ignored unknown schemas are not retries.

```python
parser = sbsv.parser().add_schema("[node] [id: int]")
parser.loads("[node] [id 1]\n[node] [id ٢]\n[node] [id 3]")
if sbsv.native_available():
    assert parser.fallback_count == 1
    assert parser.fallback_stats["last_line"] == 2
```

`fallback_stats` is a snapshot with `count`, `last_line`, and `last_reason`
(the native error, which may include input text). It counts attempted retries,
not successful rows. `load()` and `loads()` reset the counters; incremental
and detached calls accumulate them. Use `reset_fallback_stats()` to reset them
without changing results. Clones start with fresh counters. Running without
the extension or with `use_native=False` is not a retry.

Use `sbsv.parser(strict_native=True)` to raise `ValueError` on native rejection
instead of retrying. This requires the extension and cannot be combined with
`use_native=False`. `ignore_unknown` still controls unknown schemas independently.

## Details

### Basic schema
A schema consists of a schema name, optional sub-schema names, and typed field
annotations:
```sbsv
[schema-name] [var-name: type]
```
Names may use `[A-Za-z0-9_-]`.

Schemas can also have no body fields (for example, markers used with groups):
```sbsv
[data] [begin]
```

Empty lines, lines whose first non-whitespace character is `#`, and unbracketed
text outside `[...]` are ignored during parsing.

### Sub schema
```sbsv
[my-schema] [sub-schema] [some: int] [other: str] [data: bool]
```
Sub-schemas can be nested to arbitrary depth (e.g., `[a] [b] [c] [val: int]`
produces `result["a"]["b"]["c"]`).

Schema components must be consecutive: `[graph] [] [node] [id 1]` is **not**
a `[graph] [node]` record. It is skipped by default and rejected with
`ignore_unknown=False`. Blank tokens in the field body are ignored. Unicode
whitespace is accepted between keys and values.

However, a schema name cannot be a prefix of another registered schema name:
once `[my-schema] [sub-schema] ...` is registered, you cannot register
`[my-schema] [no: int] ...`, and vice versa. Attempting to do so raises
`ValueError`.

### Unknown schemas
By default (`sbsv.parser(ignore_unknown=True)`), lines whose schema is not
registered—including malformed lines under an unknown schema—are skipped.
Pass `ignore_unknown=False` to raise `ValueError` with line and schema context
when an unknown schema is encountered:
```python
parser = sbsv.parser(ignore_unknown=False)
```

### Ignore prefix
```sbsv
[2024-03-04 13:22:56] [DEBUG] [necessary] [from] [this part]
```
Log files often include a common prefix on every line. You can configure the
parser to skip or capture leading bracketed tokens with `ignore_prefix()`:

```python
# Skip or capture the first two elements for every line.
parser = sbsv.parser()
parser.ignore_prefix("[$timestamp] [$log_level]", save_ignored=True)
parser.add_schema("[necessary] [from] [this: str]")

result = parser.loads("[2024-03-04 13:22:56] [DEBUG] [necessary] [from] [this part]")
row = result["necessary"]["from"][0]
assert row["$timestamp"] == "2024-03-04 13:22:56"
assert row["$log_level"] == "DEBUG"
assert row["this"] == "part"
```
- `save_ignored` is optional and defaults to `False`.
- Capture names start with `$` and default to `str`, or can specify a type (e.g., `[$code: int]`).
- Prefix tokens without `$` act as literal tokens that must match exactly.
- Call `ignore_prefix()` before adding any schema; it raises `ValueError` if a schema already exists.

### Duplicating names
If a schema needs the same field key multiple times, distinguish each field in
the schema using a `$tag` suffix. Data lines use the base field name without
the tag:
```sbsv
[my-schema] [node 1] [node 2] [node 3]
```

```python
parser = sbsv.parser()
parser.add_schema("[my-schema] [node$0: int] [node$1: int] [node$2: int]")
result = parser.loads("[my-schema] [node 1] [node 2] [node 3]\n")
assert result["my-schema"][0]["node$0"] == 1
assert result["my-schema"][0]["node$1"] == 2
assert result["my-schema"][0]["node$2"] == 3
```

### Name matching
Fields are matched sequentially from left to right. Extra unrequested elements
in the data line are ignored, while missing required fields raise `ValueError`:
```python
parser = sbsv.parser()
parser.add_schema("[my-schema] [node: int] [value: int]")
data = "[my-schema] [node 1] [unknown element] [value 3]\n"
result = parser.loads(data)
assert result["my-schema"][0] == {"node": 1, "value": 3}
```

### Ordering
To retrieve parsed rows in global input order across schemas:
```python
parser.add_schema("[data] [string] [id: int] [actual: str]")
parser.add_schema("[data] [token] [id: int] [actual: list[str]]")
result = parser.load(f)

# Returns all parsed rows in input order (parser.data)
elems_all = parser.get_result_in_order()

# Returns rows matching the specified schemas in input order.
# For sub-schemas, use "$", e.g., "[data] [string]" -> "data$string".
elems = parser.get_result_in_order(["[data] [string]", "[data] [token]"])
# Equivalent to:
elems = parser.get_result_in_order(["data$string", "data$token"])
```
- Calling `get_result_in_order()` with no arguments returns `parser.data` directly.
- Filtered queries (`get_result_in_order(schemas)`) return a new list of the original `SbsvData` objects. A single nonempty schema or a selection covering all rows exactly once only needs a list copy. Other selections merge the ordered schema rows. Repeated schema names repeat those rows in the result.

You can build schema IDs (`"node"`, `"data$string"`) with `sbsv.get_schema_id()`:
```python
assert sbsv.get_schema_id("node") == "node"
assert sbsv.get_schema_id("data", "string") == "data$string"
```

### Group
```sbsv
[data] [begin]
[block] [data 1]
[block] [data 2]
[data] [end]
[data] [begin]
[block] [data 3]
[block] [data 4]
[data] [end]
```
You can group rows between start and end schemas:

```python
# First, register all schemas
parser.add_schema("[data] [begin]")
parser.add_schema("[data] [end]")
parser.add_schema("[block] [data: int]")

# Second, register group name, start schema, and end schema
parser.add_group("data", "[data] [begin]", "[data] [end]")
parser.load(sbsv_file)

# Iterate groups
for block in parser.iter_group("data"):
    print("group start")
    for block_data in block:
        if block_data.schema_name == "block":
            print(block_data["data"])

# Or query by index range
block_indices = parser.get_group_index("data")
for index in block_indices:
    print("use index")
    for block in parser.get_result_by_index("[block]", index):
        print(block["data"])
```
Output:
```text
group start
1
2
group start
3
4
use index
1
2
use index
3
4
```

You can also define a group without a dedicated closing schema by passing the
same schema for start and end:
```sbsv
[group-wo-closing] [new-group a]
[some] [data 9]
[some] [data 8]
[some] [data 7]
[group-wo-closing] [new-group b]
[some] [data 6]
[some] [data 5]
[group-wo-closing] [new-group c]
[some] [data 4]
```

```python
# First, register all schemas
parser.add_schema("[group-wo-closing] [new-group: str]")
parser.add_schema("[some] [data: int]")

# Second, set group start == group end
parser.add_group("new-group", "[group-wo-closing]", "[group-wo-closing]")
parser.load(sbsv_file)

# Iterate groups
for block in parser.iter_group("new-group"):
    print("group start")
    for block_data in block:
        if block_data.schema_name == "some":
            print(block_data["data"])

# Or query by index range
block_indices = parser.get_group_index("new-group")
for index in block_indices:
    print("use index")
    for block in parser.get_result_by_index("[some]", index):
        print(block["data"])
```
Output:
```text
group start
9
8
7
group start
6
5
group start
4
use index
9
8
7
use index
6
5
use index
4
```

`get_result_by_index(schema, (start, end))` includes both endpoints. It uses binary
search over that schema's row IDs and copies only the matching row references,
taking O(log n + k) time for n schema rows and k matches. Empty or reversed ranges
return an empty list. The standalone C range-query API uses the same approach.

### Built-in types
Built-in types are `str`, `int`, `hex`, `float`, `bool`, and `null`:
- `str`: unescaped string value.
- `int`: arbitrary-precision Python `int`.
- `hex`: hexadecimal integer (with or without `0x` prefix), producing an arbitrary-precision Python `int`; also works in lists (`[addresses: list[hex]]`).
- `float`: Python `float` (supports `inf`, `infinity`, `nan`; extended C `nan(payload)` syntax is rejected in native mode).
- `bool`: case-insensitive `t`, `true`, `y`, `yes`, `1` (`True`) or `f`, `false`, `n`, `no`, `0` (`False`).
- `null`: case-insensitive `"null"`, producing `None`.

Numeric fields accept Python-style digit separators, including `1_000`,
`0x_FF_FF` and `1.0e1_0`. Quoted numbers, booleans and nulls allow surrounding
whitespace. Quoted strings and custom converter inputs retain their whitespace.

Schema types are validated when `add_schema()` is called. Unknown types,
including unknown list subtypes, raise `ValueError`. No registration or Python
callback is required for built-in types.

### Complex types

#### nullable
```sbsv
[car] [id 1] [speed 100] [power 2] [price]
[car] [id 2] [speed 120] [power 3] [price 33000]
```

```python
parser.add_schema("[car] [id: int] [speed: int] [power: int] [price?: int]")
```
An empty nullable field like `[price]` parses as `None`.
The first body field of a full-line schema cannot be nullable; the following
raises `ValueError`:
```python
parser.add_schema("[car] [id?: int] [speed: int] [power: int] [price: int]")
```
`body_parser` accepts nullable first fields because it has no schema-name prefix to match.

#### list
```sbsv
[data] [token] [id 2] [actual [some] [multiple] [tokens]]
```

```python
parser.add_schema("[data] [token] [id: int] [actual: list[str]]")
```

For a list field, `[src []]` and `[src ""]` both produce an empty list.
Empty or whitespace-only brackets are ignored, so `[src [1] [] [2]]` produces
`[1, 2]`. For `list[str]`, use `[src [""]]` for a list containing one empty
string. A nullable field with no value (`[src]`) still produces `None`.

### Custom types
Register a converter only for types that do not have a built-in representation.
The converter takes a string and returns the desired Python value:

```python
parser = sbsv.parser()
parser.add_custom_type("severity", lambda value: value.upper())
parser.add_schema("[event] [address: hex] [level: severity]")

result = parser.loads("[event] [address deadbeef] [level warning]\n")
assert result["event"][0]["address"] == 3735928559
assert result["event"][0]["level"] == "WARNING"
```

With native acceleration, tokenization, schema matching, built-in conversion,
and row construction remain in C. The Python converter runs only for fields
whose declared type is `severity`; the presence of that field does not move the
schema or the rest of the input to the Python parser. Converters run in input
order. A retry does not replay earlier rows, and an exception from a converter
is not a request to retry the row. In strict native mode, bulk parsing defers
custom conversions until structural parsing succeeds.

Notes:
- Register custom types before adding any schema. `add_custom_type()` raises `ValueError` if a schema already exists.
- Built-in names cannot be replaced by custom converters.
- Schemas that reference an unregistered custom type raise `ValueError`.
- Custom types are local to each parser instance. Registering a custom type on one parser does not affect other parsers in the same process.
- `add_schema()`, `ignore_prefix()`, and `add_custom_type()` return `self` so calls can be chained.

## Utilities

### Incremental parsing (`parser.parse_line()`)
Use `parse_line()` to feed lines one at a time while accumulating rows and group
state in the parser, then call `post_process()` after the final line:
```python
parser = sbsv.parser()
parser.add_schema("[node] [id: int] [value: int]")

for line_number, line in enumerate(lines, start=1):
    parser.parse_line(line, line_number)

parser.post_process()
result = parser.get_result()
```

### `parser.parse_line_detached()` (stateless)
To parse a single line without storing it in the parser, use
`parser.parse_line_detached()`. It returns an `SbsvData` instance directly, or
`None` for empty lines, `#` comments, or ignored unknown schemas:
```python
parser = sbsv.parser()
parser.add_schema("[node] [id: int] [value: int]")
parser.add_schema("[edge] [src: int] [dst: int] [value: int]")
row = parser.parse_line_detached("[node] [id 1] [value 2]")
assert row == {"id": 1, "value": 2}
assert row.schema_name == "node"
assert row.id == -1
```
This is useful for streaming log lines one by one without retaining them in memory.

### Body parser (stateless)
```python
bp = sbsv.body_parser("[id: int] [value: int]")
result = bp.loads("[id 1] [value 2]")
assert result == {"id": 1, "value": 2}
```
`body_parser` takes only a schema body without a schema name. For example, it
can be used inside a custom type converter to implement a nested structure:
```python
parser = sbsv.parser()
bp = sbsv.body_parser("[id: int] [value: int]")
parser.add_custom_type("mytype", lambda x: bp.loads(x))
parser.add_schema("[data] [val: mytype]")
result = parser.loads("[data] [val [id 1] [value 2]]")
assert result["data"][0]["val"] == {"id": 1, "value": 2}
```
If a body parser schema uses custom types, pass them when constructing the body parser:
```python
bp = sbsv.body_parser(
    "[level: severity]", custom_types={"severity": lambda value: value.upper()}
)
assert bp.loads("[level warning]") == {"level": "WARNING"}
```

### Escape sequences for string
Quoted strings keep internal `[` and `]` as string content. Escape internal quotes with `\"`.
```sbsv
[car] [id 1] [name "[name with square bracket]"]
[car] [id 2] [name "name with \"quote\""]
```

Unquoted strings can contain balanced brackets without escaping. Escape unmatched brackets when they should be part of the string.
```sbsv
[car] [id 3] [name [name with square bracket]]
[car] [id 4] [name name with unmatched \] bracket]
```

Supported escape sequences are `\b`, `\t`, `\n`, `\f`, `\r`, `\"`, `\\`, `\[`, and `\]`.
Use `sbsv.escape_str()` to get an unquoted escaped string and `sbsv.escape_str(..., quote=True)` to get a quoted string. `sbsv.unescape_str()` decodes either form.
```python
assert sbsv.escape_str("[name with square bracket]") == "[name with square bracket]"
assert sbsv.escape_str("[name with square bracket]", quote=True) == '"[name with square bracket]"'
```
Quoted strings are strict: unknown escape sequences, unescaped internal quotes, trailing escapes, and unterminated quotes raise `ValueError`.

## Contribute
Install [uv](https://docs.astral.sh/uv/getting-started/installation/#standalone-installer):
```shell
# Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
uv sync
```
Run the `black` formatter before committing:
```shell
uv run black .
```

Before implementing new features or fixing bugs, add tests in `tests/` and run the Python test suite:
```shell
uv run pytest
```

If you modify `libsbsv/` or `sbsv/_native.c`, also rebuild the native extension
and run the standalone C tests:
```shell
uv sync --reinstall-package sbsv
uv run pytest
cmake -S libsbsv -B libsbsv/build && cmake --build libsbsv/build && ctest --test-dir libsbsv/build --output-on-failure
```

### Packaging and release
Maintainers can build distributions locally with:
```shell
uv build
```
Binary wheels for Linux, Windows, and macOS are built by the
[build-wheels workflow](https://github.com/hsh814/sbsv/blob/master/.github/workflows/build-wheels.yml) with
[cibuildwheel](https://cibuildwheel.readthedocs.io/). It runs automatically
when a GitHub release is published and publishes the wheels and sdist to PyPI.
