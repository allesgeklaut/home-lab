Produce the energy report for the smart plug exports, following README.md. Write
`report.json` in the current directory:

{
  "daily": {"YYYY-MM-DD": {"<device name, as in the file name>": <kWh>, ...}, ...},
  "cost_eur": <total cost of all devices>
}

Round kWh to 3 decimals and the cost to 2. Include only dates and devices that have
energy to report.
