# berlin-delays

Berlin v7.1, 1pct, iteration 0 with the external pt router and timetable snapshots, with and without drawn delays of
the transit stops, and with routing before the trip or in the vehicle. Local only: it needs the svn checkouts, is not
in the CI and has no reference events.

Five runs (`run.sh`):

| Run | Horizon | Delays | Compares |
|---|---|---|---|
| `base` | none (no requests, calibrated routes) | no | |
| `base-pretrip` | 180 s | no | |
| `delays` | none | yes | with `base`: effect of the delays on fixed plans |
| `delays-pretrip` | 180 s | yes | with `base-pretrip`: the same with requests before the trip |
| `delays-invehicle` | 180 s | yes, rerouting in the vehicle | with `delays-pretrip`: effect of rerouting in the vehicle |

The horizon is the snapshot interval plus the information delay (`--pretrip`, 60 s + 120 s): the router cannot start
earlier, because it routes on the snapshot of the departure minus the information delay. Until 2026-12-10 it was
600 s (`--horizon 600`).

`delays-invehicle` also measures the forecast limit for overdue departures (decision "measure first" in D02 of
`docs/exogenous-pt-delays.md`). The delays are model D01 of the same document (probability 0.446, mean 180 s, seed 1),
applied to all pt departures.

## Prerequisites

- svn checkouts as for `../berlin/` (the paths in `router-config.xml` and the simulation config)
- the router jar: `./mvnw package -DskipTests` in the repository root
- `cargo build --release` in `src/main/rust`
- the matsim-berlin jar in `../matsim-berlin` (writes the trips tables)
- `process-compose`, `grpcurl`, `uv`

## Run

From the repository root:

```shell
integration/berlin-delays/run.sh [RUN ...]
```

Without arguments, all five runs are made one after the other (a few minutes each). A run whose output exists is
refused, nothing is deleted. The variables are in the headers of `run.sh` and `process-compose.yml`.

## Output

In `output/integration/berlin-delays/`: `<RUN>/router` (with `requests.csv.gz`), `<RUN>/sim` (events, trips and legs
tables), `<RUN>.log` (console output) and `summary.md`, the comparison of the runs by `src/main/python/scripts/berlin_delays.py`.
