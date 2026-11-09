"""The Linear service's server and worker (`linear/main.py`'s `serve`), over the in-memory record, the fake Linear and
the fake API, in a process of its own, so that a test can stop it with SIGTERM, as Docker does (R2). It prints the
port once it serves, and after the stop, whether the worker was cancelled."""

from __future__ import annotations

import asyncio

from shibui_runtime.factory.linear.main import serve
from shibui_runtime.factory.linear.main import server
from shibui_runtime.factory.linear.webhook import create_app
from tests.factory_linear import WEBHOOK_SECRET
from tests.factory_linear import World
from tests.factory_linear import prompt_pages


async def main() -> None:
    world = World()
    world.linear.answers['PromptActivities'] = prompt_pages([])
    worker = await world.started(poll_s=0.05)
    cancelled: list[bool] = []
    run = worker.run

    async def watched() -> None:
        try:
            await run()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    worker.run = watched  # type: ignore[method-assign]
    uvicorn_server = server(create_app(world.record, worker.wake, world.clock, WEBHOOK_SECRET), 0, host='127.0.0.1')
    serving = asyncio.create_task(serve(worker, uvicorn_server))
    while not uvicorn_server.started:
        if serving.done():
            serving.result()
        await asyncio.sleep(0.01)
    print(uvicorn_server.servers[0].sockets[0].getsockname()[1], flush=True)
    await serving  # what follows runs only if the SIGTERM didn't end the process (main.py's `_stop_on_signals`)
    print('worker cancelled' if cancelled else 'worker running', flush=True)
    await world.close()


if __name__ == '__main__':
    asyncio.run(main())
