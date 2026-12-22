import pytest
from conf import ConfigError, load


def files(tmp_path, **content):
    for name, text in content.items():
        path = tmp_path / name.replace("__", "/").replace("_ini", ".ini")
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
    return tmp_path / "main.ini"


def test_syntax(tmp_path):
    p = files(tmp_path, main_ini='top = 1\n; c\n[a]\n x=b=c \nq = "  s  "\nh = v # not comment\n[empty]\n')
    assert load(p) == {"": {"top": "1"}, "a": {"x": "b=c", "q": "  s  ", "h": "v # not comment"}, "empty": {}}


def test_includes_relative_and_section(tmp_path):
    p = files(tmp_path, main_ini="[a]\nk=1\ninclude sub/one.ini\nz=2\n",
              sub__one_ini="g=0\ninclude two.ini\n", sub__two_ini="[a]\nk=9\n")
    assert load(p) == {"a": {"k": "9", "z": "2"}, "": {"g": "0"}}


def test_include_twice_is_fine(tmp_path):
    p = files(tmp_path, main_ini="include c.ini\ninclude c.ini\n", c_ini="v=1\n")
    assert load(p) == {"": {"v": "1"}}


def test_include_cycle(tmp_path):
    p = files(tmp_path, main_ini="include b.ini\n", b_ini="include main.ini\n")
    with pytest.raises(ConfigError):
        load(p)


def test_interpolation(tmp_path):
    p = files(tmp_path, main_ini="[a.b]\nx=${y}-${c.z}\ny=1\nm=$$${y} $5 $${y}\n[c]\nz=${a.b.y}2\n")
    assert load(p)["a.b"] == {"x": "1-12", "y": "1", "m": "$1 $5 ${y}"}


def test_uses_final_value(tmp_path):
    p = files(tmp_path, main_ini="[s]\nurl=${host}/x\nhost=a\nhost=b\n")
    assert load(p)["s"]["url"] == "b/x"


@pytest.mark.parametrize("text", ["x=${x}\n", "a=${b}\nb=${a}\n", "x=${nope}\n", "x=${y\ny=1\n", "include no.ini\n"])
def test_errors(tmp_path, text):
    with pytest.raises(ConfigError):
        load(files(tmp_path, main_ini=text))


def test_error_location(tmp_path):
    p = files(tmp_path, main_ini="include o.ini\n", o_ini="a=1\nrubbish\n")
    with pytest.raises(ConfigError, match=r"o\.ini:2"):
        load(p)
