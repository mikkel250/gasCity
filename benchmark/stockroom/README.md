# stockroom

`stockroom` reads an inventory event log from standard input and answers one question about it.

```sh
stockroom COMMAND [ARGUMENTS] < LOG
```

This file is the contract for its behavior. Output is exact: the same arguments and input always give the same bytes and
the same exit status. The program uses no files, clock, network, environment variables or randomness, and only the Go
standard library.

## Log lines

```text
2026-03-01T10:00:00Z RECV AB-123 40 W1 ref=po-7
2026-03-01T11:30:00Z MOVE AB-123 15 W1>W2
2026-03-02T09:00:00Z HOLD AB-123 5 W2 id=h1 note="check seal, box 3"
```

A line ends in LF or CRLF; the last line may have neither. Lines are numbered from 1. A line that is empty, holds only
spaces and tabs, or whose first other character is `#` is skipped, but still counted.

Every other line has five fields and then any number of attributes, separated by one or more spaces or tabs:

| Field | Form |
|---|---|
| Timestamp | `YYYY-MM-DDTHH:MM:SSZ`, a real UTC date and time, exactly 20 characters |
| Kind | `RECV`, `SHIP`, `MOVE`, `ADJUST`, `HOLD` or `RELEASE` |
| SKU | two upper-case letters, a hyphen, three digits |
| Quantity | a decimal integer from 1 to 9223372036854775807, with no leading zero. `ADJUST` must have a `+` or `-` sign; no other kind may |
| Location | a warehouse: an upper-case letter and up to seven more upper-case letters or digits. `MOVE` takes `SOURCE>DESTINATION`, which must differ |

An attribute is `key=value`. The key is lower-case letters. The value is not empty and is either bare (no space, tab,
double quote or backslash) or one double-quoted string, in which `\"` and `\\` are the only escapes and separators are
ordinary characters. A double quote always opens or closes a quoted section, wherever it appears in the line.

| Key | Allowed on | Required on |
|---|---|---|
| `ref` | every kind | – |
| `note` | every kind | – |
| `id` | `HOLD`, `RELEASE` | `HOLD`, `RELEASE` |

## Diagnostics

A rejected line produces exactly one diagnostic on standard error and changes nothing else:

```text
line N: MESSAGE
```

`Q` below is the text in question in Go `%q` form.

**Syntax diagnostics.** The first check that fails, in this order:

| Check | Message |
|---|---|
| A quoted section never closes | `unterminated quote` |
| Fewer than five fields | `expected at least 5 fields` |
| Timestamp | `bad timestamp Q` |
| Kind | `unknown kind Q` |
| SKU | `bad sku Q` |
| Quantity | `bad quantity Q` |
| Location | `bad location Q` |
| Attributes, left to right. For each: malformed (`Q` is the whole attribute) | `bad attribute Q` |
| … key not in the table above (`Q` is the key) | `unknown attribute Q` |
| … key not allowed on this kind | `attribute Q not allowed for KIND` |
| … key already seen on this line | `duplicate attribute Q` |
| After all attributes: a required key is absent | `missing attribute Q` |

**Ledger diagnostics.** Lines that pass the syntax checks are events. They are applied in line order. An event that
fails a check here is not applied:

| Check | Message |
|---|---|
| Timestamp earlier than that of the latest applied event, which is on line M. Equal timestamps are fine | `timestamp before line M` |
| `RECV`, positive `ADJUST`, or the destination of `MOVE` would take on-hand stock above 9223372036854775807 | `on-hand overflow for SKU at WAREHOUSE` |
| `SHIP`, negative `ADJUST`, `MOVE` or `HOLD` needs more than is available at its (source) warehouse | `insufficient stock: SKU at WAREHOUSE has A available, need Q` (plain integers) |
| `HOLD` with an `id` that is open, opened on line M | `hold Q already open (line M)` |
| `RELEASE` with an `id` that is not open | `unknown hold Q` |
| `RELEASE` whose SKU or warehouse differs from the hold's | `hold Q is for SKU at WAREHOUSE` |
| `RELEASE` of more than the hold has left, L | `hold Q has only L left` |

The timestamp check comes first. `MOVE` checks its source before its destination. `HOLD` checks its `id` before
stock. `RELEASE` checks in the order listed.

**Order.** All syntax diagnostics come first, in line order. All ledger diagnostics follow, in line order.

## The ledger

A position is one SKU in one warehouse. It has on-hand stock and held stock; available stock is on hand minus held.

