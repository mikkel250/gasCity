// Command stockroom answers questions about an inventory event log read from
// standard input. README.md is the contract for its output.
package main

import (
	"os"

	"example.invalid/gascity/stockroom/internal/cli"
)

func main() {
	os.Exit(cli.Run(os.Args[1:], os.Stdin, os.Stdout, os.Stderr))
}
