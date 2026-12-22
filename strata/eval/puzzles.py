"""Generate logic grid puzzles ("who lives in which house") with one solution.

Each item (a colour, a pet, ...) sits in exactly one house. A clue is
(kind, a, b) over items, or (kind, a, house) for the two position clues.
"""

import json
import random

CATEGORIES = {
    "name": ["Ada", "Bruno", "Cleo", "Dario", "Edith", "Farid"],
    "colour": ["red", "blue", "green", "yellow", "white", "black"],
    "pet": ["cat", "dog", "owl", "fish", "horse", "turtle"],
    "drink": ["tea", "coffee", "milk", "juice", "water", "cocoa"],
    "hobby": ["chess", "painting", "cycling", "gardening", "singing", "fishing"],
    "car": ["Fiat", "Skoda", "Volvo", "Mazda", "Dacia", "Honda"],
}

# (houses, categories) and how many puzzles of that size
SIZES = [(5, 5, 6), (5, 6, 7), (6, 5, 7)]


def holds(kind, x, y):
    return {
        "same": x == y,
        "diff": x != y,
        "left": x < y,
        "just_left": x + 1 == y,
        "next": abs(x - y) == 1,
        "gap": abs(x - y) == 2,
        "not_next": abs(x - y) > 1,
    }[kind]


def support_table(n):
    """For each two-item clue: the houses b may take, per house of a."""
    table = {}
    for kind in ("same", "diff", "left", "just_left", "next", "gap", "not_next"):
        forward = [sum(1 << y for y in range(n) if holds(kind, x, y)) for x in range(n)]
        back = [sum(1 << x for x in range(n) if holds(kind, x, y)) for y in range(n)]
        table[kind] = (forward, back)
    return table


def propagate(domains, clues, groups, table, n):
    changed = True
    while changed:
        changed = False
        for kind, a, b in clues:
            if kind in ("at", "not_at"):
                mask = 1 << b if kind == "at" else ~(1 << b)
                new = domains[a] & mask
                if new != domains[a]:
                    domains[a], changed = new, True
                if not new:
                    return False
                continue
            forward, back = table[kind]
            for this, other, allowed in ((a, b, back), (b, a, forward)):
                # keep the houses of `this` that some house of `other` supports
                reach = 0
                for house in range(n):
                    if domains[other] >> house & 1:
                        reach |= allowed[house]
                new = domains[this] & reach
                if new != domains[this]:
                    domains[this], changed = new, True
                if not new:
                    return False
        for group in groups:
            for item in group:
                d = domains[item]
                if d & (d - 1) == 0:
                    for other in group:
                        if other != item and domains[other] & d:
                            domains[other] &= ~d
                            changed = True
                            if not domains[other]:
                                return False
            for house in range(n):
                places = [i for i in group if domains[i] >> house & 1]
                if not places:
                    return False
                if len(places) == 1 and domains[places[0]] != 1 << house:
                    domains[places[0]] = 1 << house
                    changed = True
    return True


def solve(clues, groups, table, n, limit=2, domains=None):
    """Up to `limit` solutions, each a list of house numbers per item."""
    if domains is None:
        domains = [(1 << n) - 1] * sum(len(g) for g in groups)
    if not propagate(domains, clues, groups, table, n):
        return []
    open_items = [i for i, d in enumerate(domains) if d & (d - 1)]
    if not open_items:
        return [[d.bit_length() - 1 for d in domains]]
    item = min(open_items, key=lambda i: bin(domains[i]).count("1"))
    found = []
    for house in range(n):
        if domains[item] >> house & 1:
            guess = list(domains)
            guess[item] = 1 << house
            found += solve(clues, groups, table, n, limit - len(found), guess)
            if len(found) >= limit:
                break
    return found


