from typing import Protocol, TypeVar

Root = TypeVar('Root', contravariant=True)


class ItemSource(Protocol[Root]):
    def transitions(self, root: Root, coordinator: str, cutoff: str = "") -> tuple[list[str], list[str]]: ...


class Notifier(Protocol):
    def send(self, options: dict, item: str, summary: str) -> str: ...
