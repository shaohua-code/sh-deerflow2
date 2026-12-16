r"""DATA-02 临时 SQLite 取消与重试交错复现。只观察结果，不判定新旧行为。

从仓库根目录使用已安装依赖的后端 Python 运行。
Windows: backend\.venv\Scripts\python.exe -B docs/review-20261216/repro_cancel.py
POSIX: backend/.venv/bin/python -B docs/review-20261216/repro_cancel.py

仅创建虚构用户的导出任务元数据，不启动导出 worker、不调用删除或真实服务。
输出 t 表示模拟时钟的秒数。若失败路径不再先读后写，需重新选择同步点。
"""

import asyncio
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch


def at(seconds: int) -> datetime:
    return datetime(2026, 12, 16, tzinfo=timezone.utc) + timedelta(seconds=seconds)


async def main() -> None:
    sys.dont_write_bytecode = True
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [
        str(root / "product/backend-extension"),
        str(root / "backend/packages/extension-api"),
    ]

    from deerflow_extension_api import ExtensionRuntimeDeps
    from flow_desk_product_extension.settings import (
        DataJobInProgressConflict,
        ProductSettingsStore,
    )
    from sqlalchemy.ext.asyncio import (
        AsyncSession,
        async_sessionmaker,
        create_async_engine,
    )
    from sqlalchemy.pool import NullPool

    print(f"Python {sys.version.split()[0]}, SQLite {sqlite3.sqlite_version}")
    with tempfile.TemporaryDirectory(prefix="flowdesk-data02-") as tmp:
        db = Path(tmp) / "isolated.sqlite"
        engine = create_async_engine(
            f"sqlite+aiosqlite:///{db.as_posix()}", poolclass=NullPool
        )
        store = ProductSettingsStore()
        owner = "demo-a"

        async def submit(key, seconds):
            try:
                job = await store.create_data_job(
                    owner_user_id=owner,
                    kind="export",
                    scope=["threads"],
                    idempotency_key=key,
                    now=at(seconds),
                )
            except DataJobInProgressConflict:
                print(f"t={seconds} {key} DataJobInProgressConflict")
                return None
            print(f"t={seconds} {key} status={job['status']}")
            return job

        async def observe(label, job_id):
            job = await store.get_data_job(owner, job_id)
            print(
                f"{label} status={job['status']} cancel_requested={job['cancel_requested']} error_code={job['error_code']}"
            )

        async def interleave(job_id, token):
            read_done = asyncio.Event()
            resume = asyncio.Event()
            original = AsyncSession.execute

            async def execute(session, statement, *args, **kwargs):
                result = await original(session, statement, *args, **kwargs)
                # 第一个会话已拿到原始结果，第二个会话可以在其更新前提交取消。
                if (
                    asyncio.current_task() is worker
                    and statement.is_select
                    and not read_done.is_set()
                ):
                    fields = statement.selected_columns.keys()
                    if "cancel_requested" in fields:
                        print("t=2 paused after SELECT", ",".join(fields))
                        read_done.set()
                        await asyncio.wait_for(resume.wait(), timeout=12)
                return result

            with patch.object(AsyncSession, "execute", execute):
                worker = asyncio.create_task(
                    store.fail_data_job(
                        job_id=job_id,
                        lease_token=token,
                        error_code="temporary_storage_error",
                        retry_after_seconds=30,
                        now=at(2),
                    )
                )
                ready = asyncio.create_task(read_done.wait())
                try:
                    await asyncio.wait(
                        {ready, worker}, timeout=10, return_when=asyncio.FIRST_COMPLETED
                    )
                    if not read_done.is_set():
                        print("SELECT barrier not reached. Interleaving not tested.")
                        return False
                    cancelled = await asyncio.wait_for(
                        store.request_data_job_cancel(owner, job_id, now=at(3)),
                        timeout=5,
                    )
                    await observe(f"t=3 first cancel returned={cancelled}", job_id)
                finally:
                    resume.set()
                    ready.cancel()
                    await asyncio.gather(ready, return_exceptions=True)
                    print(
                        "worker update returned",
                        await asyncio.wait_for(worker, timeout=10),
                    )
            return True

        try:
            await store.start(
                ExtensionRuntimeDeps(session_factory=async_sessionmaker(engine))
            )
            first = await submit("job-one", 0)
            claim = await store.claim_data_job(
                worker_id="worker1", lease_seconds=60, now=at(1)
            )
            if not first or not claim or first["job_id"] != claim["job_id"]:
                raise RuntimeError("Could not claim the isolated test job")
            job_id = first["job_id"]
            await observe("t=1 claimed", job_id)
            if await interleave(job_id, claim["lease_token"]):
                await observe("after worker", job_id)
                for seconds in (40, 120, 1200):
                    polled = await store.claim_data_job(
                        worker_id="worker2", lease_seconds=60, now=at(seconds)
                    )
                    print(f"t={seconds} claimed={polled is not None}")
                    if polled:
                        break
                await observe("after polling", job_id)
                second = await submit("job-two", 1201)
                cancelled = await store.request_data_job_cancel(
                    owner, job_id, now=at(1202)
                )
                await observe(f"t=1202 second cancel returned={cancelled}", job_id)
                if second is None:
                    await submit("job-two", 1203)
        finally:
            await store.stop()
            await engine.dispose()
    print("Temporary database removed", not db.exists())


if __name__ == "__main__":
    asyncio.run(main())
