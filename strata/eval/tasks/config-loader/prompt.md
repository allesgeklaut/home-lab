Finish the configuration loader in `conf.py` in the current directory. Run `python -m pytest -q` to check your work; the existing tests are not complete.

`load(path)` returns `{section: {key: value}}` with all values as strings.

- Lines are stripped. Empty lines and lines starting with `#` or `;` are ignored. There are no inline comments.
- `[name]` starts a section. `key = value` or `key=value` sets a key; only the first `=` separates; key and value are stripped. A key before any section header belongs to the section "".
- A value wrapped in double quotes has exactly those two quotes removed (inner spaces are kept).
- `include <file>` reads another file at that point, relative to the directory of the file containing the directive. An included file starts with no section of its own (section ""), and the including file's current section is unchanged after the include. Later settings override earlier ones. The same file may be included more than once, but a file including itself directly or indirectly raises `ConfigError`.
- After everything is read, `${key}` in a value is replaced by that key of the same section and `${section.key}` by that key of `section` (split at the LAST dot). References are resolved recursively against the final values. `$$` stands for a literal `$`; a `$` not followed by `$` or `{` is literal. An unknown reference, an unterminated `${` or a reference cycle raises `ConfigError`.
- Any other line raises `ConfigError`, and so does a missing file. The message of a parse error contains `<file name>:<line number>`.
- A section header with no keys still appears in the result; "" appears only if it has keys.
