package render

import (
	"math/big"
	"strings"
	"testing"

	"example.invalid/gascity/stockroom/internal/event"
	"example.invalid/gascity/stockroom/internal/ledger"
	"example.invalid/gascity/stockroom/internal/query"
)

func TestSigned(t *testing.T) {
	for n, want := range map[int64]string{5: "+5", -5: "-5", 0: "0"} {
		if got := Signed(n); got != want {
			t.Errorf("Signed(%d) = %q, want %q", n, got, want)
		}
	}
}

func TestBalanceAndHistoryLines(t *testing.T) {
	var out strings.Builder
	Balance(&out, []ledger.Row{{Key: ledger.Key{SKU: "AB-123", Warehouse: "W2"}, Position: ledger.Position{OnHand: 15, Held: 5}}})
	History(&out, []ledger.Entry{
		{Stamp: "2026-03-01T11:00:00Z", Kind: event.Move, Warehouse: "W1", Change: -15, OnHand: 25},
		{Stamp: "2026-03-02T09:00:00Z", Kind: event.Hold, Warehouse: "W2", OnHand: 15, Held: 5},
	})
	Check(&out, 3, 2)
	want := "AB-123 W2 15 5 10\n" +
		"2026-03-01T11:00:00Z MOVE W1 -15 25 0\n" +
		"2026-03-02T09:00:00Z HOLD W2 0 15 5\n" +
		"applied=3 diagnostics=2\n"
	if out.String() != want {
		t.Errorf("got\n%s\nwant\n%s", out.String(), want)
	}
}

func TestCanonicalEvent(t *testing.T) {
	tests := []struct{ line, want string }{
		{"2026-03-01T10:00:00Z  RECV\tAB-123 40 W1 ref=po-7 note=\"first pallet\"",
			`2026-03-01T10:00:00Z RECV AB-123 40 W1 note="first pallet" ref=po-7`},
		{`2026-03-01T10:00:00Z HOLD AB-123 5 W2 id="h1" note="say \"hi\""`,
			`2026-03-01T10:00:00Z HOLD AB-123 5 W2 id=h1 note="say \"hi\""`},
		{"2026-03-01T10:00:00Z ADJUST AB-123 +3 W1", "2026-03-01T10:00:00Z ADJUST AB-123 +3 W1"},
		{"2026-03-01T10:00:00Z ADJUST AB-123 -3 W1", "2026-03-01T10:00:00Z ADJUST AB-123 -3 W1"},
		{"2026-03-01T10:00:00Z MOVE AB-123 3 W1>W2", "2026-03-01T10:00:00Z MOVE AB-123 3 W1>W2"},
	}
	for _, tt := range tests {
		ev, ok, diag := event.ParseLine(12, tt.line)
		if !ok {
			t.Fatalf("ParseLine(%q): %v", tt.line, diag)
		}
		if got := Canonical(ev); got != tt.want {
			t.Errorf("Canonical(%q) = %q, want %q", tt.line, got, tt.want)
		}
		var out strings.Builder
		Events(&out, []event.Event{ev})
		if want := "12: " + tt.want + "\n"; out.String() != want {
			t.Errorf("Events(%q) = %q, want %q", tt.line, out.String(), want)
		}
	}
}

func reportRows() []query.ReportRow {
	return []query.ReportRow{
		{Period: "2026-03-01", SKU: "AB-123",
			Received: big.NewInt(0), Shipped: big.NewInt(0), Adjusted: big.NewInt(-1), Moved: big.NewInt(15),
			Notes: []string{"damaged", "recount"}},
		{Period: "2026-03-01", SKU: "AB-123", Ref: "po-7",
			Received: big.NewInt(40), Shipped: big.NewInt(3), Adjusted: big.NewInt(2), Moved: big.NewInt(0)},
		{Period: "2026-03-02", SKU: "CD-456", Ref: "dock 4",
			Received: big.NewInt(1), Shipped: big.NewInt(0), Adjusted: big.NewInt(0), Moved: big.NewInt(0),
			Notes: []string{"late"}},
	}
}

func TestReportText(t *testing.T) {
	var out strings.Builder
	ReportText(&out, reportRows())
	want := `2026-03-01 AB-123 received=0 shipped=0 adjusted=-1 moved=15 notes="damaged; recount"
2026-03-01 AB-123 received=40 shipped=3 adjusted=+2 moved=0 ref=po-7
2026-03-02 CD-456 received=1 shipped=0 adjusted=0 moved=0 ref="dock 4" notes=late
`
	if out.String() != want {
		t.Errorf("got\n%s\nwant\n%s", out.String(), want)
	}
}

func TestReportCSV(t *testing.T) {
	var out strings.Builder
	ReportCSV(&out, reportRows())
	want := `period,sku,ref,received,shipped,adjusted,moved,notes
2026-03-01,AB-123,,0,0,-1,15,damaged; recount
2026-03-01,AB-123,po-7,40,3,+2,0,
2026-03-02,CD-456,dock 4,1,0,0,0,late
`
	if out.String() != want {
		t.Errorf("got\n%s\nwant\n%s", out.String(), want)
	}
	out.Reset()
	ReportCSV(&out, nil)
	if want := "period,sku,ref,received,shipped,adjusted,moved,notes\n"; out.String() != want {
		t.Errorf("empty report = %q, want only the header", out.String())
	}
}
