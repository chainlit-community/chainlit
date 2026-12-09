import asyncio
import json
import math
import os
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Union

import aiofiles
import asyncpg  # type: ignore

from chainlit.data.base import BaseDataLayer
from chainlit.data.storage_clients.base import BaseStorageClient
from chainlit.data.utils import queue_until_user_message, upload_element_file
from chainlit.element import ElementDict
from chainlit.logger import logger
from chainlit.step import StepDict
from chainlit.types import (
    Feedback,
    FeedbackDict,
    PageInfo,
    PaginatedResponse,
    Pagination,
    ThreadDict,
    ThreadFilter,
)
from chainlit.user import PersistedUser, User

# No longer used here; kept so existing imports of this name keep working.
try:
    from chainlit.data.storage_clients.gcs import GCSStorageClient
except ImportError:
    GCSStorageClient = None  # type: ignore[assignment,misc]

if TYPE_CHECKING:
    from chainlit.element import Element, ElementDict
    from chainlit.step import StepDict

ISO_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"

# Seconds. Bounds each SQL query (asyncpg command_timeout) and each pool
# acquire, which also bounds the wait for a cancelled query on release:
# past it asyncpg terminates the connection instead of holding it forever.
# So a query on an unresponsive connection can take up to about twice this.
DEFAULT_COMMAND_TIMEOUT: float = 60.0
# Seconds. Bound on Pool.close(); after it the pool is terminated.
POOL_CLOSE_TIMEOUT: float = 10.0
COMMAND_TIMEOUT_ENV = "DATABASE_COMMAND_TIMEOUT"


def validate_command_timeout(value: Optional[float]) -> Optional[float]:
    """Return ``value`` as a float, or None to disable the timeout.

    Accepts None or a finite number greater than zero; bools are rejected.
    """
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        # asyncpg itself accepts NaN, which would disable the timeout silently.
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(
            "command_timeout must be a positive number of seconds or None, "
            f"got {value!r}"
        )
    return float(value)


def command_timeout_from_env() -> Optional[float]:
    """Read the command timeout from ``DATABASE_COMMAND_TIMEOUT``.

    Unset or blank gives DEFAULT_COMMAND_TIMEOUT; 0 or "none" disables it.
    """
    raw = os.environ.get(COMMAND_TIMEOUT_ENV, "").strip()
    if not raw:
        return DEFAULT_COMMAND_TIMEOUT
    if raw.lower() == "none":
        return None
    try:
        value = float(raw)
        return None if value == 0 else validate_command_timeout(value)
    except ValueError:
        raise ValueError(
            f"{COMMAND_TIMEOUT_ENV} must be a positive number of seconds, "
            f"0 or 'none', got {raw!r}"
        ) from None


def _pool_is_closing(pool: Any) -> bool:
    # Only a real "closing" answer counts, so that a mock or custom pool
    # assigned to ``layer.pool`` (whose is_closing() may be missing or return
    # a truthy mock) is kept rather than replaced by a new asyncpg pool.
    is_closing = getattr(pool, "is_closing", None)
    return callable(is_closing) and is_closing() is True


