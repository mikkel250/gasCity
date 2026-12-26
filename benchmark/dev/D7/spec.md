# D7: constant memory for long logs

`README.md` in the repository is the contract for current behavior. Today the program keeps every event of the log in
memory until the end. This task changes how it works inside so that memory grows only with the state it needs to
keep, not the length of the log. What it prints does not change.

- **R1.** Every command reads a log of 200,000 event lines with a peak resident memory of at most 64 MiB, measured for
  the whole process, and finishes within 30 seconds. The limit holds for logs with up to 200 positions, 100 report
  rows, 100 open holds at any one time and 100 diagnostics, with each decoded `note` value at most 8 bytes long.
  This is a condition on the resource limit, not a new restriction on accepted notes.
- **R2.** No command stores the log of applied events. Memory may grow with the number of positions, open holds, report
  rows and diagnostics, and with the bytes of notes those retained items carry. Other than that state, memory does
  not grow with the number of applied events. The program still reads standard input once, from start to end, and
  never reads it again or writes a file.
- **R3.** For every command and every log read successfully to the end of standard input, standard output, standard
  error and the exit status are byte for byte what they are today. That includes the order on standard error: all
  syntax diagnostics in line order, then all ledger diagnostics in line order, then the `no events` line of `history`.
  A usage error still reads nothing from standard input. Behavior when reading standard input fails part-way is not
  specified or tested.
