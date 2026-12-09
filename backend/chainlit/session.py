import asyncio
import inspect
import json
import mimetypes
import re
import shutil
import uuid
from dataclasses import dataclass, field
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Deque,
    Dict,
    List,
    Literal,
    Optional,
    Union,
)

import aiofiles

from chainlit.logger import logger
from chainlit.types import AskFileSpec, FileReference

# `chainlit.config` and `chainlit.user_session` are imported inside the
# functions that use them: both import `chainlit.context`, which imports this
# module.
if TYPE_CHECKING:
    from mcp import ClientSession

    from chainlit.config import ChainlitConfig
    from chainlit.types import ChatProfile, FileDict
    from chainlit.user import PersistedUser, User

_CLOSE_TIMEOUT = 10.0  # seconds to wait for a background MCP task to finish


async def stop_mcp_task(
    task: asyncio.Task, stop_event: asyncio.Event, name: str
) -> None:
    """Signal an MCP background task to shut down and wait for it.

    Extracted from ``McpSession.close`` so other callers (the ``/mcp``
    connect handler in ``server.py``, for its timeout / blocked-destination
    failure paths) can reuse the same bounded wait-then-cancel behaviour
    instead of an ad-hoc ``await task``. The discriminator for what to do is
    always "is the task done", not "did the wait raise" — cancelling a task
    that is merely slow to close is what actually unsticks a hang: a
    ``CancelledError`` raised inside ``initialize()`` is caught by the
    runner's ``except BaseException`` and its ``finally: await
    exit_stack.aclose()`` tears down the transport (and reaps any stdio
    subprocess) regardless of why the task was still running.
    """
    stop_event.set()
    try:
        await asyncio.wait_for(task, timeout=_CLOSE_TIMEOUT)
    except TimeoutError:
        logger.warning(
            "MCP session %r did not shut down within %.1fs — cancelling",
            name,
            _CLOSE_TIMEOUT,
        )
        task.cancel()
        try:
            await task
        except BaseException:
            pass
    except asyncio.CancelledError:
        pass
    except BaseException:
        logger.debug("Error while closing MCP session %r", name, exc_info=True)


@dataclass
class McpSession:
    """Lifecycle wrapper for a single MCP connection.

    Each MCP connection is run inside its own ``asyncio.Task``.  That task
    creates the ``AsyncExitStack``, enters all context managers (transport,
    ``ClientSession``), calls ``initialize()``, and then blocks on
    ``stop_event.wait()``.  When the event is set the task wakes up and
    closes the exit stack **in the same task** that opened it, avoiding
    the cross-task cancel-scope corruption described in
    https://github.com/Chainlit/chainlit/issues/2182.

    Original solution by @nigiva:
    https://github.com/Chainlit/chainlit/issues/2182#issuecomment-2840283194
    """

    name: str
    client: "ClientSession"
    task: asyncio.Task
    stop_event: asyncio.Event = field(default_factory=asyncio.Event)

    async def close(self) -> None:
        """Signal the background task to shut down and wait for it."""
        await stop_mcp_task(self.task, self.stop_event, self.name)

    # Backward-compatible tuple unpacking.
    # The original Chainlit format is ``(ClientSession, AsyncExitStack)``.
    # Code that does ``client, _ = mcp_sessions[name]`` will get the
    # ``ClientSession`` and a safe sentinel (not the real exit stack,
    # which must only be closed by the owning background task).
    def __iter__(self):
        return iter((self.client, self))


ClientType = Literal["webapp", "copilot", "teams", "slack", "discord"]


class JSONEncoderIgnoreNonSerializable(json.JSONEncoder):
    def default(self, o):
        try:
            return super().default(o)
        except TypeError:
            return None


def clean_metadata(metadata: Dict, max_size: int = 1048576):
    cleaned_metadata = json.loads(
        json.dumps(metadata, cls=JSONEncoderIgnoreNonSerializable, ensure_ascii=False)
    )

    metadata_size = len(json.dumps(cleaned_metadata).encode("utf-8"))
    if metadata_size > max_size:
        # Redact the metadata if it exceeds the maximum size
        cleaned_metadata = {
            "message": f"Metadata size exceeds the limit of {max_size} bytes. Redacted."
        }

    return cleaned_metadata


_SESSION_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,128}")


def is_valid_session_id(session_id: Any) -> bool:
    """Whether the id is safe to use as a single path component."""
    return isinstance(session_id, str) and bool(
        _SESSION_ID_PATTERN.fullmatch(session_id)
    )


