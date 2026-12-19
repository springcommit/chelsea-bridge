import asyncio


def shared_task(pending: dict, key, factory):
    task = pending.get(key)
    if task is None:
        task = asyncio.ensure_future(factory())
        current = asyncio.current_task()
        if current is not None and hasattr(current, "_glib_idle_priority") and hasattr(task, "set_priority"):
            task.set_priority(current._glib_idle_priority)
        pending[key] = task
        task.add_done_callback(lambda done: pending.pop(key, None))
    return asyncio.shield(task)
