# Dependency resolver

    resolve(index: dict[str, dict[str, list[str]]], requirements: list[str]) -> dict[str, str]

`index[name][version]` lists the requirements of that version of a package.
The result maps each chosen package to exactly one version: it satisfies the given
requirements and those of every chosen version, and contains no package that nothing
requires. Raise `ResolutionError` if there is no such set (also for unknown packages).

## Requirements

`name` or `name<clause>[,<clause>...]`, without spaces. Every clause must hold.

| Clause | Meaning |
|---|---|
| `==V` `!=V` `>=V` `<=V` `>V` `<V` | comparison |
| `~V` | `>=V` with the same major and minor number |
| `^V` | `>=V` with the same major number; for major 0, the same minor number too |

Anything else is a `ValueError`.

## Versions

`MAJOR.MINOR.PATCH`, optionally with a pre-release `-rc.N`, which sorts before the
release itself (and numerically by N). A pre-release may only be chosen if one of the
requirements passed to `resolve` itself names it with `==`; a package's own
requirements cannot allow one.

## Which solution

Prefer newer versions. Requirements listed first matter most: the first one's package
gets its newest version that still allows a solution. When the newest versions of
everything fit together, that is the answer.

Dependency cycles are allowed. Real indexes make trying every combination impossible:
each call has to finish within seconds for 50 packages with 20 versions each, both
when there is a solution and when there is none, so a failed choice must not be
revisited through unrelated packages.
