class CycleError(Exception):
    pass


_MISSING = object()


def _same(a, b):
    """a and b are ('v', value), ('e', exception) or ('m', None)."""
    if a[0] != b[0]:
        return False
    if a[0] == "m":
        return True
    if type(a[1]) is not type(b[1]):
        return False
    return a[1].args == b[1].args if a[0] == "e" else a[1] == b[1]


class _Node:
    __slots__ = ("result", "deps", "users", "dirty", "active")

    def __init__(self):
        self.result = None
        self.deps = []          # [(key, seen result)]
        self.users = set()      # keys of results that read this
        self.dirty = True
        self.active = False


class _Query:
    def __init__(self, engine, reads):
        self.engine, self.reads = engine, reads

    def _note(self, key, result):
        self.reads.setdefault(key, result)

    def input(self, name):
        key = ("input", name)
        value = self.engine.inputs.get(name, _MISSING)
        result = ("m", None) if value is _MISSING else ("v", value)
        self._note(key, result)
        if value is _MISSING:
            raise KeyError(name)
        return value

    def get(self, fn, arg):
        key = (fn, arg)
        result = self.engine._refresh(key)
        self._note(key, result)
        if result[0] == "e":
            raise result[1]
        return result[1]


class Engine:
    def __init__(self):
        self.inputs = {}
        self.nodes = {}
        self.input_users = {}
        self.running = 0

    def derived(self, fn):
        return fn

    def _mark(self, keys):
        stack = list(keys)
        while stack:
            node = self.nodes.get(stack.pop())
            if node is not None and not node.dirty:
                node.dirty = True
                stack.extend(node.users)

    def _write(self, name, value):
        if self.running:
            raise RuntimeError("cannot write inputs while a function runs")
        old = self.inputs.get(name, _MISSING)
        if old is _MISSING and value is _MISSING:
            return
        if old is not _MISSING and value is not _MISSING and _same(("v", old), ("v", value)):
            return
        if value is _MISSING:
            del self.inputs[name]
        else:
            self.inputs[name] = value
        self._mark(self.input_users.get(name, ()))

    def set(self, name, value):
        self._write(name, value)

    def remove(self, name):
        self._write(name, _MISSING)

    def get(self, fn, arg):
        result = self._refresh((fn, arg))
        if result[0] == "e":
            raise result[1]
        return result[1]

    def _current(self, key):
        """The result of a dependency that is already up to date."""
        if key[0] == "input":
            value = self.inputs.get(key[1], _MISSING)
            return ("m", None) if value is _MISSING else ("v", value)
        return self.nodes[key].result

    def _refresh(self, root):
        """Bring one result up to date, walking stored reads without recursion."""
        node = self.nodes.get(root)
        if node is not None and node.active:
            raise CycleError(root)
        if node is not None and not node.dirty:
            return node.result
        stack = []

        def push(key):
            node = self.nodes.get(key)
            if node is None:
                node = self.nodes[key] = _Node()
            if node.active:
                raise CycleError(key)
            node.active = True
            stack.append((key, node, iter(list(node.deps))))

        try:
            push(root)
            pending = {}
            while stack:
                key, node, deps = stack[-1]
                changed = node.result is None
                descend = None
                if not changed:
                    for dep, seen in [pending.pop(key)] if key in pending else []:
                        changed = not _same(self._current(dep), seen)
                    while not changed:
                        item = next(deps, None)
                        if item is None:
                            break
                        dep, seen = item
                        if dep[0] != "input":
                            child = self.nodes.get(dep)
                            if child is None or child.dirty:
                                pending[key] = item
                                descend = dep
                                break
                        changed = not _same(self._current(dep), seen)
                if descend is not None:
                    push(descend)
                    continue
                if changed:
                    self._run(key, node)
                node.dirty = False
                node.active = False
                stack.pop()
        except CycleError:
            for key, node, _ in stack:
                node.active = False
                self._forget(key)
            raise
        return self.nodes[root].result

    def _forget(self, key):
        node = self.nodes.get(key)
        if node is None:
            return
        self._unlink(key, node)
        node.result, node.deps, node.dirty = None, [], True
        self._mark(node.users)

    def _unlink(self, key, node):
        for dep, _ in node.deps:
            if dep[0] == "input":
                self.input_users.get(dep[1], set()).discard(key)
            elif dep in self.nodes:
                self.nodes[dep].users.discard(key)

    def _run(self, key, node):
        fn, arg = key
        reads = {}
        self.running += 1
        try:
            result = ("v", fn(_Query(self, reads), arg))
        except CycleError:
            raise
        except Exception as error:
            result = ("e", error)
        finally:
            self.running -= 1
        self._unlink(key, node)
        node.result = result
        node.deps = list(reads.items())
        for dep in reads:
            if dep[0] == "input":
                self.input_users.setdefault(dep[1], set()).add(key)
            else:
                self.nodes[dep].users.add(key)
