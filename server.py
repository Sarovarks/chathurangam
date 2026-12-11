"""Chathurangam - online chess server (WebSocket).

Two players per room, everyone else who joins watches. The real board lives
here (python-chess checks every move); clients only send moves as UCI text.
Clocks run on the server, and a player whose connection drops gets
GRACE seconds to come back with their token before the game is lost.
"""
import asyncio
import json
import os
import random
import secrets
import time

import chess
import websockets

PORT = int(os.environ.get("PORT", 8765))

TIME_CONTROLS = {          # name: (seconds per side, increment)
    "none": (0, 0),
    "3+2": (180, 2),
    "10": (600, 0),
    "15+10": (900, 10),
}
MAX_MEMBERS = 8            # 2 players + 6 watching
GRACE = 60                 # seconds a dropped player has to reconnect
REACTIONS = ["😂", "🔥", "😱", "👏", "🤝", "😎", "🙏", "😤"]
CODE_CHARS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"   # no 0/O, 1/I/L look-alikes
ROOMS = {}

COLOR_NAME = {chess.WHITE: "white", chess.BLACK: "black"}


class Member:
    def __init__(self, ws, name):
        self.ws = ws
        self.name = name
        self.token = secrets.token_urlsafe(12)
        self.online = True
        self.grace = None          # asyncio task that forfeits after GRACE
        self.last_react = 0.0


class Room:
    def __init__(self, code, tc, color):
        self.code = code
        self.tc = tc
        self.color = color         # host's pick for game 1: w / b / r
        self.members = []          # join order; members[0] is the host
        self.playing = False
        self.game = 0              # bumps every new game
        self.white = self.black = None   # names
        self.reset_game_state()

    def reset_game_state(self):
        self.board = chess.Board()
        self.san = []
        self.over = False
        self.result = None
        self.draw_offer = None
        self.rematch = set()
        base = TIME_CONTROLS[self.tc][0]
        self.clocks = {chess.WHITE: float(base), chess.BLACK: float(base)}
        self.running_since = None

    @property
    def host(self):
        return self.members[0].name if self.members else None

    def names(self):
        return [m.name for m in self.members]

    def member(self, ws):
        return next((m for m in self.members if m.ws is ws), None)

    def by_name(self, name):
        return next((m for m in self.members if m.name == name), None)

    def unique_name(self, name):
        base, n = name, 2
        while name in self.names():
            name = f"{base} {n}"
            n += 1
        return name

    def role(self, name):
        if self.playing and name == self.white:
            return "white"
        if self.playing and name == self.black:
            return "black"
        return "spectator"

    def color_of(self, name):
        return chess.WHITE if name == self.white else chess.BLACK

    def player_of(self, color):
        return self.white if color == chess.WHITE else self.black

    def timed(self):
        return TIME_CONTROLS[self.tc][0] > 0

    def clock_ms(self):
        if not self.timed():
            return None
        c = dict(self.clocks)
        if self.running_since is not None and not self.over:
            c[self.board.turn] -= time.monotonic() - self.running_since
        return {"white": max(0, int(c[chess.WHITE] * 1000)), "black": max(0, int(c[chess.BLACK] * 1000))}

    def start(self, swap=False):
        if swap:
            self.white, self.black = self.black, self.white
        else:
            a, b = self.members[0].name, self.members[1].name
            pick = self.color if self.color in ("w", "b") else random.choice("wb")
            self.white, self.black = (a, b) if pick == "w" else (b, a)
        self.reset_game_state()
        self.playing = True
        self.game += 1
        if self.timed():
            self.running_since = time.monotonic()
            asyncio.create_task(watch_clock(self, self.game))


def new_code():
    while True:
        code = "".join(random.choices(CODE_CHARS, k=4))
        if code not in ROOMS:
            return code


def lobby_for(room, name):
    return {
        "type": "lobby", "you": name, "code": room.code, "host": room.host,
        "members": room.names(), "tc": room.tc, "color": room.color, "max": MAX_MEMBERS,
    }


def state_for(room, name):
    b = room.board
    last = b.move_stack[-1].uci() if b.move_stack else None
    white, black = room.by_name(room.white), room.by_name(room.black)
    return {
        "type": "state", "you": name, "role": room.role(name), "code": room.code,
        "host": room.host, "game": room.game, "tc": room.tc,
        "white": room.white, "black": room.black,
        "online": {"white": bool(white and white.online), "black": bool(black and black.online)},
        "spectators": [n for n in room.names() if n not in (room.white, room.black)],
        "fen": b.fen(), "moves": room.san, "last": last,
        "turn": COLOR_NAME[b.turn], "check": b.is_check(),
        "clock": room.clock_ms(), "running": room.running_since is not None and not room.over,
        "draw_offer": room.draw_offer, "over": room.over, "result": room.result,
    }


