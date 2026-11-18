"""Start local services together. Production runs each worker in its own container."""

import argparse
import threading
import uvicorn

from . import store
from .worker import service


def main():
    parser = argparse.ArgumentParser(description="Signalroom local studio")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-demo", action="store_true")
    args = parser.parse_args()
    store.initialize()
    if not args.no_demo:
        store.demo()
    stop = threading.Event()
    workers = [
        threading.Thread(target=service, args=(kind, stop), daemon=True)
        for kind in ("render", "capture", "distribution")
    ]
    for worker in workers:
        worker.start()
    try:
        uvicorn.run("studio.server:app", host="127.0.0.1", port=args.port, proxy_headers=False)
    finally:
        stop.set()
        for worker in workers:
            worker.join(3)


if __name__ == "__main__":
    main()