class BaseSession:
    """Base object."""

    thread_id_to_resume: Optional[str] = None
    client_type: ClientType
    current_task: Optional[asyncio.Task] = None
    chat_started: bool = False

    def __init__(
        self,
        # Id of the session
        id: str,
        client_type: ClientType,
        # Thread id
        thread_id: Optional[str],
        # Logged-in user information
        user: Optional[Union["User", "PersistedUser"]],
        # Logged-in user token
        token: Optional[str],
        # User specific environment variables. Empty if no user environment variables are required.
        user_env: Optional[Dict[str, str]],
        # WSGI environment variables for the connection request
        environ: Optional[dict[str, Any]] = None,
        # Chat profile selected before the session was created
        chat_profile: Optional[str] = None,
    ):
        if thread_id:
            self.thread_id_to_resume = thread_id
        self.thread_id = thread_id or str(uuid.uuid4())
        self.user = user
        self.client_type = client_type
        self.token = token
        self.has_first_interaction = False
        self.chat_started = False
        self.user_env = user_env or {}
        self.environ = environ or {}
        self.chat_profile = chat_profile

        self.files: Dict[str, FileDict] = {}
        self.files_spec: Dict[str, AskFileSpec] = {}
        # Files uploaded per AskFileMessage, keyed by the ask's step id
        # (`AskFileSpec.step_id`). Enforces `AskFileSpec.max_files`. The
        # key is the step id, not the ask's parent message id, so two
        # asks sent inside the same callback do not share a quota.
        self.spec_file_counts: Dict[str, int] = {}
        # Files uploaded by the user through `POST /project/file` in the
        # current turn, i.e. since the last user message. Counted
        # separately from `files`: files persisted for assistant-generated
        # elements share the `files` store but must not consume the
        # spontaneous-upload quota. The cap is turn-scoped, not
        # session-wide: a session-wide cap is a follow-up, not part of
        # this contract (GHSA-f3f2-5682-4f8p).
        self.spontaneous_file_count: int = 0

        self.id = id

        self.chat_settings: Dict[str, Any] = {}

    def start_new_turn(self) -> None:
        """Mark the start of a new conversation turn.

        Resets the turn-scoped spontaneous-upload count: each turn (one
        user message) may carry at most
        `features.spontaneous_file_upload.max_files` spontaneous uploads.
        Called when a user message is received, before it is processed,
        so files attached to the message just sent were counted against
        the turn that ended, and files attached to the next message
        count against the new one.
        """
        self.spontaneous_file_count = 0

    @property
    def files_dir(self):
        from chainlit.config import FILES_DIRECTORY

        # The id ends up in a path that is removed recursively on delete.
        if not is_valid_session_id(self.id):
            raise ValueError("Invalid session id")

        return FILES_DIRECTORY / self.id

    async def persist_file(
        self,
        name: str,
        mime: str,
        path: Optional[str] = None,
        content: Optional[Union[bytes, str]] = None,
    ) -> FileReference:
        if not path and not content:
            raise ValueError(
                "Either path or content must be provided to persist a file"
            )

        self.files_dir.mkdir(exist_ok=True)

        file_id = str(uuid.uuid4())

        file_path = self.files_dir / file_id

        file_extension = mimetypes.guess_extension(mime)

        if file_extension:
            file_path = file_path.with_suffix(file_extension)

        if path:
            # Copy the file from the given path
            async with (
                aiofiles.open(path, "rb") as src,
                aiofiles.open(file_path, "wb") as dst,
            ):
                await dst.write(await src.read())
        elif content:
            # Write the provided content to the file
            async with aiofiles.open(file_path, "wb") as buffer:
                if isinstance(content, str):
                    content = content.encode("utf-8")
                await buffer.write(content)

        # Get the file size
        file_size = file_path.stat().st_size
        # Store the file content in memory
        self.files[file_id] = {
            "id": file_id,
            "path": file_path,
            "name": name,
            "type": mime,
            "size": file_size,
        }

        return {"id": file_id}

    def to_persistable(self) -> Dict:
        from chainlit.config import get_session_config
        from chainlit.user_session import user_sessions

        user_session = user_sessions.get(self.id) or {}  # type: Dict
        user_session["chat_settings"] = self.chat_settings
        user_session["chat_profile"] = self.chat_profile
        user_session["client_type"] = self.client_type

        # Check config setting for whether to persist user environment variables
        user_session_copy = user_session.copy()
        if not get_session_config(self).project.persist_user_env:
            # Remove user environment variables (API keys) before persisting to database
            user_session_copy["env"] = {}

        metadata = clean_metadata(user_session_copy)
        return metadata


