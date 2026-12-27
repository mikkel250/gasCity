// Package event parses the lines of an inventory event log.
package event

import (
	"fmt"
	"time"
)

// Kind is the action an event records.
type Kind int

const (
	Recv Kind = iota
	Ship
	Move
	Adjust
	Hold
	Release
)

var kindNames = [...]string{"RECV", "SHIP", "MOVE", "ADJUST", "HOLD", "RELEASE"}

func (k Kind) String() string { return kindNames[k] }

// ParseKind returns the kind with the given upper-case name.
func ParseKind(name string) (Kind, bool) {
	for i, known := range kindNames {
		if name == known {
			return Kind(i), true
		}
	}
	return 0, false
}

// Attr is one key=value attribute of an event.
type Attr struct {
	Key   string
	Value string
}

// Event is one valid log line.
type Event struct {
	Line  int       // 1-based line number in the log
	Time  time.Time // parsed timestamp
	Stamp string    // timestamp as written
	Kind  Kind
	SKU   string
	// Qty is positive, except for ADJUST, where it carries the written sign.
	Qty int64
	// Warehouse is where the event happens. For MOVE it is the source.
	Warehouse string
	// Dest is the destination of a MOVE and empty otherwise.
	Dest string
	// Attrs are sorted by key and hold each key at most once.
	Attrs []Attr
}

// Attr returns the value of the named attribute.
func (e Event) Attr(key string) (string, bool) {
	for _, attr := range e.Attrs {
		if attr.Key == key {
			return attr.Value, true
		}
	}
	return "", false
}

// Location returns the location field in its written form.
func (e Event) Location() string {
	if e.Kind == Move {
		return e.Warehouse + ">" + e.Dest
	}
	return e.Warehouse
}

// Diagnostic reports one rejected log line.
type Diagnostic struct {
	Line    int
	Message string
}

// String returns the one diagnostic format every command prints.
func (d Diagnostic) String() string {
	return fmt.Sprintf("line %d: %s", d.Line, d.Message)
}

// Diagf builds a diagnostic for a line.
func Diagf(line int, format string, args ...any) *Diagnostic {
	return &Diagnostic{Line: line, Message: fmt.Sprintf(format, args...)}
}
