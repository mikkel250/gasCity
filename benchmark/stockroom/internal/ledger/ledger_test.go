package ledger

import (
	"reflect"
	"strings"
	"testing"

	"example.invalid/gascity/stockroom/internal/event"
)

// apply runs a log through a new ledger and returns it with the ledger
// diagnostics. Every line must pass the syntax checks.
func apply(t *testing.T, log string) (*Ledger, []string) {
	t.Helper()
	events, syntax, err := event.ParseAll(strings.NewReader(log))
	if err != nil || len(syntax) != 0 {
		t.Fatalf("test log does not parse: %v %v", err, syntax)
	}
	l := New()
	var diags []string
	for _, ev := range events {
		if diag := l.Apply(ev); diag != nil {
			diags = append(diags, diag.String())
		}
	}
	return l, diags
}

func row(sku, warehouse string, onHand, held int64) Row {
	return Row{Key: Key{SKU: sku, Warehouse: warehouse}, Position: Position{OnHand: onHand, Held: held}}
}

func TestApplyTracksPositions(t *testing.T) {
	l, diags := apply(t, `
2026-03-01T10:00:00Z RECV ZZ-900 7 W1
2026-03-01T10:00:00Z RECV AB-123 40 W1
2026-03-01T10:00:00Z MOVE AB-123 15 W1>W2
2026-03-01T10:00:01Z SHIP AB-123 5 W1
2026-03-01T10:00:02Z ADJUST AB-123 -2 W2
2026-03-01T10:00:03Z ADJUST AB-123 +1 W3
2026-03-01T10:00:04Z HOLD AB-123 4 W2 id=h1
2026-03-01T10:00:05Z RELEASE AB-123 1 W2 id=h1
2026-03-01T10:00:06Z SHIP ZZ-900 7 W1
`)
	if diags != nil {
		t.Fatalf("diagnostics = %v", diags)
	}
	want := []Row{row("AB-123", "W1", 20, 0), row("AB-123", "W2", 13, 3), row("AB-123", "W3", 1, 0), row("ZZ-900", "W1", 0, 0)}
	if got := l.Positions(); !reflect.DeepEqual(got, want) {
		t.Errorf("positions = %v, want %v", got, want)
	}
	if got := l.Positions()[1].Available(); got != 10 {
		t.Errorf("available at W2 = %d, want 10", got)
	}
	if got := len(l.Applied()); got != 9 {
		t.Errorf("applied %d events, want 9", got)
	}
}

func TestApplyRejectsWithoutChangingState(t *testing.T) {
	tests := []struct {
		name, line, want string
	}{
		{"backwards", "2026-03-01T09:59:59Z RECV AB-123 1 W1", "line 5: timestamp before line 4"},
		{"ship", "2026-03-01T10:00:09Z SHIP AB-123 8 W1", "line 5: insufficient stock: AB-123 at W1 has 7 available, need 8"},
		{"ship elsewhere", "2026-03-01T10:00:09Z SHIP AB-123 1 W9", "line 5: insufficient stock: AB-123 at W9 has 0 available, need 1"},
		{"adjust", "2026-03-01T10:00:09Z ADJUST AB-123 -8 W1", "line 5: insufficient stock: AB-123 at W1 has 7 available, need 8"},
		{"move", "2026-03-01T10:00:09Z MOVE AB-123 8 W1>W2", "line 5: insufficient stock: AB-123 at W1 has 7 available, need 8"},
		{"hold", "2026-03-01T10:00:09Z HOLD AB-123 8 W1 id=h2", "line 5: insufficient stock: AB-123 at W1 has 7 available, need 8"},
		{"hold twice", "2026-03-01T10:00:09Z HOLD AB-123 1 W1 id=h1", `line 5: hold "h1" already open (line 3)`},
		{"release unknown", "2026-03-01T10:00:09Z RELEASE AB-123 1 W1 id=h9", `line 5: unknown hold "h9"`},
		{"release elsewhere", "2026-03-01T10:00:09Z RELEASE AB-123 1 W2 id=h1", `line 5: hold "h1" is for AB-123 at W1`},
		{"release too much", "2026-03-01T10:00:09Z RELEASE AB-123 4 W1 id=h1", `line 5: hold "h1" has only 3 left`},
		{"overflow", "2026-03-01T10:00:09Z RECV AB-123 9223372036854775800 W1", "line 5: on-hand overflow for AB-123 at W1"},
		{"move overflow", "2026-03-01T10:00:09Z MOVE AB-123 1 W1>W5", "line 5: on-hand overflow for AB-123 at W5"},
	}
	const base = `2026-03-01T10:00:00Z RECV AB-123 10 W1
2026-03-01T10:00:00Z RECV AB-123 9223372036854775807 W5
2026-03-01T10:00:01Z HOLD AB-123 3 W1 id=h1
2026-03-01T10:00:02Z RECV AB-123 1 W2
`
	clean, _ := apply(t, base)
	for _, tt := range tests {
		l, diags := apply(t, base+tt.line+"\n")
		if !reflect.DeepEqual(diags, []string{tt.want}) {
			t.Errorf("%s: diagnostics = %q, want %q", tt.name, diags, tt.want)
		}
		if !reflect.DeepEqual(l.Positions(), clean.Positions()) || len(l.Journal()) != len(clean.Journal()) || len(l.Applied()) != 4 {
			t.Errorf("%s: a rejected event changed the ledger: %v", tt.name, l.Positions())
		}
	}
}