class HTTPSession(BaseSession):
    """Internal HTTP session object. Used to consume Chainlit through API (no websocket)."""

    def __init__(
        self,
        # Id of the session
        id: str,
        client_type: ClientType,
        # Thread id
        thread_id: Optional[str] = None,
        # Logged-in user information
        user: Optional[Union["User", "PersistedUser"]] = None,
        # Logged-in user token
        token: Optional[str] = None,
        user_env: Optional[Dict[str, str]] = None,
        # WSGI environment variables for the connection request
        environ: Optional[dict[str, Any]] = None,
    ):
        super().__init__(
            id=id,
            thread_id=thread_id,
            user=user,
            token=token,
            client_type=client_type,
            user_env=user_env,
            environ=environ,
        )

    async def delete(self):
        """Delete the session."""
        if self.files_dir.is_dir():
            shutil.rmtree(self.files_dir)


ThreadQueue = Deque[tuple[Callable, object, tuple, Dict]]


def parse_accept_language(environ: Optional[dict[str, Any]]) -> str:
    """Return the primary language tag of the request's Accept-Language header."""
    match = (
        re.match(r"^\s*([a-zA-Z0-9-]+)", environ.get("HTTP_ACCEPT_LANGUAGE", "en-US"))
        if environ
        else None
    )
    return match.group(1) if match else "en-US"


def select_chat_profile(
    profiles: Optional[List["ChatProfile"]], name: Optional[str]
) -> Optional["ChatProfile"]:
    """Return the profile called `name`, else the one the UI would pick.

    The client names its chat profile, so a missing or unknown name must not
    escape the profiles' `config_overrides`. It falls back the way the
    frontend does (`frontend/src/App.tsx`): the `default` profile, else the
    first one.
    """
    if not profiles:
        return None
    for profile in profiles:
        if profile.name == name:
            return profile
    return next((p for p in profiles if p.default), profiles[0])


async def _call_set_chat_profiles(callback: Callable, user, language: str):
    """Call the app's `set_chat_profiles` callback as `/project/settings`
    does. `@cl.set_chat_profiles` registers it with `reraise=True`, so a
    failure raises, however the app wraps or schedules it, instead of
    looking like an app without profiles."""
    result = callback(user, language)
    if inspect.isawaitable(result):
        result = await result
    return result


async def resolve_session_config(
    user: Optional[Union["User", "PersistedUser"]],
    language: str,
    chat_profile: Optional[str],
) -> "ChainlitConfig":
    """Return the config a session runs with: the global config, with the
    selected chat profile's `config_overrides` applied.

    `/project/settings` applies the same overrides to what the UI shows, so
    the backend must enforce them too (CVE-2026-110699).

    Requested versus effective profile: when `chat_profile` is missing or
    not one the app offers, `select_chat_profile` falls back to the default
    profile (else the first), and that profile's overrides decide the
    config. Only the config follows the fallback. The session keeps the
    requested value: `session.chat_profile` and
    `cl.user_session.get("chat_profile")` still say `None` or the unknown
    name, and the fallback profile's name is never written to the thread
    metadata in its place.

    Without applicable overrides the result is the global config itself.
    With overrides it is a copy that shares the callbacks object
    (`config.code`) current at resolution: callbacks registered on that
    object later are visible to the session, but `reload_config()` assigns
    a new `config.code`, which a copy made before the reload does not pick
    up.

    Fails closed: if `set_chat_profiles` raises, or the overrides don't
    validate, this raises instead of returning the global config, so the
    session can't run without its profile's restrictions. Clients can
    influence the callback's input (the language comes from the
    Accept-Language header), so a failure is not just a transient error.
    """
    from chainlit.config import config as global_config

    if not global_config.code.set_chat_profiles:
        return global_config

    # Same arguments as `/project/settings`, so both see the same profiles.
    profiles = await _call_set_chat_profiles(
        global_config.code.set_chat_profiles,
        user,
        global_config.ui.language or language,
    )
    return global_config.for_profile(select_chat_profile(profiles, chat_profile))