def generate(seed, n, categories):
    rng = random.Random(seed)
    names = list(CATEGORIES)[:categories]
    values = [(c, v) for c in names for v in rng.sample(CATEGORIES[c], n)]
    groups = [list(range(k * n, (k + 1) * n)) for k in range(categories)]
    houses = []
    for _ in groups:
        houses += rng.sample(range(n), n)
    table = support_table(n)

    pairs = [
        (i, j)
        for i in range(len(values))
        for j in range(len(values))
        if i != j and values[i][0] != values[j][0]
    ]
    pool = []
    for kind in ("same", "left", "just_left", "next", "gap", "not_next", "diff"):
        true = [(kind, i, j) for i, j in pairs if holds(kind, houses[i], houses[j])]
        if kind in ("same", "next", "gap", "not_next", "diff"):
            true = [c for c in true if c[1] < c[2]]
        rng.shuffle(true)
        pool += true[: 3 * len(values)]
    pool += [("at", i, houses[i]) for i in rng.sample(range(len(values)), 2)]
    pool += [
        ("not_at", i, rng.choice([h for h in range(n) if h != houses[i]]))
        for i in rng.sample(range(len(values)), n)
    ]
    if len(solve(pool, groups, table, n)) != 1:
        return generate(seed + 1000, n, categories)

    # Drop clues while the answer stays unique, the most revealing ones first.
    rng.shuffle(pool)
    pool.sort(key=lambda c: {"at": 0, "same": 1, "just_left": 2}.get(c[0], 3))
    clues = list(pool)
    for clue in pool:
        trial = [c for c in clues if c != clue]
        if len(solve(trial, groups, table, n)) == 1:
            clues = trial
    rng.shuffle(clues)

    solution = [{} for _ in range(n)]
    for (category, value), house in zip(values, houses):
        solution[house][category] = value
    return {
        "seed": seed,
        "houses": n,
        "categories": {c: sorted(v for k, v in values if k == c) for c in names},
        "clues": [describe(c, values) for c in clues],
        "solution": solution,
    }


def describe(clue, values):
    kind, a, b = clue

    def who(i):
        category, value = values[i]
        return {
            "name": value,
            "colour": f"the owner of the {value} house",
            "pet": f"the {value} owner",
            "drink": f"the {value} drinker",
            "hobby": f"the person whose hobby is {value}",
            "car": f"the {value} driver",
        }[category]

    if kind == "at":
        text = f"{who(a)} lives in house {b + 1}."
    elif kind == "not_at":
        text = f"{who(a)} does not live in house {b + 1}."
    else:
        text = {
            "same": "{a} is also {b}.",
            "diff": "{a} is not {b}.",
            "left": "{a} lives somewhere to the left of {b}.",
            "just_left": "{a} lives directly to the left of {b}.",
            "next": "{a} lives next to {b}.",
            "gap": "There is exactly one house between {a} and {b}.",
            "not_next": "{a} and {b} are different people who are not neighbours.",
        }[kind].format(a=who(a), b=who(b))
    return text[0].upper() + text[1:]


def prompt(puzzle):
    n = puzzle["houses"]
    attributes = "\n".join(
        f"- {c}: {', '.join(v)}" for c, v in puzzle["categories"].items()
    )
    clues = "\n".join(f"{i}. {c}" for i, c in enumerate(puzzle["clues"], 1))
    shape = json.dumps({c: "..." for c in puzzle["categories"]})
    return (
        f"{n} houses stand in a row, numbered 1 to {n} from left to right. Each house "
        f"has one person, and each value below belongs to exactly one house.\n\n"
        f"{attributes}\n\nClues:\n{clues}\n\n"
        f"Work out who lives where. End your answer with a JSON object of this form, "
        f'listing the houses from 1 to {n}:\n{{"houses": [{shape}, ...]}}'
    )


def score(puzzle, answer):
    """Fraction of grid cells that match, from the last {"houses": [...]} given."""
    decoder = json.JSONDecoder()
    given = None
    for start in (i for i, ch in enumerate(answer) if ch == "{"):
        try:
            value, _ = decoder.raw_decode(answer[start:])
        except ValueError:
            continue
        if isinstance(value, dict) and isinstance(value.get("houses"), list):
            given = value["houses"]
    if given is None:
        return 0.0
    cells = right = 0
    for index, house in enumerate(puzzle["solution"]):
        got = given[index] if index < len(given) else {}
        for category, value in house.items():
            cells += 1
            found = got.get(category) if isinstance(got, dict) else None
            right += str(found).strip().lower() == value.lower()
    return right / cells


def all_puzzles(seed=20261222):
    puzzles = []
    for n, categories, count in SIZES:
        for _ in range(count):
            puzzle = generate(seed + len(puzzles), n, categories)
            puzzle["id"] = f"logic-{len(puzzles) + 1:02d}-{n}x{categories}"
            puzzles.append(puzzle)
    return puzzles
