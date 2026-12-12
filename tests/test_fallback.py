from io import StringIO

import pytest

import sbsv

native_only = pytest.mark.skipif(
    not sbsv.native_available(), reason="native extension is unavailable"
)
backends = pytest.mark.parametrize(
    "options",
    [
        pytest.param({"use_native": False}, id="python"),
        pytest.param({"strict_native": True}, marks=native_only, id="native"),
    ],
)


@backends
def test_blank_schema_component_is_not_a_separator(options):
    schema = "[graph] [node] [id: int]"
    parser = sbsv.parser(**options).add_schema(schema)
    parser.add_schema("[def] [pc: int] [dst: int] [src: list[int]]")
    bad = "[graph] [] [node] [id 1]"
    assert parser.parse_line_detached(bad) is None
    result = parser.loads(
        bad + "\n[graph] [ \t ] [node] [id 2]\n"
        "[graph] [node] [id 3]\n"
        "[def] [] [pc 1] [] [dst 3] [src []]\n"
        '[def] [pc 2] [dst 3] [src ""]'
    )
    assert result["graph"]["node"] == [{"id": 3}]
    assert result["def"] == [
        {"pc": 1, "dst": 3, "src": []},
        {"pc": 2, "dst": 3, "src": []},
    ]
    assert [row.id for row in parser.data] == [0, 1, 2]
    with pytest.raises(ValueError, match="line=1"):
        sbsv.parser(ignore_unknown=False, **options).add_schema(schema).loads(bad)


@backends
def test_literal_prefix_is_not_a_type_annotation(options):
    parser = sbsv.parser(**options)
    parser.ignore_prefix("[LOG:DEBUG] [$thread: int]", save_ignored=True)
    parser.add_schema("[event] [seq: int]")
    assert parser.loads('[LOG:DEBUG] [" 1_024 "] [event] [seq 8]')["event"] == [
        {"$thread": 1024, "seq": 8}
    ]
    with pytest.raises(ValueError, match="ignored prefix"):
        parser.parse_line_detached("[LOG] [7] [event] [seq 9]")


WHITESPACE = (
    " \t\r\v\f\x1c\x1d\x1e\x1f\x85\xa0\u1680"
    + "".join(chr(c) for c in range(0x2000, 0x200B))
    + "\u2028\u2029\u202f\u205f\u3000"
)


@native_only
def test_unicode_token_boundaries_and_payloads_match_python():
    schema = "[graph] [node] [id: int] [name: str] [items: list[int]]"
    native = sbsv.parser(strict_native=True).add_schema(schema)
    pure = sbsv.parser(use_native=False).add_schema(schema)
    lines = []
    for i, ws in enumerate(WHITESPACE):
        line = (
            f"{ws}[{ws}graph{ws}] [{ws}node{ws}] [id{ws}{i}{ws}] "
            f'[name{ws}"{ws}한글 ]{ws}"{ws}] [items [{ws}] [{ws}1{ws}]]'
        )
        lines.extend((ws + "# " + line, line))
        expected = {"id": i, "name": ws + "한글 ]" + ws, "items": [1]}
        assert (
            pure.parse_line_detached(line)
            == native.parse_line_detached(line)
            == expected
        )
    text = "\n".join(lines)
    assert native.loads(text) == pure.loads(text)
    assert [r["id"] for r in native.data] == list(range(len(WHITESPACE)))


@native_only
@pytest.mark.parametrize(
    "kind,raw",
    [
        ("int", "42"),
        ("hex", "2a"),
        ("float", "4.2"),
        ("bool", "yes"),
        ("null", "null"),
        ("str", "abc"),
    ],
)
def test_quoted_scalar_whitespace_matches_python(kind, raw):
    schema = f"[s] [v: {kind}]"
    native = sbsv.parser(strict_native=True).add_schema(schema)
    pure = sbsv.parser(use_native=False).add_schema(schema)
    for ws in WHITESPACE:
        line = f'[s] [v "{ws}{raw}{ws}"]'
        try:
            expected = pure.parse_line_detached(line)
        except ValueError:
            with pytest.raises(ValueError):
                native.parse_line_detached(line)
        else:
            assert native.parse_line_detached(line) == expected, repr(ws)


@backends
def test_scalar_whitespace_separators_and_float_range(options):
    parser = sbsv.parser(**options)
    parser.add_custom_type("literal", lambda x: x)
    parser.add_schema(
        "[m] [d: int] [h: hex] [f: float] [b: bool] [n: null] [s: str] "
        "[c: literal] [ids: list[int]] [sizes: list[hex]] [samples: list[float]]"
    )
    row = parser.parse_line_detached(
        '[m] [d " +1_000 "] [h " 0xFF_FF "] [f " 1_2.3_4e+0_1 "] '
        '[b " TrUe\\t"] [n " null "] [s " s "] [c " c "] '
        '[ids [1_000] [] [" -3 "] [18_446_744_073_709_551_616]] '
        "[sizes [-0X_A] [0x1_0000_0000_0000_0000]] "
        '[samples [1e400] [-1e400] [1e-400] [5e-324] [" .5 "]]'
    )
    assert row == {
        "d": 1000,
        "h": 65535,
        "f": 123.4,
        "b": True,
        "n": None,
        "s": " s ",
        "c": " c ",
        "ids": [1000, -3, 2**64],
        "sizes": [-10, 2**64],
        "samples": [float("inf"), -float("inf"), 0.0, 5e-324, 0.5],
    }


