# Profiling runs on the cluster

A run of `berlin_iterations_v7` is defined by scenario size (`pct`), number of partitions (`parts`), partition
method (`method`), scoring on/off (`scoring`), event writing on/off (`events`) and optionally the global sync
(`global_sync`, default off), the traffic dynamics (`traffic`), the link dynamics (`link`), the random seed (`seed`)
and a named argument set (`variant`).

## 1. Partition networks (locally)

```bash
scripts/partition-networks.sh metis "1 3 10" 1 192
```

writes `shared-svn/projects/rust-qsim/berlin-v7.1/network/berlin-v7.1-<pct>pct.network.<method>.<NNN>.xml.zst`
(`partitions_root` and `network_pattern` in `cluster.toml` point there).

Partition methods are YAML files in `input/partitioning/` (a serialized `PartitionMethod`). The file stem is the
method label in file names and experiment definitions. A new method is a new file, e.g. `metis-uf1.03.yml`.

## 2. Submit an experiment (on the cluster)

```bash
cd src/main/rust && cargo build --release && cd -
uv run scripts/cluster/cluster.py submit experiments/example.toml --dry-run
uv run scripts/cluster/cluster.py submit experiments/example.toml
```

`uv run` uses the Python version and environment from `pyproject.toml`/`uv.lock` in the repository root and
creates `.venv` on first use (`uv sync` does that explicitly).

- `iterations = 10` at the top level of an experiment sets the number of iterations of all runs (passed as
  `controller.last_iteration=9`). Without it, the binary runs its default of two iterations.
- A grid value can be an inclusive range: `parts = { from = 1, to = 64 }` (optional `step`).
- `global_sync = [true]` in a `[[grid]]` block sets `computational_setup.global_sync=true` (through `EXTRA_ARGS` in
  `run.env`): all partitions wait at a barrier in every time step. Without the key it is off, and the run ids are the
  same as before; with it on, they end in `_gsync-on_r<rep>`. Rust only.
- `traffic` (`queue` | `kinematicWaves`), `link` (`FIFO` | `PassingQ`) and `seed` (integer) in a `[[grid]]` block set
  the traffic dynamics, link dynamics and random seed (`TRAFFIC_DYNAMICS`, `LINK_DYNAMICS`, `SEED` in `run.env`; rust
  `--set qsim.traffic_dynamics=…`, `qsim.link_dynamics=…`, `computational_setup.random_seed=…`, DSim
  `--config:dsim.trafficDynamics=…`, `dsim.linkDynamics=…`, `global.randomSeed=…`). Without the keys nothing is
  passed, the value of the config applies, and the run ids are the same as before. With them, the run ids get
  `_traffic-<queue|kw>`, `_link-<fifo|pq>` and `_seed-<n>` before `_r<rep>`, e.g.
  `1pct_metis-minconn-const_p008_score-on_events-off_traffic-kw_link-pq_seed-1_r1`. The values are case-insensitive
  and the short forms are accepted too (also by `--only traffic=kw`). They are in `params.json`, and `runs.csv` has
  their columns if a run of the experiment sets them.
- `variant` in a `[[grid]]` block selects a named argument set of the top-level table `[variants]` (names `[a-z0-9-]+`,
  values lists of strings), e.g. `[variants]` with `base = []` and `delays = ["--stop-delay-probability", "0.446"]`
  and `variant = ["base", "delays"]` in the grid. The arguments of a variant follow `extra_args` in `EXTRA_ARGS`; both
  are in `params.json` (`extra_args` as the full list of the run, `variant` as its name). Without the key the run ids
  are the same as before; with it they get `_variant-<name>` after `_seed-<n>` (before `_r<rep>`), and `--only
  variant=<name>` works. Example: `experiments/berlin-delays.toml`.
- `comment = """..."""` at the top level is a free-text description (Markdown). Every submission writes it to
  `description.md` in the experiment directory, together with the binaries and commits of `build_info.json`. `fetch`
  copies it into runs-svn. The comments of earlier submissions remain in the copies `experiment.<timestamp>.toml`.
- `config = "input/{version}/...{pct}..."` at the top level replaces the `config_pattern` of the settings, and a
  `[run_env]` table replaces single `[run_env]` values of the settings (same `{version}`/`{pct}` replacement and path
  resolution). `[pct.<n>]` of the settings still applies on top. Example: `experiments/validation-it100.toml` (nopt
  configs, `PLANS` without routes).
- `extra_args = ["--set", "a.b=c", ...]` at the top level is appended to the command of every run (`EXTRA_ARGS`, after
  the arguments of `run-sim.sh` and of `global_sync`). The arguments are engine-specific, so an experiment with
  `extra_args` is for one engine only. They are in `params.json`.
- Unknown top-level keys are an error (e.g. a misspelled `extra_args`).

