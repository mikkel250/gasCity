package event

import (
	"reflect"
	"strings"
	"testing"
)

func TestParseLineAcceptsEveryKind(t *testing.T) {
	tests := []struct {
		line string
		want Event
	}{
		{"2026-03-01T10:00:00Z RECV AB-123 40 W1 ref=po-7",
			Event{Kind: Recv, SKU: "AB-123", Qty: 40, Warehouse: "W1", Attrs: []Attr{{"ref", "po-7"}}}},
		{"2026-03-01T10:00:00Z SHIP AB-123 1 DOCK2",
			Event{Kind: Ship, SKU: "AB-123", Qty: 1, Warehouse: "DOCK2"}},
		{"2026-03-01T10:00:00Z MOVE AB-123 15 W1>W2",
			Event{Kind: Move, SKU: "AB-123", Qty: 15, Warehouse: "W1", Dest: "W2"}},
		{"2026-03-01T10:00:00Z ADJUST AB-123 -3 W1",
			Event{Kind: Adjust, SKU: "AB-123", Qty: -3, Warehouse: "W1"}},
		{"2026-03-01T10:00:00Z ADJUST AB-123 +3 W1",
			Event{Kind: Adjust, SKU: "AB-123", Qty: 3, Warehouse: "W1"}},
		{"2026-03-01T10:00:00Z HOLD AB-123 5 W2 note=\"check seal\" id=h1",
			Event{Kind: Hold, SKU: "AB-123", Qty: 5, Warehouse: "W2", Attrs: []Attr{{"id", "h1"}, {"note", "check seal"}}}},
		{"2026-03-01T10:00:00Z\tRELEASE  AB-123 5 W2 id=h1\r\n",
			Event{Kind: Release, SKU: "AB-123", Qty: 5, Warehouse: "W2", Attrs: []Attr{{"id", "h1"}}}},
		{"2026-03-01T10:00:00Z RECV AB-123 9223372036854775807 W1",
			Event{Kind: Recv, SKU: "AB-123", Qty: 9223372036854775807, Warehouse: "W1"}},
	}
	for _, tt := range tests {
		got, ok, diag := ParseLine(7, tt.line)
		if !ok || diag != nil {
			t.Errorf("ParseLine(%q) = ok %v, diagnostic %v", tt.line, ok, diag)
			continue
		}
		if got.Line != 7 || got.Stamp != "2026-03-01T10:00:00Z" || got.Time.Unix() != 1772359200 {
			t.Errorf("ParseLine(%q) line, stamp, time = %d, %q, %v", tt.line, got.Line, got.Stamp, got.Time)
		}
		got.Line, got.Stamp, got.Time = 0, "", tt.want.Time
		if !reflect.DeepEqual(got, tt.want) {
			t.Errorf("ParseLine(%q) = %+v, want %+v", tt.line, got, tt.want)
		}
	}
}

func TestParseLineSkipsBlankLinesAndComments(t *testing.T) {
	for _, line := range []string{"", "\n", "   \t", "# note", "  # indented", "\r\n"} {
		if _, ok, diag := ParseLine(1, line); ok || diag != nil {
			t.Errorf("ParseLine(%q) = ok %v, diagnostic %v; want a skipped line", line, ok, diag)
		}
	}
}