class WebsocketSession(BaseSession):
    """Internal web socket session object.

    A socket id is an ephemeral id that can't be used as a session id
    (as it is for instance regenerated after each reconnection).

    The Session object store an internal mapping between socket id and
    a server generated session id, allowing to persists session
    between socket reconnection but also retrieving a session by
    socket id for convenience.
    """

    to_clear: bool = False

    mcp_sessions: dict[str, McpSession]

    def __init__(
        self,
        # Id from the session cookie
        id: str,
        # Associated socket id
        socket_id: str,
        # Function to emit to the client
        emit: Callable[[str, Any], None],
        # Function to emit to the client and wait for a response
        emit_call: Callable[[Literal["ask", "call_fn"], Any, Optional[int]], Any],
        # User specific environment variables. Empty if no user environment variables are required.
        user_env: Dict[str, str],
        client_type: ClientType,
        # WSGI environment variables for the connection request
        environ: Optional[dict[str, Any]] = None,
        # Thread id
        thread_id: Optional[str] = None,
        # Logged-in user information
        user: Optional[Union["User", "PersistedUser"]] = None,
        # Logged-in user token
        token: Optional[str] = None,
        # Chat profile selected before the session was created
        chat_profile: Optional[str] = None,
        # Effective config for this session, with the chat profile's
        # `config_overrides` applied (see `resolve_session_config`)
        config: Optional["ChainlitConfig"] = None,
    ):
        super().__init__(
            id=id,
            thread_id=thread_id,
            user=user,
            token=token,
            user_env=user_env,
            client_type=client_type,
            chat_profile=chat_profile,
            environ=environ,
        )

        self.socket_id = socket_id
        self.emit_call = emit_call
        self.emit = emit

        self.restored = False

        self.thread_queues: Dict[str, ThreadQueue] = {}
        self.mcp_sessions = {}

        self.language = parse_accept_language(environ)

        # The socket `connect` handler resolves the chat profile's config
        # (see `resolve_session_config`) before the session is registered, so
        # no request can see the session with the wrong config. A session
        # constructed without one runs on the global config.
        if config is None:
            from chainlit.config import config as global_config

            config = global_config
        self.config: ChainlitConfig = config

        ws_sessions_id[self.id] = self
        ws_sessions_sid[socket_id] = self

    def get_config(self) -> "ChainlitConfig":
        """Return the config in effect for this session: the one resolved
        for its chat profile at connect or resume, else the global config.

        Read it through `chainlit.config.get_session_config`, which also
        covers sessions without a config and code outside a session.
        """
        from chainlit.config import config as global_config

        return getattr(self, "config", None) or global_config

    def restore(self, new_socket_id: str):
        """Associate a new socket id to the session."""
        ws_sessions_sid.pop(self.socket_id, None)
        ws_sessions_sid[new_socket_id] = self
        self.socket_id = new_socket_id
        self.restored = True

    def swap_mcp_session(
        self, name: str, new_session: McpSession
    ) -> Optional[McpSession]:
        """Atomically replace the MCP session stored under ``name`` and
        return whichever session was displaced (``None`` if there wasn't
        one).

        This is a plain, ``await``-free dict pop-then-insert. That's the
        point: asyncio only ever switches between coroutines at an ``await``
        (or task-boundary) point, so a synchronous block like this one can
        never be interleaved with another coroutine's synchronous block --
        it's atomic for free, no ``asyncio.Lock`` required.

        This closes a race between two concurrent ``POST /mcp`` reconnects
        for the same name: previously the connect handler did a separate
        "check if present" / "pop" / (``await`` on ``on_mcp_disconnect`` and
        ``close()``) / "store" sequence, with real ``await`` points sitting
        between the check and the store. A second concurrent reconnect could
        see the name already popped (skip eviction) and then have its own
        freshly stored session silently overwritten once the first request
        resumed and stored unconditionally -- orphaning the second session's
        background task (a live stdio subprocess or open HTTP/SSE client)
        forever, since it was never reachable from ``mcp_sessions`` again.

        Callers are still responsible for tearing down the returned session
        (``on_mcp_disconnect`` callback + ``close()``/``stop_mcp_task``) --
        this method only makes the dict swap itself race-free.
        """
        old = self.mcp_sessions.pop(name, None)
        self.mcp_sessions[name] = new_session
        return old

    async def delete(self):
        """Delete the session."""
        if self.files_dir.is_dir():
            shutil.rmtree(self.files_dir)
        ws_sessions_sid.pop(self.socket_id, None)
        ws_sessions_id.pop(self.id, None)

        for mcp_session in list(self.mcp_sessions.values()):
            try:
                await mcp_session.close()
            except Exception:
                logger.debug(
                    "Error closing MCP session %r during session delete",
                    mcp_session.name,
                    exc_info=True,
                )
        self.mcp_sessions.clear()

    async def flush_method_queue(self):
        for method_name, queue in self.thread_queues.items():
            while queue:
                method, self, args, kwargs = queue.popleft()
                try:
                    await method(self, *args, **kwargs)
                except Exception as e:
                    logger.error(f"Error while flushing {method_name}: {e}")

    @classmethod
    def get(cls, socket_id: str):
        """Get session by socket id."""
        return ws_sessions_sid.get(socket_id)

    @classmethod
    def get_by_id(cls, session_id: str):
        """Get session by session id."""
        return ws_sessions_id.get(session_id)

    @classmethod
    def require(cls, socket_id: str):
        """Throws an exception if the session is not found."""
        if session := cls.get(socket_id):
            return session
        raise ValueError("Session not found")


ws_sessions_sid: Dict[str, WebsocketSession] = {}
ws_sessions_id: Dict[str, WebsocketSession] = {}
