# Which advisories matter on this host?

`host/packages.tsv` is the dpkg package list (status, binary package, version, source
package), `host/os-release` the release, `host/uname-r` the running kernel.
`advisories.json` lists advisories per source package and release.

## Rules

1. Only the entry for this host's release counts. No entry, or `not-affected`: ignore.
2. A binary package counts as installed when its dpkg status is `ii` or `hi`.
3. `fixed`: an installed binary of that source is affected when its version is lower
   than `fixed_version` by Debian version ordering.
4. `needed`: there is no fix yet. It applies if any binary of the source is installed.
5. The `linux` source is judged by kernel images only (`linux-image-<release>`, whose
   dpkg source may read `linux-signed`); headers, modules and tools are ignored. What
   matters is the image of the running kernel. If it is older than the fix but another
   installed image already contains the fix, the host only needs a reboot.
