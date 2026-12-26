package query

import (
	"math/big"
	"sort"

	"example.invalid/gascity/stockroom/internal/event"
)

// ReportRow totals the stock movements of one SKU under one reference in one
// period. Totals are exact: they may exceed the range of an int64.
type ReportRow struct {
	Period   string // UTC date, YYYY-MM-DD
	SKU      string
	Ref      string // empty when the events carry no ref attribute
	Received *big.Int
	Shipped  *big.Int
	Adjusted *big.Int // signed net of ADJUST events
	Moved    *big.Int
	Notes    []string // distinct note values, in order of first appearance
}

type reportKey struct {
	period, sku, ref string
}

// Report groups RECV, SHIP, ADJUST and MOVE events by day, SKU and ref.
// HOLD and RELEASE do not move stock and are left out. Rows are sorted by
// period, then SKU, then ref, with the empty ref first.
func Report(events []event.Event) []ReportRow {
	index := map[reportKey]*ReportRow{}
	for _, ev := range events {
		if ev.Kind == event.Hold || ev.Kind == event.Release {
			continue
		}
		ref, _ := ev.Attr("ref")
		key := reportKey{period: ev.Time.Format("2006-01-02"), sku: ev.SKU, ref: ref}
		row := index[key]
		if row == nil {
			row = &ReportRow{
				Period: key.period, SKU: key.sku, Ref: key.ref,
				Received: new(big.Int), Shipped: new(big.Int), Adjusted: new(big.Int), Moved: new(big.Int),
			}
			index[key] = row
		}
		qty := big.NewInt(ev.Qty)
		switch ev.Kind {
		case event.Recv:
			row.Received.Add(row.Received, qty)
		case event.Ship:
			row.Shipped.Add(row.Shipped, qty)
		case event.Adjust:
			row.Adjusted.Add(row.Adjusted, qty)
		case event.Move:
			row.Moved.Add(row.Moved, qty)
		}
		if note, ok := ev.Attr("note"); ok && !contains(row.Notes, note) {
			row.Notes = append(row.Notes, note)
		}
	}
	rows := make([]ReportRow, 0, len(index))
	for _, row := range index {
		rows = append(rows, *row)
	}
	sort.Slice(rows, func(i, j int) bool {
		a, b := rows[i], rows[j]
		if a.Period != b.Period {
			return a.Period < b.Period
		}
		if a.SKU != b.SKU {
			return a.SKU < b.SKU
		}
		return a.Ref < b.Ref
	})
	return rows
}

func contains(values []string, value string) bool {
	for _, v := range values {
		if v == value {
			return true
		}
	}
	return false
}
