from collections import defaultdict
from typing import Dict, List

from fastapi import WebSocket


class ConnectionManager:
    """
    Tracks live WebSocket connections grouped by conversation_id.
    Thread-safe for a single-process server (asyncio cooperative multitasking).
    For multi-process horizontal scaling, replace broadcast() with Redis pub/sub.
    """

    def __init__(self):
        self._connections: Dict[int, List[WebSocket]] = defaultdict(list)

    async def connect(self, ws: WebSocket, conversation_id: int) -> None:
        await ws.accept()
        self._connections[conversation_id].append(ws)

    def disconnect(self, ws: WebSocket, conversation_id: int) -> None:
        conns = self._connections[conversation_id]
        if ws in conns:
            conns.remove(ws)
        if not conns:
            del self._connections[conversation_id]

    async def broadcast(self, data: dict, conversation_id: int) -> None:
        dead = []
        for ws in list(self._connections.get(conversation_id, [])):
            try:
                await ws.send_json(data)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws, conversation_id)

    def online_count(self, conversation_id: int) -> int:
        return len(self._connections.get(conversation_id, []))


manager = ConnectionManager()
