import os
import socket
from collections.abc import Callable
from ipaddress import ip_address

import pytest


def _require_local(address: object) -> None:
    host = address[0] if isinstance(address, tuple) and address else address
    if isinstance(host, bytes):
        host = os.fsdecode(host)
    if host is None:  # getaddrinfo uses None when setting up a local listener.
        return
    if isinstance(host, str):
        if host.lower().removesuffix(".") == "localhost":
            return
        try:
            if ip_address(host).is_loopback:
                return
        except ValueError:
            pass
    pytest.fail(f"Tests must use offline fixtures: non-local address {host!r}")


def _guard_lookup(lookup: Callable[..., object]) -> Callable[..., object]:
    def checked(host: object, *args: object, **kwargs: object) -> object:
        _require_local(host)
        return lookup(host, *args, **kwargs)

    return checked


def _guard_socket_call(
    method: Callable[..., object], address_index: int
) -> Callable[..., object]:
    def checked(sock: socket.socket, *args: object) -> object:
        if (
            sock.family in (socket.AF_INET, socket.AF_INET6)
            and args
            and address_index < len(args)
        ):
            _require_local(args[address_index])
        return method(sock, *args)

    return checked


@pytest.fixture(autouse=True)
def block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "getaddrinfo",
        "gethostbyname",
        "gethostbyname_ex",
        "gethostbyaddr",
        "getnameinfo",
    ):
        monkeypatch.setattr(socket, name, _guard_lookup(getattr(socket, name)))
    # sendto's address is last with or without flags. sendmsg's fourth argument is optional.
    for name, index in (
        ("connect", 0),
        ("connect_ex", 0),
        ("sendto", -1),
        ("sendmsg", 3),
    ):
        monkeypatch.setattr(
            socket.socket, name, _guard_socket_call(getattr(socket.socket, name), index)
        )
