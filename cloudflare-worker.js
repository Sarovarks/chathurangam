// Cloudflare Worker: serves Chathurangam through Cloudflare so networks that
// block onrender.com can still play. While the free Render server is waking
// up it returns 5xx; instead of showing that error, send a small page that
// refreshes itself until the game is back.
const ORIGIN = "https://RENDER-URL-HERE.onrender.com";
const WAIT = "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><meta http-equiv=refresh content=5><title>Chathurangam</title><body style='margin:0;font-family:system-ui,sans-serif;display:grid;place-items:center;min-height:100vh;text-align:center;background:#EEF3F8;color:#16263A'><div><div style='font-size:64px'>♞</div><h2>Server unarunnu...</h2><p>30-50 second edukkum. Ee page thaane refresh aayi game open aakum.</p></div>";

export default {
  async fetch(request) {
    const url = new URL(request.url);
    const res = await fetch(new Request(new URL(url.pathname + url.search, ORIGIN), request));
    if (res.status >= 500 && request.headers.get("Upgrade") !== "websocket") {
      return new Response(WAIT, {
        status: 503,
        headers: { "content-type": "text/html; charset=utf-8", "retry-after": "5" },
      });
    }
    return res;
  },
};
