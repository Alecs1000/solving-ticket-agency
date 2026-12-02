import json
from pathlib import Path

from collectors.base import RawTicket


class FixtureSource:
    """Reads tickets from a JSON file: [{"id", "title", "body", "product"?}]."""

    def __init__(self, path: str, name: str = "fixture"):
        self.path = Path(path)
        self.name = name

    def fetch(self) -> list[RawTicket]:
        if not self.path.exists():
            return []
        items = json.loads(self.path.read_text(encoding="utf-8"))
        return [
            RawTicket(self.name, str(i["id"]), i["title"], i["body"], i.get("product"))
            for i in items
        ]