async def send(ws, data):
    try:
        await ws.send(json.dumps(data))
    except websockets.ConnectionClosed:
        pass


async def broadcast(room, data):
    for m in list(room.members):
        if m.online:
            await send(m.ws, data)


async def broadcast_lobby(room):
    for m in list(room.members):
        if m.online:
            await send(m.ws, lobby_for(room, m.name))


async def broadcast_state(room):
    for m in list(room.members):
        if m.online:
            await send(m.ws, state_for(room, m.name))


async def finish(room, winner_color, reason):
    """winner_color: chess.WHITE / chess.BLACK, or None for a draw."""
    if room.over:
        return
    if room.running_since is not None:
        room.clocks[room.board.turn] -= time.monotonic() - room.running_since
        room.running_since = None
    room.over = True
    room.draw_offer = None
    room.result = {
        "winner": None if winner_color is None else room.player_of(winner_color),
        "color": None if winner_color is None else COLOR_NAME[winner_color],
        "reason": reason,
    }
    await broadcast_state(room)
    await broadcast(room, {"type": "game_over", **room.result})


async def watch_clock(room, game):
    """Flags the side to move when their time runs out."""
    while True:
        if room.game != game or room.over or room.running_since is None or ROOMS.get(room.code) is not room:
            return
        side = room.board.turn
        left = room.clocks[side] - (time.monotonic() - room.running_since)
        if left <= 0:
            other = not side
            if room.board.has_insufficient_material(other):
                await finish(room, None, "timeout_draw")
            else:
                await finish(room, other, "timeout")
            return
        await asyncio.sleep(left + 0.05)


async def play_move(room, m, text):
    b = room.board
    if not room.playing or room.over:
        return await send(m.ws, {"type": "error", "message": "Game ippol nadakkunnilla"})
    if m.name not in (room.white, room.black):
        return await send(m.ws, {"type": "error", "message": "Ningal kaanunnu maathram — kalikkaan pattilla"})
    if room.color_of(m.name) != b.turn:
        return await send(m.ws, {"type": "error", "message": "Ithu ningalude turn alla"})
    try:
        move = chess.Move.from_uci(str(text))
    except ValueError:
        move = None
    if move is None or move not in b.legal_moves:
        return await send(m.ws, {"type": "error", "message": "Aa move pattilla"})

    mover = b.turn
    if room.running_since is not None:
        room.clocks[mover] -= time.monotonic() - room.running_since
        if room.clocks[mover] <= 0:
            return await finish(room, not mover, "timeout")
        room.clocks[mover] += TIME_CONTROLS[room.tc][1]
        room.running_since = time.monotonic()

    room.san.append(b.san(move))
    b.push(move)
    room.draw_offer = None

    if b.is_checkmate():
        return await finish(room, mover, "checkmate")
    if b.is_stalemate():
        return await finish(room, None, "stalemate")
    if b.is_insufficient_material():
        return await finish(room, None, "insufficient")
    if b.is_repetition(3):
        return await finish(room, None, "threefold")
    if b.can_claim_fifty_moves():
        return await finish(room, None, "fifty")
    await broadcast_state(room)


async def back_to_lobby(room):
    """A seat emptied after a game: everyone left waits for the host again."""
    room.playing = False
    room.white = room.black = None
    room.reset_game_state()
    await broadcast_lobby(room)


async def remove(room, m, reason="left"):
    if m not in room.members:
        return
    if m.grace:
        m.grace.cancel()
        m.grace = None
    was_player = room.playing and m.name in (room.white, room.black)
    if was_player and not room.over:
        await finish(room, not room.color_of(m.name), "abandon")
    room.members.remove(m)
    room.rematch.discard(m.name)

    if not room.members:
        ROOMS.pop(room.code, None)
        return
    if not room.playing:
        await broadcast_lobby(room)
        return
    await broadcast(room, {"type": "player_left", "name": m.name, "player": was_player})
    if was_player:
        await broadcast(room, {"type": "seat_empty", "name": m.name})
    await broadcast_state(room)


async def grace_timer(room, m):
    try:
        await asyncio.sleep(GRACE)
    except asyncio.CancelledError:
        return
    m.grace = None
    if not m.online:
        await remove(room, m, "timeout")


async def disconnected(room, m):
    """Connection dropped without a Leave. Players mid-game get a grace period."""
    if m not in room.members:
        return
    if room.playing and not room.over and m.name in (room.white, room.black):
        m.online = False
        m.grace = asyncio.create_task(grace_timer(room, m))
        await broadcast_state(room)
    else:
        await remove(room, m)


