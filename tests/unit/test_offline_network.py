import asyncio
import socket

import pytest


def test_asyncio_can_run_with_offline_fixtures() -> None:
    with asyncio.Runner() as runner:
        assert runner.run(asyncio.sleep(0, result="ready")) == "ready"


def test_loopback_connection_can_exchange_data() -> None:
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        with socket.create_connection(
            ("localhost", server.getsockname()[1]), timeout=2
        ) as client:
            peer, _ = server.accept()
            with peer:
                client.sendall(b"x")
                assert peer.recv(1) == b"x"


@pytest.mark.parametrize("method", ["connect", "connect_ex", "sendto", "sendmsg"])
@pytest.mark.parametrize(
    ("family", "host"),
    [(socket.AF_INET, "192.0.2.1"), (socket.AF_INET6, "2001:db8::1")],
    ids=["ipv4", "ipv6"],
)
def test_nonlocal_destination_is_blocked(
    method: str, family: socket.AddressFamily, host: str
) -> None:
    # A closed socket keeps this check offline even if the guard regresses.
    sock = socket.socket(family, socket.SOCK_DGRAM)
    sock.close()
    address = (host, 443)
    with pytest.raises(pytest.fail.Exception, match="offline"):
        if method == "sendto":
            sock.sendto(b"x", address)
        elif method == "sendmsg":
            sock.sendmsg([b"x"], [], 0, address)
        else:
            getattr(sock, method)(address)


def test_nonlocal_lookup_is_blocked() -> None:
    # AI_NUMERICHOST keeps the control case from issuing a DNS query.
    with pytest.raises(pytest.fail.Exception, match="offline"):
        socket.getaddrinfo(host="news.example", port=443, flags=socket.AI_NUMERICHOST)
