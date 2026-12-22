Work out which advisories in advisories.json apply to this host, following the rules in
README.md. Write `report.json` in the current directory:

{
  "upgrade": {"<advisory id>": ["<affected binary package>", ...], ...},
  "reboot": ["<advisory id>", ...],
  "no_fix": ["<advisory id>", ...]
}

"upgrade": advisories fixed by upgrading, with every affected installed binary.
"reboot": advisories that only need a reboot. "no_fix": applicable, but without a fix.
