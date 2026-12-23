# rotate.sh: prune old backups

    bash rotate.sh [--daily N] [--weekly N] [--monthly N] [--dry-run] DIRECTORY

Backups are regular files directly in DIRECTORY named
`backup-YYYY-MM-DD.tar.gz` or `backup-YYYY-MM-DD_HHMM.tar.gz` (a name without a time
is 00:00 of that day). All other files and subdirectories are never touched.

A backup is kept if at least one of these keeps it (defaults: 7, 4, 6; 0 turns one off):

* daily: the latest backup of each of the N most recent days that have a backup
* weekly: the latest backup of each of the N most recent ISO weeks that have a backup
* monthly: the latest backup of each of the N most recent months that have a backup

"Most recent" refers to the dates in the names, not to the clock or file times.
Every other backup is pruned.

Output: one line `delete <file name>` per pruned backup, oldest first, nothing else on
stdout. With `--dry-run` print the same lines and change nothing.

Exit 0 on success, also when there is nothing to do. Exit 2 with a message on stderr,
changing nothing, for: an unknown option, a missing or non-numeric N, a missing
DIRECTORY or more than one, or a DIRECTORY that is not a directory.

DIRECTORY may contain spaces. Options may come before or after it.
