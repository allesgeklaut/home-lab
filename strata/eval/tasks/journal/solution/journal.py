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


def frames(content):
    """The payloads of the intact frames, and where the intact part ends."""
    payloads, position = [], 0
    while position + FRAME.size <= len(content):
        checksum, length = FRAME.unpack_from(content, position)
        payload = content[position + FRAME.size:position + FRAME.size + length]
        if len(payload) < length or zlib.crc32(payload) != checksum or not length:
            break
        payloads.append(payload)
        position += FRAME.size + length
    return payloads, position


class Store:
    def __init__(self, path, segment_size=1 << 20):
        self.path = str(path)
        self.segment_size = segment_size
        os.makedirs(self.path, exist_ok=True)
        for name in os.listdir(self.path):
            if name.endswith(".tmp"):
                os.remove(os.path.join(self.path, name))
        self.data = {}
        numbers = self._numbers()
        for number in numbers:
            with open(self._name(number), "rb") as handle:
                content = handle.read()
            payloads, end = frames(content)
            if end != len(content):
                if number != numbers[-1]:
                    raise CorruptError(self._name(number))
                with open(self._name(number), "r+b") as handle:
                    handle.truncate(end)
                    os.fsync(handle.fileno())
            for payload in payloads:
                self._apply(decode(payload))
        self.number = numbers[-1] if numbers else 1
        self._open()

    def _open(self):
        self.file = open(self._name(self.number), "ab")
        os.fsync(self.file.fileno())
        self._sync_directory()

    def _sync_directory(self):
        descriptor = os.open(self.path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def _name(self, number):
        return os.path.join(self.path, f"{number}.log")

    def _numbers(self):
        return sorted(int(n[:-4]) for n in os.listdir(self.path) if n.endswith(".log"))

    def _apply(self, changes):
        for key, value in changes:
            if value is None:
                self.data.pop(key, None)
            else:
                self.data[key] = value

    def write(self, changes):
        changes = list(changes)
        if not changes:
            return
        if self.file.tell() >= self.segment_size:
            self.file.close()
            self.number += 1
            self._open()
        self.file.write(encode(changes))
        self.file.flush()
        os.fsync(self.file.fileno())
        self._apply(changes)

    def put(self, key, value):
        self.write([(key, value)])

    def delete(self, key):
        self.write([(key, None)])

    def get(self, key):
        return self.data.get(key)

    def keys(self):
        return sorted(self.data)

    def compact(self):
        older = [n for n in self._numbers() if n != self.number]
        if not older:
            return
        kept = {}
        for number in older:
            with open(self._name(number), "rb") as handle:
                for payload in frames(handle.read())[0]:
                    kept.update(decode(payload))
        # Deletes are kept: a crash below may leave an older segment with the value.
        temporary = os.path.join(self.path, "compact.tmp")
        with open(temporary, "wb") as handle:
            for item in kept.items():
                handle.write(encode([item]))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, self._name(older[-1]))
        self._sync_directory()
        for number in older[:-1]:
            os.remove(self._name(number))
        self._sync_directory()

    def close(self):
        self.file.close()