- Runs that are already in `manifest.csv` are skipped, so submitting again only adds new runs (e.g. after
  increasing `repetitions` or adding values to the grid). To resubmit a run, delete its line from `manifest.csv`.
- `--only pct=1 --only parts=16,32` submits a subset.
- The binary is copied into the experiment directory, so rebuilding does not affect queued jobs. If the build
  changed since the last submission of the experiment, `--update-binary` is required. The same holds for the jar of
  `TRIPS_JAR` (copied to `trips-jar/<sha12>/`).
- `--dry-run` also prints the `run.env` of the first run (with the original binary and jar, which `submit` copies).
- All jobs of an experiment have the experiment name as job name: `squeue --me --name example`,
  `scancel --name example`. The run id is in the job comment.

Paths and Slurm settings are in `scripts/cluster/cluster.toml`.

`pct = 0` is an empty population on the same network and partitions, to measure the synchronization without agents.
Rust uses `input/v7.1/berlin-v7.1.0pct.config.yml` (the 1pct inputs without a population path), DSim the 1pct config
with the empty `input/v7.1/berlin-v7.1-0pct.plans.xml`.

### DSim (Java)

The same runs with DSim, branch `ph/v7.1.1-dsim` of matsim-berlin (see `README-dsim-benchmark.md` there), use the
settings `cluster-dsim.toml`. They use the same partitioned networks as rust.

```bash
cd ../matsim-berlin && ./mvnw clean package -DskipTests && cd -
uv run scripts/cluster/cluster.py --settings scripts/cluster/cluster-dsim.toml submit experiments/dsim-scaling.toml --dry-run
uv run scripts/cluster/cluster.py --settings scripts/cluster/cluster-dsim.toml collect dsim-scaling
```

- `binary` may be a glob pattern, the newest match is used (the jar name contains the git commit).
- `[run_env]` is written to `run.env` (`{version}` and `{pct}` are replaced). With `ENGINE = "dsim"`, `run-sim.sh` starts
  the jar. Inputs (`PLANS`, ...) are checked on submission. Path values may be glob patterns too (newest match).
- `[pct.<n>]` replaces `config_pattern` (`config = ...`) and single `[run_env]` values (`[pct.<n>.run_env]`) for one
  pct. `cluster-dsim.toml` uses it for 0pct, which has no scenario of its own in public-svn.
- `PLANS`, `VEHICLES` and `FACILITIES` are optional (otherwise those of the config). `SCORING_CONFIG` is passed as
  `--scoring-config` of `OpenBerlinDSimBenchmark` (needed by the current jar of `ph/v7.1.1-dsim`).
- DSim always scores, so `scoring = false` is not supported.
- The stopwatch has a resolution of one second. Phase times in ms per iteration:
  `python3 ../matsim-berlin/src/main/python/dsim_phase_times.py <run_dir>/output/*.logfile.log <run_dir>/phases.csv`

### Validation inputs (rust and DSim on the same XML files)

`cluster-validation.toml` (rust) and `cluster-validation-dsim.toml` (DSim) use the configs
`input/v7.1/berlin-v7.1.<pct>pct.{pt,nopt}.config.yml` and `input/v7.1/berlin-v7.1-<pct>pct.{pt,nopt}.dsim.config.xml`,
which read the same files (see `input/v7.1/README.md`); `pt` is the default, an experiment selects `nopt` with `config`.
Experiments: `validation-it0` / `dsim-validation-it0` / `qsim-validation-it0` (iteration 0 with the calibrated plans;
DSim and QSim with traffic x link dynamics, rust queue/PassingQ) and `validation-it100` / `dsim-validation-it100` /
`qsim-validation-it100` (101 iterations from plans without routes, queue/PassingQ, seed 1). QSim runs use
`cluster-validation-qsim.toml`. The rust configs set `global_sync: true` (the pt runs need it; the results of rust do
not depend on it). Earlier rust runs (without global sync or with older matsim-rust) are in `experiments/archive/`
and `<out_root>/archive/`.

```bash
uv run scripts/cluster/cluster.py --settings scripts/cluster/cluster-validation.toml submit experiments/validation-it0.toml --dry-run
uv run scripts/cluster/cluster.py --settings scripts/cluster/cluster-validation-dsim.toml submit experiments/dsim-validation-it0.toml --dry-run
```

- rust: `PLANS` in `run.env` is passed as `--set population.path=…`. With `TRIPS_JAR` (a matsim-berlin jar, set in
  `cluster-validation.toml`), `run-sim.sh` runs MATSim's `TripsAndLegsCsvWriter --run-directory <run_dir>/output`
  after a successful simulation, in the same job: it writes `output_trips.csv.zst` and `output_legs.csv.zst` from
  `output_experienced_plans.xml.zst`. `result.json` then also has `sim_end` and `sim_elapsed_s` (the simulation
  alone), and `runs.csv` has these columns too. If the trips writer fails, the run has a non-zero exit code.