async def handler(ws):
    room, me = None, None
    try:
        async for raw in ws:
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                continue
            kind = msg.get("type")
            name = str(msg.get("name", "Player")).strip()[:16] or "Player"

            if kind == "create_room" and room is None:
                tc = msg.get("tc") if msg.get("tc") in TIME_CONTROLS else "none"
                color = msg.get("color") if msg.get("color") in ("w", "b", "r") else "r"
                room = Room(new_code(), tc, color)
                me = Member(ws, name)
                room.members.append(me)
                ROOMS[room.code] = room
                await send(ws, {"type": "welcome", "code": room.code, "token": me.token, "name": me.name})
                await broadcast_lobby(room)

            elif kind == "join_room" and room is None:
                target = ROOMS.get(str(msg.get("code", "")).strip().upper())
                if target is None:
                    await send(ws, {"type": "error", "message":
                                    "Ee code-il room illa. Code sheriyaano ennu nokkuka. "
                                    "Server restart aayaal room pokum — appol host pudhiya room undaakkanam."})
                    continue
                if len(target.members) >= MAX_MEMBERS:
                    await send(ws, {"type": "error", "message": f"Room full aanu ({MAX_MEMBERS}/{MAX_MEMBERS})."})
                    continue
                room = target
                me = Member(ws, room.unique_name(name))
                room.members.append(me)
                await send(ws, {"type": "welcome", "code": room.code, "token": me.token, "name": me.name})
                if room.playing:
                    await broadcast(room, {"type": "watcher_joined", "name": me.name})
                    await broadcast_state(room)
                else:
                    await broadcast_lobby(room)

            elif kind == "rejoin" and room is None:
                target = ROOMS.get(str(msg.get("code", "")).strip().upper())
                back = next((m for m in target.members if m.token == msg.get("token")), None) if target else None
                if back is None:
                    await send(ws, {"type": "rejoin_failed", "message": "Pazhaya game kandilla"})
                    continue
                room, me = target, back
                if me.grace:
                    me.grace.cancel()
                    me.grace = None
                old, me.ws, me.online = me.ws, ws, True
                if old is not ws:                  # half-dead old socket: drop it
                    asyncio.create_task(old.close())
                await send(ws, {"type": "welcome", "code": room.code, "token": me.token, "name": me.name})
                await broadcast(room, {"type": "back_online", "name": me.name})
                await broadcast_state(room)

            elif room is None or me is None:
                continue

            elif kind == "start" and not room.playing:
                if me.name != room.host:
                    await send(ws, {"type": "error", "message": "Host-inu mathrame start cheyyaan pattu"})
                elif len(room.members) < 2:
                    await send(ws, {"type": "error", "message": "Kalikkaan randu per venam"})
                else:
                    room.start()
                    await broadcast_state(room)

            elif kind == "move":
                await play_move(room, me, msg.get("uci", ""))

            elif kind == "resign" and room.playing and not room.over and me.name in (room.white, room.black):
                await finish(room, not room.color_of(me.name), "resign")

            elif kind == "draw_offer" and room.playing and not room.over and me.name in (room.white, room.black):
                if room.draw_offer and room.draw_offer != me.name:
                    await finish(room, None, "agreement")       # both offered = agreed
                elif room.draw_offer is None:
                    room.draw_offer = me.name
                    await broadcast_state(room)

            elif kind == "draw_reply" and room.playing and not room.over and room.draw_offer \
                    and me.name in (room.white, room.black) and room.draw_offer != me.name:
                if msg.get("accept"):
                    await finish(room, None, "agreement")
                else:
                    room.draw_offer = None
                    await broadcast(room, {"type": "draw_declined", "name": me.name})
                    await broadcast_state(room)

            elif kind == "rematch" and room.playing and room.over:
                if not (room.by_name(room.white) and room.by_name(room.black)):
                    await back_to_lobby(room)              # a seat is empty: pick players again
                    continue
                if me.name not in (room.white, room.black):
                    continue
                room.rematch.add(me.name)
                if room.rematch >= {room.white, room.black}:
                    room.start(swap=True)
                    await broadcast_state(room)
                else:
                    await broadcast(room, {"type": "rematch_wait", "ready": sorted(room.rematch)})

            elif kind == "react" and msg.get("emoji") in REACTIONS:
                now = time.monotonic()
                if now - me.last_react > 0.7:
                    me.last_react = now
                    await broadcast(room, {"type": "reaction", "name": me.name, "emoji": msg["emoji"]})

            elif kind == "leave":
                await remove(room, me)
                room, me = None, None

    except websockets.ConnectionClosed:
        pass
    finally:
        if room is not None and me is not None and me.ws is ws:
            await disconnected(room, me)


async def serve(host="0.0.0.0", port=PORT):
    return await websockets.serve(handler, host, port)


async def main():
    srv = await serve()
    print(f"Chathurangam server running on port {PORT}")
    await srv.wait_closed()


if __name__ == "__main__":
    asyncio.run(main())
