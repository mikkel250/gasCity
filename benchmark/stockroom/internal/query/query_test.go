package query

import (
	"reflect"
	"strings"
	"testing"

	"example.invalid/gascity/stockroom/internal/event"
	"example.invalid/gascity/stockroom/internal/ledger"
)

const sample = `2026-03-01T10:00:00Z RECV AB-123 40 W1 ref=po-7 note="first pallet"
2026-03-01T11:00:00Z MOVE AB-123 15 W1>W2
2026-03-01T12:00:00Z RECV CD-456 9 W2 ref=po-8
2026-03-02T09:00:00Z HOLD AB-123 5 W2 id=h1
2026-03-02T10:00:00Z ADJUST AB-123 -2 W1 note=damaged
2026-03-02T11:00:00Z SHIP AB-123 10 W1 ref=so-1
2026-03-02T12:00:00Z RECV AB-123 5 W1 ref=po-7 note="second pallet"
2026-03-02T13:00:00Z ADJUST AB-123 +1 W1 note=damaged
`

func sampleLedger(t *testing.T) *ledger.Ledger {
	t.Helper()
	events, syntax, err := event.ParseAll(strings.NewReader(sample))
	if err != nil || len(syntax) != 0 {
		t.Fatalf("sample does not parse: %v %v", err, syntax)
	}
	l := ledger.New()
	for _, ev := range events {
		if diag := l.Apply(ev); diag != nil {
			t.Fatalf("sample is rejected: %v", diag)
		}
	}
	return l
}

func TestFind(t *testing.T) {
	events := sampleLedger(t).Applied()
	tests := []struct {
		query string
		want  []int // matching line numbers
	}{
		{"kind=RECV", []int{1, 3, 7}},
		{"sku=CD-456", []int{3}},
		{"sku~AB", []int{1, 2, 4, 5, 6, 7, 8}},
		{"wh=W2", []int{2, 3, 4}},
		{"wh~W", []int{1, 2, 3, 4, 5, 6, 7, 8}},
		{"ref=po-7", []int{1, 7}},
		{"ref~po", []int{1, 3, 7}},
		{"note~pallet", []int{1, 7}},
		{"id=h1", []int{4}},
		{"qty=5", []int{4, 7}},
		{"qty<0", []int{5}},
		{"qty<=1", []int{5, 8}},
		{"qty>10", []int{1, 2}},
		{"qty>=10", []int{1, 2, 6}},
		{"qty=-2", []int{5}},
		{"kind=RECV  wh=W1 qty>5", []int{1}},
		{" ref~po kind=RECV sku=AB-123 ", []int{1, 7}},
		{"ref=po-9", nil},
		{"note=a=b", nil},
	}
	for _, tt := range tests {
		q, err := Parse(tt.query)
		if err != nil {
			t.Errorf("Parse(%q): %v", tt.query, err)
			continue
		}
		var got []int
		for _, ev := range Find(events, q) {
			got = append(got, ev.Line)
		}
		if !reflect.DeepEqual(got, tt.want) {
			t.Errorf("Find(%q) = lines %v, want %v", tt.query, got, tt.want)
		}
	}
}

func TestParseRejectsBadQueries(t *testing.T) {
	for _, query := range []string{"", "   ", "kind", "=RECV", "kind=", "colour=red", "kind=XFER", "kind~RECV", "qty~5", "qty=five", "ref<a", "sku>=AB-123"} {
		if _, err := Parse(query); err == nil {
			t.Errorf("Parse(%q) succeeded, want an error", query)
		}
	}
}

func TestHistorySelectsOneSKU(t *testing.T) {
	journal := sampleLedger(t).Journal()
	got := History(journal, "CD-456")
	if len(got) != 1 || got[0].Line != 3 || got[0].OnHand != 9 {
		t.Errorf("History(CD-456) = %+v", got)
	}
	if got := History(journal, "AB-123"); len(got) != 8 {
		t.Errorf("History(AB-123) has %d entries, want 8 (the MOVE makes two)", len(got))
	}
	if got := History(journal, "ZZ-999"); got != nil {
		t.Errorf("History(ZZ-999) = %+v, want none", got)
	}
}

func TestReportGroupsByDaySKUAndRef(t *testing.T) {
	type flat struct {
		period, sku, ref                   string
		received, shipped, adjusted, moved string
		notes                              string
	}
	var got []flat
	for _, row := range Report(sampleLedger(t).Applied()) {
		got = append(got, flat{row.Period, row.SKU, row.Ref,
			row.Received.String(), row.Shipped.String(), row.Adjusted.String(), row.Moved.String(),
			strings.Join(row.Notes, "|")})
	}
	want := []flat{
		{"2026-03-01", "AB-123", "", "0", "0", "0", "15", ""},
		{"2026-03-01", "AB-123", "po-7", "40", "0", "0", "0", "first pallet"},
		{"2026-03-01", "CD-456", "po-8", "9", "0", "0", "0", ""},
		{"2026-03-02", "AB-123", "", "0", "0", "-1", "0", "damaged"},
		{"2026-03-02", "AB-123", "po-7", "5", "0", "0", "0", "second pallet"},
		{"2026-03-02", "AB-123", "so-1", "0", "10", "0", "0", ""},
	}
	if !reflect.DeepEqual(got, want) {
		t.Errorf("Report = %+v\nwant %+v", got, want)
	}
}

func TestReportTotalsAreExact(t *testing.T) {
	log := `2026-03-01T10:00:00Z RECV AB-123 9223372036854775807 W1
2026-03-01T10:00:01Z SHIP AB-123 9223372036854775807 W1
2026-03-01T10:00:02Z RECV AB-123 9223372036854775807 W1
`
	events, _, _ := event.ParseAll(strings.NewReader(log))
	rows := Report(events)
	if len(rows) != 1 || rows[0].Received.String() != "18446744073709551614" {
		t.Errorf("Report = %+v, want one row with received 18446744073709551614", rows)
	}
}
