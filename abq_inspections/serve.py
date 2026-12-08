"""Preview the built site: python -m abq_inspections.serve [--port 8000] [--lan]

Serves dist/ exactly as GitHub Pages will (the site at the root), with
caching off so a rebuild shows up on reload. --lan listens on all
interfaces so a phone on the same network can open http://<pc-ip>:<port>/.
"""
from __future__ import annotations

import argparse
import functools
import socket
import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from .build import DEFAULT_OUT_DIR


class NoCacheHandler(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".xml": "application/atom+xml; charset=utf-8"}

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt, *args):  # quieter: only errors
        if args and str(args[1]).startswith(("4", "5")):
            super().log_message(fmt, *args)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--lan", action="store_true", help="Listen on all interfaces (for testing from a phone)")
    args = ap.parse_args(argv)

    if not (DEFAULT_OUT_DIR / "index.html").exists():
        print("dist/ has no build yet. Run: python -m abq_inspections.build", file=sys.stderr)
        return 1

    host = "0.0.0.0" if args.lan else "127.0.0.1"
    handler = functools.partial(NoCacheHandler, directory=str(DEFAULT_OUT_DIR))
    with ThreadingHTTPServer((host, args.port), handler) as httpd:
        print(f"Serving {DEFAULT_OUT_DIR} at http://localhost:{args.port}/")
        if args.lan:
            try:
                ip = socket.gethostbyname(socket.gethostname())
                print(f"On your LAN: http://{ip}:{args.port}/")
            except OSError:
                pass
        print("Ctrl+C to stop.")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
