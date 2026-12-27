# D3: holds that expire

`README.md` in the repository is the contract for current behavior. This task lets a hold run out after a set time and
lets a `SHIP` take its stock from a hold. Time is always the timestamps in the log; the program never reads a clock.

- **R1.** `HOLD` accepts the attribute `ttl=N` followed by one unit letter: `s` seconds, `m` minutes, `h` hours or `d`
  days of 24 hours. `N` is a decimal integer from 1 to 99999 with no leading zero. No other kind accepts `ttl`; it gets
  the existing `attribute Q not allowed for KIND` diagnostic. A `ttl` value of any other form is the syntax diagnostic
  `bad ttl Q`, with the value quoted as in other diagnostics. It is checked for each `ttl` attribute after the
  duplicate check.
- **R2.** `SHIP` accepts the attribute `hold=ID`; no other kind does. Such a `SHIP` takes its quantity out of that
  hold: on-hand and held stock of the position both go down by the quantity, and available stock is not checked. It
  makes the checks `RELEASE` makes for its `id`, in the same order and with the same messages. A hold with nothing
  left is closed, as after a `RELEASE`.
- **R3.** A hold with a `ttl` has an expiry instant: the timestamp of its `HOLD` plus the `ttl`. For every event whose
  timestamp is at or after that instant, the hold is not open: what was left of it is available again, and it no
  longer counts as held. For every event with an earlier timestamp it is open. A hold without a `ttl` never expires.
  Output shows a hold as expired once an applied event has a timestamp at or after its expiry instant; until then
  `balance` still counts it as held, also at the end of the log.
- **R4.** An event that is not applied changes nothing, as today. That includes expiry: after a rejected event with a
  timestamp at or after the expiry instant, a later event with an earlier timestamp still finds the hold open.
- **R5.** `history` shows each expiry as a line of its own: `TIMESTAMP EXPIRE WAREHOUSE 0 ON_HAND HELD`, where
  `TIMESTAMP` is the expiry instant and `ON_HAND` and `HELD` are the position's values after the expiry. The line
  comes just before the lines of the first applied event whose timestamp is at or after the expiry instant, whatever
  SKU that event has. When several holds expire before the same event, their lines are in order of expiry instant, and
  for equal instants in order of the lines of their `HOLD` events.
- **R6.** A `RELEASE`, or a `SHIP` with `hold=`, at or after the expiry instant of the hold it names is rejected with
  `hold Q expired at TIMESTAMP`, where `TIMESTAMP` is the expiry instant. This replaces `unknown hold Q` for that id
  until a later `HOLD` opens the id again.
- **R7.** The id of an expired hold is free from the expiry instant on: a `HOLD` at or after it can use the id again.
  Before that instant the id is taken. The id of a hold closed by `SHIP` is free as well.
- **R8.** Nothing else changes. `EXPIRE` is not an event kind, in a log or in a `find` query, and an expiry is not
  counted by `check`. `ttl` and `hold` are not `find` fields; `find` prints them like any other attribute. `report`
  counts a `SHIP` with `hold=` as shipped.
