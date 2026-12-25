// Package ledger applies events to stock positions and open holds.
package ledger

import (
	"math"
	"sort"
	"time"

	"example.invalid/gascity/stockroom/internal/event"
)

// Key names one stock position.
type Key struct {
	SKU       string
	Warehouse string
}

// Position is the stock of one SKU in one warehouse. Held stock is still on
// hand but cannot be shipped, moved, adjusted away or held again.
type Position struct {
	OnHand int64
	Held   int64
}

// Available is the stock that is on hand and not held.
func (p Position) Available() int64 { return p.OnHand - p.Held }

// Row is one position, as listed by Positions.
type Row struct {
	Key
	Position
}

// Entry records the effect of one applied event on one position. A MOVE makes
// two entries: the source, then the destination.
type Entry struct {
	Line      int
	Stamp     string
	Kind      event.Kind
	SKU       string
	Warehouse string
	Change    int64 // change to on-hand stock
	OnHand    int64 // on-hand stock after the event
	Held      int64 // held stock after the event
}

type hold struct {
	key       Key
	remaining int64
	line      int
}

// Ledger is the state built from the applied events of one log.
type Ledger struct {
	positions map[Key]*Position
	holds     map[string]*hold
	lastTime  time.Time
	lastLine  int
	journal   []Entry
	applied   []event.Event
}

// New returns an empty ledger.
func New() *Ledger {
	return &Ledger{positions: map[Key]*Position{}, holds: map[string]*hold{}}
}

// Apply checks an event against the current state. A valid event changes the
// state and is recorded. An invalid one changes nothing and yields a
// diagnostic.
func (l *Ledger) Apply(ev event.Event) *event.Diagnostic {
	if l.lastLine != 0 && ev.Time.Before(l.lastTime) {
		return event.Diagf(ev.Line, "timestamp before line %d", l.lastLine)
	}
	var diag *event.Diagnostic
	switch ev.Kind {
	case event.Recv:
		diag = l.receive(ev, ev.Qty)
	case event.Ship:
		diag = l.remove(ev, ev.Qty)
	case event.Adjust:
		if ev.Qty > 0 {
			diag = l.receive(ev, ev.Qty)
		} else {
			diag = l.remove(ev, -ev.Qty)
		}
	case event.Move:
		diag = l.move(ev)
	case event.Hold:
		diag = l.hold(ev)
	case event.Release:
		diag = l.release(ev)
	}
	if diag != nil {
		return diag
	}
	l.lastTime, l.lastLine = ev.Time, ev.Line
	l.applied = append(l.applied, ev)
	return nil
}

func (l *Ledger) position(sku, warehouse string) *Position {
	key := Key{SKU: sku, Warehouse: warehouse}
	pos := l.positions[key]
	if pos == nil {
		pos = &Position{}
		l.positions[key] = pos
	}
	return pos
}

// peek returns a position without creating it, so that a rejected event does
// not add a row to the balance.
func (l *Ledger) peek(sku, warehouse string) Position {
	if pos := l.positions[Key{SKU: sku, Warehouse: warehouse}]; pos != nil {
		return *pos
	}
	return Position{}
}

func (l *Ledger) record(ev event.Event, warehouse string, change int64) {
	pos := l.position(ev.SKU, warehouse)
	pos.OnHand += change
	l.journal = append(l.journal, Entry{
		Line: ev.Line, Stamp: ev.Stamp, Kind: ev.Kind, SKU: ev.SKU, Warehouse: warehouse,
		Change: change, OnHand: pos.OnHand, Held: pos.Held,
	})
}

func overflow(ev event.Event, warehouse string) *event.Diagnostic {
	return event.Diagf(ev.Line, "on-hand overflow for %s at %s", ev.SKU, warehouse)
}

func insufficient(ev event.Event, available, need int64) *event.Diagnostic {
	return event.Diagf(ev.Line, "insufficient stock: %s at %s has %d available, need %d",
		ev.SKU, ev.Warehouse, available, need)
}

func (l *Ledger) receive(ev event.Event, qty int64) *event.Diagnostic {
	if l.peek(ev.SKU, ev.Warehouse).OnHand > math.MaxInt64-qty {
		return overflow(ev, ev.Warehouse)
	}
	l.record(ev, ev.Warehouse, qty)
	return nil
}

func (l *Ledger) remove(ev event.Event, qty int64) *event.Diagnostic {
	if available := l.peek(ev.SKU, ev.Warehouse).Available(); qty > available {
		return insufficient(ev, available, qty)
	}
	l.record(ev, ev.Warehouse, -qty)
	return nil
}

func (l *Ledger) move(ev event.Event) *event.Diagnostic {
	if available := l.peek(ev.SKU, ev.Warehouse).Available(); ev.Qty > available {
		return insufficient(ev, available, ev.Qty)
	}
	if l.peek(ev.SKU, ev.Dest).OnHand > math.MaxInt64-ev.Qty {
		return overflow(ev, ev.Dest)
	}
	l.record(ev, ev.Warehouse, -ev.Qty)
	l.record(ev, ev.Dest, ev.Qty)
	return nil
}

func (l *Ledger) hold(ev event.Event) *event.Diagnostic {
	id, _ := ev.Attr("id")
	if open := l.holds[id]; open != nil {
		return event.Diagf(ev.Line, "hold %q already open (line %d)", id, open.line)
	}
	if available := l.peek(ev.SKU, ev.Warehouse).Available(); ev.Qty > available {
		return insufficient(ev, available, ev.Qty)
	}
	l.holds[id] = &hold{key: Key{SKU: ev.SKU, Warehouse: ev.Warehouse}, remaining: ev.Qty, line: ev.Line}
	l.position(ev.SKU, ev.Warehouse).Held += ev.Qty
	l.record(ev, ev.Warehouse, 0)
	return nil
}

func (l *Ledger) release(ev event.Event) *event.Diagnostic {
	id, _ := ev.Attr("id")
	open := l.holds[id]
	if open == nil {
		return event.Diagf(ev.Line, "unknown hold %q", id)
	}
	if (open.key != Key{SKU: ev.SKU, Warehouse: ev.Warehouse}) {
		return event.Diagf(ev.Line, "hold %q is for %s at %s", id, open.key.SKU, open.key.Warehouse)
	}
	if ev.Qty > open.remaining {
		return event.Diagf(ev.Line, "hold %q has only %d left", id, open.remaining)
	}
	open.remaining -= ev.Qty
	if open.remaining == 0 {
		delete(l.holds, id)
	}
	l.position(ev.SKU, ev.Warehouse).Held -= ev.Qty
	l.record(ev, ev.Warehouse, 0)
	return nil
}

// Positions returns every position an applied event has touched, sorted by
// SKU and then warehouse. A position that is back to zero stays listed.
func (l *Ledger) Positions() []Row {
	rows := make([]Row, 0, len(l.positions))
	for key, pos := range l.positions {
		rows = append(rows, Row{Key: key, Position: *pos})
	}
	sort.Slice(rows, func(i, j int) bool {
		if rows[i].SKU != rows[j].SKU {
			return rows[i].SKU < rows[j].SKU
		}
		return rows[i].Warehouse < rows[j].Warehouse
	})
	return rows
}

// Journal returns one entry per position change, in the order applied.
func (l *Ledger) Journal() []Entry { return l.journal }

// Applied returns the applied events in log order.
func (l *Ledger) Applied() []event.Event { return l.applied }
