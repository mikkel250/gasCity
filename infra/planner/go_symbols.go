// Parses Go syntax only; it never loads packages or compiles checkout code.
package main

import (
	"encoding/json"
	"go/ast"
	"go/parser"
	"go/token"
	"os"
)

type request struct {
	Path        string
	Declaration string
}

type result struct {
	Package string   `json:"package,omitempty"`
	Symbols []string `json:"symbols"`
	Error   string   `json:"error,omitempty"`
}

func receiverName(expr ast.Expr) string {
	switch receiver := expr.(type) {
	case *ast.Ident:
		return receiver.Name
	case *ast.StarExpr:
		return receiverName(receiver.X)
	case *ast.IndexExpr:
		return receiverName(receiver.X)
	case *ast.IndexListExpr:
		return receiverName(receiver.X)
	case *ast.ParenExpr:
		return receiverName(receiver.X)
	}
	return ""
}

func declarationNames(decl ast.Decl) []string {
	switch decl := decl.(type) {
	case *ast.FuncDecl:
		if decl.Recv == nil {
			return []string{decl.Name.Name}
		}
		if len(decl.Recv.List) == 1 {
			if name := receiverName(decl.Recv.List[0].Type); name != "" {
				return []string{name + "." + decl.Name.Name}
			}
		}
	case *ast.GenDecl:
		var names []string
		for _, spec := range decl.Specs {
			switch spec := spec.(type) {
			case *ast.TypeSpec:
				names = append(names, spec.Name.Name)
			case *ast.ValueSpec:
				for _, name := range spec.Names {
					names = append(names, name.Name)
				}
			}
		}
		return names
	}
	return nil
}

func inspect(req request) result {
	var input any
	if req.Path == "" {
		input = "package p\n" + req.Declaration + "\n"
	}
	file, err := parser.ParseFile(token.NewFileSet(), req.Path, input, parser.SkipObjectResolution)
	if err != nil {
		return result{Error: err.Error()}
	}
	names := []string{}
	for _, decl := range file.Decls {
		names = append(names, declarationNames(decl)...)
	}
	if req.Path == "" {
		if len(file.Decls) != 1 || len(names) == 0 {
			return result{Error: "expected one function, method, type, variable or constant declaration"}
		}
		if fn, ok := file.Decls[0].(*ast.FuncDecl); ok && fn.Body != nil {
			return result{Error: "function and method declarations must not have a body"}
		}
	}
	return result{Package: file.Name.Name, Symbols: names}
}

func main() {
	var requests []request
	if json.NewDecoder(os.Stdin).Decode(&requests) != nil {
		os.Exit(1)
	}
	results := make([]result, len(requests))
	for i, req := range requests {
		results[i] = inspect(req)
	}
	if json.NewEncoder(os.Stdout).Encode(results) != nil {
		os.Exit(1)
	}
}
