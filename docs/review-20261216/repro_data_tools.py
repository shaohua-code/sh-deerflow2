"""Offline observations for DATA-01/03/04 and SYS-01/02/03.

Run from the repository root with the backend Python environment. Uses the
product source, synthetic lists, temporary SQLite and a fake MCP client. No
Gateway, provider, real user files, or production settings are needed.
Outputs observations, not expectations. Compare to 09-验证记录.md.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def main():
    os.environ["DEER_FLOW_CONFIG_PATH"] = str(ROOT / "config.example.yaml")
    os.environ["DEER_FLOW_EXTENSIONS_CONFIG_PATH"] = str(
        ROOT / "extensions_config.example.json"
    )
    sys.path[:0] = [
        str(ROOT / part)
        for part in (
            "product/backend-extension",
            "backend/packages/harness",
            "backend/packages/extension-api",
            "backend",
        )
    ]
    import asyncio
    import runpy
    import tempfile
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock, patch

    import flow_desk_product_extension.settings as mod
    from deerflow.agents.memory.backends.deermem.deermem.core.queue import (
        MemoryUpdateQueue,
    )
    from deerflow.config.extensions_config import ExtensionsConfig
    from deerflow.mcp import cache
    from deerflow_extension_api import ExtensionRuntimeDeps, OwnerThreadPage
    from flow_desk_product_extension.jobs import DataJobWorker
    from flow_desk_product_extension.settings import ProductSettingsStore
    from langchain_core.tools import StructuredTool
    from pydantic import BaseModel
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    class FakeThreads:
        def __init__(self):
            self.items = ["A", "B"]
            self.seen = []

        async def list_threads(self, *, user_id, limit, offset):
            return OwnerThreadPage(
                threads=tuple(
                    {"thread_id": i} for i in self.items[offset : offset + limit]
                ),
                has_more=False,
                next_offset=None,
            )

        async def delete_thread(self, *, user_id, thread_id):
            self.seen.append(thread_id)
            if thread_id == "B" and self.seen.count("B") == 1:
                raise OSError("transient test failure")
            self.items.remove(thread_id)
            return "deleted"

    async def check(base):
        db = create_async_engine(
            f"sqlite+aiosqlite:///{base / 'review.sqlite'}", poolclass=NullPool
        )
        store = ProductSettingsStore()
        data = FakeThreads()
        worker = DataJobWorker(
            store,
            base / "out",
            owner_data_reader=data,
            owner_data_deleter=data,
            worker_id="test",
        )
        try:
            await store.start(
                ExtensionRuntimeDeps(
                    session_factory=async_sessionmaker(db, expire_on_commit=False)
                )
            )
            j = await store.create_data_job(
                owner_user_id="demo",
                kind="deletion",
                scope=["threads"],
                idempotency_key="demo-test-001",
            )
            with patch("flow_desk_product_extension.jobs.logger.exception"):
                await worker.run_once()
            job = await store.get_data_job("demo", j["job_id"])
            print("first", job["status"], data.seen, data.items)
            data.items.append("C")

            class Clock(datetime):
                @classmethod
                def now(cls, tz=None):
                    return datetime.now(tz) + timedelta(seconds=36)

            with patch("flow_desk_product_extension.settings.datetime", Clock):
                await worker.run_once()
            job = await store.get_data_job("demo", j["job_id"])
            print("second", job["status"], data.seen, data.items, job["result"])
            t = datetime.now(UTC) + timedelta(minutes=3)
            job2 = await store.create_data_job(
                owner_user_id="demo2",
                kind="deletion",
                scope=["threads"],
                idempotency_key="demo-test-002",
                max_attempts=1,
                now=t,
            )
            await store.claim_data_job(worker_id="w1", lease_seconds=5, now=t)
            await store.claim_data_job(
                worker_id="w2", lease_seconds=5, now=t + timedelta(seconds=6)
            )
            final = await store.get_data_job("demo2", job2["job_id"])
            print("terminal", final["status"], final.get("error_code"))
            print(
                "audit all",
                [
                    x["action"]
                    for x in await store.list_audit_events(limit=20, offset=0)
                ],
            )
        finally:
            await store.stop()
            await db.dispose()

    def probe_jobs():
        with tempfile.TemporaryDirectory() as td:
            asyncio.run(check(Path(td)))

    base = runpy.run_path(
        str(ROOT / "product/backend-extension/tests/test_file_catalog.py")
    )

    class Reader(base["MutableFileReader"]):
        def __init__(self):
            super().__init__(
                [
                    base["_entry"]("upload:a", "Alpha.pdf"),
                    base["_entry"]("upload:b", "Beta.pdf"),
                ]
            )
            self.read = asyncio.Event()
            self.resume = asyncio.Event()

        async def list_files(self, **kwargs):
            page = await super().list_files(**kwargs)
            if self.calls == 2:
                self.read.set()
                await self.resume.wait()
            return page

    async def probe_catalog():
        db = create_async_engine("sqlite+aiosqlite://")
        reader = Reader()
        store = mod.ProductSettingsStore()

        async def page():
            return await store.list_owner_files("user-a", limit=5, offset=0)

        try:
            await store.start(
                ExtensionRuntimeDeps(
                    session_factory=async_sessionmaker(db, expire_on_commit=False),
                    owner_data_reader=reader,
                )
            )
            await page()
            with (
                patch.object(mod, "_FILE_CATALOG_TTL", timedelta(0)),
                patch.object(mod, "_FILE_CATALOG_REFRESH_INTERVAL", timedelta(0)),
            ):
                await page()
                await asyncio.wait_for(reader.read.wait(), timeout=3)
            reader.entries = reader.entries[1:]
            ok = await store.invalidate_owner_file_catalog_entry("user-a", "upload:a")
            print("invalidated", ok, [f.name for f in (await page()).files])
            reader.resume.set()
            await store.wait_for_file_catalog_refreshes()
            final = await page()
            print(
                "after old refresh",
                [f.name for f in final.files],
                "stale=",
                final.catalog_stale,
                "actual",
                [f.name for f in reader.entries],
                "scans",
                reader.calls,
            )
        finally:
            reader.resume.set()
            await store.wait_for_file_catalog_refreshes()
            await store.stop()
            await db.dispose()

    Q = "deerflow.agents.memory.backends.deermem.deermem.core.queue"

    def probe_memory():
        updater = MagicMock()
        with patch(Q + ".threading.Timer") as T:
            q = MemoryUpdateQueue(
                SimpleNamespace(debounce_seconds=10, queue_max_depth=50), updater
            )
            q.add_nowait("a", ["before1"], user_id="u1")
            q.add_nowait("a", ["before2"], user_id="u1")
            q.add("b", ["later"], user_id="u2")
            print(
                "memory scheduled delays",
                [t.args[0] for t in T.call_args_list],
                "cancels",
                T.return_value.cancel.call_count,
            )
            print(
                "queue batch before drain",
                [(c.thread_id, c.messages, c.bypass_watermark) for c in q._items],
            )
            q._process_queue(skip_inter_item_delay=True)
            print(
                "extracted",
                [
                    a.kwargs.get("messages")
                    for a in updater.update_memory.call_args_list
                ],
            )

    calls = []

    class Args(BaseModel):
        word: str

    async def search(word: str):
        return word

    class Fake:
        def __init__(self, *a, **kw):
            pass

        async def get_tools(self, *, server_name=None):
            calls.append(server_name)
            if server_name == "s1" and calls.count("s1") == 1:
                raise TimeoutError("simulated timeout")
            return [
                StructuredTool(
                    name=server_name + "_lookup",
                    description="test",
                    args_schema=Args,
                    coroutine=search,
                )
            ]

    cfg = ExtensionsConfig.model_validate(
        {
            "mcpServers": {
                k: {"type": "stdio", "command": "fake", "args": []}
                for k in ("s1", "s2")
            }
        }
    )

    def probe_mcp():
        with (
            patch("deerflow.mcp.tools.ExtensionsConfig.from_file", return_value=cfg),
            patch(
                "deerflow.mcp.tools.build_servers_config",
                return_value={
                    k: {"transport": "stdio", "command": "fake"} for k in ("s1", "s2")
                },
            ),
            patch(
                "deerflow.mcp.tools.get_initial_oauth_headers",
                new_callable=AsyncMock,
                return_value={},
            ),
            patch("deerflow.mcp.tools.build_oauth_tool_interceptor", return_value=None),
            patch("langchain_mcp_adapters.client.MultiServerMCPClient", Fake),
            patch(
                "deerflow.mcp.tools._make_session_pool_tool",
                side_effect=lambda t, *args, **kw: t,
            ),
            patch.object(cache, "_current_config_state", return_value=(None, None)),
        ):
            print(
                "MCP cold",
                [t.name for t in asyncio.run(cache.initialize_mcp_tools())],
                calls,
            )
            print("MCP warm", [t.name for t in cache.get_cached_mcp_tools()], calls)
            cache.reset_mcp_tools_cache()
            print(
                "MCP reset",
                [t.name for t in asyncio.run(cache.initialize_mcp_tools())],
                calls,
            )

    print("DATA-01 and DATA-04")
    probe_jobs()
    print("DATA-03")
    asyncio.run(probe_catalog())
    print("SYS-01 and SYS-02")
    probe_memory()
    print("SYS-03")
    probe_mcp()


if __name__ == "__main__":
    main()
