"""In-memory stand-ins for LiveKit's RoomService and SIPService APIs."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..core.ledger import Ledger
from . import seams


class _VirtualRoomService:
    def __init__(
        self, room: Any, ledger: Ledger | None, on_close: Callable[[str], None] | None
    ) -> None:
        self._room = room
        self._ledger = ledger
        self._on_close = on_close
        self.deleted_rooms: list[str] = []

    async def delete_room(self, request: Any = None) -> Any:
        name = seams.request_room(request, self._room.name)
        self.deleted_rooms.append(str(name))
        if self._ledger is not None and self._ledger.events:
            self._ledger.append("framework", "fw.room_deleted", room=str(name))
        self._room.set_connected(False)
        if self._on_close is not None:
            self._on_close("room_deleted")
        return None

    async def list_participants(self, request: Any = None) -> Any:
        return type(
            "ListParticipantsResponse",
            (),
            {"participants": list(self._room.remote_participants.values())},
        )()

    async def remove_participant(self, request: Any = None) -> None:
        identity = seams.request_identity(request)
        for sid, p in list(self._room.remote_participants.items()):
            if p.identity == identity:
                del self._room.remote_participants[sid]

    async def update_participant(self, request: Any = None) -> Any:
        return None


class _VirtualSIPService:
    def __init__(self, ledger: Ledger | None) -> None:
        self._ledger = ledger
        self.transfers: list[dict[str, Any]] = []

    async def transfer_sip_participant(self, request: Any = None) -> None:
        info = seams.sip_transfer_fields(request)
        self.transfers.append(info)
        if self._ledger is not None and self._ledger.events:
            self._ledger.append("framework", "fw.sip_transferred", **info)

    async def create_sip_participant(self, request: Any = None) -> Any:
        return None


class VirtualAPI:
    """In-memory LiveKitAPI stub exposing ``room`` and ``sip`` services."""

    def __init__(
        self, room: Any, ledger: Ledger | None, on_close: Callable[[str], None] | None
    ) -> None:
        self.room = _VirtualRoomService(room, ledger, on_close)
        self.sip = _VirtualSIPService(ledger)

    async def aclose(self) -> None:
        pass
