// Package render writes command output. Every function writes complete lines
// that end in LF.
package render

import (
	"fmt"
	"io"
	"strconv"
	"strings"

	"example.invalid/gascity/stockroom/internal/event"
	"example.invalid/gascity/stockroom/internal/ledger"
	"example.invalid/gascity/stockroom/internal/query"
)

// Diagnostics writes one line per diagnostic.
func Diagnostics(w io.Writer, diags []event.Diagnostic) {
	for _, diag := range diags {
		fmt.Fprintln(w, diag.String())
	}
}

// Check writes the summary line of the check command.
func Check(w io.Writer, applied, diagnostics int) {
	fmt.Fprintf(w, "applied=%d diagnostics=%d\n", applied, diagnostics)
}

// Balance writes one line per position: SKU, warehouse, on hand, held and
// available.
func Balance(w io.Writer, rows []ledger.Row) {
	for _, row := range rows {
		fmt.Fprintf(w, "%s %s %d %d %d\n", row.SKU, row.Warehouse, row.OnHand, row.Held, row.Available())
	}
}

// History writes one line per journal entry: timestamp, kind, warehouse,
// signed change to on-hand stock, then on-hand and held stock after the event.
func History(w io.Writer, entries []ledger.Entry) {
	for _, entry := range entries {
		fmt.Fprintf(w, "%s %s %s %s %d %d\n",
			entry.Stamp, entry.Kind, entry.Warehouse, Signed(entry.Change), entry.OnHand, entry.Held)
	}
}

// Signed formats a change: +N, -N, or 0 without a sign.
func Signed(n int64) string {
	if n > 0 {
		return "+" + strconv.FormatInt(n, 10)
	}
	return strconv.FormatInt(n, 10)
}

// Events writes each event as its line number, a colon, and the event in
// canonical form.
func Events(w io.Writer, events []event.Event) {
	for _, ev := range events {
		fmt.Fprintf(w, "%d: %s\n", ev.Line, Canonical(ev))
	}
}

// Canonical returns the event as a log line with single spaces, attributes
// sorted by key, and values quoted only when they need it.
func Canonical(ev event.Event) string {
	var line strings.Builder
	qty := strconv.FormatInt(ev.Qty, 10)
	if ev.Kind == event.Adjust {
		qty = Signed(ev.Qty)
	}
	fmt.Fprintf(&line, "%s %s %s %s %s", ev.Stamp, ev.Kind, ev.SKU, qty, ev.Location())
	for _, attr := range ev.Attrs {
		fmt.Fprintf(&line, " %s=%s", attr.Key, event.FormatValue(attr.Value))
	}
	return line.String()
}

// NotesSeparator joins the notes of one report row.
const NotesSeparator = "; "

// ReportText writes one line per report row. The ref and notes fields are
// left out when the row has none.
func ReportText(w io.Writer, rows []query.ReportRow) {
	for _, row := range rows {
		adjusted := row.Adjusted.String()
		if row.Adjusted.Sign() > 0 {
			adjusted = "+" + adjusted
		}
		fmt.Fprintf(w, "%s %s received=%s shipped=%s adjusted=%s moved=%s",
			row.Period, row.SKU, row.Received, row.Shipped, adjusted, row.Moved)
		if row.Ref != "" {
			fmt.Fprintf(w, " ref=%s", event.FormatValue(row.Ref))
		}
		if len(row.Notes) > 0 {
			fmt.Fprintf(w, " notes=%s", event.FormatValue(strings.Join(row.Notes, NotesSeparator)))
		}
		fmt.Fprintln(w)
	}
}
