# Integration tests: Rust simulation and router

Each directory is a scenario: the router of this repository and a matsim-rust simulation run as separate processes
(`process-compose.yml`), and `compare_events` compares the events with `expected/events/`. The run fails if the
router does not start, the simulation fails or the events differ.

Run from the repository root:

```shell
ROUTER_JAR=parallel-qsim-berlin-1.0-<commit>.jar \
SIM_BIN=<matsim-rust>/target/release/local_qsim_routing \
COMPARE_BIN=<matsim-rust>/target/release/compare_events \
  process-compose --no-server up -t=false -f integration/pt-tutorial-dummy/process-compose.yml
```

`ROUTER_JAR` comes from `./mvnw package -DskipTests`. Build the binaries from matsim-rust at the revision that
`src/main/rust/Cargo.lock` pins. `process-compose` and `grpcurl` must be on the `PATH`.

On a Slurm cluster, use `sbatch --export=ROUTER_JAR=...,SIM_BIN=...,COMPARE_BIN=... integration/<scenario>/slurm.sh`. This is a heterogeneous job
with the router and the simulation on nodes of their own; the script header has the details.

After an intended change, replace `expected/events/` with the uncompressed events of the run
(`output/integration/<scenario>/sim/output_events/`) and check the diff.

CI: the job `integration` in `.github/workflows/ci.yml`. To add a scenario, add an entry to its matrix.

`berlin/` is no such scenario: Berlin v7.1, 1pct, iteration 0 with the router, for local tests only (it needs the svn
checkouts and has no reference events). Run `process-compose up -f integration/berlin/process-compose.yml` from the
repository root; the defaults are in its header.

`berlin-delays/` is `berlin/` with timetable snapshots: five runs, with and without drawn transit delays and with routing
before the trip or in the vehicle, compared in `summary.md`. Run `integration/berlin-delays/run.sh` from the repository
root; see its README. Local only.

`pt-delays/` is the contract test of the simulation and the router with timetable updates: the simulation streams its
timetable snapshots to the router, and the persons ask for routes on them. It needs newer versions than the other
scenarios and runs only locally for now; see its README. Its `SIM_BIN` is matsim-rust's `local_qsim_timetable_routing`
at the revision that `src/main/rust/Cargo.lock` pins, like the other scenarios. It is not in the CI matrix yet,
because the CI cannot resolve the snapshot of matsim that the router needs (`matsim 2027.0-SNAPSHOT`,
matsim-org/matsim-libs#5306); the CI installs only `local_qsim_routing` and `compare_events` so far. The Java test
`PtDelaysServerTest` uses its inputs too.

`pt-delays-rerouting/` is the same contract test with rerouting in the vehicle: on the inputs of `pt-delays/`, a
passenger who will miss a transfer asks the router in its vehicle, and the router routes it around a connection whose
delay is already in the snapshot of the request. Its `SIM_BIN` is
`local_qsim_timetable_routing` at the revision of `Cargo.lock` (option `--in-vehicle-rerouting`).
Like `pt-delays/`, it runs only locally for now; see its README.
