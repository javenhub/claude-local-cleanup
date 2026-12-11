"""Create self-contained reports for the local cleanup workflow."""

import json
from pathlib import Path


def _page(data: dict, kind: str) -> str:
    template = Path(__file__).with_name("report.html").read_text(encoding="utf-8")
    # Script data is raw text to HTML parsers, even with an application/json type.
    # Leave no literal '<' for a filename to terminate the script element.
    payload = json.dumps(data, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    payload = payload.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
    return template.replace("@@KIND@@", kind).replace("@@PAYLOAD@@", payload)


def render(data: dict) -> str:
    return _page(data, "scan")


def render_result(data: dict) -> str:
    return _page(data, "result")
