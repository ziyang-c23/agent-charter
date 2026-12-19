from agent_charter.core.ports import ItemSource, Notifier


__all__ = ["Offline", "ItemSource", "Notifier"]


class Offline:
    def transitions(self, root, coordinator, cutoff=""):
        return [], []
