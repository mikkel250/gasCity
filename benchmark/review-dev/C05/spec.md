# The last matches of `find`

`README.md` in the repository is the contract for current behavior. This task adds the option `--last N` to `find`.

- **R1.** `find --last N QUERY` prints only the last N of the events that match, still in log order and in the form
  they have today. If fewer match, it prints all of them.
- **R2.** With `--count`, the number printed is the number of events that `find` would print without it. `--count` and
  `--last N` can come in either order, both before the query.
- **R3.** N is a decimal integer from 1 to 1000000 with no sign and no leading zero. Anything else is the command line
  error `bad count Q`, a missing value is `--last needs a count`, and a repeat is `duplicate flag "--last"`.
- **R4.** The first argument that is neither option starts the query, as today. A second `--count` is part of the query.
- **R5.** `find` without `--last` is unchanged, and no other command accepts it.
