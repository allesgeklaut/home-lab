import os
import random
import struct
import zlib

import pytest

from journal import CorruptError, Store


def contents(store):
    return {k: store.get(k) for k in store.keys()}


def reopened(path, **options):
    store = Store(path, **options)
    result = contents(store)
    store.close()
    return result


def segments(path):
    return sorted((int(n[:-4]), path / n) for n in os.listdir(path) if n.endswith(".log"))


def frame(key, value):
    payload = struct.pack(">BII", 0, len(key), len(value)) + key + value
    return struct.pack(">II", zlib.crc32(payload), len(payload)) + payload


def filled(path, segment_size=64, seed=0, steps=120):
    """A store with many segments, and what it should contain."""
    rng = random.Random(seed)
    store, model = Store(path, segment_size=segment_size), {}
    for _ in range(steps):
        key = f"k{rng.randrange(8)}".encode()
        if rng.random() < 0.25:
            store.delete(key)
            model.pop(key, None)
        else:
            value = f"v{rng.randrange(1000)}".encode() * 3
            store.put(key, value)
            model[key] = value
    return store, model


def test_basics(tmp_path):
    store = Store(tmp_path)
    store.put(b"a", b"1")
    store.write([(b"b", b"2"), (b"c", b"3"), (b"a", None)])
    store.delete(b"c")
    assert contents(store) == {b"b": b"2"} and store.get(b"a") is None
    store.close()
    assert reopened(tmp_path) == {b"b": b"2"}


def test_reads_the_existing_format(tmp_path):
    (tmp_path / "1.log").write_bytes(frame(b"a", b"old") + frame(b"b", b"2"))
    (tmp_path / "2.log").write_bytes(frame(b"a", b"new"))
    assert reopened(tmp_path) == {b"a": b"new", b"b": b"2"}


@pytest.mark.parametrize("seed", range(3))
def test_many_segments(tmp_path, seed):
    store, model = filled(tmp_path, seed=seed)
    store.close()
    assert len(segments(tmp_path)) > 12
    assert reopened(tmp_path, segment_size=64) == model
    store = Store(tmp_path, segment_size=64)
    store.put(b"k1", b"last")
    store.close()
    assert reopened(tmp_path, segment_size=64) == {**model, b"k1": b"last"}


@pytest.mark.parametrize("cut", [1, 5, 9, 12])
def test_torn_write_then_more_writes(tmp_path, cut):
    store = Store(tmp_path)
    store.put(b"a", b"1")
    store.put(b"b", b"2" * 20)
    store.close()
    path = segments(tmp_path)[-1][1]
    path.write_bytes(path.read_bytes()[:-cut])
    store = Store(tmp_path)
    assert contents(store) == {b"a": b"1"}
    store.put(b"c", b"3")
    store.close()
    assert reopened(tmp_path) == {b"a": b"1", b"c": b"3"}


@pytest.mark.parametrize("damage", ["last byte", "zeros", "short header"])
def test_damaged_tail(tmp_path, damage):
    store = Store(tmp_path)
    store.put(b"a", b"1")
    store.put(b"b", b"2")
    store.close()
    path = segments(tmp_path)[-1][1]
    data = path.read_bytes()
    expected = {b"a": b"1", b"b": b"2"}
    if damage == "last byte":
        data, expected = data[:-1] + b"X", {b"a": b"1"}
    elif damage == "zeros":
        data += bytes(64)
    else:
        data += b"\x01\x02\x03"
    path.write_bytes(data)
    store = Store(tmp_path)
    assert contents(store) == expected
    store.put(b"c", b"3")
    store.close()
    assert reopened(tmp_path) == {**expected, b"c": b"3"}


@pytest.mark.parametrize("damage", ["flip", "truncate"])
def test_damage_in_an_older_segment(tmp_path, damage):
    store, _ = filled(tmp_path, steps=30)
    store.close()
    path = segments(tmp_path)[0][1]
    data = path.read_bytes()
    path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]) if damage == "flip" else data[:-2])
    with pytest.raises(CorruptError):
        Store(tmp_path, segment_size=64)


def test_batch_is_one_frame(tmp_path):
    store = Store(tmp_path)
    store.put(b"a", b"0")
    store.write([(b"a", b"1"), (b"b", b"2"), (b"c", b"3")])
    store.close()
    path = segments(tmp_path)[-1][1]
    path.write_bytes(path.read_bytes()[:-1])
    assert reopened(tmp_path) == {b"a": b"0"}


def test_writes_are_synced(tmp_path, monkeypatch):
    synced = []
    for name in ("fsync", "fdatasync"):
        real = getattr(os, name)

        def record(descriptor, real=real):
            synced.append(os.fstat(descriptor if isinstance(descriptor, int) else descriptor.fileno()).st_ino)
            real(descriptor)
        monkeypatch.setattr(os, name, record)
    store = Store(tmp_path, segment_size=40)
    for change in (lambda: store.put(b"a", b"1" * 40), lambda: store.delete(b"a"),
                   lambda: store.write([(b"b", b"2" * 40)]), lambda: store.put(b"c", b"3")):
        before = {p.name for _, p in segments(tmp_path)}
        synced.clear()
        change()
        newest = segments(tmp_path)[-1][1]
        assert os.stat(newest).st_ino in synced
        if newest.name not in before:
            assert os.stat(tmp_path).st_ino in synced
    store.close()


@pytest.mark.parametrize("seed", range(4))
def test_compact_keeps_contents(tmp_path, seed):
    store, model = filled(tmp_path, seed=seed)
    store.compact()
    assert contents(store) == model
    store.put(b"k0", b"after")
    store.compact()
    store.close()
    assert reopened(tmp_path, segment_size=64) == {**model, b"k0": b"after"}


def test_compact_then_write_then_reopen(tmp_path):
    store, model = filled(tmp_path)
    store.compact()
    for i in range(40):
        store.put(f"k{i % 8}".encode(), f"new{i}".encode())
        model[f"k{i % 8}".encode()] = f"new{i}".encode()
    store.close()
    store = Store(tmp_path, segment_size=64)
    store.compact()
    store.put(b"z", b"1")
    store.close()
    assert reopened(tmp_path, segment_size=64) == {**model, b"z": b"1"}


def test_compact_frees_space(tmp_path):
    store = Store(tmp_path, segment_size=256)
    for i in range(300):
        store.put(b"same", bytes([i % 251]) * 100)
    store.put(b"gone", b"x" * 5000)
    store.delete(b"gone")
    for i in range(10):
        store.put(b"same", bytes([i]) * 100)
    store.compact()
    older = segments(tmp_path)[:-1]
    assert sum(p.stat().st_size for _, p in older) < 1000
    store.close()


class Crash(Exception):
    pass


@pytest.mark.parametrize("step", range(1, 25))
def test_crash_during_compact(tmp_path, monkeypatch, step):
    store, model = filled(tmp_path, seed=step % 3, steps=60)
    calls = 0

    def guard(real):
        def wrapped(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls >= step:
                raise Crash
            return real(*args, **kwargs)
        return wrapped

    with monkeypatch.context() as patch:
        for name in ("remove", "unlink", "rename", "replace", "fsync", "fdatasync"):
            patch.setattr(os, name, guard(getattr(os, name)))
        try:
            store.compact()
        except Crash:
            pass
    assert reopened(tmp_path, segment_size=64) == model
