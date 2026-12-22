class MissingDependency(Exception):
    pass


class Cycle(Exception):
    pass


def order(tasks):
    placed = []
    pending = sorted(tasks, key=lambda n: tasks[n].get("priority", 0))
    while pending:
        for name in pending:
            if all(d in placed for d in tasks[name].get("deps", [])):
                placed.append(name)
                pending.remove(name)
                break
        else:
            raise Cycle()
    return placed


def levels(tasks):
    result, seen = [], set()
    while len(seen) < len(tasks):
        level = [n for n in tasks if n not in seen and set(tasks[n]["deps"]) <= seen]
        result.append(level)
        seen.update(level)
    return result


def run(tasks, execute, retries=0):
    done, failed, skipped = [], [], []
    for name in order(tasks):
        if any(d in failed for d in tasks[name].get("deps", [])):
            skipped.append(name)
            continue
        for _ in range(retries):
            try:
                execute(name)
                done.append(name)
                break
            except Exception:
                failed.append(name)
    return {"done": done, "failed": failed, "skipped": skipped}
