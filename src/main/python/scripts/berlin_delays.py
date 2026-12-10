#!/usr/bin/env python3
"""Summary of the runs of integration/berlin-delays/run.sh (Berlin v7.1 1pct, iteration 0, pt delays, rerouting).

Reads, for each run (base, base-pretrip, delays, delays-pretrip, delays-invehicle, and base-pretrip-early and
delays-pretrip-early with --early-requests; missing runs and missing files are skipped), in one of two layouts:

- local, <root>/<RUN>/ with the simulation in sim/ and one request log router/requests.csv.gz,
- cluster experiment, <dir>/runs/<run_id>/ with the simulation in output/ and one request log per router,
  routers/<node>/requests.csv.gz (all concatenated); the RUN is `variant` in params.json, runs without it are skipped.

The files of a run:

- <sim>/output_trips.csv.zst, <sim>/output_legs.csv.zst (MATSim TripsAndLegsCsvWriter),
- <sim>/instrument/instrument_process_0.csv (wall time of the simulation loop, the span simulation::run of rank 0;
  run_mobsim_phase of the controller also includes the wait at the initial barrier until all routers are up),
- the request logs of the router(s),
- <sim>/output_events/events.<rank>.xml.zst (only delays-invehicle, streamed, only two event types),
- the console output, for the preplanning horizon of the run (see horizon_of).

Writes <root>/summary.md (or <dir>/summary.md):

1. per run: pt trips, travel time, wall time of the simulation loop, preplanning horizon, routing requests, those
   with slack 0, re-asked
   and early ones (see early_request_counts) and their durations; requests per hour,
2. pairs of runs (delays vs base, delays-pretrip vs base-pretrip, delays-invehicle vs delays-pretrip, and each early
   run vs the run without early requests) per trip,
3. the limit of the forecast in delays-invehicle: requests from a vehicle whose planned connection had a departure that
   was overdue in the snapshot (scheduled before its bound b) but actually still reachable (actual >= b and > A).

Run in src/main/python:

    uv run --group analysis python scripts/berlin_delays.py ../../../output/integration/berlin-delays
    uv run --group analysis python scripts/berlin_delays.py --experiment <fetched experiment dir>
"""

from __future__ import annotations

import argparse
import io
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd
import zstandard

RUNS = ["base", "base-pretrip", "delays", "delays-pretrip", "delays-invehicle", "base-pretrip-early",
        "delays-pretrip-early"]
PAIRS = [("delays", "base"), ("delays-pretrip", "base-pretrip"), ("delays-invehicle", "delays-pretrip"),
         ("base-pretrip-early", "base-pretrip"), ("delays-pretrip-early", "delays-pretrip")]
# Logged by berlin_iterations_v7 when it marks the pt trips (--horizon until 2026-12-10, then --pretrip).
HORIZON_LINE = re.compile(r"with a preplanning horizon of (\d+) s")
EVENT_TYPES = ("TransitDriverStarts", "VehicleDepartsAtFacility")
ATTRIBUTE = re.compile(r'(\w+)="([^"]*)"')
# ids stay strings, also where they look like numbers
TRIP_IDS = {c: str for c in ("person", "trip_id", "start_link", "end_link", "first_pt_boarding_stop",
                             "last_pt_egress_stop")}
LEG_IDS = {c: str for c in ("person", "trip_id", "start_link", "end_link", "access_stop_id", "egress_stop_id",
                            "transit_line", "transit_route", "vehicle_id")}
REQUEST_IDS = {c: str for c in ("request_id", "person", "from_link", "to_link", "pt_line", "pt_route",
                                "pt_access_stop", "pt_egress_stop")}


def fmt(value: object) -> str:
    if isinstance(value, (float, np.floating)):
        return "" if np.isnan(value) else f"{value:,.2f}"
    return str(value)


