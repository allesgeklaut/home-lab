class MissingDependency(Exception):
    def __init__(self, name):
        super().__init__(name)
        self.name = name


class Cycle(Exception):
    def __init__(self, path):
        super().__init__(" -> ".join(path))
        self.path = path


def _deps(tasks, name):
    return set(tasks[name].get("deps", []))


def _check(tasks):
    for name in tasks:
        for dep in tasks[name].get("deps", []):
            if dep not in tasks:
                raise MissingDependency(dep)
    state = {}

    def visit(name, stack):
        state[name] = 1
        stack.append(name)
        for dep in sorted(_deps(tasks, name)):
            if state.get(dep) == 1:
                path = stack[stack.index(dep):]
                first = path.index(min(path))
                raise Cycle(path[first:] + path[:first])
            if dep not in state:
                visit(dep, stack)
        stack.pop()
        state[name] = 2

    for name in sorted(tasks):
        if name not in state:
            visit(name, [])


def _rank(tasks):
    return lambda n: (-tasks[n].get("priority", 0), n)


def order(tasks):
    _check(tasks)
    placed, done = [], set()
    while len(placed) < len(tasks):
        ready = [n for n in tasks if n not in done and _deps(tasks, n) <= done]
        best = min(ready, key=_rank(tasks))
        placed.append(best)
        done.add(best)
    return placed


def levels(tasks):
    _check(tasks)
    result, seen = [], set()
    while len(seen) < len(tasks):
        level = sorted((n for n in tasks if n not in seen and _deps(tasks, n) <= seen), key=_rank(tasks))
        result.append(level)
        seen.update(level)
    return result


def run(tasks, execute, retries=0):
    done, failed, skipped = [], [], []
    for name in order(tasks):
        if _deps(tasks, name) & set(failed + skipped):
            skipped.append(name)
            continue
        for _ in range(retries + 1):
            try:
                execute(name)
                done.append(name)
                break
            except Exception:
                pass
        else:
            failed.append(name)
    return {"done": done, "failed": failed, "skipped": skipped}
