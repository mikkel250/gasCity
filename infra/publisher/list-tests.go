// List the test declarations in every test file without compiling or running the candidate.
package main

import (
	"fmt"
	"go/ast"
	"go/parser"
	"go/token"
	"os"
	"path/filepath"
	"strings"
	"unicode"
	"unicode/utf8"
)

func main() {
	names, err := filepath.Glob("*_test.go")
	if err != nil || len(names) == 0 {
		os.Exit(1)
	}
	for _, name := range names {
		file, err := parser.ParseFile(token.NewFileSet(), name, nil, parser.SkipObjectResolution)
		if err != nil {
			os.Exit(1)
		}
		for _, decl := range file.Decls {
			fn, ok := decl.(*ast.FuncDecl)
			if !ok || fn.Recv != nil {
				continue
			}
			if fn.Name.Name == "TestMain" {
				os.Exit(1)
			}
			// Match go test: Test is not followed by a lowercase letter.
			suffix, hasPrefix := strings.CutPrefix(fn.Name.Name, "Test")
			first, _ := utf8.DecodeRuneInString(suffix)
			if hasPrefix && !unicode.IsLower(first) {
				fmt.Println(name, fn.Name.Name)
			}
		}
	}
}
