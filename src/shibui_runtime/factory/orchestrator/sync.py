"""The small sync call (docs/specs/orchestrator.md R43, D36): the operator reports each `FactoryJob`'s start and end,
`POST /jobs/{name}/observed`, and the orchestrator answers whether it has recorded it; and from M9 the run call (R47,
D45), `POST /runs/{name}/sync`, with a `PlaybookRun`, its new messages and its `FactoryJob`s, which the orchestrator
records and answers with the run's state and the `FactoryJob`s to create; and from M10 the playbook call (R57, D51),
`POST /playbooks/{name}/sync`, with a `Playbook`'s files, which the orchestrator checks and records and answers with the
version it then decides with; and from M12 the workspace call (R64, D56), `POST /workspaces/{name}/sync`, with a
`Workspace`'s spec, which the orchestrator checks and records and answers with the version it then holds. FastAPI in
the orchestrator's process, on its event loop, on all interfaces, on port 8020, with no other route (no docs pages, no
health check). The `Authorization` header is compared in constant time with `Bearer <FACTORY_OPERATOR_TOKEN>`, before
the body is read; no log line holds the token or the header, uvicorn's access log off. A valid call is a unit under the
lock (R2, R44, R47, R57, R64), R46's check of a `finished` outcome's result in a report's: its transaction, its status
events written in it (R54), then the answer; the decisions due it marked follow the answer (R30, R38). A run call or a
report whose unit a playbook missing for now rolled back is answered 503, logged as a WARNING (D55), and so is a run
call whose unit a repo missing for now rolled back (D58)."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import socket
from collections.abc import AsyncIterator
from typing import Any

import uvicorn
from fastapi import FastAPI
from fastapi import Request
from fastapi import Response
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.background import BackgroundTask

from shibui_runtime.factory import contracts as c
from shibui_runtime.factory.orchestrator.core import Orchestrator
from shibui_runtime.factory.orchestrator.core import PlaybookMissingError
from shibui_runtime.factory.orchestrator.core import WorkspaceMissingError
from shibui_runtime.factory.playbooks import validation_errors

log = logging.getLogger(__name__)

SYNC_PORT = 8020  # R43: a constant; no variable sets it
SHUTDOWN_S = 3  # a stop waits this long for a call in flight


def observed_report(name: str, body: bytes) -> c.JobObserved:
    """R43, R44, contracts D19: the body as a `JobObserved`. An `outcome` that doesn't validate while the rest does, or
    that lacks its state's fields, is no outcome: the report is taken without it, logged at WARNING. Any other body
    that doesn't validate raises the ValidationError (422)."""
    try:
        report = c.JobObserved.model_validate_json(body)
    except ValidationError as e:
        if not all(error['loc'][:1] == ('outcome',) for error in e.errors()):
            raise
        log.warning('the report of %s: its outcome does not validate, taken without it: %s', name, validation_errors(e))
        data = json.loads(body)
        del data['outcome']
        return c.JobObserved.model_validate(data)
    if report.outcome is not None and not c.has_state_fields(report.outcome):
        log.warning(
            "the report of %s: its %s outcome lacks its state's fields, taken without it", name, report.outcome.state
        )
        return report.model_copy(update={'outcome': None})
    return report


