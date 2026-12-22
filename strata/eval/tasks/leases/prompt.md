`allocator.py` hands out addresses like a DHCP server. It behaves as intended, but is
far too slow for a large pool. Make it fast without changing its behaviour in any
way: the same calls must keep giving the same results.

A workload of 100,000 calls on a pool of 50,000 addresses should take a few seconds
at most. Times passed as `now` never go backwards. Use only the standard library.