- `RECV` adds to on hand. `SHIP` takes from on hand. `ADJUST` adds or takes by its sign.
- `MOVE` takes from the source and adds to the destination.
- `HOLD` opens a hold under its `id` and adds its quantity to held. On-hand stock does not change.
- `RELEASE` returns part or all of a hold to available. A hold with nothing left is closed, and its `id` may be used again.

A position exists once an applied event has touched it, and it stays even when it returns to zero.

## Commands

Standard output is built from the applied events, whether or not the log has diagnostics.

**`check`** prints `applied=A diagnostics=D`: the number of applied events and the number of diagnostics.

**`balance [--sku SKU] [--wh WAREHOUSE]`** prints one line per position, sorted by SKU and then warehouse, both in byte
order: `SKU WAREHOUSE ON_HAND HELD AVAILABLE`. Each flag keeps only the positions that match it.

**`history SKU`** prints one line for each change that an applied event made to a position of that SKU, in log order:
`TIMESTAMP KIND WAREHOUSE CHANGE ON_HAND HELD`. `CHANGE` is the change to on-hand stock, written `+N`, `-N` or `0`.
`ON_HAND` and `HELD` are that position's values after the event. A `MOVE` gives two lines, the source and then the
destination. If no applied event has the SKU, the line `stockroom: no events for SKU` follows the diagnostics on standard
error.

**`find [--count] QUERY`** prints each applied event that matches, in log order, as `LINE: EVENT`. `EVENT` is the line in
canonical form: fields separated by single spaces, `ADJUST` quantities signed, attributes sorted by key, and values
quoted only when they contain a space, tab, double quote or backslash. With `--count`, which must come first, it prints
only the number of matches. The remaining arguments, joined by single spaces, are the query: one or more terms
separated by whitespace (as Go's `strings.Fields` splits it), all of which must match. A term is `FIELD`, an operator
and a value with no whitespace between them.

| Field | Operators | Matches |
|---|---|---|
| `kind` | `=` | the kind |
| `sku`, `wh` | `=` equal, `~` contains | the SKU; the warehouse (either one of a `MOVE`) |
| `ref`, `note`, `id` | `=`, `~` | that attribute; an event without it does not match |
| `qty` | `=`, `<`, `<=`, `>`, `>=` | the quantity, negative for a negative `ADJUST`, against a decimal integer with an optional sign |

**`report [--format text|csv]`** totals `RECV`, `SHIP`, `ADJUST` and `MOVE` events by period (the UTC date,
`YYYY-MM-DD`), SKU and `ref`. Events without a `ref` form their own group. Rows are sorted by period, SKU and then ref
in byte order, with the group without a ref first. `adjusted` is the signed net of the adjustments, written `+N`, `-N`
or `0`. `notes` is the distinct `note` values of the group in order of first appearance, joined by `; `. Totals are
exact, however large.

- Text: `PERIOD SKU received=N shipped=N adjusted=N moved=N`, then ` ref=VALUE` if the group has a ref and
  ` notes=VALUE` if it has notes. Values are quoted as in `find`.
- CSV: the header `period,sku,ref,received,shipped,adjusted,moved,notes`, then one record per row, each ending in LF. A
  field is enclosed in double quotes if and only if it contains a comma, a double quote, CR or LF; inside the quotes a
  double quote is written twice.

**`help`** prints the usage line and `commands: check balance history find report help`, and exits 0 without reading
standard input.

## Command line errors

A flag and its value are separate arguments. A flag may appear once. A bad command line prints `stockroom: MESSAGE` and
then `usage: stockroom COMMAND [ARGUMENTS] < LOG` on standard error. Standard input is not read and standard output is
empty. Query errors read `stockroom: query: MESSAGE`.

## Exit status

| Status | Meaning |
|---|---|
| 0 | Success |
| 1 | The log has at least one diagnostic, or an I/O failure prevented success |
| 2 | Bad command line |
| 3 | `history` found no applied event for the SKU |

For command-line and log diagnostics, the order is 2, then 1, then 3. A write failure does not replace an already
nonzero status. A failed standard output write is reported on standard error when it is writable.

## Layout

| Path | Content |
|---|---|
| `main.go` | Entry point |
| `internal/event` | Line parsing |
| `internal/ledger` | Positions, holds and the journal |
| `internal/query` | `find` queries, history selection, report totals |
| `internal/render` | Output formats |
| `internal/cli` | Command line and exit status |

Run `go test ./...` to test.
