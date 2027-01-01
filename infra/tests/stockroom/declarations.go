// The top-level declarations of the Go file on standard input, as JSON.
//
// The rehearsals compare what a context pack shows with this. It is written apart from the planner's helper,
// go_symbols.go, which renders the packs.
package main

import (
	"encoding/json"
	"go/ast"
	"go/parser"
	"go/token"
	"io"
	"log"
	"os"
)

type declaration struct {
	Symbols []string `json:"symbols"` // a method is Type.Method
	First   int      `json:"first"`   // lines, the doc comment included
	Last    int      `json:"last"`
	Start   int      `json:"start"` // lines of Text
	End     int      `json:"end"`
	Text    string   `json:"text"` // without the doc comment and a function's body
}

func receiver(field *ast.Field) string {
	expr := field.Type
	if star, ok := expr.(*ast.StarExpr); ok {
		expr = star.X
	}
	return expr.(*ast.Ident).Name + "."
}

func main() {
	source, err := io.ReadAll(os.Stdin)
	if err != nil {
		log.Fatal(err)
	}
	files := token.NewFileSet()
	file, err := parser.ParseFile(files, "", source, parser.ParseComments)
	if err != nil {
		log.Fatal(err)
	}
	found := []declaration{}
	for _, decl := range file.Decls {
		var symbols []string
		first, end := decl.Pos(), decl.End()
		switch d := decl.(type) {
		case *ast.FuncDecl:
			name := d.Name.Name
			if d.Recv != nil {
				name = receiver(d.Recv.List[0]) + name
			}
			symbols, end = []string{name}, d.Type.End()
			if d.Doc != nil {
				first = d.Doc.Pos()
			}
		case *ast.GenDecl:
			if d.Tok == token.IMPORT {
				continue
			}
			for _, spec := range d.Specs {
				if typed, ok := spec.(*ast.TypeSpec); ok {
					symbols = append(symbols, typed.Name.Name)
				} else {
					for _, name := range spec.(*ast.ValueSpec).Names {
						symbols = append(symbols, name.Name)
					}
				}
			}
			if d.Doc != nil {
				first = d.Doc.Pos()
			}
		}
		line := func(pos token.Pos) int { return files.Position(pos).Line }
		found = append(found, declaration{symbols, line(first), line(decl.End() - 1), line(decl.Pos()), line(end - 1),
			string(source[files.Position(decl.Pos()).Offset:files.Position(end).Offset])})
	}
	if err := json.NewEncoder(os.Stdout).Encode(found); err != nil {
		log.Fatal(err)
	}
}
