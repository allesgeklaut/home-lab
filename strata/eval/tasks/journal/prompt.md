`journal.py` is a small key-value store that should survive crashes, as described in
SPEC.md. Users report that data gets lost, comes back after being deleted, or goes
back to old values. Find and fix everything that breaks the guarantees in SPEC.md.
Use only the standard library, and keep calling the file functions through the `os`
module (`os.fsync`, `os.replace`, ...), since the tests watch them.
