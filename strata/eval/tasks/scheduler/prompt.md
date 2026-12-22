The job runner in `scheduler.py` in the current directory has several bugs. Make it follow this specification. Run `python -m pytest -q` to check your work; the existing tests are not complete.

Tasks are given as a dict `{name: {"deps": [names], "priority": int}}` (both entries optional; defaults: no deps, priority 0).

- `order(tasks)` returns all names in execution order: repeatedly pick, among the tasks whose dependencies are all already placed, the one with the highest priority, ties broken by name.
- `levels(tasks)` returns a list of lists: each task is in the first level after all its dependencies' levels; inside a level sort by priority (highest first), then name.
- `run(tasks, execute, retries=0)` calls `execute(name)` in the order given by `order`. A task fails if `execute` raises an `Exception`; it is retried immediately up to `retries` more times. Every task depending directly or indirectly on a failed task is not executed. All other tasks still run. It returns `{"done": [...], "failed": [...], "skipped": [...]}`, each list in the order of `order`.
- All three raise `MissingDependency` (with attribute `name` set to the missing name) if a dependency is not a task, and `Cycle` if the dependencies contain a cycle, including a task depending on itself. `Cycle.path` lists the names of one cycle, each depending on the next and the last on the first, without repeating a name, rotated so the alphabetically smallest name is first. Both checks happen before anything is executed; missing dependencies are reported first. Duplicate entries in `deps` are allowed.
- The input must not be modified.
