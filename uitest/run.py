"""Run the UI/UX harness: python uitest/run.py

Builds a demo database, starts the app on a spare port with background jobs
off, and runs uitest/check.js (Playwright + axe-core) against it on phone and
desktop sizes. Screenshots and the report go to uitest/out/. Exit code 1 if
any check fails.

Needs Node.js with Playwright and Chromium, and `npm install` in uitest/
(for axe-core).
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
os.environ.update({"AUTO_SEED": "0", "RUN_SCHEDULER": "0", "TZ_NAME": "UTC",
                   "ANTHROPIC_API_KEY": "", "SITE_URL": "http://127.0.0.1"})

import demo_db  # noqa: E402


def main():
    out = os.path.join(HERE, "out")
    os.makedirs(out, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="feeds-ui-")
    dbfile = os.path.join(tmp, "demo.db")
    info = demo_db.build(dbfile)
    info_path = os.path.join(tmp, "info.json")
    with open(info_path, "w") as fh:
        json.dump(info, fh)

    from werkzeug.serving import make_server
    from feedsapp import llm
    from feedsapp.web import create_app
    llm.available = lambda: False          # never call the real API from the harness
    app = create_app(dbfile)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = make_server("127.0.0.1", port, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        code = subprocess.call(["node", os.path.join(HERE, "check.js"),
                                f"http://127.0.0.1:{port}", out, info_path])
    finally:
        server.shutdown()
    print(f"\nscreenshots and report: {out}")
    return code


if __name__ == "__main__":
    sys.exit(main())
