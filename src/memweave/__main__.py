"""Single-worker local server for the embedded Qdrant index."""

import argparse

import uvicorn


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    uvicorn.run("memweave.api.app:app", host=args.host, port=args.port, workers=1)


if __name__ == "__main__":
    main()
