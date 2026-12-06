import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from scripts import check_stack


@pytest.mark.parametrize("quota", [0, 3_000_000_000])
def test_stack_check_rejects_unlimited_or_excessive_worker_cpu(
    monkeypatch: pytest.MonkeyPatch, quota: int
) -> None:
    async def docker(*arguments: str) -> str:
        if arguments[:2] == ("compose", "ps"):
            return "container"
        if arguments[0] == "inspect":
            return json.dumps(
                [
                    {
                        "Config": {"Env": ["NEWS_FEED_URLS=http://fixtures:8000/feed"]},
                        "HostConfig": {"NanoCpus": quota},
                    }
                ]
            )
        if arguments[0] == "info":
            return "4"
        raise AssertionError("Invalid CPU configuration started verification work")

    def snapshot() -> list[tuple[object, ...]]:
        raise AssertionError("Invalid CPU configuration reached database verification")

    monkeypatch.setattr(check_stack, "docker", docker)
    monkeypatch.setattr(check_stack, "snapshot", snapshot)
    monkeypatch.setattr("sys.argv", ["check_stack.py"])
    with pytest.raises(RuntimeError, match="CPU"):
        asyncio.run(check_stack.main())


@pytest.mark.parametrize(
    ("remove_fails", "creation_fails", "exit_code"),
    [(False, False, 0), (True, False, 0), (False, True, 0), (False, False, 1)],
)
@pytest.mark.parametrize("index_pending", [False, True])
def test_replay_exit_during_sampling_is_safe_and_cleanup_always_restarts_worker(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    remove_fails: bool,
    creation_fails: bool,
    exit_code: int,
    index_pending: bool,
) -> None:
    calls: list[tuple[str, ...]] = []
    requests: list[str] = []
    replay_name = ""
    replay_inspections = 0
    index_reads = 0
    output = tmp_path / "report.json"
    manifest = json.loads(
        (Path(__file__).parents[1] / "fixtures/replay/expected.json").read_text()
    )
    expected: list[tuple[object, ...]] = [
        (
            url.replace("https://replay.test", "http://fixtures:8000"),
            manifest["content_hash"],
            datetime(2026, 12, 6, tzinfo=UTC),
        )
        for url in manifest["urls"]
    ]

    async def docker(*arguments: str) -> str:
        nonlocal replay_name, replay_inspections
        calls.append(arguments)
        if arguments[:2] == ("compose", "ps"):
            return arguments[-1]
        if arguments[0] == "info":
            return "4"
        if arguments[0] == "inspect":
            if arguments[1] == replay_name:
                replay_inspections += 1
                return json.dumps(
                    [
                        {
                            "State": {
                                "Running": replay_inspections <= 2,
                                "ExitCode": exit_code,
                                "OOMKilled": False,
                            }
                        }
                    ]
                )
            return json.dumps(
                [
                    {
                        "Config": {"Env": ["NEWS_FEED_URLS=http://fixtures:8000/feed"]},
                        "HostConfig": {"NanoCpus": 500_000_000, "Memory": 1_000_000},
                        "State": {"Health": {"Status": "healthy"}},
                    }
                ]
            )
        if arguments[:2] == ("compose", "run"):
            if creation_fails:
                raise RuntimeError("injected creation failure")
            replay_name = arguments[arguments.index("--name") + 1]
            return replay_name
        if arguments[0] == "exec":
            if arguments[1] == replay_name and replay_inspections >= 2:
                raise RuntimeError("container is not running")
            return "anon 64\nfile 9000\n"
        if arguments[:2] == ("compose", "exec"):
            return json.dumps({"services": {"database": {"ok": True}}})
        if arguments[0] == "logs":
            if exit_code != 0:
                return "Replay worker timed out on its first case"
            return json.dumps(
                {
                    "logger": "news_search.replay",
                    "message": json.dumps({"cases": [{"trace_id": "a" * 32}]}),
                }
            )
        if arguments[0] == "rm" and remove_fails:
            raise RuntimeError("injected removal failure")
        if arguments[0] == "rm" and creation_fails:
            raise RuntimeError("replay container was never created")
        return ""

    original_client = httpx.AsyncClient

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(200, json={"dashboard": {"title": "News ingestion"}})

    def client(**kwargs: object) -> httpx.AsyncClient:
        return original_client(transport=httpx.MockTransport(respond))

    monkeypatch.setattr(check_stack, "docker", docker)
    monkeypatch.setattr(check_stack, "snapshot", lambda: expected)

    def indexes() -> list[tuple[object, ...]]:
        nonlocal index_reads
        index_reads += 1
        if index_pending and index_reads == 1:
            return []
        return [
            (*row[:2], "00-" + "b" * 32 + "-" + "b" * 16 + "-01") for row in expected
        ]

    monkeypatch.setattr(check_stack, "index_snapshot", indexes)
    monkeypatch.setattr(httpx, "AsyncClient", client)
    monkeypatch.setattr(
        "sys.argv", ["check_stack.py", "--runs", "1", "--output", str(output)]
    )
    if exit_code != 0:
        with pytest.raises(RuntimeError, match="Replay worker timed out") as error:
            asyncio.run(check_stack.main())
        assert '"ExitCode": 1' in str(error.value)
        assert not output.exists()
    elif creation_fails:
        with pytest.raises(RuntimeError, match="injected creation failure"):
            asyncio.run(check_stack.main())
    elif remove_fails:
        with pytest.raises(RuntimeError, match="injected removal failure"):
            asyncio.run(check_stack.main())
    else:
        asyncio.run(check_stack.main())
        assert (
            json.loads(output.read_text())["anonymous_memory_peak_bytes"]["worker"]
            == 64
        )
    assert ("compose", "start", "worker") in calls
    if exit_code != 0:
        assert requests == []
    elif not creation_fails:
        assert sum("/traces/" + "a" * 32 in url for url in requests) == 2
        assert not any("/traces/" + "b" * 32 in url for url in requests)
