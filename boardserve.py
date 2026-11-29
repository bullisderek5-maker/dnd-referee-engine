#!/usr/bin/env python3.11
"""boardserve.py (FB-30): tiny local second-screen page for the PLAYER view.

  python3.11 boardserve.py [--map ID] [--port 8765] [--lan]

Binds 127.0.0.1 unless --lan is given (then 0.0.0.0, same Wi-Fi only; no auth, no internet, no external requests). Serves ONLY:
  /                 page that shows the player view and re-checks every 2 s
  /player_view.png  /player_view.pdf  /tokens.json (player-visible tokens)  /seq  /status
It cannot serve the DM view: the file whitelist excludes everything under _dm_only. A background watcher polls the engine's event-log sequence number
(plus campaign.json mtime and the fog sidecar) every second and re-renders both views when it changes. Never edits engine state.
"""
import argparse, http.server, json, os, socket, sys, threading, time

import boardrender as BR

PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Battle board</title><noscript><meta http-equiv="refresh" content="2"></noscript>
<style>html,body{margin:0;background:#101014;color:#ddd;font-family:sans-serif;height:100%}
img{display:block;max-width:100vw;max-height:100vh;margin:auto;object-fit:contain}#s{position:fixed;right:6px;bottom:4px;font-size:11px;opacity:.5}</style></head>
<body><img id="b" src="/player_view.png" alt="battle board"><div id="s"></div>
<script>var last=null;function tick(){fetch('/seq',{cache:'no-store'}).then(r=>r.text()).then(function(s){
if(s!==last){last=s;document.getElementById('b').src='/player_view.png?s='+encodeURIComponent(s);}
document.getElementById('s').textContent='board '+s;}).catch(function(){document.getElementById('s').textContent='offline';});}
tick();setInterval(tick,2000);</script></body></html>"""

ALLOWED = {"/player_view.png": ("player_view.png", "image/png"), "/player_view.pdf": ("player_view.pdf", "application/pdf"), "/tokens.json": ("player_tokens.json", "application/json")}


class State:
    def __init__(self, map_arg=None, bg=True):
        self.map_arg, self.bg = map_arg, bg
        self.token = None
        self.seq = "0"
        self.error = None
        self.session = "S001"
        self.renders = 0
        self.lock = threading.Lock()
        self.stop = threading.Event()

    def _token(self):
        t = BR.sequence()
        try:
            p = BR.fog_path(self.session)
            t += ":" + str(os.stat(p).st_mtime_ns if os.path.exists(p) else 0)
        except Exception:
            pass
        return t

    def refresh(self, force=False):
        """Re-render when the sequence token moved. Returns True if it rendered."""
        try:
            tok = self._token()
            if not force and tok == self.token:
                return False
            with self.lock:
                BR.write_board(self.map_arg, bg=self.bg)
                _, self.session = BR.read_state()
                self.token = self._token()
                self.seq = f"{self.renders + 1}"
                self.renders += 1
                self.error = None
            return True
        except SystemExit as ex:
            self.error = f"board not ready: {ex}"
        except Exception as ex:
            self.error = f"{type(ex).__name__}: {ex}"
        return False


def make_handler(state):
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                return self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            if path == "/seq":
                return self._send(200, state.seq.encode(), "text/plain")
            if path == "/status":
                return self._send(200, json.dumps({"seq": state.seq, "renders": state.renders, "error": state.error, "token": state.token}).encode(), "application/json")
            if path in ALLOWED:
                name, ctype = ALLOWED[path]
                fp = os.path.join(BR.board_dir(state.session), name)
                if os.path.isfile(fp):
                    with open(fp, "rb") as fh:
                        return self._send(200, fh.read(), ctype)
                return self._send(404, b"board not rendered yet", "text/plain")
            return self._send(404, b"not found", "text/plain")
    return H


def make_server(map_arg=None, port=8765, lan=False, interval=1.0, bg=True):
    """-> (httpd, state, thread). Starts the watcher thread; caller runs httpd.serve_forever() (or in a thread). port=0 picks a free port."""
    state = State(map_arg, bg)
    state.refresh(force=True)
    httpd = http.server.ThreadingHTTPServer(("0.0.0.0" if lan else "127.0.0.1", port), make_handler(state))

    def watch():
        while not state.stop.wait(interval):
            state.refresh()
    th = threading.Thread(target=watch, daemon=True)
    th.start()
    return httpd, state, th


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "your-mac-ip"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--map"); ap.add_argument("--port", type=int, default=8765); ap.add_argument("--lan", action="store_true", help="expose on the local network (default: this Mac only)")
    ap.add_argument("--no-bg", action="store_true")
    a = ap.parse_args(argv)
    httpd, state, _ = make_server(a.map, a.port, a.lan, bg=not a.no_bg)
    host = lan_ip() if a.lan else "127.0.0.1"
    print(f"player board: http://{host}:{httpd.server_address[1]}/   ({'LAN: anyone on this Wi-Fi can open it' if a.lan else 'this Mac only'})  Ctrl-C to stop")
    if state.error:
        print("note:", state.error)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    state.stop.set()
    return 0


if __name__ == "__main__":
    sys.exit(main())
