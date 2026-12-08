// Check the appended Go source without executing it.
package main

import (
	"fmt"
	"go/ast"
	"go/parser"
	"go/token"
	"os"
	"strings"
	"unicode"
	"unicode/utf8"
)

func main() {
	if len(os.Args) != 4 {
		fmt.Fprintln(os.Stderr, "usage: flat-test BASELINE SUBMISSION TEST_NAME")
		os.Exit(1)
	}
	if err := checkFlat(os.Args[1], os.Args[2], os.Args[3]); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func checkFlat(baseline, submission, testName string) error {
	base, err := os.Stat(baseline)
	if err != nil {
		return err
	}
	files := token.NewFileSet()
	file, err := parser.ParseFile(files, submission, nil, parser.SkipObjectResolution)
	if err != nil {
		return err
	}
	var tests []string
	for _, decl := range file.Decls {
		fn, ok := decl.(*ast.FuncDecl)
		if !ok || fn.Recv != nil || int64(files.PositionFor(fn.Pos(), false).Offset) < base.Size() {
			continue
		}
		// Match go test's naming rule: Test is not followed by a lowercase letter.
		suffix, hasPrefix := strings.CutPrefix(fn.Name.Name, "Test")
		first, _ := utf8.DecodeRuneInString(suffix)
		if hasPrefix && !unicode.IsLower(first) {
			tests = append(tests, fn.Name.Name)
		}
	}
	if len(tests) != 1 || tests[0] != testName {
		return fmt.Errorf("expected exactly one appended test named %s, found %v", testName, tests)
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
