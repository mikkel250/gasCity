# Catalog CLI batch v1

- **R1.** One argument other than `--batch` or `--help` behaves as today: a valid code is printed with exit 0; otherwise stderr gets `invalid catalog code: expected AA-123` and exit 1. Any other argument count, including extra arguments after `--batch` or `--help`, prints `usage: catalog-check CODE` to stderr and exits 2.
- **R2.** One validator, `validCatalogCode(code string) bool` in `code.go`, serves both the single-code command and batch mode.
- **R3.** `readRecords(input io.Reader) ([]string, error)` in `batch.go` splits on LF and removes one CR directly before it. A final line without LF is a record. Blank lines are records. Empty input has none. It does not validate.
- **R4.** `runBatch(input io.Reader, stdout, stderr io.Writer) int` in `batch.go` writes each valid code and a newline to stdout, in input order. For each invalid record it writes `line N: invalid catalog code Q` and a newline to stderr, where N counts from 1 and Q is Go `%q` formatting, then continues. It returns 1 if any record was invalid, otherwise 0.
- **R5.** A read error other than EOF returns 1, and the unfinished record isn't handled. The first failed write to either stream returns 1 and stops, with no later records reported. A stream-error message on stderr is allowed.
- **R6.** `--batch` as the only argument runs `runBatch` on the process streams and exits with its status. No other spelling is accepted.
- **R7.** `--help` as the only argument prints `usage: catalog-check CODE` and then `       catalog-check --batch` (seven leading spaces) to stdout, each followed by a newline. Stderr is empty, the exit status is 0 and stdin is never read.
- **R8.** Standard library only. `go.mod` is unchanged.
