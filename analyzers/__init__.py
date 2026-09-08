from typing import Protocol, runtime_checkable

from models import RaidReport


@runtime_checkable
class Analyzer(Protocol):
    """Extension point for log analysis passes. Add new analysis types by implementing this protocol."""

    def analyze(self, raid_report: RaidReport, **kwargs) -> None: ...