- DSim: `SCORING_CONFIG` is the scoring file of shared-svn (the same as in the rust configs); vehicles and facilities
  come from the configs.
- `[fetch] extra_files` add the trips files (`runs/*/output/output_trips.csv.zst`, DSim
  `runs/*/output/*.output_trips.csv.zst`).

### Runs with external pt routers

`scripts/cluster/run-routing.sh` runs a rust simulation together with external pt routers as a heterogeneous Slurm
job: component 0 is the simulation on one node, component 1 the routers, one per node. The settings
`cluster-routing.toml` select it (`[slurm] script = "run-routing.sh"`), set the number of router nodes
(`[slurm] routers = 1`) and set the router in `[run_env]`. `cluster.py` then submits
`sbatch … --nodes=1 --ntasks=1 : --nodes=<routers> --ntasks=<routers> run-routing.sh <run_dir>`.

```bash
uv run scripts/cluster/cluster.py --settings scripts/cluster/cluster-routing.toml submit experiments/<x>.toml --dry-run
```

```toml
[run_env]
ROUTER_JAR = "./parallel-qsim-berlin-1.0-*.jar"     # newest match, copied to router-jar/<sha12>/ like the binary
ROUTER_CONFIG = "./input/{version}/berlin-{version}-{pct}pct.pt.dsim.config.xml"  # with ./, so that it is resolved as a path
ROUTER_THREADS = 192                                # optional, default: the CPUs of a router node
ROUTER_MEMORY = "400g"                              # optional, maximum heap of a router
HORIZON = 600                                       # optional: --horizon, preplanning horizon of the pt trips in s
WORKER_THREADS = 4                                  # optional: computational_setup.adapter_worker_threads
ROUTER_ARGS = "--request-log"                       # optional: extra arguments of every router (here the request log)
```

The jar is the one of this repository (`./mvnw package`, main class `org.matsim.routing.RoutingServer`). Another
router: instead of `ROUTER_JAR`, set `ROUTER_CLASSPATH` (a jar, copied to `router-classpath/<sha12>/`; a class path
with several entries, separated by `:`, is passed as written and must then be absolute) and `ROUTER_CLASS` (its main
class). Any router works that takes the options `--config`, `--threads`, `--port` and `--output`, opens its port only
when it is ready and ends on `Shutdown`, as `org.matsim.routing.RoutingServer` does.

`run-routing.sh` starts both components with one `srun` as one heterogeneous job step (`srun … sim : … router`), each
task with all CPUs of its node. So simulation and routers start and end together:

1. All tasks start together. The simulation gets `--router-ip http://<node>.ib.hlrn.de:50051 …` (`ROUTER_DOMAIN`
   changes the domain) and retries each connection for up to `computational_setup.retry_time_seconds` (default
   600 s). A router opens its port only when its routing threads are ready.
2. If a task ends with an error, Slurm stops all tasks (`--kill-on-bad-exit`).
3. Otherwise the step ends with its last task: the simulation sends `Shutdown` to the routers as the last thing it
   does, after writing its output, and the routers end right after.
4. `scancel` and the time limit stop the whole step. `result.json` is written as by `run-sim.sh`.

The console output of all tasks goes into `slurm-<jobid>.log`, prefixed with the task number (`--label`): `0:` for
the simulation, `1:`, `2:`, ... for the routers. Router output is in `runs/<run_id>/routers/<node>/`.

Without Slurm, start the router and the simulation in two terminals (`./mvnw package` writes the jar to the
repository root):

```bash
# Terminal 1, from the repository root
java -jar parallel-qsim-berlin-1.0-*.jar --config /path/to/router-config.xml --threads 8 --port 50051

# Terminal 2, from the repository root
src/main/rust/target/debug/berlin_iterations_v7 --config /path/to/simulation.yml 8 \
    --router-ip http://localhost:50051 --horizon 600
```

The simulation ends the router with `Shutdown`. A prepared run directory also works with `run-sim.sh` and
`EXTRA_ARGS=(--router-ip http://localhost:50051 --horizon 600)` in its `run.env`.

Outlook (not built yet): to use Apptainer, put `apptainer exec --bind <dirs> <image.sif>` before the programs in the
`srun` of `run-routing.sh` (on Lise after `module load apptainer/1.4.5`). Apptainer uses the network of the node, so ports
and addresses stay the same, and Slurm still starts and stops the tasks.

## 3. Collect results

```bash
uv run scripts/cluster/cluster.py collect example
```

writes `<out_root>/example/runs.csv` with the parameters, Slurm state, elapsed time and peak memory (`sacct`) and
`result.json` of every run. `run_dir` is relative to the experiment directory.

