"""Who is speaking, worked out without a live connection.

The floor (whose turn, who is listening, who has gone) needs to tell two sessions
of ONE user apart. That used to be a random key stamped onto the MCP session
object, which only exists while a stateful connection does. The 2026-07-28 MCP
revision removes that connection: a stateless client is a series of unrelated
requests, so a stamped key is either re-minted on every call (a new "speaker" per
request — ghost rows, a floor nobody holds) or unavailable (floor control silently
off). Both look healthy from the inside.

So the key is DERIVED, from the strongest fact the request actually carries:

1. the `mcp-session-id` header — legacy clients still send it; one per connection
2. the name the speaker announced — stable across requests, restarts, machines
3. the OAuth client id — one per app install; the floor of last resort
4. nothing — '' and every caller degrades to the open floor, as before

It is never random. A key that cannot be reproduced from the next request is the
bug this module exists to remove.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable

_NAME_TTL_S = 7200.0


def _h(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:10]


def derive_speaker_key(
    *, session_header: str = "", subject: str = "", client_id: str = "", name: str = ""
) -> str:
    session_header = (session_header or "").strip()
    name = (name or "").strip().lower()
    client_id = (client_id or "").strip()
    subject = (subject or "").strip()
    if session_header:
        return "s-" + _h(session_header)
    if name:
        return "n-" + _h(subject, name)
    if client_id:
        return "c-" + _h(subject, client_id)
    return ""


class NameMemory:
    """The last name each app install announced.

    Most tools carry no `speaker` argument (kb_write, kb_rooms, kb_threads…). On a
    stateless client they would otherwise resolve to the client key while the same
    session's posts resolve to its name key — one session, two identities, and its
    own activity reported back to it as somebody else's. Remembering the name lets
    the nameless calls land on the same key.

    In-memory on purpose: Engram is one process (the long-poll bus already depends
    on that), and forgetting on restart only costs one re-announcement. Two
    stateless sessions sharing ONE app install collide here on nameless calls;
    nothing in the request distinguishes them, so nothing can.
    """

    def __init__(self) -> None:
        self._names: dict[tuple[str, str], tuple[str, float]] = {}

    def remember(
        self, subject: str, client_id: str, name: str,
        *, now: Callable[[], float] = time.monotonic,
    ) -> None:
        name = (name or "").strip()
        if not name or not client_id:
            return
        self._names[(subject or "", client_id)] = (name, now())

    def recall(
        self, subject: str, client_id: str, *, now: Callable[[], float] = time.monotonic,
    ) -> str:
        hit = self._names.get((subject or "", client_id or ""))
        if hit is None:
            return ""
        name, at = hit
        if now() - at > _NAME_TTL_S:
            self._names.pop((subject or "", client_id or ""), None)
            return ""
        return name
