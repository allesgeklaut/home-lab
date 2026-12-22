`debversion.py` in the current directory compares Debian package versions wrongly. Make `compare(a, b)` return -1, 0 or 1 exactly as `dpkg --compare-versions` orders them, and make `affected(installed, fixed)` return True when `installed` is older than `fixed`. dpkg is not available here; implement the Debian policy rules yourself:

- A version is `[epoch:]upstream[-revision]`. The epoch is a number, 0 if absent. The revision is the part after the LAST hyphen; if there is no hyphen it is empty, which compares equal to "0".
- Compare epoch numerically, then upstream, then revision.
- Upstream and revision are compared by alternating parts: first a non-digit part, then a digit part, repeated until both strings are used up.
- Non-digit parts are compared character by character, where `~` sorts before everything, even the end of the part; the end of the part comes next; then letters; then all other characters; letters among themselves and others among themselves in ASCII order.
- Digit parts are compared as numbers (empty counts as 0).

Run `python -m pytest -q` to check your work; the existing tests are not complete.
