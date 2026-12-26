package event

import (
	"bufio"
	"errors"
	"io"
	"sort"
	"strconv"
	"strings"
	"time"
)

// StampLayout is the only accepted timestamp form: UTC, to the second.
const StampLayout = "2006-01-02T15:04:05Z"

// attrKinds lists, for each known attribute key, the kinds that accept it.
// A nil list means every kind.
var attrKinds = map[string][]Kind{
	"ref":  nil,
	"note": nil,
	"id":   {Hold, Release},
}

// requiredAttrs lists the attributes a kind must carry.
var requiredAttrs = map[Kind][]string{
	Hold:    {"id"},
	Release: {"id"},
}

// ParseAll reads a whole log. It returns the valid events and one diagnostic
// for each rejected line, both in line order.
func ParseAll(r io.Reader) ([]Event, []Diagnostic, error) {
	var events []Event
	var diags []Diagnostic
	reader := bufio.NewReader(r)
	for line := 1; ; line++ {
		text, err := reader.ReadString('\n')
		if err != nil && !errors.Is(err, io.EOF) {
			return nil, nil, err
		}
		if text != "" {
			ev, ok, diag := ParseLine(line, text)
			switch {
			case diag != nil:
				diags = append(diags, *diag)
			case ok:
				events = append(events, ev)
			}
		}
		if err != nil {
			return events, diags, nil
		}
	}
}

// ParseLine parses one line. The line may end in LF or CRLF. A blank line or
// a comment yields neither an event nor a diagnostic.
func ParseLine(line int, text string) (Event, bool, *Diagnostic) {
	text = strings.TrimSuffix(text, "\n")
	text = strings.TrimSuffix(text, "\r")
	trimmed := strings.TrimLeft(text, " \t")
	if trimmed == "" || trimmed[0] == '#' {
		return Event{}, false, nil
	}
	fields, ok := splitFields(text)
	if !ok {
		return Event{}, false, Diagf(line, "unterminated quote")
	}
	if len(fields) < 5 {
		return Event{}, false, Diagf(line, "expected at least 5 fields")
	}
	ev := Event{Line: line, Stamp: fields[0]}
	var err error
	if ev.Time, err = time.Parse(StampLayout, fields[0]); err != nil || len(fields[0]) != len(StampLayout) {
		return Event{}, false, Diagf(line, "bad timestamp %q", fields[0])
	}
	if ev.Kind, ok = ParseKind(fields[1]); !ok {
		return Event{}, false, Diagf(line, "unknown kind %q", fields[1])
	}
	if !ValidSKU(fields[2]) {
		return Event{}, false, Diagf(line, "bad sku %q", fields[2])
	}
	ev.SKU = fields[2]
	if ev.Qty, ok = parseQuantity(fields[3], ev.Kind == Adjust); !ok {
		return Event{}, false, Diagf(line, "bad quantity %q", fields[3])
	}
	if ev.Warehouse, ev.Dest, ok = parseLocation(fields[4], ev.Kind == Move); !ok {
		return Event{}, false, Diagf(line, "bad location %q", fields[4])
	}
	if diag := parseAttrs(&ev, fields[5:]); diag != nil {
		return Event{}, false, diag
	}
	return ev, true, nil
}

// ValidSKU reports whether s is two upper-case letters, a hyphen and three
// digits, such as AB-123.
func ValidSKU(s string) bool {
	if len(s) != 6 || s[2] != '-' {
		return false
	}
	for i := 0; i < len(s); i++ {
		switch {
		case i < 2 && (s[i] < 'A' || s[i] > 'Z'):
			return false
		case i > 2 && (s[i] < '0' || s[i] > '9'):
			return false
		}
	}
	return true
}

// ParseCount parses a positive decimal integer without sign or leading zero
// that fits in an int64.
func ParseCount(s string) (int64, bool) {
	if s == "" || s[0] == '0' {
		return 0, false
	}
	for i := 0; i < len(s); i++ {
		if s[i] < '0' || s[i] > '9' {
			return 0, false
		}
	}
	n, err := strconv.ParseInt(s, 10, 64)
	return n, err == nil
}

// parseQuantity parses a quantity field. ADJUST needs a sign; no other kind
// may have one.
func parseQuantity(s string, signed bool) (int64, bool) {
	if !signed {
		return ParseCount(s)
	}
	if s == "" || (s[0] != '+' && s[0] != '-') {
		return 0, false
	}
	n, ok := ParseCount(s[1:])
	if s[0] == '-' {
		n = -n
	}
	return n, ok
}

// ValidWarehouse reports whether s is an upper-case letter followed by up to
// seven upper-case letters or digits.
func ValidWarehouse(s string) bool {
	if len(s) < 1 || len(s) > 8 || s[0] < 'A' || s[0] > 'Z' {
		return false
	}
	for i := 1; i < len(s); i++ {
		if (s[i] < 'A' || s[i] > 'Z') && (s[i] < '0' || s[i] > '9') {
			return false
		}
	}
	return true
}

func parseLocation(s string, move bool) (warehouse, dest string, ok bool) {
	if !move {
		return s, "", ValidWarehouse(s)
	}
	warehouse, dest, found := strings.Cut(s, ">")
	ok = found && ValidWarehouse(warehouse) && ValidWarehouse(dest) && warehouse != dest
	return warehouse, dest, ok
}

func parseAttrs(ev *Event, tokens []string) *Diagnostic {
	for _, token := range tokens {
		key, raw, found := strings.Cut(token, "=")
		value, valid := parseValue(raw)
		if !found || !validKey(key) || !valid {
			return Diagf(ev.Line, "bad attribute %q", token)
		}
		kinds, known := attrKinds[key]
		if !known {
			return Diagf(ev.Line, "unknown attribute %q", key)
		}
		if kinds != nil && !hasKind(kinds, ev.Kind) {
			return Diagf(ev.Line, "attribute %q not allowed for %s", key, ev.Kind)
		}
		if _, dup := ev.Attr(key); dup {
			return Diagf(ev.Line, "duplicate attribute %q", key)
		}
		ev.Attrs = append(ev.Attrs, Attr{Key: key, Value: value})
	}
	for _, key := range requiredAttrs[ev.Kind] {
		if _, present := ev.Attr(key); !present {
			return Diagf(ev.Line, "missing attribute %q", key)
		}
	}
	sort.Slice(ev.Attrs, func(i, j int) bool { return ev.Attrs[i].Key < ev.Attrs[j].Key })
	return nil
}

func validKey(key string) bool {
	if key == "" {
		return false
	}
	for i := 0; i < len(key); i++ {
		if key[i] < 'a' || key[i] > 'z' {
			return false
		}
	}
	return true
}

func hasKind(kinds []Kind, kind Kind) bool {
	for _, k := range kinds {
		if k == kind {
			return true
		}
	}
	return false
}