def table(header: list[str], rows: list[list[object]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(fmt(cell) for cell in row) + " |" for row in rows]
    return "\n".join(lines)


def seconds(column: pd.Series) -> pd.Series:
    """HH:MM:SS (hours may exceed 24) to seconds."""
    parts = column.astype(str).str.split(":", expand=True).astype(float)
    return parts[0] * 3600 + parts[1] * 60 + parts[2]


def read_csv(path: Path, **kwargs) -> pd.DataFrame | None:
    if not path.exists():
        return None
    if path.suffix == ".zst":
        with path.open("rb") as file:
            return pd.read_csv(zstandard.ZstdDecompressor().stream_reader(file), **kwargs)
    return pd.read_csv(path, **kwargs)


def sim_dir(run: Path) -> Path:
    """Simulation output of a run: output/ in the cluster layout, sim/ in the local one."""
    return run / "output" if (run / "params.json").exists() else run / "sim"


def request_logs(run: Path) -> list[Path]:
    """Request logs of a run: one per router in the cluster layout, router/requests.csv.gz in the local one."""
    if (run / "params.json").exists():
        return sorted(run.glob("routers/*/requests.csv.gz"))
    return [run / "router" / "requests.csv.gz"]


def experiment_runs(experiment: Path) -> dict[str, Path]:
    """Runs of a cluster experiment by their `variant` in params.json (runs without a known variant are skipped)."""
    runs = {}
    for params in sorted((experiment / "runs").glob("*/params.json")):
        variant = json.loads(params.read_text()).get("variant")
        if variant in RUNS:
            runs[variant] = params.parent
        else:
            print(f"skipping {params.parent.name}: unknown variant {variant!r}")
    return {n: runs[n] for n in RUNS if n in runs}


def horizon_of(run: Path) -> float:
    """Preplanning horizon in s of a run, from the line of berlin_iterations_v7 in its console output: slurm-*.log in
    the cluster layout, <RUN>.log next to the run directory in the local one. NaN if there is none (no requests before
    the trips, or no log)."""
    logs = sorted(run.glob("slurm-*.log")) if (run / "params.json").exists() else [run.parent / f"{run.name}.log"]
    for log in logs:
        if log.exists():
            with log.open(errors="replace") as lines:
                for line in lines:
                    if match := HORIZON_LINE.search(line):
                        return float(match.group(1))
    return np.nan


def load_trips(run: Path) -> pd.DataFrame | None:
    trips = read_csv(sim_dir(run) / "output_trips.csv.zst", sep=";", dtype=TRIP_IDS)
    if trips is not None:
        trips["dep"] = seconds(trips["dep_time"])
        trips["trav"] = seconds(trips["trav_time"])
        trips["arrival"] = trips["dep"] + trips["trav"]
    return trips


def load_legs(run: Path) -> pd.DataFrame | None:
    legs = read_csv(sim_dir(run) / "output_legs.csv.zst", sep=";", dtype=LEG_IDS)
    if legs is not None:
        legs["dep"] = seconds(legs["dep_time"])
        legs["end"] = legs["dep"] + seconds(legs["trav_time"])
    return legs


def load_requests(run: Path) -> pd.DataFrame | None:
    logs = [read_csv(path, dtype=REQUEST_IDS) for path in request_logs(run)]
    logs = [log for log in logs if log is not None]
    return pd.concat(logs, ignore_index=True) if logs else None


def loop_seconds(run: Path) -> float:
    """Wall time of the simulation loop: the span simulation::run of rank 0."""
    path = sim_dir(run) / "instrument" / "instrument_process_0.csv"
    if not path.exists():
        return np.nan
    data = pd.read_csv(path)
    loop = data[(data["target"] == "matsim_rust::simulation::simulation") & (data["func_name"] == "run")]
    return loop["duration_ns"].sum() / 1e9


def line_sequences(legs: pd.DataFrame) -> pd.Series:
    """Sequence of transit lines per trip_id (trips without pt legs are absent)."""
    pt = legs[legs["transit_line"].notna()].sort_values("dep")
    return pt.groupby("trip_id")["transit_line"].agg(tuple)


def read_events(run: Path) -> dict[str, pd.DataFrame] | None:
    """Stream the events of all ranks; keep only the two types needed for the forecast limit."""
    files = sorted((sim_dir(run) / "output_events").glob("events.*.xml.zst"))
    if not files:
        return None
    starts, departs = [], []
    for path in files:
        with path.open("rb") as file:
            for line in io.TextIOWrapper(zstandard.ZstdDecompressor().stream_reader(file), encoding="utf-8"):
                for kind in EVENT_TYPES:
                    if f'type="{kind}"' in line:
                        break
                else:
                    continue
                a = dict(ATTRIBUTE.findall(line))
                time = float(a["time"])
                if kind == "TransitDriverStarts":
                    starts.append((a["vehicleId"], a["transitLineId"], a["transitRouteId"]))
                else:
                    departs.append((time, a["vehicle"], a["facility"], float(a.get("delay", 0))))
    return {
        "starts": pd.DataFrame(starts, columns=["vehicle", "line", "route"]).drop_duplicates("vehicle"),
        "departs": pd.DataFrame(departs, columns=["time", "vehicle", "facility", "delay"]),
    }


# 1. per run

def early_request_counts(requests: pd.DataFrame, horizon: float) -> tuple[int, int, int]:
    """Counts (slack 0, re-asked, early) of the requests of a run for the early requests of matsim-rust
    (`--early-requests`):

    - slack 0: departure_time == now, the agent asks at its departure itself and waits for the answer,
    - early: requests with slack departure_time - now > horizon (a normal request goes out at the wake-up, planned end
      minus the horizon, or later), or sent before the midpoint between departure_time and arrival of the previous
      request of the same person if that one ends where they start (a normal request goes out at the arrival at the
      earliest, an early one at the departure of the trip before). Early requests after a trip without a request and
      with slack <= horizon are not found, so this is a lower bound. horizon is that of the run (horizon_of); with
      NaN, only the second rule applies,
    - re-asked: early requests whose next request of the same person has the same from_link and to_link: the agent
      dropped the answer (it departed outside the tolerance) and asked again. Requests of the rerouting in the vehicle
      start at the transfer stop, so they do not pair with the request of their trip. Pairs of other requests with the
      same links (trips with from == to, the same trip twice with another mode in between) are not counted.

    The requests of a person are ordered by `now`, then by `arrival_ns` if the log has it."""
    order = ["person", "now"] + (["arrival_ns"] if "arrival_ns" in requests.columns else [])
    req = requests.sort_values(order, kind="stable")
    prev = req.groupby("person", sort=False)[["from_link", "to_link", "departure_time", "arrival"]].shift()
    nxt = req.groupby("person", sort=False)[["from_link", "to_link"]].shift(-1)
    slack0 = int((req["departure_time"] == req["now"]).sum())
    midpoint = (prev["departure_time"] + prev["arrival"]) / 2
    early = ((req["departure_time"] - req["now"] > horizon)
             | ((prev["to_link"] == req["from_link"]) & (req["now"] < midpoint)))
    re_asked = early & (req["from_link"] == nxt["from_link"]) & (req["to_link"] == nxt["to_link"])
    return slack0, int(re_asked.sum()), int(early.sum())


def run_table(runs: dict[str, Path], trips: dict, requests: dict) -> str:
    rows = []
    for name, run in runs.items():
        pt = trips[name][trips[name]["main_mode"] == "pt"]["trav"] if trips.get(name) is not None else None
        req = requests.get(name)
        row = [name, len(pt) if pt is not None else "", pt.mean() if pt is not None else "",
               pt.median() if pt is not None else "", loop_seconds(run), horizon_of(run)]
        if req is None or req.empty:
            row += [0 if req is not None else ""] + [""] * 16
        else:
            row += [len(req), (req["status"] != "ok").sum(), *early_request_counts(req, horizon_of(run))]
            for column in ("routing_ms", "wait_ms", "total_ms"):
                x = req[column]
                row += [x.mean(), x.median(), x.quantile(0.95), x.max()]
        rows.append(row)
    header = ["run", "pt trips", "mean pt trav [s]", "median pt trav [s]", "sim loop [s]", "horizon [s]", "requests",
              "failed",
              "slack 0", "re-asked", "early"]
    header += [f"{c} {s}" for c in ("routing", "wait", "total") for s in ("mean", "p50", "p95", "max")]
    text = table(header, rows)
    hours = {n: (r["now"] // 3600).astype(int).value_counts() for n, r in requests.items() if r is not None}
    hourly = pd.DataFrame(hours).fillna(0).astype(int).sort_index()
    if not hourly.empty:
        text += "\n\nRequests per hour of simulation time (`now` // 3600):\n\n"
        text += table(["hour"] + list(hourly.columns), [[h] + list(r) for h, r in hourly.iterrows()])
    return text


# 2. pairs

def pair_table(trips: dict, legs: dict) -> str:
    rows = []
    for a, b in PAIRS:
        if trips.get(a) is None or trips.get(b) is None:
            rows.append([f"{a} - {b}", "missing"] + [""] * 8)
            continue
        m = trips[a].merge(trips[b], on="trip_id", suffixes=("_a", "_b"))
        m = m[(m["main_mode_a"] == "pt") | (m["main_mode_b"] == "pt")].copy()
        diff = m["trav_a"] - m["trav_b"]
        sequences = [line_sequences(legs[x]) if legs.get(x) is not None else None for x in (a, b)]
        if all(s is not None for s in sequences):
            sa = m["trip_id"].map(sequences[0])
            sb = m["trip_id"].map(sequences[1])
            different_lines = sum(not (x == y or (pd.isna(x) and pd.isna(y))) for x, y in zip(sa, sb))
            lines = f"{different_lines / max(len(m), 1):.1%}"
        else:
            lines = ""
        rows.append([f"{a} - {b}", len(m), f"{(diff != 0).mean():.1%}", diff.mean(),
                     *(diff.quantile(q) for q in (0.05, 0.5, 0.95)), lines,
                     int((m["main_mode_a"] != m["main_mode_b"]).sum()), diff.sum() / 3600])
    header = ["pair a - b", "pt trips", "different trav time", "mean diff [s]", "p5", "p50", "p95",
              "different line sequence", "different main mode", "sum diff [h]"]
    return table(header, rows)


# 3. forecast limit

def forecast_limit(runs: dict[str, Path], trips: dict, legs: dict, requests: dict, interval: float) -> str:
    inv, pre = "delays-invehicle", "delays-pretrip"
    if any(x.get(inv) is None for x in (trips, legs)) or trips.get(pre) is None or legs.get(pre) is None:
        return "Needs delays-invehicle and delays-pretrip (trips and legs); skipped."
    req = requests.get(inv)
    if req is None or req.empty:
        return "No requests in delays-invehicle; skipped."
    events = read_events(runs[inv])
    if events is None:
        return "No events in delays-invehicle; skipped."

    # in-vehicle requests: `now` lies in a pt leg of the person that ends at the link of the request, the transfer
    # stop S (the legs of rust have no vehicle id; a request before the next trip starts at an activity)
    r = req.reset_index().rename(columns={"index": "row"})
    pt_legs = legs[inv][legs[inv]["transit_line"].notna()]
    cand = r.merge(pt_legs, on="person", suffixes=("", "_leg"))
    cand = cand[(cand["dep"] <= cand["now"]) & (cand["now"] <= cand["end"]) & (cand["end_link"] == cand["from_link"])]
    cand = cand.drop_duplicates("row").copy()
    text = (f"Requests in delays-invehicle: {len(r)}, in a transit vehicle (`now` in a pt leg of the person that "
            f"ends at `from_link`): {len(cand)}, others: {len(r) - len(cand)}.\n\n")
    cand["S"] = cand["egress_stop_id"]
    cand["A"] = cand["departure_time"]
    cand["b"] = cand["snapshot_id"] * interval

    # planned connection: next pt leg after the one that egresses at S in delays-pretrip
    planned = {}
    for trip_id, group in legs[pre][legs[pre]["transit_line"].notna()].sort_values("dep").groupby("trip_id"):
        stops, lines, access = list(group["egress_stop_id"]), list(group["transit_line"]), list(group["access_stop_id"])
        for i, stop in enumerate(stops[:-1]):
            planned.setdefault((trip_id, stop), (lines[i + 1], access[i + 1]))
    keys = list(zip(cand["trip_id"], cand["S"]))
    cand["L"] = [planned.get(k, (None, None))[0] for k in keys]
    cand["S2"] = [planned.get(k, (None, None))[1] for k in keys]
    matched = cand[cand["L"].notna()].copy()

    # potentially affected: scheduled before b, actual >= b and > A
    d = events["departs"].merge(events["starts"][["vehicle", "line"]], on="vehicle")
    d["scheduled"] = d["time"] - d["delay"]
    by_key = {k: g for k, g in d.groupby(["line", "facility"])}
    found = []
    for row in matched.itertuples():
        g = by_key.get((row.L, row.S2))
        hit = None
        if g is not None and not np.isnan(row.b):
            ok = g[(g["scheduled"] < row.b) & (g["time"] >= row.b) & (g["time"] > row.A)]
            if len(ok):
                hit = ok.sort_values("time").iloc[0]
        found.append(hit)
    matched["affected"] = pd.Series([h is not None for h in found], index=matched.index, dtype=bool)
    matched["scheduled"] = [h["scheduled"] if h is not None else np.nan for h in found]
    matched["actual"] = [h["time"] if h is not None else np.nan for h in found]

    arrival = trips[pre].set_index("trip_id")["arrival"]
    matched["arrival_diff"] = matched["trip_id"].map(trips[inv].set_index("trip_id")["arrival"]) \
        - matched["trip_id"].map(arrival)
    rows = []
    for label, sel in (("potentially affected", matched[matched["affected"]]), ("all matched", matched)):
        x = sel["arrival_diff"].dropna()
        rows.append([label, len(sel), int((x > 0).sum()), int((x == 0).sum()), int((x < 0).sum()), x.mean()])
    text += f"In-vehicle requests: {len(cand)}, matched to a planned connection: {len(matched)}, " \
            f"without match: {len(cand) - len(matched)}, potentially affected: {int(matched['affected'].sum())}.\n\n"
    text += "Arrival in delays-invehicle against delays-pretrip (per request):\n\n"
    text += table(["set", "requests", "later", "equal", "earlier", "mean diff [s]"], rows)
    examples = matched[matched["affected"]].head(10)
    if len(examples):
        text += "\n\nExamples of potentially affected requests:\n\n"
        text += table(["person", "trip", "S", "L", "A", "b", "scheduled", "actual", "arrival diff [s]"],
                      [[e.person, e.trip_id, e.S, e.L, e.A, e.b, e.scheduled, e.actual, e.arrival_diff]
                       for e in examples.itertuples()])
    text += ("\n\nNote: the condition approximates the rule of the forecast (overdue in the snapshot, "
             "decision D02 of docs/exogenous-pt-delays.md). If not even the arrival at S' is observed, "
             "the forecast departure is a bit above b. Departures are matched by line and stop facility, so a stop "
             "that serves both directions of a line may count a departure in the other direction.")
    return text


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("root", type=Path, nargs="?", help="output/integration/berlin-delays (local layout)")
    parser.add_argument("--experiment", type=Path, help="fetched cluster experiment (runs/<run_id>/), instead of root")
    parser.add_argument("--interval", type=float, default=60, help="snapshot interval in s (b = snapshot_id * interval)")
    args = parser.parse_args()
    if (args.root is None) == (args.experiment is None):
        parser.error("give either root or --experiment")
    if args.experiment is not None:
        args.root = args.experiment
        runs = experiment_runs(args.root)
    else:
        runs = {n: args.root / n for n in RUNS if (args.root / n).is_dir()}
    trips = {n: load_trips(r) for n, r in runs.items()}
    legs = {n: load_legs(r) for n, r in runs.items()}
    requests = {n: load_requests(r) for n, r in runs.items()}

    out = [f"# Berlin delays\n\nroot: `{args.root}`  \nruns found: {', '.join(runs) or 'none'}  \n"
           f"snapshot interval: {args.interval:g} s\n",
           "## Runs\n", run_table(runs, trips, requests),
           "\n## Pairs\n\nDifference a - b of the travel time of the trips that are pt in a or b.\n",
           pair_table(trips, legs),
           "\n## Forecast limit in delays-invehicle\n", forecast_limit(runs, trips, legs, requests, args.interval)]
    (args.root / "summary.md").write_text("\n".join(out) + "\n")
    print(f"wrote {args.root / 'summary.md'}")


if __name__ == "__main__":
    main()
