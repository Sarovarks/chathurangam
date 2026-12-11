# Chathurangam ♞

Online chess for friends in the browser (Manglish UI), plus vs-computer and
pass-and-play modes. Same setup as Memory Match: one Python process serves the
page and the WebSocket on `PORT`, hosted on Render behind a Cloudflare Worker.

- `server.py` — rooms (2 players + up to 6 watching), python-chess validation,
  server clocks (∞ / 3+2 / 10 / 15+10), draw offer, resign, rematch with colour
  swap, 60 s reconnect window for dropped players.
- `web_server.py` — serves `index.html` + WebSocket on one port.
- `index.html` — whole client incl. the JS chess engine / computer player.
- `cloudflare-worker.js` — proxy + wake-up page (set `ORIGIN` to the Render URL).

Run locally: `pip install -r requirements.txt && python web_server.py`
Test: `python sim_chess.py .`
