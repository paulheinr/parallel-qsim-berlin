# Scenario `pt-delays-rerouting`

The contract test of the Rust simulation and the Java router with rerouting in the vehicle. It runs on the inputs of
[`../pt-delays`](../pt-delays/README.md) (network, plans, vehicles, scoring parameters, router config). Only the
schedule of the simulation differs: in `input/transit_schedule.feeder_and_local_late.xml`,
- `feeder_0800` leaves village 3 min late (`[{"stopIndex":0,"departureDelayOffset":180}]`), and
- `local_0800` leaves suburb 5 min late (`[{"stopIndex":0,"departureDelayOffset":300}]`), so it is at hub at 08:15
  and at center at 08:25; `local_0802` stays behind it.

The router keeps the schedule without delays and learns about them only from the timetable stream.

`process-compose.yml` runs:
- the router with `../pt-delays/input/router-config.xml`;
- matsim-rust's `local_qsim_timetable_routing` with `--interval 60 --information-delay 120 --in-vehicle-rerouting`.

No person asks before its trips; pt passengers ask in their vehicle when they will likely miss a planned transfer.

## What happens

- `transfers_with_two_minutes_at_hub` rides `feeder_0800`, which leaves village at 08:03, so it expects to reach hub at
  08:09, after `trunk_0808` (08:08).
- At the departure from village, the last one at least g = 2 min before the arrival at hub, it asks the router for the
  rest of its trip from hub at 08:09. The request names the snapshot of 08:07.
- That snapshot contains the late departure of `local_0800` from suburb at 08:05, so the router expects `local_0800` at
  center only at 08:25. It answers with `trunk_0815` (hub 08:15, center 08:21).
- The passenger rides `trunk_0815` and reaches center at 08:21. No other person asks: their transfers are on time, or
  they have none.

## Why the information delay matters here

The answer depends on what the snapshot of the request knows. With older information, the router routes the passenger
into the late connection. For example, with g = 600 s (snapshot of 07:59) or an interval of 600 s (snapshot of 08:00),
the router still sees `local_0800` on schedule (center 08:20) and answers with it. The passenger then waits at hub until
08:15 and reaches center only at 08:25. A run with g = 600 s gave exactly this.

The delay of the passenger's own vehicle does not depend on the snapshot. The passenger takes it from what it observes
of its vehicle and asks from hub at the expected arrival, 08:09.

The events in `expected/events/` are those of the run with the parameters of `process-compose.yml`.
