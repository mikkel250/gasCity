// Check the appended Go source without executing it.
package main

import (
	"fmt"
	"go/ast"
	"go/parser"
	"go/token"
	"os"
)

func main() {
	if len(os.Args) != 3 {
		fmt.Fprintln(os.Stderr, "usage: flat-test BASELINE SUBMISSION")
		os.Exit(1)
	}
	if err := checkFlat(os.Args[1], os.Args[2]); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func checkFlat(baseline, submission string) error {
	base, err := os.Stat(baseline)
	if err != nil {
		return err
	}
	files := token.NewFileSet()
	file, err := parser.ParseFile(files, submission, nil, parser.SkipObjectResolution)
	if err != nil {
		return err
	}
	// The prefix is checked separately and may have its own subtests. In the
	// appended code, reject Run selectors even if a call would never execute
	// or the method is first assigned to a variable.
	var found error
	ast.Inspect(file, func(n ast.Node) bool {
		if found != nil {
			return false
		}
		if sel, ok := n.(*ast.SelectorExpr); ok && sel.Sel.Name == "Run" {
			pos := files.PositionFor(sel.Sel.Pos(), false)
			if int64(pos.Offset) >= base.Size() {
				found = fmt.Errorf("%s: the appended test must be flat (no .Run selectors)", pos)
			}
		}
		return true
	})
	return found
}
