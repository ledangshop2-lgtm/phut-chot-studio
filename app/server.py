"""Run the real PHUT CHOT engine with its mobile web interface.

Usage: ``python -m app.server``.  It binds to localhost deliberately; publish
it to the private tailnet with ``tailscale serve --bg 8765``.
"""
from __future__ import annotations

import argparse
import signal
import sys

from app.remote import RemoteController, RemoteHttpServer


def main() -> None:
    parser = argparse.ArgumentParser(description="PHÚT CHÓT remote controller")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    controller = RemoteController()
    controller.start()
    server = RemoteHttpServer(controller, args.host, args.port)
    stopping = False

    def stop(_signum=None, _frame=None) -> None:
        nonlocal stopping
        if stopping:
            return
        stopping = True
        # shutdown() must run off the serve_forever thread.
        import threading
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, stop)

    print("\n  PHÚT CHÓT — điều khiển điện thoại")
    print("  ----------------------------------------------")
    print(f"  Cục bộ          http://{server.host}:{server.port}")
    print(f"  Tailscale       tailscale serve --bg {server.port}")
    print("  Chỉ bind localhost; không mở cổng LAN công cộng.")
    print("  ----------------------------------------------\n", flush=True)
    try:
        server.serve_forever()
    finally:
        controller.shutdown()
        print("PHÚT CHÓT remote đã dừng.", flush=True)


if __name__ == "__main__":
    main()
