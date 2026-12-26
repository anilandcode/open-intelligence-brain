import json
from typing import Any


def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"))


def json_size(value: Any) -> int:
    return len(json_text(value))


def truncate_output(output: dict, limit: int) -> tuple[dict, bool]:
    if json_size(output) <= limit:
        return output, False

    value = output["data"]
    preview = {**output, "data": None, "_truncated": True}
    if isinstance(value, str | list | dict):
        preview["original_count"] = len(value)
        preview["returned_count"] = 0
        entries = list(value.items()) if isinstance(value, dict) else value

        def prefix(count):
            return dict(entries[:count]) if isinstance(value, dict) else entries[:count]

        # Keep the largest prefix that fits without splitting a JSON value.
        low, high = 0, len(entries)
        while low < high:
            middle = (low + high + 1) // 2
            candidate = {**preview, "data": prefix(middle), "returned_count": middle}
            if json_size(candidate) <= limit:
                low = middle
            else:
                high = middle - 1
        preview.update(data=prefix(low), returned_count=low)
    return preview, True
