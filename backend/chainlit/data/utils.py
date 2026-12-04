import functools
import inspect
from collections import deque
from typing import TYPE_CHECKING, Literal, Optional, Union

from chainlit.context import context
from chainlit.file_serving import downgrade_if_undeclared, storage_object_headers
from chainlit.logger import logger
from chainlit.session import WebsocketSession

if TYPE_CHECKING:
    from chainlit.data.storage_clients.base import BaseStorageClient


def queue_until_user_message():
    def decorator(method):
        @functools.wraps(method)
        async def wrapper(self, *args, **kwargs):
            if (
                isinstance(context.session, WebsocketSession)
                and not context.session.has_first_interaction
            ):
                # Queue the method invocation waiting for the first user message
                queues = context.session.thread_queues
                method_name = method.__name__
                if method_name not in queues:
                    queues[method_name] = deque()
                queues[method_name].append((method, self, args, kwargs))

            else:
                # Otherwise, Execute the method immediately
                return await method(self, *args, **kwargs)

        return wrapper

    return decorator


def _accepts_content_disposition(upload_file, var_keyword_counts: bool) -> bool:
    """Whether `upload_file` takes `content_disposition` by keyword: a
    parameter of that name, or (if `var_keyword_counts`) a `**kwargs`.

    This only decides whether the keyword can be *passed* without a
    TypeError; it does not mean the client reliably *persists* it (a
    `**kwargs` client may silently ignore keywords it doesn't recognize).
    For that, see `chainlit.file_serving.declares_content_disposition`, used
    below to decide whether a script-capable type needs a safer fallback
    type instead.
    """
    try:
        params = inspect.signature(upload_file).parameters.values()
    except (TypeError, ValueError):
        return var_keyword_counts
    return any(
        (var_keyword_counts and p.kind is inspect.Parameter.VAR_KEYWORD)
        or (
            p.name == "content_disposition"
            and p.kind
            in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        )
        for p in params
    )


async def upload_element_file(
    storage: "BaseStorageClient",
    object_key: str,
    data: Union[bytes, str],
    mime: Optional[str],
    filename: Optional[str],
    safe_disposition: Optional[Literal["inline", "attachment"]] = None,
    always_passed_disposition: bool = False,
):
    """Upload an element's bytes with the serving policy of `/project/file`
    (CVE-2026-110699): see `storage_object_headers`.

    `always_passed_disposition` is for a data layer that has always passed
    `content_disposition` to the storage client (the Chainlit data layer):
    a client that takes `**kwargs` gets it, as before. Otherwise only a
    client that declares the parameter gets it, so a client that worked
    without it keeps working.

    Either way, a client that doesn't *declare* `content_disposition` by
    name can't be relied on to persist it: a `**kwargs` client may accept
    the keyword and still silently drop it (it's still given the keyword,
    for the data layers that always passed it, in case it does use it).
    Active documents already get an opaque type regardless; SVG is the
    other script-capable type that would otherwise keep its own type
    (`<img>` needs it), so an undeclared client gets it as
    `application/octet-stream` instead. Other types keep theirs: the
    frontend parses `application/json` responses (Plotly and dataframe
    elements).
    """
    stored_mime, disposition = storage_object_headers(mime, filename, safe_disposition)
    if disposition is None:
        return await storage.upload_file(
            object_key=object_key, data=data, mime=stored_mime, overwrite=True
        )
    stored_mime, downgraded = downgrade_if_undeclared(stored_mime, storage.upload_file)
    if downgraded:
        logger.warning(
            "%s.upload_file does not declare a content_disposition parameter; "
            "storing %r as application/octet-stream. Declare a "
            "content_disposition parameter in upload_file (and persist it) "
            "to keep SVG previews.",
            type(storage).__name__,
            filename,
        )
    if _accepts_content_disposition(
        storage.upload_file, var_keyword_counts=always_passed_disposition
    ):
        return await storage.upload_file(
            object_key=object_key,
            data=data,
            mime=stored_mime,
            overwrite=True,
            content_disposition=disposition,
        )
    return await storage.upload_file(
        object_key=object_key, data=data, mime=stored_mime, overwrite=True
    )
