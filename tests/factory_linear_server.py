"""The Linear service's server and worker (`linear/main.py`'s `serve`), over the in-memory record, the fake Linear and
the fake API, in a process of its own, so that a test can stop it with SIGTERM, as Docker does (R2). It prints the
port once it serves, and after the stop, whether the worker was cancelled; it exits 1 when `serve` says that the worker
ended by itself, as `main.py` does."""

from __future__ import annotations

import asyncio
import sys

from shibui_runtime.factory.linear.main import serve
from shibui_runtime.factory.linear.main import server
from shibui_runtime.factory.linear.webhook import create_app
from tests.factory_linear import WEBHOOK_SECRET
from tests.factory_linear import World
from tests.factory_linear import ignore
from tests.factory_linear import prompt_pages


async def main() -> bool:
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
    uvicorn_server = server(
        create_app(world.record, worker.wake, world.clock, WEBHOOK_SECRET, released=ignore), 0, host='127.0.0.1'
    )
    serving = asyncio.create_task(serve(worker, uvicorn_server))
    while not uvicorn_server.started:
        if serving.done():
            serving.result()
        await asyncio.sleep(0.01)
    print(uvicorn_server.servers[0].sockets[0].getsockname()[1], flush=True)
    crashed = await serving  # what follows runs only if the SIGTERM didn't end the process (`_stop_on_signals`)
    print('worker cancelled' if cancelled else 'worker running', flush=True)
    await world.close()
    return crashed


if __name__ == '__main__':
    sys.exit(1 if asyncio.run(main()) else 0)  # as main.py's `main`: 1 when the worker ended by itself
