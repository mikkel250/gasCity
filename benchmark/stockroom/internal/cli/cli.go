// Package cli parses the command line and runs one command over the log.
package cli

import (
	"bufio"
	"fmt"
	"io"
	"strings"

	"example.invalid/gascity/stockroom/internal/ledger"
	"example.invalid/gascity/stockroom/internal/query"
	"example.invalid/gascity/stockroom/internal/render"
)

// Exit statuses. When more than one applies, the first listed here wins:
// usage, then diagnostics, then not found.
const (
	ExitOK          = 0
	ExitDiagnostics = 1 // the log has a diagnostic or an I/O error
	ExitUsage       = 2 // bad command line; standard input is not read
	ExitNotFound    = 3 // history: no applied event has the SKU
)

const usage = "usage: stockroom COMMAND [ARGUMENTS] < LOG"

// Run executes one command and returns the exit status.
func Run(args []string, stdin io.Reader, stdout, stderr io.Writer) int {
	out, errOut := bufio.NewWriter(stdout), bufio.NewWriter(stderr)
	status := runCommand(args, stdin, out, errOut)
	// Buffered writers retain earlier write errors, including those from renderers.
	outErr, errErr := out.Flush(), errOut.Flush()
	if outErr != nil && errErr == nil {
		fmt.Fprintf(stderr, "stockroom: write error: %v\n", outErr)
	}
	if status == ExitOK && (outErr != nil || errErr != nil) {
		return ExitDiagnostics
	}
	return status
}

func runCommand(args []string, stdin io.Reader, out, errOut io.Writer) int {
	cmd, err := parseArgs(args)
	if err != nil {
		fmt.Fprintf(errOut, "stockroom: %v\n%s\n", err, usage)
		return ExitUsage
	}
	if cmd.name == "help" {
		fmt.Fprintf(out, "%s\ncommands: %s\n", usage, strings.Join(commandNames, " "))
		return ExitOK
	}
	log, err := load(stdin)
	if err != nil {
		fmt.Fprintf(errOut, "stockroom: read error: %v\n", err)
		return ExitDiagnostics
	}
	// Syntax diagnostics come first, then ledger diagnostics. Each group is in
	// line order.
	render.Diagnostics(errOut, log.syntax)
	render.Diagnostics(errOut, log.rejected)

	status := ExitOK
	if log.diagnostics() > 0 {
		status = ExitDiagnostics
	}
	switch cmd.name {
	case "check":
		render.Check(out, len(log.ledger.Applied()), log.diagnostics())
	case "balance":
		render.Balance(out, filterRows(log.ledger.Positions(), cmd.sku, cmd.warehouse))
	case "history":
		entries := query.History(log.ledger.Journal(), cmd.sku)
		if len(entries) == 0 {
			fmt.Fprintf(errOut, "stockroom: no events for %s\n", cmd.sku)
			if status == ExitOK {
				status = ExitNotFound
			}
		}
		render.History(out, entries)
	case "find":
		matches := query.Find(log.ledger.Applied(), cmd.query)
		if cmd.count {
			fmt.Fprintln(out, len(matches))
		} else {
			render.Events(out, matches)
		}
	case "report":
		rows := query.Report(log.ledger.Applied())
		if cmd.format == "csv" {
			render.ReportCSV(out, rows)
		} else {
			render.ReportText(out, rows)
		}
	}
	return status
}

// filterRows keeps the rows that match each filter that is set.
func filterRows(rows []ledger.Row, sku, warehouse string) []ledger.Row {
	if sku == "" && warehouse == "" {
		return rows
	}
	var kept []ledger.Row
	for _, row := range rows {
		if (sku == "" || row.SKU == sku) && (warehouse == "" || row.Warehouse == warehouse) {
			kept = append(kept, row)
		}
	}
	return kept
}
