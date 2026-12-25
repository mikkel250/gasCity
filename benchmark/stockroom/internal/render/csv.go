package render

import (
	"io"
	"strings"

	"example.invalid/gascity/stockroom/internal/query"
)

// ReportHeader is the first record of every CSV report.
var ReportHeader = []string{"period", "sku", "ref", "received", "shipped", "adjusted", "moved", "notes"}

// ReportCSV writes the header and one record per report row. A row without
// a ref or without notes has an empty field there.
func ReportCSV(w io.Writer, rows []query.ReportRow) {
	writeRecord(w, ReportHeader)
	for _, row := range rows {
		adjusted := row.Adjusted.String()
		if row.Adjusted.Sign() > 0 {
			adjusted = "+" + adjusted
		}
		writeRecord(w, []string{
			row.Period, row.SKU, row.Ref,
			row.Received.String(), row.Shipped.String(), adjusted, row.Moved.String(),
			strings.Join(row.Notes, NotesSeparator),
		})
	}
}

// writeRecord writes one CSV record that ends in LF.
func writeRecord(w io.Writer, fields []string) {
	quoted := make([]string, len(fields))
	for i, field := range fields {
		quoted[i] = csvField(field)
	}
	io.WriteString(w, strings.Join(quoted, ",")+"\n")
}

// csvField quotes a field when it contains a comma, a double quote, CR or
// LF. Inside quotes, a double quote is written twice.
func csvField(field string) string {
	if !strings.ContainsAny(field, ",\"\r\n") {
		return field
	}
	return `"` + strings.ReplaceAll(field, `"`, `""`) + `"`
}
