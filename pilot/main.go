package main

import (
	"fmt"
	"io"
	"os"
	"regexp"
)

var catalogCode = regexp.MustCompile(`^[A-Z]{2}-[0-9]{3}$`)

func run(args []string, out, errOut io.Writer) int {
	if len(args) != 1 {
		fmt.Fprintln(errOut, "usage: catalog-check CODE")
		return 2
	}
	if !catalogCode.MatchString(args[0]) {
		fmt.Fprintln(errOut, "invalid catalog code: expected AA-123")
		return 1
	}
	fmt.Fprintln(out, args[0])
	return 0
}

func main() {
	os.Exit(run(os.Args[1:], os.Stdout, os.Stderr))
}
