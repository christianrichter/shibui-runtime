"""The factory's record (docs/specs/store.md): the tables, the migrations and the queries the API and the orchestrator
share. It re-exports the Postgres store's classifier of a database failure, `is_db_failure`, so importing it loads
asyncpg, a hard dependency; the in-memory store needs no database."""

from shibui_runtime.factory.store.base import DecisionRow
from shibui_runtime.factory.store.base import Effect
from shibui_runtime.factory.store.base import InputNameTakenError
from shibui_runtime.factory.store.base import InputRow
from shibui_runtime.factory.store.base import JobRow
from shibui_runtime.factory.store.base import MessageRow
from shibui_runtime.factory.store.base import OutboxRow
from shibui_runtime.factory.store.base import ReceivedRow
from shibui_runtime.factory.store.base import StatusEventRow
from shibui_runtime.factory.store.base import Store
from shibui_runtime.factory.store.base import StoreUnavailableError
from shibui_runtime.factory.store.base import TaskRow
from shibui_runtime.factory.store.base import Trigger
from shibui_runtime.factory.store.base import Tx
from shibui_runtime.factory.store.base import busy
from shibui_runtime.factory.store.base import newest_question
from shibui_runtime.factory.store.memory import MemoryStore
from shibui_runtime.factory.store.postgres import is_db_failure
