from typing import Any, Callable, List, Mapping, Optional, Sequence, Tuple

_Fallback = Callable[[str, Optional[int], str, int], Any]

class NativeParseError(ValueError): ...

def compile_parser(
    schemas: Sequence[str],
    custom_types: Mapping[str, Any],
    row_type: type,
    ignore_unknown: bool = ...,
    ignored_prefix: Optional[str] = ...,
    save_ignored: bool = ...,
) -> Any: ...
def parse_rows(
    parser: Any,
    content: str,
    buckets: Tuple[List[Any], ...],
    fallback: Optional[_Fallback] = ...,
) -> List[Any]: ...
def parse_line(
    parser: Any,
    line: str,
    line_number: Optional[int] = ...,
    fallback: Optional[_Fallback] = ...,
) -> Optional[Any]: ...
def version() -> Tuple[int, int, int]: ...
