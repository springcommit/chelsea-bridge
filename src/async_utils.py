import asyncio


def shared_task(pending: dict, key, factory):
    task = pending.get(key)
    if task is None:
        task = asyncio.ensure_future(factory())
        pending[key] = task
        task.add_done_callback(lambda done: pending.pop(key, None))
    return asyncio.shield(task)
