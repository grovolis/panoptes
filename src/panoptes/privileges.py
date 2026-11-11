"""Leaving root before anything else happens.

The Compose example starts the container as root with only the SETUID and SETGID capabilities, so
that Panoptes can join whatever group owns the Docker socket on this host and then run as its own
unprivileged user. Nobody has to look up the socket's group id.
"""

import contextlib
import os
from pathlib import Path

from panoptes.errors import StartupError


def drop_privileges(*, uid: int = 10001, gid: int = 10001, socket_path: Path | None) -> None:
    if os.geteuid() != 0:
        return
    groups: list[int] = []
    # With no socket here, the source reports that in its own words once the hub is up.
    if socket_path is not None:
        with contextlib.suppress(OSError):
            groups = [os.stat(socket_path).st_gid]
    try:
        # Groups first and the user last: once the user id changes, the rest is no longer allowed.
        os.setgroups(groups)
        os.setgid(gid)
        os.setuid(uid)
    except OSError as error:
        raise StartupError(
            f"Panoptes started as root and could not switch to uid {uid} ({error.strerror}); "
            f"give the container the SETUID and SETGID capabilities, or start it as uid {uid}."
        ) from None
    try:
        os.setuid(0)
    except OSError:
        regained = False
    else:
        regained = True
    ids = (os.getuid(), os.geteuid(), os.getgid(), os.getegid())
    if regained or ids != (uid, uid, gid, gid) or sorted(os.getgroups()) != sorted(groups):
        raise StartupError(
            f"Panoptes switched from root to uid {uid} but could still act as root, so it refuses "
            "to run."
        )
