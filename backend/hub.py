"""WebSocket fan-out. Each client has its own bounded queue and sender task, so a
slow or dead browser can never block the pipeline or other clients."""
import asyncio
import json
import logging

from fastapi import WebSocket, WebSocketDisconnect

logger = logging.getLogger(__name__)

CLIENT_QUEUE_MAX = 200


class Hub:
    def __init__(self):
        self._clients: dict[WebSocket, asyncio.Queue] = {}

    def __len__(self):
        return len(self._clients)

    def broadcast(self, event: dict):
        """Non-blocking. Drops the message for clients that are too far behind."""
        if not self._clients:
            return
        msg = json.dumps(event, default=str)
        for q in list(self._clients.values()):
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass

    async def serve(self, ws: WebSocket):
        await ws.accept()
        queue: asyncio.Queue = asyncio.Queue(maxsize=CLIENT_QUEUE_MAX)
        self._clients[ws] = queue

        async def sender():
            while True:
                await ws.send_text(await queue.get())

        async def receiver():
            while True:
                await ws.receive_text()  # we ignore input; this just detects disconnects

        tasks = [asyncio.create_task(sender()), asyncio.create_task(receiver())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except WebSocketDisconnect:
            pass
        finally:
            self._clients.pop(ws, None)
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


hub = Hub()