## 4. Fetch results into runs-svn (locally)

```bash
uv run scripts/cluster/cluster.py fetch example --dry-run
uv run scripts/cluster/cluster.py fetch example
uv run scripts/cluster/cluster.py --settings scripts/cluster/cluster-dsim.toml fetch dsim-scaling
```

runs `collect` on the cluster, copies the evaluation files (`FETCH_FILES` in `cluster.py`: metadata, `result.json`,
Slurm logs, rust `instrument/`, DSim stats and logs) with rsync into `<target>/<experiment>/` and schedules them for
addition in svn. It does not commit. Binary snapshots, plans, events, `ITERS/` and per-process logs stay on the
cluster. Fetching again only copies new or changed files.

- `[fetch]` in the settings: `host` (ssh alias), `remote_repo` (this repository on the cluster, relative to `~`),
  `target` (local runs-svn directory) and optionally `extra_files` (more patterns, e.g.
  `"runs/*/output/runtimes-*/tasks.csv"`).
- An experiment outside `out_root` is given as a directory relative to the repository on the cluster, e.g.
  `fetch output/experiments/archive/scaling` (stored as `<target>/archive/scaling`).
- `--no-collect` skips `collect`. `run_dir` in `runs.csv` of older versions of `collect` is rewritten to
  `runs/<run_id>`.
- Commit the target directory, e.g. `svn commit -m '...' ~/runs-svn/matsim-rust/iterations-vs-dsim-2026`.

## Layout

```
<out_root>/<experiment>/
    description.md                # comment of the definition, binaries and commits (only with comment)
    experiment.<timestamp>.toml   # copy of the definition at every submission
    build_info.json               # git commit and dirty flag of both repositories per binary
    bin/<sha12>/berlin_iterations_v7
    trips-jar/<sha12>/matsim-berlin-*.jar   # only with TRIPS_JAR
    router-jar/<sha12>/parallel-qsim-berlin-*.jar   # only with ROUTER_JAR
    router-classpath/<sha12>/*.jar  # only with ROUTER_CLASSPATH (a single jar)
    manifest.csv                  # run_id, job_id, submitted_at
    runs.csv                      # written by collect
    runs/<run_id>/                # e.g. 1pct_metis_p016_score-on_events-off_r1
        params.json  run.env
        slurm-<jobid>.log         # run-routing.sh: output of all tasks, prefixed with the task number
        result.json               # job_id, node, start, end, elapsed_s, [sim_end, sim_elapsed_s,] exit_code
        output/                   # simulation output (instrument/, logs/, ...)
        routers/<node>/           # only run-routing.sh: output of the router on <node>
```

`result.json` is written by `run-sim.sh` (or `run-routing.sh`) when the job ends, also on failure, `scancel` and time limit. If it is
missing, the job is pending, running or was killed hard; `collect` also reports the state from `sacct`.

On Lise, `sacct` reports no useful memory usage (MaxRSS of the batch step is 0), so `max_rss_mb` is not meaningful there.

## Running a single run by hand

`run-sim.sh` reads everything from `<run_dir>/run.env` (absolute paths, the script changes into the run directory)
and also works without Slurm: `scripts/cluster/run-sim.sh <run_dir>`.

```bash
BIN=/path/to/src/main/rust/target/release/berlin_iterations_v7
CONFIG=/path/to/input/v7.1/berlin-v7.1.1pct.config.yml
NUM_PARTS=4
NETWORK=/path/to/shared-svn/projects/rust-qsim/berlin-v7.1/network/berlin-v7.1-1pct.network.metis.004.xml.zst
SCORING_MODE=disabled
WRITE_EVENTS=none
PLANS=/path/to/plans.binpb                                   # optional, also TRAFFIC_DYNAMICS, LINK_DYNAMICS, SEED, TRIPS_JAR
EXTRA_ARGS=(--set controller.last_iteration=0)               # optional
```

The header of `run-sim.sh` lists all variables.

## Profiling with hotpath

`scripts/cluster/hotpath.sh [name]` (on the login node, in the repository root) builds `berlin_iterations_v7` with
`--features hotpath` into `src/main/rust/target/hotpath` (`target/release` stays as it is) and submits one job that runs
a few cases one after the other on the same node: 1 % and 3 % at 32, 96 and 192 partitions with hotpath, and the plain
binaries of scaling-v4 and scaling-v3 for comparison. The cases are at the top of the script; their `run.env` is
copied from the runs of scaling-v4. Output: `output/hotpath/<name>/runs/<case>/`, with `hotpath.json` (wall time and
calls of the functions marked with `#[hotpath::measure]` in matsim-rust, summed over all threads, plus the channels
and the CPU usage per thread). The header of the script has the rsync command to fetch the results.