func TestParseLineDiagnostics(t *testing.T) {
	const prefix = "2026-03-01T10:00:00Z RECV AB-123 40 W1"
	tests := []struct {
		line, want string
	}{
		{prefix + ` note="open`, `unterminated quote`},
		{`"`, `unterminated quote`},
		{"2026-03-01T10:00:00Z RECV AB-123 40", `expected at least 5 fields`},
		{"oops", `expected at least 5 fields`},
		{"2026-03-01 RECV AB-123 40 W1", `bad timestamp "2026-03-01"`},
		{"2026-02-30T10:00:00Z RECV AB-123 40 W1", `bad timestamp "2026-02-30T10:00:00Z"`},
		{"2026-03-01T10:00:00+01:00 RECV AB-123 40 W1", `bad timestamp "2026-03-01T10:00:00+01:00"`},
		{"2026-03-01T9:00:00Z RECV AB-123 40 W1", `bad timestamp "2026-03-01T9:00:00Z"`},
		{"2026-03-01T10:00:00Z XFER AB-123 40 W1", `unknown kind "XFER"`},
		{"2026-03-01T10:00:00Z recv AB-123 40 W1", `unknown kind "recv"`},
		{"2026-03-01T10:00:00Z RECV ab-123 40 W1", `bad sku "ab-123"`},
		{"2026-03-01T10:00:00Z RECV AB-1234 40 W1", `bad sku "AB-1234"`},
		{"2026-03-01T10:00:00Z RECV AB-123 0 W1", `bad quantity "0"`},
		{"2026-03-01T10:00:00Z RECV AB-123 05 W1", `bad quantity "05"`},
		{"2026-03-01T10:00:00Z RECV AB-123 -5 W1", `bad quantity "-5"`},
		{"2026-03-01T10:00:00Z RECV AB-123 1.5 W1", `bad quantity "1.5"`},
		{"2026-03-01T10:00:00Z RECV AB-123 9223372036854775808 W1", `bad quantity "9223372036854775808"`},
		{"2026-03-01T10:00:00Z ADJUST AB-123 5 W1", `bad quantity "5"`},
		{"2026-03-01T10:00:00Z ADJUST AB-123 +0 W1", `bad quantity "+0"`},
		{"2026-03-01T10:00:00Z RECV AB-123 40 w1", `bad location "w1"`},
		{"2026-03-01T10:00:00Z RECV AB-123 40 WAREHOUSE", `bad location "WAREHOUSE"`},
		{"2026-03-01T10:00:00Z RECV AB-123 40 W1>W2", `bad location "W1>W2"`},
		{"2026-03-01T10:00:00Z MOVE AB-123 40 W1", `bad location "W1"`},
		{"2026-03-01T10:00:00Z MOVE AB-123 40 W1>W1", `bad location "W1>W1"`},
		{prefix + " urgent", `bad attribute "urgent"`},
		{prefix + " ref=", `bad attribute "ref="`},
		{prefix + " Ref=a", `bad attribute "Ref=a"`},
		{prefix + ` ref=""`, `bad attribute "ref=\"\""`},
		{prefix + ` note="a\nb"`, `bad attribute "note=\"a\\nb\""`},
		{prefix + ` note="a"b`, `bad attribute "note=\"a\"b"`},
		{prefix + " color=red", `unknown attribute "color"`},
		{prefix + " id=h1", `attribute "id" not allowed for RECV`},
		{prefix + " ref=a ref=b", `duplicate attribute "ref"`},
		{"2026-03-01T10:00:00Z HOLD AB-123 5 W1 ref=a", `missing attribute "id"`},
		{"2026-03-01T10:00:00Z RELEASE AB-123 5 W1", `missing attribute "id"`},
		// The first failing check wins.
		{"2026-03-01 XFER ab-123 0 w1 urgent", `bad timestamp "2026-03-01"`},
		{prefix + " color=red urgent", `unknown attribute "color"`},
	}
	for _, tt := range tests {
		_, ok, diag := ParseLine(3, tt.line)
		if ok || diag == nil {
			t.Errorf("ParseLine(%q) = ok %v, diagnostic %v; want %q", tt.line, ok, diag, tt.want)
			continue
		}
		if got, want := diag.String(), "line 3: "+tt.want; got != want {
			t.Errorf("ParseLine(%q) = %q, want %q", tt.line, got, want)
		}
	}
}

func TestQuotedValuesRoundTrip(t *testing.T) {
	for _, value := range []string{"plain", "two words", `say "hi"`, `back\slash`, "tab\there", "a=b", "x,y"} {
		line := "2026-03-01T10:00:00Z RECV AB-123 40 W1 note=" + FormatValue(value)
		ev, ok, diag := ParseLine(1, line)
		if !ok {
			t.Errorf("ParseLine(%q): %v", line, diag)
			continue
		}
		if got, _ := ev.Attr("note"); got != value {
			t.Errorf("note of %q = %q, want %q", line, got, value)
		}
	}
	if got := FormatValue("plain"); got != "plain" {
		t.Errorf(`FormatValue("plain") = %q; a value without special characters stays bare`, got)
	}
}

func TestParseAllNumbersEveryLine(t *testing.T) {
	log := "# header\n\n2026-03-01T10:00:00Z RECV AB-123 40 W1\noops\r\n2026-03-01T10:00:01Z SHIP AB-123 4 W1"
	events, diags, err := ParseAll(strings.NewReader(log))
	if err != nil {
		t.Fatal(err)
	}
	if len(events) != 2 || events[0].Line != 3 || events[1].Line != 5 {
		t.Errorf("events = %+v, want lines 3 and 5", events)
	}
	if len(diags) != 1 || diags[0].String() != "line 4: expected at least 5 fields" {
		t.Errorf("diagnostics = %v", diags)
	}
	if events, diags, err := ParseAll(strings.NewReader("")); err != nil || events != nil || diags != nil {
		t.Errorf("empty log = %v, %v, %v", events, diags, err)
	}
}
