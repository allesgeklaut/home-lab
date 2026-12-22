import re

VERSION = r"\d+\.\d+\.\d+(?:-rc\.\d+)?"


class ResolutionError(Exception):
    pass


def key(version):
    core, _, pre = version.partition("-rc.")
    return (*map(int, core.split(".")), 0 if pre else 1, int(pre or 0))


def parse(text):
    match = re.fullmatch(r"([A-Za-z_][\w\-]*)(.*)", text)
    if not match:
        raise ValueError(text)
    clauses = []
    for part in match[2].split(",") if match[2] else []:
        found = re.fullmatch(rf"(==|!=|>=|<=|>|<|~|\^)({VERSION})", part)
        if not found:
            raise ValueError(text)
        clauses.append((found[1], found[2]))
    return match[1], clauses


def holds(version, op, wanted):
    a, b = key(version), key(wanted)
    if op == "~":
        return a >= b and a[:2] == b[:2]
    if op == "^":
        return a >= b and a[0] == b[0] and (b[0] != 0 or a[1] == b[1])
    return {"==": a == b, "!=": a != b, ">=": a >= b, "<=": a <= b, ">": a > b, "<": a < b}[op]


def candidates(index, name, constraints):
    clauses = [c for found, _ in constraints for c in found]
    allowed = [c for found, source in constraints if source is None for c in found]
    out = []
    for version in sorted(index.get(name, {}), key=key, reverse=True):
        if "-rc." in version and ("==", version) not in allowed:
            continue
        if all(holds(version, op, wanted) for op, wanted in clauses):
            out.append(version)
    return out


def resolve(index, requirements):
    wanted, order = {}, []
    for text in requirements:
        name, clauses = parse(text)
        if name not in wanted:
            order.append(name)
        wanted.setdefault(name, []).append((clauses, None))

    def sources(constraints):
        return {source for _, source in constraints if source is not None}

    def search(chosen, constraints, pending):
        """(solution, None) or (None, packages whose choice caused the failure)."""
        todo = [n for n in pending if n not in chosen]
        if not todo:
            return chosen, None
        name = todo[0]
        conflict = set()
        for version in candidates(index, name, constraints[name]):
            added = dict(constraints)
            queue = list(pending)
            bad = None
            for text in index[name][version]:
                dep, clauses = parse(text)
                added[dep] = added.get(dep, []) + [(clauses, name)]
                if dep not in queue:
                    queue.append(dep)
                if dep in chosen or dep == name:
                    picked = version if dep == name else chosen[dep]
                    if not all(holds(picked, op, w) for op, w in clauses):
                        bad = {dep}
                        break
                elif not candidates(index, dep, added[dep]):
                    bad = sources(added[dep])
                    break
            if bad is None:
                solution, bad = search({**chosen, name: version}, added, queue)
                if solution is not None:
                    return solution, None
                if name not in bad:
                    return None, bad
            conflict |= bad - {name}
        return None, conflict | sources(constraints[name])

    solution, _ = search({}, wanted, order)
    if solution is None:
        raise ResolutionError("no solution")
    return solution
