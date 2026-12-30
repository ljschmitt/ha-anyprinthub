"""Transport-independent lifecycle for one future native MQTT session.

A running worker, successful CONNACK and confirmed subscriptions are distinct.
Create a new generation for every attempt, including automatic reconnects.
"""

from enum import StrEnum


class Phase(StrEnum):
    OFFLINE = "offline"
    CONNECTING = "connecting"
    SUBSCRIBING = "subscribing"
    READY = "ready"
    REFUSED = "refused"


class MqttSession:
    """Only callbacks belonging to the active attempt can mark it ready."""

    def __init__(self) -> None:
        self._generation = 0
        self._pending: set[int] = set()
        self._phase = Phase.OFFLINE

    @property
    def phase(self) -> Phase:
        return self._phase

    @property
    def ready(self) -> bool:
        return self.phase is Phase.READY

    def begin(self) -> int:
        self._generation += 1
        self._pending.clear()
        self._phase = Phase.CONNECTING
        return self._generation

    def connected(self, attempt: int, *, accepted: bool, subscriptions: set[int]) -> None:
        """Register all expected SUBACK packet identifiers after CONNACK."""
        if attempt != self._generation or self.phase is not Phase.CONNECTING:
            return
        if not accepted or not subscriptions:
            self._phase = Phase.REFUSED
            return
        self._pending = set(subscriptions)
        self._phase = Phase.SUBSCRIBING

    def acknowledged(self, attempt: int, packet: int, *, accepted: bool) -> None:
        if attempt != self._generation or packet not in self._pending:
            return
        if not accepted:
            self._pending.clear()
            self._phase = Phase.REFUSED
            return
        self._pending.remove(packet)
        if not self._pending:
            self._phase = Phase.READY

    def disconnect(self, attempt: int) -> None:
        if attempt == self._generation:
            self._pending.clear()
            self._phase = Phase.OFFLINE
