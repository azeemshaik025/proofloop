"""Shows how the app's answers changed between two versions, ignoring values that differ on every run."""

import json
import re

VOLATILE = re.compile(
    r"\d{4}-\d\d-\d\dT[\d:.]+(?:Z|[+-]\d\d:\d\d)?"  # time
    r"|eyJ[\w-]+\.[\w-]+\.[\w-]+"  # signed token
    r"|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"|\b[0-9a-f]{8,}\b"
)


def normalize(records: list[dict]) -> list[str]:
    """One line per response. The first volatile value becomes <1>, the second <2>, and repeats keep their number."""
    names: dict[str, str] = {}

    def name(value: str) -> str:
        return names.setdefault(value, f"<{len(names) + 1}>")

    def clean(value, key=""):
        if isinstance(value, dict):
            return {k: clean(v, k) for k, v in sorted(value.items())}
        if isinstance(value, list):
            return [clean(v, key) for v in value]
        if isinstance(value, str):
            return VOLATILE.sub(lambda m: name(m[0]), value)
        if key == "id" and isinstance(value, int):
            return name(f"id {value}")
        return value

    lines = []
    for r in records:
        if r["race"]:
            continue  # simultaneous answers have no fixed order
        path = re.sub(r"/(\d+)(?=/|$)", lambda m: f"/{name(f'id {m[1]}')}", clean(r["path"]))
        body = json.dumps(clean(r["body"]), ensure_ascii=False)
        lines.append(f"{r['method']} {path} -> {r['status']} {body}")
    return lines


def differences(old: list[dict], new: list[dict]) -> list[str]:
    before, after = normalize(old), normalize(new)
    found = []
    for i in range(max(len(before), len(after))):
        a = before[i] if i < len(before) else "nothing"
        b = after[i] if i < len(after) else "nothing"
        if a != b:
            found.append(f"before: {a[:600]}\nafter:  {b[:600]}")
    return found
