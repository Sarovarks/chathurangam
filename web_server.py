"""Chathurangam - browser version (page + WebSocket on one port).

Host:   python web_server.py
Then open the address it prints. Your friend on the same LAN opens
http://<your-LAN-IP>:8765 in any browser - no install needed.
"""
import asyncio
import os
import socket
from http import HTTPStatus
from pathlib import Path

import websockets
from websockets.datastructures import Headers
from websockets.http11 import Response

import server as game

PORT = int(os.environ.get("PORT", 8765))
PAGE = Path(__file__).with_name("index.html")


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


LAN_URL = f"http://{lan_ip()}:{PORT}"


def http_response(status, body, content_type):
    data = body.encode("utf-8")
    headers = Headers({
        "Content-Type": content_type,
        "Content-Length": str(len(data)),
        "Cache-Control": "no-store",
    })
    return Response(status.value, status.phrase, headers, data)


def process_request(connection, request):
    # WebSocket upgrade -> let the game handler take it
    if request.headers.get("Upgrade", "").lower() == "websocket":
        return None
    if request.path in ("/", "/index.html"):
        html = PAGE.read_text(encoding="utf-8").replace("{{LAN_URL}}", LAN_URL)
        return http_response(HTTPStatus.OK, html, "text/html; charset=utf-8")
    return http_response(HTTPStatus.NOT_FOUND, "Not found", "text/plain; charset=utf-8")


async def main():
    async with websockets.serve(game.handler, "0.0.0.0", PORT,
                                process_request=process_request):
        print("Chathurangam running")
        print(f"  Ee computer-il:  http://localhost:{PORT}")
        print(f"  Friend-nu:       {LAN_URL}")
        await asyncio.Future()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
