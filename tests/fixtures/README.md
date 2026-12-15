# Vendored fixtures

Offline inputs for the hermetic runs. Nothing here is fetched at test time.

| Path | Origin |
|---|---|
| `sec-companyfacts/` | Synthetic documents in the real SEC `companyfacts` schema |
| `gleif/lei-records.json` | First three records of the live GLEIF LEI level-1 endpoint, captured as-is |
| `treasury/avg-interest-rates.json` | First six rows of the live Treasury avg-interest-rates endpoint, captured as-is |
| `ecb/eur-usd-daily.json` | Last five observations of the live ECB EXR D.USD.EUR series, captured as-is |
| `fred/dgs10.json` | **Hand-written** in the documented FRED observations shape. FRED needs an API key, so no capture was possible. |

Captured fixtures are frozen bytes. Re-capturing them changes the golden hashes for
the `fixture-p1` profile, which must be reviewed like any other golden change.
