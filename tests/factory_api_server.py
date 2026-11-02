"""The API's app (the tests' in-memory `Api`) served by `api.main.server()` on 127.0.0.1:0 in a process of its own, so
a test can stop it with SIGTERM, as Docker does. It prints the port and a task's ID once it serves."""

from __future__ import annotations

import asyncio

from shibui_runtime.factory.api.main import server
from tests.test_factory_api import Api


async def main() -> None:
    api = Api()
    task_id = await api.task()
    uvicorn_server = server(api.app, 0, host='127.0.0.1')
    serving = asyncio.create_task(uvicorn_server.serve())
    while not uvicorn_server.started:
        if serving.done():
            serving.result()
        await asyncio.sleep(0.01)
    print(uvicorn_server.servers[0].sockets[0].getsockname()[1], task_id, flush=True)
    await serving


if __name__ == '__main__':
    asyncio.run(main())
