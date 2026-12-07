"""Verify one real search, its exported telemetry and the API's memory cap."""

import asyncio
import json
import os
import sys
from time import time_ns

import httpx

from scripts.check_stack import docker

STAGES = {
    "search",
    "search.parse",
    "search.embed",
    "search.words",
    "search.vectors",
    "search.fuse",
    "search.load",
}


async def main() -> None:
    api_port = int(os.environ.get("NEWS_API_PORT", "8000"))
    grafana_port = int(os.environ.get("NEWS_GRAFANA_PORT", "3000"))
    api = (await docker("compose", "ps", "-q", "api")).strip()
    worker = (await docker("compose", "ps", "-q", "worker")).strip()
    api_state, worker_state = json.loads(await docker("inspect", api, worker))
    if api_state["Image"] != worker_state["Image"]:
        raise RuntimeError("API and worker must run the same image")
    cap = api_state["HostConfig"]["Memory"]
    if not 0 < cap <= 512 * 1024**2:
        raise RuntimeError("API memory cap must be at most 512 MiB")

    started = time_ns()
    async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
        response = await client.get(
            f"http://127.0.0.1:{api_port}/search", params={"q": "Europa Clipper"}
        )
        response.raise_for_status()
        hits = response.json()
        if (
            len(hits) != 10
            or any(
                set(hit) != {"title", "url", "first_seen_at"}
                or not hit["url"].startswith("http://fixtures:8000/")
                for hit in hits
            )
            or len({hit["url"] for hit in hits}) != 10
        ):
            raise RuntimeError("Search returned unexpected fixture articles")

        grafana = f"http://127.0.0.1:{grafana_port}/api/datasources/proxy/uid/news-"
        peak = 0
        async with asyncio.timeout(90):
            while True:
                memory = await docker("exec", api, "cat", "/sys/fs/cgroup/memory.stat")
                peak = max(
                    peak,
                    int(dict(line.split() for line in memory.splitlines())["anon"]),
                )
                traces = await client.get(
                    grafana + "traces/api/search",
                    params={
                        "q": '{ resource.service.name = "news-api" && name = "search" }',
                    },
                )
                traces.raise_for_status()
                for trace in traces.json()["traces"]:
                    if int(trace["startTimeUnixNano"]) < started:
                        continue
                    payload = await client.get(
                        grafana + "traces/api/traces/" + trace["traceID"]
                    )
                    payload.raise_for_status()
                    batches = payload.json()["batches"]
                    spans = {
                        span["name"]
                        for batch in batches
                        for scope in batch["scopeSpans"]
                        for span in scope["spans"]
                    }
                    if not spans >= STAGES:
                        continue
                    instance = next(
                        attribute["value"]["stringValue"]
                        for batch in batches
                        for attribute in batch["resource"]["attributes"]
                        if attribute["key"] == "service.instance.id"
                    )
                    metrics = await client.get(
                        grafana + "metrics/api/v1/query",
                        params={
                            "query": 'sum(news_search_duration_seconds_bucket{le="0.2",outcome="ok",service_instance_id='
                            + json.dumps(instance)
                            + "})"
                        },
                    )
                    metrics.raise_for_status()
                    if metrics.json()["data"]["result"]:
                        if not 0 < peak <= cap:
                            raise RuntimeError(f"API memory exceeds its budget: {peak}")
                        sys.stdout.write(
                            f"Search returned {len(hits)} articles, exported all stages and duration, and used {peak} bytes of anonymous memory.\n"
                        )
                        return
                await asyncio.sleep(0.5)


if __name__ == "__main__":
    asyncio.run(main())
