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
5. router time per request (requests.csv.gz with the columns *_ns, unix wall-clock ns of the router's node): queue,
   version wait, requeue, routing and send, per setting, for requests that waited for their timetable version and
   those that did not,
6. lateness per run. With global sync the simulation runs in lockstep, so a request with `now` that arrives at
   `arrival_ns` tells when the simulation reached sim time `now` on the clock of that router. Per router file, the
   earliest arrival of each `now` (made monotone) gives wall_at(t) by interpolation. The lateness of a request is
   sent_ns - wall_at(departure_time): > 0 means the answer came after the simulation had reached the departure, so the
   agent most likely blocked. The union of the late intervals [wall_at(departure), sent] over all routers mixes the
   clocks of the nodes (NTP),
7. timetable deltas (timetable.csv.gz of each router): delay = received_ns - wall_at(60 * snapshot_id), i.e. how long
   after the simulation reached the snapshot boundary the router received the delta, then lock wait, apply and settle,
8. router threads, per run from the request logs: requests that waited more than 1 ms in the queue of the routing
   threads before they were handled (start - arrival), and the most requests routed at the same time on one router,
9. lateness by slack = departure_time - now: the union of the late intervals of all requests, of those with slack 0
   (sent at the departure itself, the horizon cannot move them earlier) and of those with slack > 0, and the early
   requests of --early-requests (a lower bound, with the horizon of the run from its Slurm log) and how many of them
   were dropped and asked again (re-asked; see berlin_delays.early_request_counts),
10. check of the lateness estimate in TRACE runs: the spans blocking_recv carry the request_uuid (the request_id of
    the request log), so each request has its measured blocking and its estimated lateness; compared per request and
    as unions,
11. trips against the control: a setting whose variant ends in -e<n> (with --early-requests n) against the same
    variant without the suffix, first repetitions: difference of the travel time of the trips that are pt in either
    (output/output_trips.csv.zst).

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

from berlin_delays import (REQUEST_IDS, early_request_counts, fmt, horizon_of, load_requests, load_trips,
                           loop_seconds as loop_seconds_csv, request_logs, sim_dir, table)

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
    """Spans blocking_recv of all ranks (columns rank, end_ns, duration_ns, request_id), None without routing parquet
    files.

    end_ns is the wall time in ns when the span closed: `timestamp`, an u128 in little-endian bytes. request_id is the
    `request_uuid` (a little-endian u128) as 32 hex chars, the request_id of the request logs."""
    files = sorted((sim_dir(run) / "instrument").glob("routing_process_*.parquet"))
    frames = []
    for path in files:
        match = re.search(r"routing_process_(\d+)\.parquet$", path.name)
        if match is None:
            continue
        try:
            data = pd.read_parquet(path, columns=["func_name", "timestamp", "duration_ns", "request_uuid"])
        except Exception as error:  # unreadable or truncated file of a failed run
            print(f"skipping {path}: {error}")
            continue
        data = data[data["func_name"] == "blocking_recv"]
        end_ns = data["timestamp"].map(lambda value: int.from_bytes(value, "little"))
        request_id = data["request_uuid"].map(lambda value: value[::-1].hex() if value is not None else None)
        frames.append(pd.DataFrame({"rank": int(match.group(1)), "end_ns": end_ns, "duration_ns": data["duration_ns"],
                                    "request_id": request_id}))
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


NS_COLUMNS = ["arrival_ns", "start_ns", "ready_ns", "routing_start_ns", "sent_ns"]


def router_requests(run: Path) -> dict[Path, pd.DataFrame] | None:
    """Request log of each router (key: router dir) with the *_ns columns as nullable int64, None if a log lacks
    them (older runs) or there is none."""
    logs = {}
    for path in request_logs(run):
        data = pd.read_csv(path, dtype={**REQUEST_IDS, **{c: "Int64" for c in NS_COLUMNS}})
        if not set(NS_COLUMNS) <= set(data.columns):
            return None
        logs[path.parent] = data
    return logs or None


def wall_at_function(requests: pd.DataFrame):
    """Function t [sim s] -> wall time [ns, float, NaN outside the range] when the simulation reached t, from the
    earliest arrival of each `now`; None without usable requests.

    Interpolated relative to the first arrival, since floats cannot hold unix ns exactly."""
    data = requests[["now", "arrival_ns"]].dropna().sort_values("arrival_ns")
    data = data.groupby("now", as_index=False)["arrival_ns"].min().sort_values("arrival_ns")
    data = data[data["now"] > data["now"].cummax().astype(float).shift(fill_value=-np.inf)]
    if len(data) < 2:
        return None
    base = int(data["arrival_ns"].iloc[0])
    xs, ys = data["now"].to_numpy(float), (data["arrival_ns"].astype("int64") - base).to_numpy(float)
    return lambda t: np.interp(t, xs, ys, left=np.nan, right=np.nan) + base


def with_lateness(requests: pd.DataFrame) -> pd.DataFrame:
    """Adds wall_dep_ns (wall_at(departure_time), NaN if unknown) and lateness_ns = sent_ns - wall_dep_ns."""
    wall_at = wall_at_function(requests)
    requests = requests.copy()
    requests["wall_dep_ns"] = np.nan if wall_at is None else wall_at(requests["departure_time"].to_numpy(float))
    requests["lateness_ns"] = requests["sent_ns"].astype("float64") - requests["wall_dep_ns"]
    return requests


def stats(x: pd.Series) -> list[float]:
    """mean, p50, p95 and max of a series."""
    return [x.mean(), x.quantile(0.5), x.quantile(0.95), x.max()]


def router_time_pieces(req: pd.DataFrame) -> pd.DataFrame:
    """Pieces of the time in the router [ms] per request; the pieces after the version wait are NaN if it did not wait."""
    ms = lambda a, b: (req[a] - req[b]).astype("float64") / 1e6
    return pd.DataFrame({"queue": ms("start_ns", "arrival_ns"), "version wait": ms("ready_ns", "start_ns"),
                         "requeue": ms("routing_start_ns", "ready_ns"), "routing": req["routing_ms"].astype(float),
                         "send": ms("sent_ns", "routing_start_ns") - req["routing_ms"]})


def router_time_table(settings: dict[str, list[Path]]) -> str:
    rows = []
    for name, runs in settings.items():
        logs = [log for r in runs if (rr := router_requests(r)) for log in rr.values()]
        if not logs:
            continue
        req = pd.concat(logs, ignore_index=True)
        req = req[req["status"] == "ok"]
        pieces = router_time_pieces(req)
        for group, mask in (("waited", req["ready_ns"].notna()), ("immediate", req["ready_ns"].isna())):
            if not mask.any():
                continue
            row = [name, group, int(mask.sum())]
            for piece in pieces.columns:
                x = pieces.loc[mask, piece].dropna()
                row += stats(x) if len(x) else [np.nan] * 4
            rows.append(row)
    if not rows:
        return "No requests.csv.gz with the columns *_ns found; skipped."
    header = ["setting", "group", "requests"] + [f"{p} {s}" for p in ("queue", "version wait", "requeue", "routing", "send")
                                                for s in ("mean", "p50", "p95", "max")]
    return "All repetitions, status ok, times in ms.\n\n" + table(header, rows)


def late_union(req: pd.DataFrame) -> float:
    """Wall seconds covered by the intervals [wall_dep_ns, sent_ns] of the requests with lateness_ns > 0."""
    late = req[req["lateness_ns"] > 0]
    spans = pd.DataFrame({"end_ns": late["sent_ns"].astype("int64"),
                          "duration_ns": late["lateness_ns"].round().astype("int64")})
    return union_seconds(spans)


def requests_with_lateness(run: Path) -> pd.DataFrame | None:
    """All requests of the run (all routers) with lateness and slack_s = departure_time - now, None without the
    request logs with *_ns."""
    logs = router_requests(run)
    if logs is None:
        return None
    req = pd.concat([with_lateness(log) for log in logs.values()], ignore_index=True)
    req["slack_s"] = req["departure_time"] - req["now"]
    return req


def lateness_table(settings: dict[str, list[Path]]) -> str:
    rows = []
    for name, runs in settings.items():
        for run in runs:
            logs = router_requests(run)
            if logs is None:
                continue
            req = pd.concat([with_lateness(log) for log in logs.values()], ignore_index=True)
            req = req[req["lateness_ns"].notna()]
            late = req[req["lateness_ns"] > 0]
            union, loop = late_union(req), loop_seconds(run)
            rows.append([run.name, name, len(req), f"{len(late) / len(req):.1%}" if len(req) else "",
                         late["lateness_ns"].sum() / 1e9, late["lateness_ns"].quantile(0.95) / 1e6 if len(late) else np.nan,
                         late["lateness_ns"].max() / 1e6 if len(late) else np.nan, union, loop,
                         f"{union / loop:.0%}" if loop > 0 else ""])
    if not rows:
        return "No requests.csv.gz with the columns *_ns found; skipped."
    return ("Requests with an estimate of wall_at(departure_time). The union mixes the clocks of the router nodes "
            "(NTP).\n\n" + table(["run", "setting", "requests", "late", "sum late [s]", "p95 late [ms]", "max late [ms]",
                                  "union [s]", "loop [s]", "union / loop"], rows))


def slack_table(settings: dict[str, list[Path]]) -> str:
    rows = []
    for name, runs in settings.items():
        for run in runs:
            req = requests_with_lateness(run)
            if req is None:
                continue
            horizon = horizon_of(run)
            _, re_asked, early = early_request_counts(req, horizon)
            req = req[req["lateness_ns"].notna()]
            zero = req["slack_s"] == 0
            rows.append([run.name, name, loop_seconds(run), horizon, len(req), int(zero.sum()),
                         f"{(req.loc[zero, 'lateness_ns'] > 0).mean():.1%}" if zero.any() else "",
                         req.loc[zero, "routing_ms"].mean() if zero.any() else np.nan, early, re_asked,
                         late_union(req), late_union(req[zero]), late_union(req[~zero])])
    if not rows:
        return "No requests.csv.gz with the columns *_ns found; skipped."
    return ("Slack = departure_time - now: how far ahead of the departure the request was sent. With slack 0 the agent "
            "asks at the departure itself (e.g. it arrived after the planned end of its activity), so the horizon "
            "cannot move the request earlier and any routing time is waiting. Early: requests of --early-requests "
            "(slack > horizon or after a routed trip, a lower bound), re-asked: those of them that the agent dropped "
            "and asked again. The unions use the clocks of the routers.\n\n"
            + table(["run", "setting", "loop [s]", "horizon [s]", "requests", "slack 0", "slack 0 late",
                     "slack 0 routing mean [ms]",
                     "early", "re-asked", "late union [s]", "union slack 0 [s]", "union slack > 0 [s]"], rows))


def estimate_check_table(settings: dict[str, list[Path]]) -> str:
    rows = []
    for name, runs in settings.items():
        for run in runs:
            spans, req = blocking_spans(run), requests_with_lateness(run)
            if spans is None or req is None:
                continue
            joined = req.merge(spans, on="request_id")
            block_ms, late_ms = joined["duration_ns"] / 1e6, joined["lateness_ns"] / 1e6
            blocked, late = block_ms > 1, late_ms > 0
            diff = (late_ms - block_ms)[blocked].dropna()
            zero = joined["slack_s"] == 0
            share = f"{(blocked & late).sum() / blocked.sum():.0%}" if blocked.any() else ""
            rows.append([run.name, name, len(joined), int(blocked.sum()), share, int((~blocked & late).sum())]
                        + [diff.quantile(q) if len(diff) else np.nan for q in (0.05, 0.5, 0.95)]
                        + [union_seconds(joined), late_union(req), union_seconds(joined[zero]),
                           union_seconds(joined[~zero])])
    if not rows:
        return "No run with output/instrument/routing_process_*.parquet and requests.csv.gz with *_ns found; skipped."
    return ("Per request (joined on request_id): the measured blocking (span blocking_recv) against the estimated "
            "lateness. Blocked = more than 1 ms; the union of the estimate is over all requests.\n\n"
            + table(["run", "setting", "joined", "blocked (> 1 ms)", "blocked and late (> 0)",
                     "not blocked, late (> 0)", "late - block p5 [ms]", "p50", "p95", "union blocking [s]",
                     "union estimate [s]", "union blocking slack 0 [s]", "slack > 0 [s]"], rows))


def delta_pieces(run: Path) -> pd.DataFrame | None:
    """One row per delta of all routers of the run (delay and the phases in ms, settled), None without the files."""
    logs, frames = router_requests(run), []
    for router, requests in (logs or {}).items():
        path = router / "timetable.csv.gz"
        wall_at = wall_at_function(requests)
        if not path.exists() or wall_at is None:
            continue
        data = pd.read_csv(path, dtype={c: "Int64" for c in ("received_ns", "locked_ns", "applied_ns", "done_ns")})
        data = data[data["kind"] == "delta"]
        ms = lambda a, b: (data[a] - data[b]).astype("float64") / 1e6
        delay = (data["received_ns"].astype("float64")
                 - wall_at(SNAPSHOT_INTERVAL * data["snapshot_id"].to_numpy(float))) / 1e6
        frames.append(pd.DataFrame({"delay": delay, "lock wait": ms("locked_ns", "received_ns"),
                                    "apply": ms("applied_ns", "locked_ns"), "settle": ms("done_ns", "applied_ns"),
                                    "settled": data["settled"].astype("float64")}))
    return pd.concat(frames, ignore_index=True) if frames else None


def deltas_table(settings: dict[str, list[Path]]) -> str:
    rows = []
    for name, runs in settings.items():
        frames = [f for f in (delta_pieces(r) for r in runs) if f is not None]
        if not frames:
            continue
        data = pd.concat(frames, ignore_index=True)
        row = [name, len(data)]
        for piece in ("delay", "lock wait", "apply", "settle"):
            x = data[piece].dropna()
            row += [x.quantile(0.5), x.quantile(0.95), x.max()] if len(x) else [np.nan] * 3
        rows.append(row + [data["settled"].mean(), data["settled"].max()])
    if not rows:
        return "No timetable.csv.gz (with requests.csv.gz columns *_ns) found; skipped."
    header = ["setting", "deltas"] + [f"{p} {s}" for p in ("delay", "lock wait", "apply", "settle")
                                      for s in ("p50", "p95", "max")] + ["settled mean", "settled max"]
    return "All repetitions and routers, times in ms; delay = received - wall_at(60 * snapshot_id).\n\n" + table(header, rows)


def max_concurrent(requests: pd.DataFrame) -> int:
    """Most requests of one router log routed at the same time, from [routing_start_ns, + routing_ms]."""
    start = requests["routing_start_ns"].dropna().astype("int64").to_numpy()
    end = start + (requests.loc[requests["routing_start_ns"].notna(), "routing_ms"].to_numpy(float) * 1e6).astype("int64")
    events = np.concatenate([np.stack([start, np.ones_like(start)], 1), np.stack([end, -np.ones_like(end)], 1)])
    events = events[np.lexsort((events[:, 1], events[:, 0]))]  # an end before a start at the same time
    return int(np.cumsum(events[:, 1]).max()) if len(events) else 0


def threads_table(settings: dict[str, list[Path]]) -> str:
    rows = []
    for name, runs in settings.items():
        for run in runs:
            logs = router_requests(run)
            if logs is None:
                continue
            req = pd.concat(logs.values(), ignore_index=True)
            queue = ((req["start_ns"] - req["arrival_ns"]).astype("float64") / 1e6).dropna()
            rows.append([run.name, name, len(queue), f"{(queue > 1).mean():.1%}" if len(queue) else "",
                         queue.max() if len(queue) else np.nan, max(max_concurrent(log) for log in logs.values())])
    if not rows:
        return "No requests.csv.gz with the columns *_ns found; skipped."
    return ("From the request logs: queue = start - arrival of a request (the time in the queue of the routing threads "
            "before it was handled), concurrent = most requests routed at the same time on one router.\n\n"
            + table(["run", "setting", "requests", "queue > 1 ms", "max queue [ms]", "max concurrent"], rows))


def control_of(setting: str) -> str | None:
    """The setting without early requests that `setting` is compared with: its variant without the suffix -e<n>."""
    match = re.search(r"-e\d+$", setting)
    return setting[:match.start()] if match else None


def trips_table(settings: dict[str, list[Path]]) -> str:
    rows = []
    for name, runs in settings.items():
        control = control_of(name)
        if control is None or control not in settings:
            continue
        a, b = load_trips(runs[0]), load_trips(settings[control][0])
        if a is None or b is None:
            rows.append([name, control, "missing"] + [""] * 7)
            continue
        m = a.merge(b, on="trip_id", suffixes=("_a", "_b"))
        m = m[(m["main_mode_a"] == "pt") | (m["main_mode_b"] == "pt")]
        diff = m["trav_a"] - m["trav_b"]
        rows.append([name, control, len(m), f"{(diff != 0).mean():.1%}", diff.mean(),
                     *(diff.quantile(q) for q in (0.05, 0.5, 0.95)), int((m["main_mode_a"] != m["main_mode_b"]).sum()),
                     diff.sum() / 3600])
    if not rows:
        return "No setting with early requests (variant ending in -e<n>) together with its control; skipped."
    return ("Difference a - b of the travel time of the trips that are pt in a or b, a with early requests and b the "
            "same variant without them, first repetitions.\n\n"
            + table(["setting a", "control b", "pt trips", "different trav time", "mean diff [s]", "p5", "p50", "p95",
                     "different main mode", "sum diff [h]"], rows))


def investigate(experiment: Path) -> Path:
    settings = settings_of(experiment)
    out = [f"# Mobsim investigation\n\nexperiment: `{experiment}`  \nsettings: {len(settings)}, runs: "
           f"{sum(len(r) for r in settings.values())}\n",
           "## Runs\n", runs_table(settings),
           "\n## Wall seconds per sim hour\n", hours_table(settings),
           "\n## Requests\n", requests_table(settings),
           "\n## Blocking in the agents (blocking_recv)\n", blocking_table(settings),
           "\n## Router time per request\n", router_time_table(settings),
           "\n## Lateness of the answers\n", lateness_table(settings),
           "\n## Lateness by slack\n", slack_table(settings),
           "\n## Check of the lateness estimate (TRACE)\n", estimate_check_table(settings),
           "\n## Timetable deltas\n", deltas_table(settings),
           "\n## Router threads\n", threads_table(settings),
           "\n## Trips against the control\n", trips_table(settings)]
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
