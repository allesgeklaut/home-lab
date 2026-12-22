import pytest
from regex import search

CASES = [
    ('a|ab', 'xab', (1, 2, ())),
    ('(a|ab)(c|bcd)(d*)', 'abcd', (0, 4, ('a', 'bcd', ''))),
    ('a*?b', 'aaab', (0, 4, ())),
    ('a.*c', 'abcbc\nc', (0, 5, ())),
    ('a.*?c', 'abcbc', (0, 3, ())),
    ('(a+)(b+)?', 'aaa', (0, 3, ('aaa', None))),
    ('(?:(a)|b)+', 'ab', (0, 2, ('a',))),
    ('(a)|(b)', 'b', (0, 1, (None, 'b'))),
    ('^\\d{2,3}', '12345', (0, 3, ())),
    ('\\d{2}$', '123\n', (1, 3, ())),
    ('a{,x}', 'a{,x}', (0, 5, ())),
    ('x{2,}?', 'xxxx', (0, 2, ())),
    ('[]a]+', 'b]a]', (1, 4, ())),
    ('[^]a]+', ']abc]', (2, 4, ())),
    ('[a\\-z]+', 'b-za', (1, 4, ())),
    ('[-a]+[b-]+', 'a-a-b', (0, 5, ())),
    ('[\\d\\s]+', 'ab 12 c', (2, 6, ())),
    ('\\bfoo\\b', 'afoo foo', (5, 8, ())),
    ('(\\w+)@(\\w+)\\.com', 'x: bob@ex.com!', (3, 13, ('bob', 'ex'))),
    ('()', 'a', (0, 0, ('',))),
    ('a(|b)c', 'ac', (0, 2, ('',))),
    ('(ab)*c', 'ababc', (0, 5, ('ab',))),
    ('$', 'ab\n', (2, 2, ())),
    ('\\W\\D\\S', 'a!b c', None),
    ('a{2}?b', 'aaab', (1, 4, ())),
    ('(.)(.)??x', 'abx', (0, 3, ('a', 'b'))),
    ('((a)|b){2}', 'ab', (0, 2, ('b', 'a'))),
    ('q', 'abc', None),
    ('\\.\\*\\\\', '.*\\x', (0, 3, ())),
    ('^$', '', (0, 0, ())),
    ('(a|b)*?c', 'ababc', (0, 5, ('b',))),
    ('x*', '', (0, 0, ())),
]


@pytest.mark.parametrize('pattern,text,want', CASES)
def test_search(pattern, text, want):
    assert search(pattern, text) == want


@pytest.mark.parametrize('pattern', ['(', 'a)', '[a', '*a', 'a**', '^*', '\\b+', '[z-a]', 'a{3,2}', 'a|+', '\\', '\\q', '(+a)'])
def test_invalid(pattern):
    with pytest.raises(ValueError):
        search(pattern, 'abc')
