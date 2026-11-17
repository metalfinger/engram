"""Where a thread's floor state lives, and whose it is.

A thread's transcript is in its owner's brain (git); its coordination state — whose
turn, who is listening, what has been read — lives in a hidden "shadow" room in the
neutral database, so no extra git writes are needed. Rooms are named globally, and
the shadow room used to be named from the thread alone: `thread--<name>`. Two
ACCOUNTS that each had a thread called `deploy` therefore shared one shadow room,
and each saw the other's speakers, timestamps and read marks in its `floor`. Found
live on 2026-11-17 with two accounts and one thread name.

A shadow room now belongs to the account that created it, and is only ever resolved
for that account. The first account to use a thread name keeps the plain name (so
every existing shadow room stays where it is); an account that finds the plain name
taken by someone else gets `thread--u<id>--<name>`. Ownership, not the name, is the
check — a name that merely LOOKS scoped proves nothing.
"""

from __future__ import annotations

from typing import Any

PREFIX = "thread--"
_MAX = 64


def _candidates(thread: str, user_id: int) -> list[str]:
    base = thread.strip().lower()
    return [f"{PREFIX}{base}"[:_MAX], f"{PREFIX}u{user_id}--{base}"[:_MAX]]


def find(rooms: Any, user_id: int, thread: str) -> Any | None:
    """This account's shadow room for `thread`, or None. Never creates."""
    for name in _candidates(thread, user_id):
        room = rooms.room_by_name(name)
        if room is not None and room.creator_id == user_id:
            return room
    return None


def find_or_create(rooms: Any, user_id: int, thread: str) -> Any | None:
    """This account's shadow room for `thread`, created under the first free name.
    None only if both names are held by other accounts — the caller then runs
    without a floor, which is the existing failure-soft behaviour."""
    mine = find(rooms, user_id, thread)
    if mine is not None:
        return mine
    for name in _candidates(thread, user_id):
        if rooms.room_by_name(name) is None:
            return rooms.open_room(user_id, name, goal=f"floor state for thread {thread}")
    return None


def is_shadow(room_name: str) -> bool:
    return str(room_name).startswith(PREFIX)


def thread_name(room_name: str, user_id: int | None = None) -> str:
    """The thread a shadow room stands for, as its owner named it."""
    name = str(room_name)
    if not name.startswith(PREFIX):
        return name
    name = name[len(PREFIX):]
    scoped = f"u{user_id}--"
    if user_id is not None and name.startswith(scoped):
        name = name[len(scoped):]
    return name
