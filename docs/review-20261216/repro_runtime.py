"""运行与调度分册的离线诊断，使用 Python 3.12+ 标准库。

从当前检出提取函数，去掉装饰器，用内存替身执行。仅对可信工作区运行。
没有 HTTP、数据库、Redis、模型或生产环境验证。退出码 0 只表示脚本完成。
修复后观察输出变化，正式验收应以分册中建议的行为测试为准。
"""

from __future__ import annotations

import ast
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

GATEWAY = Path(__file__).resolve().parents[2] / "backend" / "app" / "gateway"


def load_functions(source, *names, **dependencies):
    path = GATEWAY / source
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    selected = []
    for node in tree.body:
        if isinstance(node, ast.AsyncFunctionDef) and node.name in names:
            node.decorator_list.clear()
            selected.append(node)
    missing = set(names) - {node.name for node in selected}
    if missing:
        raise RuntimeError(f"Update the diagnostic for {path}: {sorted(missing)}")
    tree.body = selected
    exec(compile(tree, str(path), "exec"), dependencies)
    return SimpleNamespace(**dependencies)


async def inspect_wait():
    """RUN-02：B 运行失败，线程上只有 A 的旧快照。"""
    run = SimpleNamespace(
        run_id="B", task=None, status=SimpleNamespace(value="error"), error="B failed"
    )
    snapshot = SimpleNamespace(
        config={"configurable": {"checkpoint_id": "A"}}, values={"messages": ["A"]}
    )
    deps = dict(
        start_run=AsyncMock(return_value=run),
        get_stream_bridge=lambda request: None,
        get_run_manager=lambda request: None,
        abuild_checkpoint_state_accessor=AsyncMock(
            return_value=(SimpleNamespace(aget=AsyncMock(return_value=snapshot)), {})
        ),
        serialize_channel_values_for_api=lambda values: values,
        _scope_http_run_idempotency_key=lambda *args: None,
        _resolve_thread_id=lambda body: "thread",
        _require_stateless_run_data_scope=AsyncMock(),
    )
    threaded = load_functions("routers/thread_runs.py", "wait_run", **deps)
    stateless = load_functions("routers/runs.py", "stateless_wait", **deps)
    body = SimpleNamespace(assistant_id="lead")
    request = SimpleNamespace()
    return {
        "run": run.run_id,
        "error": run.error,
        "thread_wait": await threaded.wait_run("thread", body, request, None),
        "stateless_wait": await stateless.stateless_wait(body, request),
    }


async def inspect_resume():
    """RUN-04：一次性任务已完成，模拟仓库只应用路由要求的字段。"""
    task = dict(id="t", status="completed", next_run_at=None, schedule_type="once")

    async def pause(*args, **kwargs):
        task["status"] = "paused"
        return "paused"

    async def update(*args, **kwargs):
        task.update(kwargs["updates"])
        return task

    repo = SimpleNamespace(
        get=AsyncMock(return_value=task),
        pause_with_queue_cancellation=pause,
        update=update,
        get_active_run_status=AsyncMock(return_value=None),
    )
    api = load_functions(
        "routers/scheduled_tasks.py",
        "pause_scheduled_task",
        "resume_scheduled_task",
        "_ensure_task_mutable",
        datetime=datetime,
        UTC=UTC,
        get_scheduled_task_repo=lambda request: repo,
        get_optional_user_from_request=AsyncMock(
            return_value=SimpleNamespace(id="owner")
        ),
        _require_scope=AsyncMock(),
        notify_action_audit=AsyncMock(),
    )
    states = [task["status"]]
    await api.pause_scheduled_task("t", SimpleNamespace())
    states.append(task["status"])
    await api.resume_scheduled_task("t", SimpleNamespace())
    states.append(task["status"])
    return {"states": states, "next_run_at": task["next_run_at"]}


async def inspect_missing_end():
    """RUN-06：只模拟 4 个心跳后关闭迭代器，不能据此推断线上等待时长。"""
    heartbeat = object()
    seen = 0

    async def subscribe(*args, **kwargs):
        nonlocal seen
        for _ in range(4):
            seen += 1
            yield heartbeat

    api = load_functions(
        "services.py",
        "wait_for_run_completion",
        "_orphan_recovery_observed_after_heartbeat",
        _terminal_record_stream_missing=AsyncMock(return_value=False),
        END_SENTINEL=object(),
        HEARTBEAT_SENTINEL=heartbeat,
        StreamGap=tuple,
        RunStatus=SimpleNamespace(
            pending="pending", running="running", success="success"
        ),
    )
    completed = await api.wait_for_run_completion(
        SimpleNamespace(subscribe=subscribe),
        SimpleNamespace(run_id="r", status="success", store_only=False),
        SimpleNamespace(is_disconnected=AsyncMock(return_value=False)),
        None,
    )
    return {"heartbeats_consumed": seen, "completed": completed}


async def main():
    for code, probe in (
        ("RUN-02", inspect_wait),
        ("RUN-04", inspect_resume),
        ("RUN-06", inspect_missing_end),
    ):
        print(code, json.dumps(await probe()))


if __name__ == "__main__":
    asyncio.run(main())
