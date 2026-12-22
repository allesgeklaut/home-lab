Write a regular expression engine in `regex.py` in the current directory, without importing `re` or any other regex library. Run `python -m pytest -q` to check your work; the existing tests are not complete.

`search(pattern, text)` returns `(start, end, groups)` for the leftmost match, or `None`. `groups` is a tuple with one entry per capture group: the matched substring, or `None` if the group did not take part. Behaviour (which match is chosen, what groups capture) is that of Python's `re.search` for this subset:

- literals; `.` matches any character except "\n";
- `\d`, `\w`, `\s` and their negations `\D`, `\W`, `\S` (ASCII meaning); `\n`, `\t`; a backslash before any other punctuation makes it literal;
- classes `[abc]`, `[a-z]`, `[^...]`, which may contain the escapes above; `]` directly after `[` or `[^` is literal, `-` first or last is literal;
- groups `(...)`, non-capturing `(?:...)`, alternation `|` (empty alternatives allowed);
- quantifiers `*`, `+`, `?`, `{m}`, `{m,}`, `{m,n}`, each greedy, or lazy with a following `?`; a `{` that does not form one of these is literal;
- anchors `^` and `$` (`$` matches at the end of the text or just before a final "\n"), and `\b`.

Invalid patterns raise `ValueError`: unbalanced parentheses or brackets, a quantifier with nothing to repeat (including directly after an anchor or another quantifier other than the lazy `?`), a reversed range, `{m,n}` with m > n, a trailing backslash, or a backslash before an unsupported letter or digit.

Test inputs are small; patterns where a quantified group can match the empty string are not tested.
