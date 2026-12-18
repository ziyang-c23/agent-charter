from pathlib import Path
from typing import Protocol


class ItemSource(Protocol):
    def transitions(self, root: Path, coordinator: str, cutoff: str = "") -> tuple[list[str], list[str]]: ...


class Offline:
    def transitions(self, root, coordinator, cutoff=""):
        return [], []
