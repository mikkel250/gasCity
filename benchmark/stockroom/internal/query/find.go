// Package query selects and summarizes applied events.
package query

import (
	"fmt"
	"strconv"
	"strings"

	"example.invalid/gascity/stockroom/internal/event"
)

// Query is a parsed find expression: a list of terms that must all match.
type Query struct {
	terms []term
}

type term struct {
	field string
	op    string
	text  string     // value for text fields
	qty   int64      // value for qty
	kind  event.Kind // value for kind
}

// operators is ordered so that a two-character operator is tried before its
// one-character prefix.
var operators = []string{"<=", ">=", "=", "~", "<", ">"}

// textFields are compared as strings with = (equal) or ~ (contains).
var textFields = map[string]bool{"sku": true, "wh": true, "ref": true, "note": true, "id": true}

// Parse reads terms separated by whitespace as strings.Fields defines it.
// Each term is a field, an operator and a value, with no whitespace between them.
func Parse(text string) (Query, error) {
	words := strings.Fields(text)
	if len(words) == 0 {
		return Query{}, fmt.Errorf("empty query")
	}
	var q Query
	for _, word := range words {
		t, err := parseTerm(word)
		if err != nil {
			return Query{}, err
		}
		q.terms = append(q.terms, t)
	}
	return q, nil
}

func parseTerm(word string) (term, error) {
	at, op := -1, ""
	for i := 0; i < len(word) && at < 0; i++ {
		for _, candidate := range operators {
			if strings.HasPrefix(word[i:], candidate) {
				at, op = i, candidate
				break
			}
		}
	}
	if at <= 0 || at+len(op) == len(word) {
		return term{}, fmt.Errorf("bad term %q", word)
	}
	t := term{field: word[:at], op: op, text: word[at+len(op):]}
	switch {
	case t.field == "qty":
		if op == "~" {
			return term{}, fmt.Errorf("operator %q not allowed for %s", op, t.field)
		}
		n, err := strconv.ParseInt(t.text, 10, 64)
		if err != nil {
			return term{}, fmt.Errorf("bad number %q", t.text)
		}
		t.qty = n
	case t.field == "kind":
		if op != "=" {
			return term{}, fmt.Errorf("operator %q not allowed for %s", op, t.field)
		}
		kind, ok := event.ParseKind(t.text)
		if !ok {
			return term{}, fmt.Errorf("unknown kind %q", t.text)
		}
		t.kind = kind
	case textFields[t.field]:
		if op != "=" && op != "~" {
			return term{}, fmt.Errorf("operator %q not allowed for %s", op, t.field)
		}
	default:
		return term{}, fmt.Errorf("unknown field %q", t.field)
	}
	return t, nil
}

// Match reports whether every term matches the event.
func (q Query) Match(ev event.Event) bool {
	for _, t := range q.terms {
		if !t.match(ev) {
			return false
		}
	}
	return true
}

func (t term) match(ev event.Event) bool {
	switch t.field {
	case "kind":
		return ev.Kind == t.kind
	case "qty":
		return compare(ev.Qty, t.op, t.qty)
	case "sku":
		return t.matchText(ev.SKU)
	case "wh":
		// A MOVE matches on either of its warehouses.
		return t.matchText(ev.Warehouse) || (ev.Dest != "" && t.matchText(ev.Dest))
	default:
		value, ok := ev.Attr(t.field)
		return ok && t.matchText(value)
	}
}

func (t term) matchText(value string) bool {
	if t.op == "~" {
		return strings.Contains(value, t.text)
	}
	return value == t.text
}

func compare(a int64, op string, b int64) bool {
	switch op {
	case "=":
		return a == b
	case "<":
		return a < b
	case "<=":
		return a <= b
	case ">":
		return a > b
	default:
		return a >= b
	}
}

// Find returns the events that match the query, in log order.
func Find(events []event.Event, q Query) []event.Event {
	var matches []event.Event
	for _, ev := range events {
		if q.Match(ev) {
			matches = append(matches, ev)
		}
	}
	return matches
}
