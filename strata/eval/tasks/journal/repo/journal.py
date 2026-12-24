"""A small crash-safe key-value store, see SPEC.md."""

import os
import struct
import zlib

FRAME = struct.Struct(">II")
RECORD = struct.Struct(">BII")


class CorruptError(Exception):
    pass


def encode(changes):
    payload = b""
    for key, value in changes:
        body = b"" if value is None else value
        payload += RECORD.pack(1 if value is None else 0, len(key), len(body)) + key + body
    return FRAME.pack(zlib.crc32(payload), len(payload)) + payload


def decode(payload):
    position = 0
    while position < len(payload):
        operation, key_length, value_length = RECORD.unpack_from(payload, position)
        position += RECORD.size
        key = payload[position:position + key_length]
        position += key_length
        value = payload[position:position + value_length]
        position += value_length
        yield key, None if operation == 1 else value


class Store:
    def __init__(self, path, segment_size=1 << 20):
        self.path = str(path)
        self.segment_size = segment_size
        os.makedirs(self.path, exist_ok=True)
        self.data = {}
        for name in self._segments():
            self._replay(name)
        names = self._segments()
        self.number = len(names) or 1
        self.file = open(self._name(self.number), "ab")

    def _name(self, number):
        return os.path.join(self.path, f"{number}.log")

    def _segments(self):
        return sorted(os.path.join(self.path, n) for n in os.listdir(self.path) if n.endswith(".log"))

    def _replay(self, name):
        with open(name, "rb") as handle:
            content = handle.read()
        position = 0
        while position + FRAME.size <= len(content):
            checksum, length = FRAME.unpack_from(content, position)
            payload = content[position + FRAME.size:position + FRAME.size + length]
            if len(payload) < length:
                break
            self._apply(decode(payload))
            position += FRAME.size + length

    def _apply(self, changes):
        for key, value in changes:
            if value is None:
                self.data.pop(key, None)
            else:
                self.data[key] = value

    def _append(self, changes):
        if self.file.tell() >= self.segment_size:
            self.file.close()
            self.number += 1
            self.file = open(self._name(self.number), "ab")
        self.file.write(encode(changes))
        self.file.flush()
        self._apply(changes)

    def put(self, key, value):
        self._append([(key, value)])

    def delete(self, key):
        self._append([(key, None)])

    def write(self, changes):
        for key, value in changes:
            self._append([(key, value)])

    def get(self, key):
        return self.data.get(key)

    def keys(self):
        return sorted(self.data)

    def compact(self):
        older = [n for n in self._segments() if n != self._name(self.number)]
        if not older:
            return
        kept = {}
        for name in older:
            with open(name, "rb") as handle:
                content = handle.read()
            position = 0
            while position < len(content):
                _, length = FRAME.unpack_from(content, position)
                for key, value in decode(content[position + FRAME.size:position + FRAME.size + length]):
                    if value is None:
                        kept.pop(key, None)
                    else:
                        kept[key] = value
                position += FRAME.size + length
        for name in older:
            os.remove(name)
        target = self._name(self.number + 1)
        with open(target, "wb") as handle:
            for item in kept.items():
                handle.write(encode([item]))

    def close(self):
        self.file.close()
