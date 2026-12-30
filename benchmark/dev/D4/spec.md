# D4: a query grammar for `find`

`README.md` in the repository is the contract for current behavior. This task gives `find` queries `and`, `or`, `not`,
parentheses and quoted values, and puts a column number in every query error.

- **R1.** Terms can be joined with `or` and `and`, and `not` in front of a term negates it. Two terms with nothing
  between them are joined as if by `and`, as today. The query is still the arguments joined by single spaces.
- **R2.** `not` binds tightest, then `and` (written or not), then `or`. `not` applies to the one term or parenthesized
  group that follows it and can be repeated. `and` and `or` each group from the left.
- **R3.** Parentheses group and can be nested to any depth.
- **R4.** The value of a term is either bare or one double-quoted string. Inside quotes, `\"` is a double quote and
  `\\` is a backslash, there are no other escapes, and whitespace and parentheses are ordinary characters. `""` is
  the empty value. A bare value has no double quote and no backslash. A quoted value is decoded and then used exactly
  as a bare value with that text would be, for every field.
- **R5.** The query is read as words and parentheses. Outside quotes, words are separated by the same whitespace
  that separates terms today (`strings.Fields`). A parenthesis ends a word and needs no whitespace around it. A
  word that is exactly `and`, `or` or `not`, in lower case, is that keyword. Every other word is a term. A double
  quote anywhere in a word opens quoted text, which runs to the next double quote that no backslash escapes.
- **R6.** Every query error is `stockroom: query: column C: MESSAGE`, followed by the usage line, with exit status 2
  as today. `C` counts bytes of the query from 1. The errors of the grammar are: `empty query` at column 1 when the
  query has no word and no parenthesis; `expected a term` at a `)`, `and` or `or` that stands where a term, `not` or
  `(` must come, or one column past the end when the query ends there; `unbalanced ")"` at a `)` that closes
  nothing; and `missing ")"` one column past the end when a `(` is never closed. Where `expected a term` and
  `unbalanced ")"` or `missing ")"` fit the same place, `expected a term` is reported: at column 1 for `)`, and at
  column 2 for `(`. A query with no word and no parenthesis is always `empty query`.
- **R7.** A term is checked in this order and reports the first fault found: `unterminated quote`, at the quote that
  never closes; `bad term "WORD"`, at the first column of the term, when the word is not a field, an operator and a
  value in one of the two forms of R4; `unknown field "FIELD"`, at the first column of the term; `operator "OP" not
  allowed for FIELD`, at the operator; `bad escape`, at the backslash; then `bad number "TEXT"` or
  `unknown kind "TEXT"`, at the first column of the value, with the decoded text. The first column of a quoted value
  is its opening quote. Fields, operators and the texts in quotes are as today.
- **R8.** Only one error is reported: the first one met reading the query from left to right. Within one term, the
  order of R7 decides.
- **R9.** A query that has no parenthesis, double quote, backslash or keyword selects the events it selects today.
  `--count`, the output format and everything outside query parsing stay as they are.
