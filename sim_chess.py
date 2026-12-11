"""Headless end-to-end check of the Chathurangam server.

    python sim_chess.py .

Covers: create/join/watcher, start + colours, wrong-turn and illegal moves,
checkmate, rematch with colour swap, draw offer/decline/accept, resign,
clock timeout, drop + rejoin inside the grace period, forfeit after it,
and back-to-lobby when a seat is empty. Exit code 0 = all passed.
"""
import asyncio
import json
import socket
import sys


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Client:
    def __init__(self, name, ws):
        self.name, self.ws, self.inbox = name, ws, asyncio.Queue()
        self.task = asyncio.create_task(self._read())

    async def _read(self):
        try:
            async for raw in self.ws:
                await self.inbox.put(json.loads(raw))
        except Exception:
            pass

    async def send(self, **msg):
        await self.ws.send(json.dumps(msg))

    async def wait(self, kind, timeout=5, cond=lambda m: True):
        while True:
            m = await asyncio.wait_for(self.inbox.get(), timeout)
            if m["type"] == kind and cond(m):
                return m

    def clear(self):
        while not self.inbox.empty():
            self.inbox.get_nowait()


async def main(game_dir):
    sys.path.insert(0, game_dir)
    import server
    import websockets

    server.TIME_CONTROLS["test"] = (2, 0)
    server.GRACE = 1.5
    port = free_port()
    await server.serve("127.0.0.1", port)
    url = f"ws://127.0.0.1:{port}"
    results = []

    def check(label, ok):
        results.append(ok)
        print(("PASS " if ok else "FAIL ") + label)

    async def connect(name):
        return Client(name, await websockets.connect(url))

    a, b, w = await connect("Sarovar"), await connect("Shravan"), await connect("Anu")
    await a.send(type="create_room", name="Sarovar", tc="none", color="w")
    welcome = await a.wait("welcome")
    code = welcome["code"]
    check("code has no look-alikes", not set(code) & set("0O1IL"))
    await b.send(type="join_room", name="Shravan", code=code.lower())
    await w.send(type="join_room", name="Anu", code=code)
    lob = await a.wait("lobby", cond=lambda m: len(m["members"]) == 3)
    check("lobby lists 3 members, host first", lob["members"][0] == "Sarovar" and lob["host"] == "Sarovar")

    await b.send(type="start")
    err = await b.wait("error")
    check("non-host cannot start", "Host" in err["message"])

    await a.send(type="start")
    sa = await a.wait("state")
    sb = await b.wait("state")
    sw = await w.wait("state")
    check("host picked white", sa["role"] == "white" and sb["role"] == "black" and sw["role"] == "spectator")
    check("watcher listed", sa["spectators"] == ["Anu"])

    await b.send(type="move", uci="e7e5")
    check("wrong turn refused", "turn" in (await b.wait("error"))["message"])
    await a.send(type="move", uci="e2e5")
    check("illegal move refused", "pattilla" in (await a.wait("error"))["message"])
    await w.send(type="move", uci="e2e4")
    check("watcher cannot move", "kaanunnu" in (await w.wait("error"))["message"])

    # fool's mate: 1.f3 e5 2.g4 Qh4#
    for who, mv in [(a, "f2f3"), (b, "e7e5"), (a, "g2g4"), (b, "d8h4")]:
        await who.send(type="move", uci=mv)
        await asyncio.sleep(0.05)
    over = await w.wait("game_over")
    check("checkmate, black wins", over["winner"] == "Shravan" and over["reason"] == "checkmate")
    st = await a.wait("state", cond=lambda m: m["over"])
    check("SAN list", st["moves"] == ["f3", "e5", "g4", "Qh4#"])

    await w.send(type="rematch")          # watcher press ignored while seats full
    await a.send(type="rematch")
    rw = await b.wait("rematch_wait")
    check("rematch waits for both", rw["ready"] == ["Sarovar"])
    await b.send(type="rematch")
    s2 = await a.wait("state", cond=lambda m: m["game"] == 2)
    check("rematch swaps colours", s2["white"] == "Shravan" and s2["black"] == "Sarovar" and not s2["moves"])

    await b.send(type="move", uci="d2d4")
    await a.wait("state", cond=lambda m: m["moves"] == ["d4"])
    await a.send(type="draw_offer")
    s = await b.wait("state", cond=lambda m: m["draw_offer"] == "Sarovar")
    check("draw offer reaches opponent", bool(s))
    await b.send(type="draw_reply", accept=False)
    await a.wait("draw_declined")
    await a.send(type="draw_offer")
    await b.wait("state", cond=lambda m: m["draw_offer"] == "Sarovar")
    await b.send(type="draw_reply", accept=True)
    over = await w.wait("game_over")
    check("draw by agreement", over["winner"] is None and over["reason"] == "agreement")

    await a.send(type="rematch"); await b.send(type="rematch")
    await a.wait("state", cond=lambda m: m["game"] == 3)
    await b.send(type="resign")
    over = await w.wait("game_over")
    check("resign gives win to opponent", over["winner"] == "Sarovar" and over["reason"] == "resign")

    # react
    await w.send(type="react", emoji="🔥")
    r = await a.wait("reaction")
    check("reaction broadcast", r["name"] == "Anu" and r["emoji"] == "🔥")

    # timeout in a separate room
    c, d = await connect("Rahul"), await connect("Meera")
    await c.send(type="create_room", name="Rahul", tc="test", color="w")
    code2 = (await c.wait("welcome"))["code"]
    await d.send(type="join_room", name="Meera", code=code2)
    await c.wait("lobby", cond=lambda m: len(m["members"]) == 2)
    await c.send(type="start")
    st = await c.wait("state")
    check("clock sent", st["clock"] and st["clock"]["white"] <= 2000 and st["running"])
    over = await d.wait("game_over", timeout=4)
    check("white flags on time", over["reason"] == "timeout" and over["winner"] == "Meera")

    # drop + rejoin inside grace, then forfeit after grace
    await c.send(type="rematch"); await d.send(type="rematch")
    await c.wait("state", cond=lambda m: m["game"] == 2)
    server.TIME_CONTROLS["test"] = (2, 0)
    tok = None
    # Rahul's token: ask again through a fresh room member view
    room = server.ROOMS[code2]
    tok = room.by_name("Meera").token
    await d.ws.close()
    s = await c.wait("state", cond=lambda m: not m["online"][m["role"] == "white" and "black" or "white"])
    check("opponent shown offline", True)
    d2 = await connect("Meera")
    await d2.send(type="rejoin", code=code2, token=tok)
    wel = await d2.wait("welcome")
    st = await d2.wait("state")
    check("rejoin restores seat", wel["name"] == "Meera" and st["role"] in ("white", "black"))

    # third room for grace forfeit + back to lobby
    e, f, g = await connect("Arjun"), await connect("Devi"), await connect("Kiran")
    await e.send(type="create_room", name="Arjun", tc="none", color="b")
    code3 = (await e.wait("welcome"))["code"]
    await f.send(type="join_room", name="Devi", code=code3)
    await e.wait("lobby", cond=lambda m: len(m["members"]) == 2)
    await e.send(type="start")
    st = await e.wait("state")
    check("host picked black", st["role"] == "black")
    await g.send(type="join_room", name="Kiran", code=code3)
    st = await g.wait("state")
    check("late joiner watches", st["role"] == "spectator")
    await f.ws.close()
    over = await e.wait("game_over", timeout=4)
    check("forfeit after grace", over["reason"] == "abandon" and over["winner"] == "Arjun")
    await e.wait("seat_empty")
    await g.send(type="rematch")
    lob = await e.wait("lobby")
    check("empty seat sends room back to lobby", lob["members"] == ["Arjun", "Kiran"])
    g.clear()
    await e.send(type="start")
    st = await g.wait("state", cond=lambda m: m["game"] == 2)
    check("watcher now plays", st["role"] in ("white", "black"))
    await e.send(type="leave")
    over = await g.wait("game_over")
    check("leave mid-game = abandon", over["reason"] == "abandon" and over["winner"] == "Kiran")

    bad = results.count(False)
    print(f"\n{len(results) - bad}/{len(results)} checks passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else ".")))