@backends
@pytest.mark.parametrize(
    "kind,values",
    [
        ("int", ["_1", "1_", "1__2", "+_1", '" "']),
        ("hex", ["0x_", "0x__a", "0_x1", "a__f", "-0x_0_", "_f"]),
        ("float", ["1_.0", "1._0", "1_e2", "1e_2", "1e+_3", "nan(payload)"]),
    ],
)
def test_invalid_numeric_syntax_stays_invalid(options, kind, values):
    parser = sbsv.parser(**options).add_schema(f"[m] [v: {kind}]")
    for value in values:
        with pytest.raises(ValueError, match="line=23"):
            parser.parse_line_detached(f"[m] [v {value}]", 23)


@native_only
def test_only_rejected_lines_are_retried_in_order_across_batches():
    calls = []
    parser = sbsv.parser()
    parser.add_custom_type("record", lambda x: calls.append(x) or x)
    parser.ignore_prefix("[LOG:DEBUG]")
    parser.add_schema("[begin]").add_schema("[end]")
    parser.add_schema("[item] [tag: record] [n: int]")
    parser.add_group("block", "begin", "end")
    lines = ["# ignored even with \0", "[LOG:DEBUG] [begin]"]
    tags = []
    for i in range(620):
        tag = f"t{i}" if i != 512 else "embedded\0nul"
        tags.append(tag)
        number = "١٢٣" if i in (0, 257) else str(i)
        lines.append(f"[LOG:DEBUG] [item] [tag {tag}] [n {number}]")
    lines.extend(("[LOG:DEBUG] [unknown]", "[LOG:DEBUG] [end]"))
    items = parser.load(StringIO("\n".join(lines)))["item"]
    assert calls == tags
    assert [r["n"] for r in items] == [123 if i in (0, 257) else i for i in range(620)]
    assert all(r.id == i and r is parser.data[i] for i, r in enumerate(items, 1))
    assert parser.get_group_index("block") == [(0, 621)]
    assert parser.fallback_count == 3
    stats = parser.fallback_stats
    assert stats["last_line"] == 515
    assert "NUL" in stats["last_reason"]
    assert parser.clone().fallback_count == 0
    parser.loads("[LOG:DEBUG] [item] [tag next] [n 1]")
    assert parser.fallback_count == 0 and stats["count"] == 3
    assert items[512]["tag"] == "embedded\0nul"


@native_only
def test_incremental_and_detached_fallback_lifecycle():
    parser = sbsv.parser().add_schema("[x] [v: int]")
    detached = parser.parse_line_detached("[x] [v ٢]", 42)
    assert detached.id == -1 and detached["v"] == 2 and not parser.data
    assert parser.fallback_stats["last_line"] == 42
    parser.parse_line("[x] [v 3]", 43)
    parser.parse_line("[x] [v ٤]", 44)
    parser.post_process()
    assert [(r.id, r["v"]) for r in parser.get_result()["x"]] == [(0, 3), (1, 4)]
    assert parser.fallback_count == 2
    assert parser.fallback_stats["last_line"] == 44
    parser.reset_fallback_stats()
    assert parser.fallback_stats == {"count": 0, "last_line": None, "last_reason": None}
    assert parser.data[1]["v"] == 4


@native_only
def test_strict_native_and_rollback_after_failed_retry():
    strict = sbsv.parser(strict_native=True).add_schema("[x] [v: int]").clone()
    assert strict.strict_native
    with pytest.raises(ValueError, match="line=2"):
        strict.loads("[x] [v 1]\n[x] [v ٢]")
    with pytest.raises(ValueError, match="line=17"):
        strict.parse_line_detached("[x] [v ٢]", 17)
    assert strict.fallback_count == 0
    parser = sbsv.parser().add_schema("[x] [v: int]")
    with pytest.raises(ValueError, match="line=302"):
        parser.loads("[x] [v ١]\n" + "[x] [v 2]\n" * 300 + "[x] [v invalid]")
    assert parser.fallback_count == 2
    assert not parser.data and not parser.get_result_in_order(["x"])
    assert parser.loads("[x] [v 5]")["x"][0].id == 0


@native_only
def test_converter_error_is_not_a_retry_request():
    from sbsv import _native

    seen = []

    def convert(value):
        seen.append(value)
        raise _native.NativeParseError("converter failed")

    parser = (
        sbsv.parser().add_custom_type("custom", convert).add_schema("[d] [x: custom]")
    )
    for method in (parser.loads, parser.parse_line_detached):
        with pytest.raises(_native.NativeParseError, match="converter failed"):
            method("[d] [x test]")
    assert seen == ["test", "test"] and parser.fallback_count == 0


def test_strict_native_requires_the_extension():
    with pytest.raises(ValueError, match="use_native"):
        sbsv.parser(use_native=False, strict_native=True)
    if not sbsv.native_available():
        with pytest.raises(RuntimeError, match="native extension"):
            sbsv.parser(strict_native=True)
