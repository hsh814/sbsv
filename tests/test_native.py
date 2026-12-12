import unittest

import sbsv


class TestNativeBackend(unittest.TestCase):
    @unittest.skipUnless(sbsv.native_available(), "native extension is unavailable")
    def test_native_and_python_backends_match(self):
        schema = (
            "[event] [metric] [id: int] [value: float] [active: bool] "
            "[tags: list[str]] [message: str]"
        )
        content = (
            "[event] [metric] [id 9223372036854775808] [value 42.5] "
            "[active true] [tags [one] [two]] [message some payload]\n"
        )

        native_parser = sbsv.parser()
        native_parser.add_schema(schema)
        python_parser = sbsv.parser(use_native=False)
        python_parser.add_schema(schema)

        native_row = native_parser.loads(content)["event"]["metric"][0]
        python_row = python_parser.loads(content)["event"]["metric"][0]

        self.assertEqual(native_row.schema_name, python_row.schema_name)
        self.assertEqual(native_row.id, python_row.id)
        self.assertEqual(native_row.data, python_row.data)

    @unittest.skipUnless(sbsv.native_available(), "native extension is unavailable")
    def test_native_backend_preserves_ignored_prefix_fields(self):
        parser = sbsv.parser()
        parser.ignore_prefix("[$timestamp] [$level]", save_ignored=True)
        parser.add_schema("[event] [value: int]")

        row = parser.loads("[2026-09-12 12:00:00] [INFO] [event] [value 3]\n")["event"][
            0
        ]

        self.assertEqual(row["$timestamp"], "2026-09-12 12:00:00")
        self.assertEqual(row["$level"], "INFO")
        self.assertEqual(row["value"], 3)

    @unittest.skipUnless(sbsv.native_available(), "native extension is unavailable")
    def test_empty_list_tokens_parse_without_fallback(self):
        from sbsv import _native

        schema = "[def] [pc: int] [dst: int] [src: list[int]]"
        backend = sbsv.parser().add_schema(schema)._get_native_backend()
        pure = sbsv.parser(use_native=False).add_schema(schema)
        cases = [
            ("[]", []),
            ('""', []),
            ("[ ] []", []),
            ("[] [1] [] [2] [ ]", [1, 2]),
        ]
        lines = [f"[def] [pc 1] [dst 3] [src {value}]" for value, _ in cases]
        # The public wrapper retries in Python on native errors. Exercise
        # both extension entry points directly so that retry cannot hide one.
        rows = _native.parse_rows(backend, "\n".join(lines), ([],))
        self.assertEqual(rows, pure.loads("\n".join(lines))["def"])
        for i, (line, (_, expected)) in enumerate(zip(lines, cases)):
            self.assertEqual(rows[i]["src"], expected)
            self.assertEqual(_native.parse_line(backend, line), rows[i])
        with self.assertRaises(_native.NativeParseError):
            _native.parse_line(backend, "[def] [pc 1] [dst 3] [src [] [bad]]")

    @unittest.skipUnless(sbsv.native_available(), "native extension is unavailable")
    def test_empty_tokens_are_skipped_before_custom_conversion(self):
        from sbsv import _native

        calls = []
        parser = sbsv.parser().add_custom_type("record", lambda s: calls.append(s) or s)
        parser.add_schema("[data] [words: list[str]] [values: list[record]]")
        row = _native.parse_line(
            parser._get_native_backend(),
            '[data] [words [] [""] [one]] [values [ ] [two] [] [""]]',
        )
        self.assertEqual(row, {"words": ["", "one"], "values": ["two", ""]})
        self.assertEqual(calls, ["two", ""])

    def test_native_backend_falls_back_for_python_integer_syntax(self):
        parser = sbsv.parser()
        parser.add_schema("[data] [value: int]")

        row = parser.loads("[data] [value ١٢٣]\n")["data"][0]

        self.assertEqual(row["value"], 123)

    def test_native_backend_uses_custom_converter_only_for_custom_fields(self):
        calls = []
        parser = sbsv.parser()
        parser.add_custom_type(
            "custom", lambda value: calls.append(value) or value.upper()
        )
        parser.add_schema("[data] [address: hex] [value: custom]")

        row = parser.loads("[data] [address ff] [value abc]\n")["data"][0]

        self.assertEqual(row["address"], 255)
        self.assertEqual(row["value"], "ABC")
        self.assertEqual(calls, ["abc"])

    def test_native_retry_does_not_repeat_custom_converter(self):
        calls = []
        parser = sbsv.parser()
        parser.add_custom_type("custom", lambda value: calls.append(value) or value)
        parser.add_schema("[data] [value: custom] [number: int]")

        row = parser.loads("[data] [value abc] [number ١٢٣]\n")["data"][0]

        self.assertEqual(row.data, {"value": "abc", "number": 123})
        self.assertEqual(calls, ["abc"])

    def test_backends_reject_unmatched_closing_bracket(self):
        for use_native in (True, False):
            with self.subTest(use_native=use_native):
                parser = sbsv.parser(use_native=use_native)
                parser.add_schema("[data] [value: int]")
                with self.assertRaises(ValueError):
                    parser.loads("[data]] [value 1]\n")

    def test_shared_schema_prefixes_survive_growth_and_parser_reuse(self):
        for native in (False, True):
            with self.subTest(native=native):
                parser = sbsv.parser(use_native=native)
                parser.ignore_prefix("[LOG] [$code: int]", save_ignored=True)
                for i in range(100):
                    parser.add_schema(f"[app] [event] [s{i}] [v{i}: int]")
                for invalid in ("[app] [event]", "[app] [event] [s5] [child]"):
                    with self.assertRaises(ValueError):
                        parser.add_schema(invalid)
                lines = [
                    f"[LOG] [{i}] [app] [event] [s{i}] [v{i} {i + 1}]"
                    for i in reversed(range(100))
                ]
                for order in (lines, lines[::-1]):
                    result = parser.loads("\n".join(order))
                    for i in range(100):
                        row = result["app"]["event"][f"s{i}"][0]
                        self.assertEqual(row, {"$code": i, f"v{i}": i + 1})
                        self.assertIs(row, parser.data[row.id])

    def test_prefixed_malformed_unknown_does_not_run_converter(self):
        for native in (False, True):
            with self.subTest(native=native):
                calls = []
                parser = sbsv.parser(use_native=native)
                parser.add_custom_type("record", lambda x: calls.append(x) or x)
                parser.ignore_prefix("[$tag: record]", save_ignored=True)
                parser.add_schema("[app] [known] [values: list[record]]")
                result = parser.loads(
                    '[skip] [app] [unknown] [values "bad]\n'
                    "[keep] [app] [known] [values [one] [two]]"
                )
                self.assertEqual(calls, ["keep", "one", "two"])
                self.assertEqual(
                    result["app"]["known"][0],
                    {"$tag": "keep", "values": ["one", "two"]},
                )
                with self.assertRaises(ValueError):
                    parser.loads("[fail] [app] [known] [values [one]")

    def test_bulk_groups_span_batches_and_preserve_row_identity(self):
        parser = sbsv.parser()
        parser.add_schema("[section]").add_schema("[item] [id: int]")
        parser.add_group("sections", "section", "section")
        records = ["[section]"]
        for i in range(800):
            if i == 333:
                records.append("[section]")
            records.extend(("# comment", "[ignored]", f"[item] [id {i}]"))
        items = parser.loads("\n".join(records))["item"]
        self.assertEqual(parser.get_group_index("sections"), [(0, 333), (334, 801)])
        for i, item in enumerate(items):
            self.assertEqual(item["id"], i)
            self.assertIs(item, parser.data[i + 1 + (i >= 333)])
        self.assertEqual([row.id for row in parser.data], list(range(802)))

    def test_late_fallback_preserves_row_ids_without_duplicates(self):
        parser = sbsv.parser()
        parser.add_schema("[item] [id: int]")
        lines = "".join(f"[item] [id {i}]\n" for i in range(600))
        result = parser.loads(lines + "[item] [id ٦٠٠]")
        self.assertEqual([r["id"] for r in result["item"]], list(range(601)))
        self.assertEqual([r.id for r in parser.data], list(range(601)))
        with self.assertRaisesRegex(ValueError, "line=601"):
            parser.loads(lines + "[item] [id nope]")
        self.assertEqual(parser.loads("[item] [id 1]")["item"], [{"id": 1}])
        self.assertEqual(result["item"][-1]["id"], 600)

    def test_late_fallback_calls_custom_converters_once(self):
        calls = []
        parser = sbsv.parser()
        parser.add_custom_type("record", lambda v: calls.append(v) or v)
        parser.add_schema("[item] [tag: record] [id: int]")
        lines = "".join(f"[item] [tag {i}] [id 1]\n" for i in range(600))
        rows = parser.loads(lines + "[item] [tag last] [id ٢]")["item"]
        self.assertEqual(calls, [str(i) for i in range(600)] + ["last"])
        self.assertEqual(rows[-1], {"tag": "last", "id": 2})

    def test_detached_scratch_reuse_and_nul_fallback(self):
        parser = sbsv.parser().add_schema("[m] [value: str]")
        values = ["first", "x" * 70000 + "λ", "a\0b", "last"]
        lines = [f"[m] [value {value}]" for value in values]
        rows = [parser.parse_line_detached(line) for line in lines]
        self.assertEqual([r["value"] for r in rows], values)
        self.assertTrue(all(r.id == -1 for r in rows))
        self.assertEqual(parser.data, [])
        self.assertEqual(parser.loads("\n".join(lines))["m"], rows)

    def test_signed_unsigned_and_arbitrary_precision_boundaries(self):
        parser = sbsv.parser()
        parser.add_schema("[n] [d: int] [h: hex] [items: list[hex]]")
        limits = [0, 2**63, 2**64, 2**128]
        for limit in limits:
            for n in (limit - 1, limit, limit + 1, -limit, -limit - 1):
                with self.subTest(n=n):
                    row = parser.parse_line_detached(
                        f'[n] [d "{n:+d}"] [h {n:+#X}] [items [{n:x}] [0000]]'
                    )
                    self.assertEqual(row, {"d": n, "h": n, "items": [n, 0]})
        for value in ("+", "-0x", "0x", "f" * 100 + "z"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parser.loads(f"[n] [d 1] [h {value}] [items [0]]")

    def test_native_backend_does_not_accept_extended_c_float_syntax(self):
        parser = sbsv.parser()
        parser.add_schema("[data] [value: float]")

        with self.assertRaises(ValueError):
            parser.loads("[data] [value nan(payload)]\n")
