package cli

import (
	"io"

	"example.invalid/gascity/stockroom/internal/event"
	"example.invalid/gascity/stockroom/internal/ledger"
)

// loaded is a whole log after parsing and applying.
type loaded struct {
	ledger   *ledger.Ledger
	syntax   []event.Diagnostic // lines that did not parse
	rejected []event.Diagnostic // events the ledger refused
}

func (l loaded) diagnostics() int { return len(l.syntax) + len(l.rejected) }

func load(stdin io.Reader) (loaded, error) {
	events, syntax, err := event.ParseAll(stdin)
	if err != nil {
		return loaded{}, err
	}
	log := loaded{ledger: ledger.New(), syntax: syntax}
	for _, ev := range events {
		if diag := log.ledger.Apply(ev); diag != nil {
			log.rejected = append(log.rejected, *diag)
		}
	}
	return log, nil
}
