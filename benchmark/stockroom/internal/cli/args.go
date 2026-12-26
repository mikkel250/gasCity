package cli

import (
	"fmt"
	"strings"

	"example.invalid/gascity/stockroom/internal/event"
	"example.invalid/gascity/stockroom/internal/query"
)

// commandNames is the list the help command prints.
var commandNames = []string{"check", "balance", "history", "find", "report", "help"}

// command is a parsed command line.
type command struct {
	name      string
	sku       string      // history; optional filter for balance
	warehouse string      // optional filter for balance
	query     query.Query // find
	count     bool        // find --count
	format    string      // report
}

// flags reads "--name value" pairs. Each flag may appear once.
type flags struct {
	seen map[string]bool
}

// value returns the value that follows the flag at args[*i] and advances *i
// to it.
func (f *flags) value(args []string, i *int, need string) (string, error) {
	name := args[*i]
	if f.seen[name] {
		return "", fmt.Errorf("duplicate flag %q", name)
	}
	if f.seen == nil {
		f.seen = map[string]bool{}
	}
	f.seen[name] = true
	*i++
	if *i == len(args) {
		return "", fmt.Errorf("%s needs %s", name, need)
	}
	return args[*i], nil
}

func parseArgs(args []string) (command, error) {
	if len(args) == 0 {
		return command{}, fmt.Errorf("missing command")
	}
	cmd := command{name: args[0]}
	rest := args[1:]
	var err error
	switch cmd.name {
	case "check", "help":
		if len(rest) != 0 {
			err = fmt.Errorf("%s takes no arguments", cmd.name)
		}
	case "balance":
		err = parseBalance(&cmd, rest)
	case "history":
		err = parseHistory(&cmd, rest)
	case "find":
		err = parseFind(&cmd, rest)
	case "report":
		err = parseReport(&cmd, rest)
	default:
		err = fmt.Errorf("unknown command %q", cmd.name)
	}
	if err != nil {
		return command{}, err
	}
	return cmd, nil
}

func parseBalance(cmd *command, args []string) error {
	var seen flags
	for i := 0; i < len(args); i++ {
		switch args[i] {
		case "--sku":
			value, err := seen.value(args, &i, "a SKU")
			if err != nil {
				return err
			}
			if !event.ValidSKU(value) {
				return fmt.Errorf("bad sku %q", value)
			}
			cmd.sku = value
		case "--wh":
			value, err := seen.value(args, &i, "a warehouse")
			if err != nil {
				return err
			}
			if !event.ValidWarehouse(value) {
				return fmt.Errorf("bad warehouse %q", value)
			}
			cmd.warehouse = value
		default:
			return fmt.Errorf("unknown argument %q", args[i])
		}
	}
	return nil
}

func parseHistory(cmd *command, args []string) error {
	if len(args) != 1 {
		return fmt.Errorf("history needs one SKU")
	}
	if !event.ValidSKU(args[0]) {
		return fmt.Errorf("bad sku %q", args[0])
	}
	cmd.sku = args[0]
	return nil
}

// parseFind accepts --count only as the first argument. Everything after it
// is the query, joined with single spaces.
func parseFind(cmd *command, args []string) error {
	if len(args) > 0 && args[0] == "--count" {
		cmd.count = true
		args = args[1:]
	}
	if len(args) == 0 {
		return fmt.Errorf("find needs a query")
	}
	q, err := query.Parse(strings.Join(args, " "))
	if err != nil {
		return fmt.Errorf("query: %v", err)
	}
	cmd.query = q
	return nil
}

func parseReport(cmd *command, args []string) error {
	cmd.format = "text"
	var seen flags
	for i := 0; i < len(args); i++ {
		switch args[i] {
		case "--format":
			value, err := seen.value(args, &i, "text or csv")
			if err != nil {
				return err
			}
			if value != "text" && value != "csv" {
				return fmt.Errorf("--format needs text or csv")
			}
			cmd.format = value
		default:
			return fmt.Errorf("unknown argument %q", args[i])
		}
	}
	return nil
}
