#!/usr/bin/env bash
# The five runs of integration/berlin-delays, one after the other, then the comparison. Run from the repository root:
#
#   integration/berlin-delays/run.sh [RUN ...]      (default: the five runs of ALL)
#
# Runs: base, base-pretrip, delays, delays-pretrip, delays-invehicle (see README.md), and on request
# base-pretrip-early and delays-pretrip-early: base-pretrip and delays-pretrip with --early-requests 5 (agents ask early
# for the trip after a late arrival). They are sequential, because
# the router listens on port 50051, and take a few minutes each. A run whose output directory exists is refused;
# nothing is deleted. process-compose shows its TUI, so run this in a terminal to follow the progress; without one, set
# PC_DISABLE_TUI=true. The console output of each run is in output/integration/berlin-delays/<RUN>.log.
#
# Passed through to process-compose.yml: ROUTER_JAR, SIM_BIN, ROUTER_THREADS, INTERVAL, INFORMATION_DELAY.
# MATSim-Berlin jar for the trips tables: MATSIM_BERLIN_JAR, default the newest ../matsim-berlin/matsim-berlin-7.1-SNAPSHOT-*.jar.
set -euo pipefail

# Model D01 of docs/exogenous-pt-delays.md, applied to all pt departures.
DELAYS="--stop-delay-probability 0.446 --stop-delay-mean 180 --stop-delay-seed 1"

OUT=output/integration/berlin-delays
ALL=(base base-pretrip delays delays-pretrip delays-invehicle)
EXTRA=(base-pretrip-early delays-pretrip-early)

run_settings() { # sets HORIZON and SIM_ARGS for the run $1
  HORIZON=""
  SIM_ARGS=""
  case "$1" in
    base) ;;
    base-pretrip) HORIZON=600 ;;
    delays) SIM_ARGS="$DELAYS" ;;
    delays-pretrip) HORIZON=600; SIM_ARGS="$DELAYS" ;;
    delays-invehicle) HORIZON=600; SIM_ARGS="$DELAYS --in-vehicle-rerouting" ;;
    base-pretrip-early) HORIZON=600; SIM_ARGS="--early-requests 5" ;;
    delays-pretrip-early) HORIZON=600; SIM_ARGS="$DELAYS --early-requests 5" ;;
    *) echo "Unknown run '$1'. Usage: $0 [${ALL[*]} ${EXTRA[*]}]" >&2; exit 2 ;;
  esac
}

RUNS=("$@")
[ ${#RUNS[@]} -gt 0 ] || RUNS=("${ALL[@]}")
for r in "${RUNS[@]}"; do run_settings "$r"; done # check the names before the first run

if [ -z "${MATSIM_BERLIN_JAR:-}" ]; then
  MATSIM_BERLIN_JAR=$(ls -t ../matsim-berlin/matsim-berlin-7.1-SNAPSHOT-*.jar 2>/dev/null | head -1 || true)
fi
if [ ! -f "${MATSIM_BERLIN_JAR:-}" ]; then
  echo 'No matsim-berlin jar, build it in ../matsim-berlin or set MATSIM_BERLIN_JAR.' >&2
  exit 1
fi

for r in "${RUNS[@]}"; do
  if [ -e "$OUT/$r" ]; then
    echo "$OUT/$r exists, delete it first." >&2
    exit 1
  fi
done

mkdir -p "$OUT"
for r in "${RUNS[@]}"; do
  run_settings "$r"
  echo "=== $r (horizon: ${HORIZON:-none}, sim args: ${SIM_ARGS:-none})"
  export RUN="$r" SIM_ARGS
  if [ -n "$HORIZON" ]; then export HORIZON; else unset HORIZON; fi
  set +e
  process-compose --no-server up -f integration/berlin-delays/process-compose.yml
  status=$?
  set -e
  mv "$OUT/process-compose.log" "$OUT/$r.log"
  unset RUN SIM_ARGS HORIZON
  if [ "$status" -ne 0 ]; then
    echo "Run $r failed (exit $status), see $OUT/$r.log." >&2
    exit 1
  fi
  if grep -q 'breaks the contract' "$OUT/$r.log"; then
    echo "Run $r: the log contains 'breaks the contract', see $OUT/$r.log." >&2
    exit 1
  fi
  grep -q 'Timetable stream ended' "$OUT/$r.log" || echo "Warning: run $r: no 'Timetable stream ended' in the log." >&2
  lines=$(gzip -dc "$OUT/$r/router/requests.csv.gz" | wc -l)
  echo "Run $r: $((lines - 1)) routing requests"
  java -cp "$MATSIM_BERLIN_JAR" org.matsim.application.analysis.population.TripsAndLegsCsvWriter \
    --run-directory "$OUT/$r/sim"
done

(cd src/main/python && uv run --group analysis python scripts/berlin_delays.py ../../../output/integration/berlin-delays)