func TestRejectedEventDoesNotMoveTheClock(t *testing.T) {
	_, diags := apply(t, `2026-03-01T10:00:00Z RECV AB-123 1 W1
2026-03-01T12:00:00Z SHIP AB-123 5 W1
2026-03-01T11:00:00Z SHIP AB-123 1 W1
`)
	if want := []string{"line 2: insufficient stock: AB-123 at W1 has 1 available, need 5"}; !reflect.DeepEqual(diags, want) {
		t.Errorf("diagnostics = %q, want %q", diags, want)
	}
}

func TestClosedHoldIDCanBeReused(t *testing.T) {
	l, diags := apply(t, `2026-03-01T10:00:00Z RECV AB-123 10 W1
2026-03-01T10:00:01Z HOLD AB-123 3 W1 id=h1
2026-03-01T10:00:02Z RELEASE AB-123 2 W1 id=h1
2026-03-01T10:00:03Z RELEASE AB-123 1 W1 id=h1
2026-03-01T10:00:04Z HOLD AB-123 10 W1 id=h1
`)
	if diags != nil {
		t.Fatalf("diagnostics = %v", diags)
	}
	if got, want := l.Positions(), []Row{row("AB-123", "W1", 10, 10)}; !reflect.DeepEqual(got, want) {
		t.Errorf("positions = %v, want %v", got, want)
	}
}

func TestJournalRecordsEachPositionChange(t *testing.T) {
	l, _ := apply(t, `2026-03-01T10:00:00Z RECV AB-123 40 W1
2026-03-01T11:00:00Z MOVE AB-123 15 W1>W2
2026-03-01T12:00:00Z HOLD AB-123 5 W2 id=h1
`)
	want := []Entry{
		{Line: 1, Stamp: "2026-03-01T10:00:00Z", Kind: event.Recv, SKU: "AB-123", Warehouse: "W1", Change: 40, OnHand: 40},
		{Line: 2, Stamp: "2026-03-01T11:00:00Z", Kind: event.Move, SKU: "AB-123", Warehouse: "W1", Change: -15, OnHand: 25},
		{Line: 2, Stamp: "2026-03-01T11:00:00Z", Kind: event.Move, SKU: "AB-123", Warehouse: "W2", Change: 15, OnHand: 15},
		{Line: 3, Stamp: "2026-03-01T12:00:00Z", Kind: event.Hold, SKU: "AB-123", Warehouse: "W2", OnHand: 15, Held: 5},
	}
	if got := l.Journal(); !reflect.DeepEqual(got, want) {
		t.Errorf("journal = %+v, want %+v", got, want)
	}
}
