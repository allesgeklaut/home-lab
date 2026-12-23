# Journal store

A key-value store in a directory. Keys and values are `bytes`.

    Store(path, segment_size=1 << 20)
    put(key, value)   delete(key)   write([(key, value or None), ...])
    get(key) -> bytes or None       keys() -> sorted list
    compact()         close()

## Files

Data is appended to segment files `1.log`, `2.log`, ... in the directory. A higher
number holds newer data. When the newest segment has reached `segment_size` bytes,
the next write starts a new one.

A segment is a sequence of frames: `>II` (CRC-32 of the payload, payload length),
then the payload. The payload is a sequence of records: `>BII` (operation: 0 put,
1 delete; key length; value length), the key, the value. The format of existing
data must stay readable.

## Guarantees

1. When `put`, `delete` or `write` has returned, the change survives a crash or a
   power cut: the data, and the directory entry of a new file, are on disk.
2. `write` applies all of its changes or none, also across a crash.
3. A crash while writing leaves a damaged or incomplete frame at the end of the
   newest segment. Opening the store drops it, and everything after it in that
   segment, and the store works normally afterwards.
4. Damage in an older segment is not a crash: opening raises `CorruptError`.
5. `compact()` reduces the older segments (all but the newest), so that values that
   were overwritten or deleted no longer take up space. It never changes what `get`
   and `keys` return, also after reopening.
6. A crash at any point during `compact()` leaves a store that opens with the same
   contents as before.
