package query

import "example.invalid/gascity/stockroom/internal/ledger"

// History returns the journal entries for one SKU, in the order applied.
func History(journal []ledger.Entry, sku string) []ledger.Entry {
	var entries []ledger.Entry
	for _, entry := range journal {
		if entry.SKU == sku {
			entries = append(entries, entry)
		}
	}
	return entries
}
