"""Run the DocuMind server: python -m documind [--host 0.0.0.0] [--port 8000]"""

import argparse
import logging
import os

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(description="DocuMind AI server")
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8000)))
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run("documind.main:app", host=args.host, port=args.port, reload=args.reload,
                proxy_headers=True, timeout_keep_alive=75)


if __name__ == "__main__":
    main()
