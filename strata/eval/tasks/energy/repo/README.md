# Smart plug export

One CSV per device in `data/`, `;`-separated. `total_kwh` is the plug's running energy
counter, sampled every 30 minutes. Times are local wall-clock time in Europe/Vienna
without an offset; rows are in the order they were recorded.

* Some exports use a decimal comma.
* A row with an empty counter is a failed reading: skip it, so that the energy since the
  last good reading belongs to the interval that started at that reading.
* The export sometimes repeats a row. Identical neighbouring rows are one reading.
* A counter lower than the previous reading means the plug restarted from zero: the
  energy of that interval is the new counter value.
* The energy of an interval belongs to the local date and tariff of the moment the
  interval *started*.
* Tariff: night 0.18 EUR/kWh from 22:00 up to 06:00 local time, otherwise 0.29 EUR/kWh.