def create_sync_app(orchestrator: Orchestrator, token: str) -> FastAPI:
    """R43: the per-job route, from M9 the run call's (R47), from M10 the playbook call's (R57) and from M12 the
    workspace call's (R64). A missing or wrong token: 401, nothing read or changed; a body that isn't a `JobObserved`
    (contracts R19), an outcome that isn't one aside (`observed_report`), a `RunObserved` (contracts R22), a
    `PlaybookObserved` (contracts R23) or a `WorkspaceObserved` (contracts R24): 422; a database failure (D9), a run
    call's or a report's playbook missing for now (D55), or a run call's repo missing for now (D58), its text the body's
    `detail`: 503; any other error: 500, logged with its traceback; else 200 with `recorded` true, the run's
    `RunAnswer`, the `PlaybookAnswer` or the `WorkspaceAnswer`."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    expected = f'Bearer {token}'.encode()

    def authorized(request: Request) -> bool:
        header = request.headers.get('authorization', '')
        return hmac.compare_digest(header.encode('latin-1'), expected)

    @app.post('/runs/{name}/sync')
    async def run_sync(name: str, request: Request) -> Response:
        """R47 (D45): the run call; the decisions due its unit marked follow the answer (R38)."""
        if not authorized(request):
            return Response(status_code=401)
        try:
            run = c.RunObserved.model_validate_json(await request.body())
        except ValidationError as e:
            return JSONResponse({'detail': validation_errors(e)}, status_code=422)
        try:
            answer, marked = await orchestrator.run_sync(name, run)
        except (PlaybookMissingError, WorkspaceMissingError) as e:  # D55, D58: nothing written; called again (R27)
            log.warning('the run call of %s is answered 503: %s', name, e)
            return JSONResponse({'detail': str(e)}, status_code=503)
        except Exception as e:
            if orchestrator.is_db_failure(e):
                return JSONResponse({'detail': 'the database failed'}, status_code=503)
            log.exception('the run call of %s failed', name)
            return JSONResponse({'detail': 'the run call failed'}, status_code=500)
        after = BackgroundTask(orchestrator.take_due) if marked else None
        return JSONResponse(answer.model_dump(mode='json'), background=after)

    @app.post('/playbooks/{name}/sync')
    async def playbook_sync(name: str, request: Request) -> Response:
        """R57 (D51): the playbook call; no decision follows it, since a version is used from the next unit on."""
        if not authorized(request):
            return Response(status_code=401)
        try:
            observed = c.PlaybookObserved.model_validate_json(await request.body())
        except ValidationError as e:
            return JSONResponse({'detail': validation_errors(e)}, status_code=422)
        try:
            answer = await orchestrator.playbook_sync(name, observed)
        except Exception as e:
            if orchestrator.is_db_failure(e):
                return JSONResponse({'detail': 'the database failed'}, status_code=503)
            log.exception('the playbook call of %s failed', name)
            return JSONResponse({'detail': 'the playbook call failed'}, status_code=500)
        return JSONResponse(answer.model_dump(mode='json'))

    @app.post('/workspaces/{name}/sync')
    async def workspace_sync(name: str, request: Request) -> Response:
        """R64 (D56): the workspace call; no decision follows it, since a version is used from the next unit on."""
        if not authorized(request):
            return Response(status_code=401)
        try:
            observed = c.WorkspaceObserved.model_validate_json(await request.body())
        except ValidationError as e:
            return JSONResponse({'detail': validation_errors(e)}, status_code=422)
        try:
            answer = await orchestrator.workspace_sync(name, observed)
        except Exception as e:
            if orchestrator.is_db_failure(e):
                return JSONResponse({'detail': 'the database failed'}, status_code=503)
            log.exception('the workspace call of %s failed', name)
            return JSONResponse({'detail': 'the workspace call failed'}, status_code=500)
        return JSONResponse(answer.model_dump(mode='json'))

    @app.post('/jobs/{name}/observed')
    async def observed(name: str, request: Request) -> Response:
        if not authorized(request):
            return Response(status_code=401)
        try:
            report = observed_report(name, await request.body())
        except ValidationError as e:
            return JSONResponse({'detail': validation_errors(e)}, status_code=422)
        try:
            ended = await orchestrator.observe(name, report)
        except PlaybookMissingError as e:  # D55: nothing written; the operator reports it again (operator R17)
            log.warning('the report of %s is answered 503: %s', name, e)
            return JSONResponse({'detail': str(e)}, status_code=503)
        except Exception as e:
            if orchestrator.is_db_failure(e):
                return JSONResponse({'detail': 'the database failed'}, status_code=503)
            log.exception('the report of %s failed', name)
            return JSONResponse({'detail': 'the report failed'}, status_code=500)
        # R30, R38: the decisions it marked due, after the answer, so the operator's call doesn't wait for the router
        after = BackgroundTask(orchestrator.take_due) if ended else None
        return JSONResponse(c.JobObservedAnswer(recorded=True).model_dump(mode='json'), background=after)

    return app


@contextlib.asynccontextmanager
async def serving(app: Any, port: int = SYNC_PORT) -> AsyncIterator[None]:
    """R42: the server listens on all interfaces once this enters; a port it can't listen on stops the start. The
    socket is bound here: uvicorn's own bind would call `sys.exit` inside its task."""
    try:
        sock = socket.create_server(('0.0.0.0', port))  # noqa: S104 (R43: the operator reaches it through its Service)
    except OSError as e:
        raise SystemExit(f'the sync call cannot listen on port {port}: {e}') from None
    config = uvicorn.Config(
        app, lifespan='off', access_log=False, log_config=None, timeout_graceful_shutdown=SHUTDOWN_S
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        while not server.started:
            if task.done():
                task.result()
                raise SystemExit(f'the sync call stopped before it served on port {port}')
            await asyncio.sleep(0.01)
        log.info('serving the sync call on port %d', port)
        yield
    finally:
        server.should_exit = True
        await task
        sock.close()
