#!/usr/bin/env python3
"""Evaluation of the mobsim investigation (experiments/mobsim-*.toml, berlin-delays): where does the wall time of the
simulation loop go?

For each fetched cluster experiment dir (runs/<run_id>/params.json), writes <dir>/investigation.md and prints its path.
Runs are grouped by setting, the run id without the trailing `_r<n>`. Tables (missing data is skipped and said so):

1. runs: loop seconds (span simulation::run of rank 0) per repetition and their median, RTR = 129600 s / median loop,
   empty step = median over the sim hours 0-3 of (wall time of the hour / 3600 steps), i.e. a step with few agents,
2. hours: wall seconds per sim hour, from the timestamps of the lines `#0 of Qsim at HH:MM` in
   output/logs/log_process_0.txt (JSON lines), median over the repetitions,
3. requests: the request logs of the routers (routers/*/requests.csv.gz), first repetition of each setting, and the
   sim-time slack departure_time - 60 * snapshot_id of the requests with a snapshot,
4. blocking: spans `blocking_recv` of output/instrument/routing_process_<rank>.parquet (TRACE profiling; the rank is
   in the file name). The spans have no sim time (-1), but `timestamp` is the wall time in ns when the span closed, so
   each span is the interval [timestamp - duration, timestamp]. With global sync, the whole simulation stands while
   any rank blocks, so the union of these intervals over all ranks is the wall time that the waiting costs the loop.

Run in src/main/python:

    uv run --group analysis python scripts/mobsim_investigation.py ../../../output/cluster/berlin-delays [<dir> ...]
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd

from berlin_delays import fmt, load_requests, loop_seconds as loop_seconds_csv, sim_dir, table

SIM_SECONDS = 129600  # 36 h
STEPS_PER_HOUR = 3600
EMPTY_HOURS = (0, 1, 2, 3)
SNAPSHOT_INTERVAL = 60
HOUR_LINE = re.compile(r"Qsim at (\d+):(\d+)")


def settings_of(experiment: Path) -> dict[str, list[Path]]:
    """Runs of the experiment by setting (run id without `_r<n>`), repetitions in order."""
    settings: dict[str, list[Path]] = {}
    for params in sorted((experiment / "runs").glob("*/params.json")):
        settings.setdefault(re.sub(r"_r\d+$", "", params.parent.name), []).append(params.parent)
    return settings


def loop_seconds(run: Path) -> float:
    """Wall time of the simulation loop, the span simulation::run of rank 0, from the CSV or (TRACE runs) the Parquet
    profiling file."""
    path = sim_dir(run) / "instrument" / "instrument_process_0.parquet"
    if not path.exists():
        return loop_seconds_csv(run)
    data = pd.read_parquet(path, columns=["target", "func_name", "duration_ns"])
    loop = data[(data["target"] == "matsim_rust::simulation::simulation") & (data["func_name"] == "run")]
    return loop["duration_ns"].sum() / 1e9


def hour_walls(run: Path) -> pd.Series | None:
    """Wall seconds per sim hour (index = hour that started) from the log of rank 0, None without the log."""
    path = sim_dir(run) / "logs" / "log_process_0.txt"
    if not path.exists():
        return None
    stamps = {}
    for line in path.open(errors="replace"):
        try:
            entry = json.loads(line)
            message = entry["fields"]["message"]
            match = HOUR_LINE.search(message) if message.startswith("#") else None
            if match and int(match.group(2)) == 0:
                stamps[int(match.group(1))] = pd.Timestamp(entry["timestamp"])
        except (ValueError, KeyError, TypeError):
            continue
    hours = sorted(stamps)
    walls = {h: (stamps[n] - stamps[h]).total_seconds() for h, n in zip(hours, hours[1:]) if n == h + 1}
    return pd.Series(walls, dtype=float) if walls else None


def empty_step_us(walls: pd.Series | None) -> float:
    if walls is None:
        return np.nan
    x = walls.reindex(EMPTY_HOURS).dropna()
    return x.median() / STEPS_PER_HOUR * 1e6 if len(x) else np.nan


def median(values: list[float]) -> float:
    return float(np.nanmedian(values)) if not np.all(np.isnan(values)) else np.nan


def runs_table(settings: dict[str, list[Path]]) -> str:
    rows = []
    for name, runs in settings.items():
        loops = [loop_seconds(r) for r in runs]
        med = median(loops)
        step = median([empty_step_us(hour_walls(r)) for r in runs])
        rows.append([name, len(runs), ", ".join(f"{x:.2f}" for x in loops), med,
                     "" if np.isnan(med) or med == 0 else f"{SIM_SECONDS / med:.0f}", step])
    return table(["setting", "repetitions", "loop [s] per repetition", "median loop [s]", "RTR", "empty step [us]"],
                 rows)


def hours_table(settings: dict[str, list[Path]]) -> str:
    columns, missing = {}, []
    for name, runs in settings.items():
        walls = [w for w in (hour_walls(r) for r in runs) if w is not None]
        if walls:
            columns[name] = pd.concat(walls, axis=1).median(axis=1)
        else:
            missing.append(name)
    text = ""
    if columns:
        data = pd.DataFrame(columns).sort_index()
        text = table(["hour"] + list(data.columns), [[h] + list(r) for h, r in data.iterrows()])
    if missing:
        text += f"\n\nWithout output/logs/log_process_0.txt (skipped): {', '.join(missing)}"
    return text or "No log_process_0.txt found; skipped."


def requests_table(settings: dict[str, list[Path]]) -> str:
    rows, slack_rows = [], []
    for name, runs in settings.items():
        req = load_requests(runs[0])
        if req is None or req.empty:
            continue
        row = [name, len(req), int((req["status"] != "ok").sum())]
        for column in ("wait_ms", "routing_ms", "total_ms"):
            x = req[column]
            row += [x.mean(), x.quantile(0.5), x.quantile(0.95), x.max()]
        rows.append(row)
        with_snapshot = req[req["snapshot_id"].notna()]
        if len(with_snapshot):
            slack = with_snapshot["departure_time"] - SNAPSHOT_INTERVAL * with_snapshot["snapshot_id"]
            slack_rows.append([name, len(with_snapshot)] + [slack.quantile(q) for q in (0.1, 0.5, 0.9)])
    if not rows:
        return "No routers/*/requests.csv.gz found; skipped."
    header = ["setting", "requests", "failed"] + [f"{c} {s}" for c in ("wait", "routing", "total")
                                                 for s in ("mean", "p50", "p95", "max")]
    text = "First repetition of each setting.\n\n" + table(header, rows)
    if slack_rows:
        text += ("\n\nSim-time slack departure_time - 60 * snapshot_id [s] of the requests with a snapshot:\n\n"
                 + table(["setting", "requests", "p10", "p50", "p90"], slack_rows))
    return text


def union_seconds(spans: pd.DataFrame) -> float:
    """Wall seconds covered by at least one of the intervals [end_ns - duration_ns, end_ns]."""
    total, start, end = 0, None, None
    for s, e in sorted(zip(spans["end_ns"] - spans["duration_ns"], spans["end_ns"])):
        if end is None or s > end:
            total += 0 if end is None else end - start
            start, end = s, e
        else:
            end = max(end, e)
    return (total + (0 if end is None else end - start)) / 1e9


def blocking_spans(run: Path) -> pd.DataFrame | None:
    """Spans blocking_recv of all ranks (columns rank, end_ns, duration_ns), None without routing parquet files.

    end_ns is the wall time in ns when the span closed: `timestamp`, an u128 in little-endian bytes."""
    files = sorted((sim_dir(run) / "instrument").glob("routing_process_*.parquet"))
    frames = []
    for path in files:
        match = re.search(r"routing_process_(\d+)\.parquet$", path.name)
        if match is None:
            continue
        try:
            data = pd.read_parquet(path, columns=["func_name", "timestamp", "duration_ns"])
        except Exception as error:  # unreadable or truncated file of a failed run
            print(f"skipping {path}: {error}")
            continue
        data = data[data["func_name"] == "blocking_recv"]
        end_ns = data["timestamp"].map(lambda value: int.from_bytes(value, "little"))
        frames.append(pd.DataFrame({"rank": int(match.group(1)), "end_ns": end_ns, "duration_ns": data["duration_ns"]}))
    return pd.concat(frames, ignore_index=True) if frames else None


def blocking_table(settings: dict[str, list[Path]]) -> str:
    rows = []
    for name, runs in settings.items():
        for run in runs:
            spans = blocking_spans(run)
            if spans is None:
                continue
            ms = spans["duration_ns"] / 1e6
            union = union_seconds(spans)
            loop = loop_seconds(run)
            rows.append([run.name[len(name) + 1:] if run.name != name else "", name, len(spans), ms.mean(),
                         ms.quantile(0.5), ms.quantile(0.95), ms.max(), f"{(ms > 1).mean():.1%}",
                         spans["duration_ns"].sum() / 1e9, union, f"{union / loop:.0%}" if loop > 0 else ""])
    if not rows:
        return "No output/instrument/routing_process_*.parquet found; skipped."
    return table(["run", "setting", "spans", "mean [ms]", "p50", "p95", "max", "> 1 ms", "sum over partitions [s]",
                  "union [s]", "union / loop"], rows)


def investigate(experiment: Path) -> Path:
    settings = settings_of(experiment)
    out = [f"# Mobsim investigation\n\nexperiment: `{experiment}`  \nsettings: {len(settings)}, runs: "
           f"{sum(len(r) for r in settings.values())}\n",
           "## Runs\n", runs_table(settings),
           "\n## Wall seconds per sim hour\n", hours_table(settings),
           "\n## Requests\n", requests_table(settings),
           "\n## Blocking in the agents (blocking_recv)\n", blocking_table(settings)]
    path = experiment / "investigation.md"
    path.write_text("\n".join(out) + "\n")
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("experiments", type=Path, nargs="+", help="fetched cluster experiments (runs/<run_id>/)")
    for experiment in parser.parse_args().experiments:
        print(f"wrote {investigate(experiment)}")


if __name__ == "__main__":
    main()
