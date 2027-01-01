# Stock by SKU

`README.md` in the repository is the contract for current behavior. This task adds the flag `--by-sku` to `balance`.

- **R1.** `balance --by-sku` prints one line per SKU, `SKU ON_HAND HELD AVAILABLE`, with the sums over its warehouses. The
  lines are in byte order of the SKU.
- **R2.** The sums are exact, however large they are.
- **R3.** With `--sku` and `--wh`, which can come before or after it, only the matching positions are added up. A SKU
  without one has no line, and if no position matches, nothing is printed.
- **R4.** A SKU whose stock is back at zero has a line, as its positions do today. A SKU that no applied event has touched
  has none.
- **R5.** `--by-sku` takes no value. Given twice, it is the command line error `duplicate flag "--by-sku"`. No other
  command accepts it, and each reports it with the message it gives today for an argument it does not take.
- **R6.** Diagnostics and the exit status do not depend on the flag, and `balance` without it is unchanged.