class ChainlitDataLayer(BaseDataLayer):
    """Built-in Postgres data layer, backed by an asyncpg connection pool.

    Each query, each wait for a connection from the pool, and each wait for
    another caller to finish opening the pool is limited to
    ``command_timeout`` seconds (60 by default; ``None`` disables it). On an
    unresponsive connection a timed-out query can take up to about twice that
    to fail, because asyncpg then waits up to ``command_timeout`` for the
    cancellation before terminating the connection. When the layer is built
    from ``DATABASE_URL``, ``DATABASE_COMMAND_TIMEOUT`` sets it.

    Connection errors are logged and re-raised without closing the pool:
    asyncpg discards the broken connection and opens a new one on the next
    acquire. A pool that was closed elsewhere is replaced on the next query.
    Closing the pool in ``cleanup()`` and ``close()`` is bounded by
    ``POOL_CLOSE_TIMEOUT`` seconds; closing the storage client is not.
    """

    # Class-level defaults keep subclasses that skip super().__init__ working.
    pool: Optional[asyncpg.Pool] = None
    command_timeout: Optional[float] = DEFAULT_COMMAND_TIMEOUT
    _pool_lock: Optional[asyncio.Lock] = None
    _pool_lock_loop: Optional[asyncio.AbstractEventLoop] = None

    def __init__(
        self,
        database_url: str,
        storage_client: Optional[BaseStorageClient] = None,
        show_logger: bool = False,
        *,
        command_timeout: Optional[float] = DEFAULT_COMMAND_TIMEOUT,
    ):
        self.database_url = database_url
        self.pool = None
        self.storage_client = storage_client
        self.show_logger = show_logger
        self.command_timeout = validate_command_timeout(command_timeout)
        self._pool_lock = None
        self._pool_lock_loop = None

    async def connect(self):
        if not self.pool:
            self.pool = await asyncpg.create_pool(
                self.database_url, command_timeout=self.command_timeout
            )

    def _get_pool_lock(self) -> asyncio.Lock:
        # An asyncio.Lock binds to the loop it is first contended in, and the
        # same layer may be used from successive event loops.
        loop = asyncio.get_running_loop()
        if self._pool_lock is None or self._pool_lock_loop is not loop:
            self._pool_lock = asyncio.Lock()
            self._pool_lock_loop = loop
        return self._pool_lock

    async def _ensure_pool(self) -> "asyncpg.Pool":
        pool = self.pool
        if pool is not None and not _pool_is_closing(pool):
            return pool
        lock = self._get_pool_lock()
        # Bound only the wait for the lock, so that callers queued behind a
        # slow or failing connect() do not each wait for every attempt ahead.
        try:
            async with asyncio.timeout(self.command_timeout):
                await lock.acquire()
        except TimeoutError:
            logger.error(
                f"Timed out after {self.command_timeout}s waiting for the "
                "database connection pool"
            )
            raise
        try:
            if self.pool is not None and _pool_is_closing(self.pool):
                logger.warning("Database connection pool was closed; opening a new one")
                self.pool = None
            if self.pool is None:
                # Under the lock so that concurrent callers, including
                # overridden connect() methods, create a single pool.
                await self.connect()
            if self.pool is None:
                raise RuntimeError("connect() did not create a connection pool")
            return self.pool
        finally:
            lock.release()

    async def get_current_timestamp(self) -> datetime:
        return datetime.now()

    async def execute_query(
        self, query: str, params: Union[Dict, None] = None
    ) -> List[Dict[str, Any]]:
        pool = await self._ensure_pool()
        try:
            async with pool.acquire(timeout=self.command_timeout) as connection:
                try:
                    if params:
                        records = await connection.fetch(query, *params.values())
                    else:
                        records = await connection.fetch(query)
                    return [dict(record) for record in records]
                except Exception as e:
                    logger.error(f"Database error: {e!s}")
                    raise
        except (
            asyncpg.exceptions.ConnectionDoesNotExistError,
            asyncpg.exceptions.InterfaceError,
        ) as e:
            # asyncpg drops a lost connection itself and opens a new one on the
            # next acquire. Closing the whole pool here would wait for every
            # borrowed connection, possibly forever.
            logger.error(f"Connection error: {e!s}")
            raise
        except TimeoutError as e:
            limit = (
                f" after {self.command_timeout}s"
                if self.command_timeout is not None
                else ""
            )
            logger.error(f"Database timeout{limit}: {e!s}")
            raise

    async def get_user(self, identifier: str) -> Optional[PersistedUser]:
        query = """
        SELECT * FROM "User"
        WHERE identifier = $1
        """
        result = await self.execute_query(query, {"identifier": identifier})
        if not result or len(result) == 0:
            return None
        row = result[0]

        return PersistedUser(
            id=str(row.get("id")),
            identifier=str(row.get("identifier")),
            createdAt=row.get("createdAt").isoformat(),  # type: ignore
            metadata=json.loads(row.get("metadata", "{}")),
        )

    async def create_user(self, user: User) -> Optional[PersistedUser]:
        query = """
        INSERT INTO "User" (id, identifier, metadata, "createdAt", "updatedAt")
        VALUES ($1, $2, $3, $4, $5)
        ON CONFLICT (identifier) DO UPDATE
        SET metadata = $3
        RETURNING *
        """
        now = await self.get_current_timestamp()
        params = {
            "id": str(uuid.uuid4()),
            "identifier": user.identifier,
            "metadata": json.dumps(user.metadata),
            "created_at": now,
            "updated_at": now,
        }
        result = await self.execute_query(query, params)
        row = result[0]

        return PersistedUser(
            id=str(row.get("id")),
            identifier=str(row.get("identifier")),
            createdAt=row.get("createdAt").isoformat(),  # type: ignore
            metadata=json.loads(row.get("metadata", "{}")),
        )

    async def delete_feedback(self, feedback_id: str) -> bool:
        query = """
        DELETE FROM "Feedback" WHERE id = $1
        """
        await self.execute_query(query, {"feedback_id": feedback_id})
        return True

    async def upsert_feedback(self, feedback: Feedback) -> str:
        query = """
        INSERT INTO "Feedback" (id, "stepId", name, value, comment)
        VALUES ($1, $2, $3, $4, $5)
        ON CONFLICT (id) DO UPDATE
        SET value = $4, comment = $5
        RETURNING id
        """
        feedback_id = feedback.id or str(uuid.uuid4())
        params = {
            "id": feedback_id,
            "step_id": feedback.forId,
            "name": "user_feedback",
            "value": float(feedback.value),
            "comment": feedback.comment,
        }
        results = await self.execute_query(query, params)
        return str(results[0]["id"])

    @queue_until_user_message()
    async def create_element(self, element: "Element"):
        if not element.for_id:
            return

        if element.thread_id:
            query = 'SELECT id FROM "Thread" WHERE id = $1'
            results = await self.execute_query(query, {"thread_id": element.thread_id})
            if not results:
                await self.update_thread(thread_id=element.thread_id)

        if element.for_id:
            query = 'SELECT id FROM "Step" WHERE id = $1'
            results = await self.execute_query(query, {"step_id": element.for_id})
            if not results:
                await self.create_step(
                    {
                        "id": element.for_id,
                        "metadata": {},
                        "type": "run",
                        "start_time": await self.get_current_timestamp(),
                        "end_time": await self.get_current_timestamp(),
                    }
                )

        # Handle file uploads only if storage_client is configured
        path = None
        if self.storage_client:
            content: Optional[Union[bytes, str]] = None

            if element.path:
                async with aiofiles.open(element.path, "rb") as f:
                    content = await f.read()
            elif element.content:
                content = element.content
            elif not element.url:
                raise ValueError("Element url, path or content must be provided")

            if content is not None:
                if element.thread_id:
                    path = f"threads/{element.thread_id}/files/{element.id}"
                else:
                    path = f"files/{element.id}"

                # Normalized type; script-capable types are stored as
                # downloads (CVE-2026-110699). A type the script-free inline
                # allowlist covers is served inline (#24); every other file
                # stays a download, as before.
                await upload_element_file(
                    self.storage_client,
                    object_key=path,
                    data=content,
                    mime=element.mime,
                    filename=element.name,
                    safe_disposition=element.get_content_disposition() or "attachment",
                    always_passed_disposition=True,
                )

        else:
            # Log warning only if element has file content that needs uploading
            if element.path or element.url or element.content:
                logger.warning(
                    "Data Layer: No storage client configured. "
                    "File will not be uploaded."
                )

        # Always persist element metadata to database. The upsert never updates
        # an element of another thread; the upload above needs no such check,
        # as its path is per thread.
        query = """
        INSERT INTO "Element" (
            id, "threadId", "stepId", metadata, mime, name, "objectKey", url,
            "chainlitKey", display, size, language, page, props
        ) VALUES (
            $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14
        )
        ON CONFLICT (id) DO UPDATE SET
            props = EXCLUDED.props
        WHERE "Element"."threadId" = EXCLUDED."threadId"
        """
        params = {
            "id": element.id,
            "thread_id": element.thread_id,
            "step_id": element.for_id,
            "metadata": json.dumps(
                {
                    "size": element.size,
                    "language": element.language,
                    "display": element.display,
                    "type": element.type,
                    "page": getattr(element, "page", None),
                }
            ),
            "mime": element.mime,
            "name": element.name,
            "object_key": path,
            "url": element.url,
            "chainlit_key": element.chainlit_key,
            "display": element.display,
            "size": element.size,
            "language": element.language,
            "page": getattr(element, "page", None),
            "props": json.dumps(getattr(element, "props", {})),
        }
        await self.execute_query(query, params)

    async def get_element(
        self, thread_id: str, element_id: str
    ) -> Optional[ElementDict]:
        query = """
        SELECT * FROM "Element"
        WHERE id = $1 AND "threadId" = $2
        """
        results = await self.execute_query(
            query, {"element_id": element_id, "thread_id": thread_id}
        )

        if not results:
            return None

        row = results[0]
        metadata = json.loads(row.get("metadata", "{}"))

        return ElementDict(
            id=str(row["id"]),
            threadId=str(row["threadId"]),
            type=metadata.get("type", "file"),
            url=row.get("url"),
            name=str(row["name"]),
            mime=row.get("mime"),
            objectKey=row.get("objectKey"),
            forId=str(row["stepId"]),
            chainlitKey=row.get("chainlitKey"),
            display=row["display"],
            size=row["size"],
            language=row["language"],
            page=row["page"],
            autoPlay=row.get("autoPlay"),
            playerConfig=row.get("playerConfig"),
            props=json.loads(row.get("props") or "{}"),
        )

    @queue_until_user_message()
    async def delete_element(self, element_id: str, thread_id: Optional[str] = None):
        query = """
        SELECT * FROM "Element"
        WHERE id = $1
        """
        params = {"id": element_id}
        if thread_id:
            query += ' AND "threadId" = $2'
            params["thread_id"] = thread_id
        elements = await self.execute_query(query, params)

        if self.storage_client is not None and len(elements) > 0:
            if elements[0]["objectKey"]:
                await self.storage_client.delete_file(
                    object_key=elements[0]["objectKey"]
                )
        query = """
        DELETE FROM "Element"
        WHERE id = $1
        """

        if thread_id:
            query += ' AND "threadId" = $2'

        await self.execute_query(query, params)

    @queue_until_user_message()
    async def create_step(self, step_dict: StepDict):
        if step_dict.get("threadId"):
            thread_query = 'SELECT id FROM "Thread" WHERE id = $1'
            thread_results = await self.execute_query(
                thread_query, {"thread_id": step_dict["threadId"]}
            )
            if not thread_results:
                await self.update_thread(thread_id=step_dict["threadId"])

        if step_dict.get("parentId"):
            parent_query = 'SELECT id FROM "Step" WHERE id = $1'
            parent_results = await self.execute_query(
                parent_query, {"parent_id": step_dict["parentId"]}
            )
            if not parent_results:
                await self.create_step(
                    {
                        "id": step_dict["parentId"],
                        "metadata": {},
                        "type": "run",
                        "createdAt": step_dict.get("createdAt"),
                    }
                )

        query = """
        INSERT INTO "Step" (
            id, "threadId", "parentId", input, metadata, name, output,
            type, "startTime", "endTime", "showInput", "isError"
        ) VALUES (
            $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12
        )
        ON CONFLICT (id) DO UPDATE SET
            "parentId" = COALESCE(EXCLUDED."parentId", "Step"."parentId"),
            input = COALESCE(NULLIF(EXCLUDED.input, ''), "Step".input),
            metadata = CASE
                WHEN EXCLUDED.metadata <> '{}' THEN EXCLUDED.metadata
                ELSE "Step".metadata
            END,
            name = COALESCE(EXCLUDED.name, "Step".name),
            output = COALESCE(NULLIF(EXCLUDED.output, ''), "Step".output),
            type = CASE
                WHEN EXCLUDED.type = 'run' THEN "Step".type
                ELSE EXCLUDED.type
            END,
            "threadId" = COALESCE(EXCLUDED."threadId", "Step"."threadId"),
            "endTime" = COALESCE(EXCLUDED."endTime", "Step"."endTime"),
            "startTime" = LEAST(EXCLUDED."startTime", "Step"."startTime"),
            "showInput" = COALESCE(EXCLUDED."showInput", "Step"."showInput"),
            "isError" = COALESCE(EXCLUDED."isError", "Step"."isError")
        """

        timestamp = await self.get_current_timestamp()
        created_at = step_dict.get("createdAt")
        if created_at:
            timestamp = datetime.strptime(created_at, ISO_FORMAT)

        params = {
            "id": step_dict["id"],
            "thread_id": step_dict.get("threadId"),
            "parent_id": step_dict.get("parentId"),
            "input": step_dict.get("input"),
            "metadata": json.dumps(step_dict.get("metadata", {})),
            "name": step_dict.get("name"),
            "output": step_dict.get("output"),
            "type": step_dict["type"],
            "start_time": timestamp,
            "end_time": timestamp,
            "show_input": str(step_dict.get("showInput", "json")),
            "is_error": step_dict.get("isError", False),
        }
        await self.execute_query(query, params)

    @queue_until_user_message()
    async def update_step(self, step_dict: StepDict):
        await self.create_step(step_dict)

    @queue_until_user_message()
    async def delete_step(self, step_id: str):
        # Delete associated elements and feedbacks first
        await self.execute_query(
            'DELETE FROM "Element" WHERE "stepId" = $1', {"step_id": step_id}
        )
        await self.execute_query(
            'DELETE FROM "Feedback" WHERE "stepId" = $1', {"step_id": step_id}
        )
        # Delete the step
        await self.execute_query(
            'DELETE FROM "Step" WHERE id = $1', {"step_id": step_id}
        )

    async def get_step(self, step_id: str) -> Optional[StepDict]:
        # Get step and related feedback
        query = """
        SELECT  s.*,
                f.id feedback_id,
                f.value feedback_value,
                f."comment" feedback_comment
        FROM "Step" s left join "Feedback" f on s.id = f."stepId"
        WHERE s.id = $1
        """
        result = await self.execute_query(query, {"step_id": step_id})
        if not result:
            return None
        return self._convert_step_row_to_dict(result[0])

    async def get_thread_author(self, thread_id: str) -> str:
        query = """
        SELECT u.identifier
        FROM "Thread" t
        JOIN "User" u ON t."userId" = u.id
        WHERE t.id = $1
        """
        results = await self.execute_query(query, {"thread_id": thread_id})
        if not results:
            raise ValueError(f"Thread {thread_id} not found")
        return results[0]["identifier"]

    async def delete_thread(self, thread_id: str):
        elements_query = """
        SELECT * FROM "Element"
        WHERE "threadId" = $1
        """
        elements_results = await self.execute_query(
            elements_query, {"thread_id": thread_id}
        )

        if self.storage_client is not None:
            for elem in elements_results:
                if elem["objectKey"]:
                    await self.storage_client.delete_file(object_key=elem["objectKey"])

        await self.execute_query(
            'DELETE FROM "Thread" WHERE id = $1', {"thread_id": thread_id}
        )

    async def list_threads(
        self, pagination: Pagination, filters: ThreadFilter
    ) -> PaginatedResponse[ThreadDict]:
        query = """
        SELECT
            t.*,
            u.identifier as user_identifier,
            (SELECT COUNT(*) FROM "Thread" WHERE "userId" = t."userId") as total
        FROM "Thread" t
        LEFT JOIN "User" u ON t."userId" = u.id
        WHERE t."deletedAt" IS NULL
        """
        params: Dict[str, Any] = {}
        param_count = 1

        if filters.search:
            query += f" AND t.name ILIKE ${param_count}"
            params["name"] = f"%{filters.search}%"
            param_count += 1

        if filters.userId:
            query += f' AND t."userId" = ${param_count}'
            params["user_id"] = filters.userId
            param_count += 1

        if pagination.cursor:
            query += f' AND t."updatedAt" < (SELECT "updatedAt" FROM "Thread" WHERE id = ${param_count})'
            params["cursor"] = pagination.cursor
            param_count += 1

        query += f' ORDER BY t."updatedAt" DESC LIMIT ${param_count}'
        params["limit"] = pagination.first + 1

        results = await self.execute_query(query, params)
        threads = results

        has_next_page = len(threads) > pagination.first
        if has_next_page:
            threads = threads[:-1]

        thread_dicts = []
        for thread in threads:
            thread_dict = ThreadDict(
                id=str(thread["id"]),
                createdAt=thread["updatedAt"].isoformat(),
                name=thread["name"],
                userId=str(thread["userId"]) if thread["userId"] else None,
                userIdentifier=thread["user_identifier"],
                metadata=json.loads(thread["metadata"]),
                steps=[],
                elements=[],
                tags=[],
            )
            thread_dicts.append(thread_dict)

        return PaginatedResponse(
            pageInfo=PageInfo(
                hasNextPage=has_next_page,
                startCursor=thread_dicts[0]["id"] if thread_dicts else None,
                endCursor=thread_dicts[-1]["id"] if thread_dicts else None,
            ),
            data=thread_dicts,
        )

    async def get_thread(self, thread_id: str) -> Optional[ThreadDict]:
        query = """
        SELECT t.*, u.identifier as user_identifier
        FROM "Thread" t
        LEFT JOIN "User" u ON t."userId" = u.id
        WHERE t.id = $1 AND t."deletedAt" IS NULL
        """
        results = await self.execute_query(query, {"thread_id": thread_id})

        if not results:
            return None

        thread = results[0]

        # Get steps and related feedback
        steps_query = """
        SELECT  s.*,
                f.id feedback_id,
                f.value feedback_value,
                f."comment" feedback_comment
        FROM "Step" s left join "Feedback" f on s.id = f."stepId"
        WHERE s."threadId" = $1
        ORDER BY "startTime"
        """
        steps_results = await self.execute_query(steps_query, {"thread_id": thread_id})

        # Get elements
        elements_query = """
        SELECT * FROM "Element"
        WHERE "threadId" = $1
        """
        elements_results = await self.execute_query(
            elements_query, {"thread_id": thread_id}
        )

        if self.storage_client is not None:
            for elem in elements_results:
                if not elem["url"] and elem["objectKey"]:
                    try:
                        elem["url"] = await self.storage_client.get_read_url(
                            object_key=elem["objectKey"],
                        )
                    except Exception as e:
                        logger.warning(
                            "Failed to get read URL for element '%s': %s",
                            elem.get("id", "unknown"),
                            e,
                        )

        return ThreadDict(
            id=str(thread["id"]),
            createdAt=thread["createdAt"].isoformat(),
            name=thread["name"],
            userId=str(thread["userId"]) if thread["userId"] else None,
            userIdentifier=thread["user_identifier"],
            metadata=json.loads(thread["metadata"]),
            steps=[self._convert_step_row_to_dict(step) for step in steps_results],
            elements=[
                self._convert_element_row_to_dict(elem) for elem in elements_results
            ],
            tags=[],
        )

    async def update_thread(
        self,
        thread_id: str,
        name: Optional[str] = None,
        user_id: Optional[str] = None,
        metadata: Optional[Dict] = None,
        tags: Optional[List[str]] = None,
    ):
        if self.show_logger:
            logger.info(f"asyncpg: update_thread, thread_id={thread_id}")

        has_updates = (
            metadata is not None
            or name is not None
            or user_id is not None
            or tags is not None
        )

        if metadata is None:
            metadata = {}

        thread_name = truncate(
            name
            if name is not None
            else (metadata.get("name") if metadata and "name" in metadata else None)
        )

        existing = await self.execute_query(
            'SELECT "metadata" FROM "Thread" WHERE id = $1',
            {"thread_id": thread_id},
        )

        thread_exists = isinstance(existing, list) and existing
        if thread_exists and not has_updates:
            return

        base = {}
        if thread_exists:
            raw = existing[0].get("metadata") or {}
            if isinstance(raw, str):
                try:
                    base = json.loads(raw)
                except json.JSONDecodeError:
                    base = {}
            elif isinstance(raw, dict):
                base = raw
        to_delete = {k for k, v in metadata.items() if v is None}
        incoming = {k: v for k, v in metadata.items() if v is not None}
        base = {k: v for k, v in base.items() if k not in to_delete}
        metadata = {**base, **incoming}

        data = {
            "id": thread_id,
            "name": thread_name,
            "userId": user_id,
            "tags": tags,
            "metadata": json.dumps(metadata),
            "updatedAt": datetime.now(),
        }

        # Remove None values
        data = {k: v for k, v in data.items() if v is not None}

        # Build the query dynamically based on available fields
        columns = [f'"{k}"' for k in data.keys()]
        placeholders = [f"${i + 1}" for i in range(len(data))]
        values = list(data.values())

        update_sets = [f'"{k}" = EXCLUDED."{k}"' for k in data.keys() if k != "id"]

        if update_sets:
            query = f"""
                INSERT INTO "Thread" ({", ".join(columns)})
                VALUES ({", ".join(placeholders)})
                ON CONFLICT (id) DO UPDATE
                SET {", ".join(update_sets)};
            """
        else:
            query = f"""
                INSERT INTO "Thread" ({", ".join(columns)})
                VALUES ({", ".join(placeholders)})
                ON CONFLICT (id) DO NOTHING
            """

        await self.execute_query(query, {str(i + 1): v for i, v in enumerate(values)})

    async def get_favorite_steps(self, user_id: str) -> List[StepDict]:
        query = """
                SELECT s.*
                FROM "Step" s
                         JOIN "Thread" t ON s."threadId" = t.id
                WHERE t."userId" = $1
                  AND s.metadata::jsonb->>'favorite' = 'true'
                ORDER BY s."createdAt" DESC \
                """
        results = await self.execute_query(query, {"user_id": user_id})
        return [self._convert_step_row_to_dict(row) for row in results]

    def _extract_feedback_dict_from_step_row(self, row: Dict) -> Optional[FeedbackDict]:
        if row.get("feedback_id", None) is not None:
            return FeedbackDict(
                forId=str(row["id"]),
                id=str(row["feedback_id"]),
                value=row["feedback_value"],
                comment=row["feedback_comment"],
            )
        return None

    def _convert_step_row_to_dict(self, row: Dict) -> StepDict:
        return StepDict(
            id=str(row["id"]),
            threadId=str(row["threadId"]) if row.get("threadId") else "",
            parentId=str(row["parentId"]) if row.get("parentId") else None,
            name=str(row.get("name")),
            type=row["type"],
            input=row.get("input", {}),
            output=row.get("output", {}),
            metadata=json.loads(row.get("metadata", "{}")),
            createdAt=row["createdAt"].isoformat() if row.get("createdAt") else None,
            start=row["startTime"].isoformat() if row.get("startTime") else None,
            showInput=row.get("showInput"),
            isError=row.get("isError"),
            end=row["endTime"].isoformat() if row.get("endTime") else None,
            feedback=self._extract_feedback_dict_from_step_row(row),
        )

    def _convert_element_row_to_dict(self, row: Dict) -> ElementDict:
        metadata = json.loads(row.get("metadata", "{}"))
        return ElementDict(
            id=str(row["id"]),
            threadId=str(row["threadId"]) if row.get("threadId") else None,
            type=metadata.get("type", "file"),
            url=row["url"],
            name=row["name"],
            mime=row["mime"],
            objectKey=row["objectKey"],
            forId=str(row["stepId"]),
            chainlitKey=row.get("chainlitKey"),
            display=row["display"],
            size=row["size"],
            language=row["language"],
            page=row["page"],
            autoPlay=row.get("autoPlay"),
            playerConfig=row.get("playerConfig"),
            props=json.loads(row.get("props") or "{}"),
        )

    async def build_debug_url(self) -> str:
        return ""

    async def cleanup(self):
        """Close the connection pool, terminating it if it does not close in time."""
        # Detach before awaiting so a pool opened meanwhile is not discarded
        # and a concurrent cleanup() does not close the same pool twice.
        pool, self.pool = self.pool, None
        if pool is None:
            return
        logger.debug("Cleaning up connection pool")
        try:
            await asyncio.wait_for(pool.close(), POOL_CLOSE_TIMEOUT)
        except Exception as e:  # includes TimeoutError; CancelledError propagates
            logger.warning(
                f"Database connection pool did not close cleanly ({e!r}); "
                "terminating it"
            )
            try:
                pool.terminate()
            except Exception:
                logger.exception("Failed to terminate database connection pool")

    async def close(self) -> None:
        try:
            if self.storage_client:
                await self.storage_client.close()
        finally:
            await self.cleanup()


def truncate(text: Optional[str], max_length: int = 255) -> Optional[str]:
    return None if text is None else text[:max_length]
