import os
import sys
from pathlib import Path

import uvicorn


def main():
    port_file = Path(sys.argv[1])
    stop_file = Path(sys.argv[2])
    config = uvicorn.Config(sys.argv[3], host="127.0.0.1", port=0)

    class TestServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets)
            if self.started:
                socket = self.servers[0].sockets[0]
                port_file.write_text(str(socket.getsockname()[1]), encoding="ascii")

        async def on_tick(self, counter):
            if stop_file.exists():
                if stop_file.read_text(encoding="ascii") == "crash":
                    os._exit(85)
                return True
            return await super().on_tick(counter)

    server = TestServer(config)
    server.run()
    if not server.started:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
