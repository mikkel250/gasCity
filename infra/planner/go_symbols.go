// Parses Go syntax only; it never loads packages or compiles checkout code.
package main

import (
	"encoding/json"
	"go/ast"
	"go/parser"
	"go/token"
	"os"
	"slices"
)

type request struct {
	Path        string
	Declaration string
}

type result struct {
	Package string   `json:"package,omitempty"`
	Symbols []string `json:"symbols"`
	// Unstubbable marks a declaration that the bead judge could write no zero-value stub of.
	Unstubbable bool `json:"unstubbable,omitempty"`
	// TypedConstant marks a constant declaration that states a type, which the bead judge cannot check.
	TypedConstant bool   `json:"typed_constant,omitempty"`
	Error         string `json:"error,omitempty"`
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

// computed reports whether expr is anything but a literal with signs, negations or parentheses around it.
func computed(expr ast.Expr) bool {
	switch expr := expr.(type) {
	case *ast.ParenExpr:
		return computed(expr.X)
	case *ast.UnaryExpr:
		return expr.Op != token.ADD && expr.Op != token.SUB && expr.Op != token.NOT || computed(expr.X)
	case *ast.Ident:
		return expr.Name != "true" && expr.Name != "false"
	case *ast.BasicLit:
		return false
	}
	return true
}

// unstubbable reports whether decl is a constant, or a variable without a type, whose value is
// absent or computed. The zero value of anything else can be written without knowing its type.
// It mirrors zero in infra/bead_judge/gosource.go, and the judge's canaries compare the two.
func unstubbable(decl ast.Decl) bool {
	group, ok := decl.(*ast.GenDecl)
	return ok && slices.ContainsFunc(group.Specs, func(spec ast.Spec) bool {
		value, ok := spec.(*ast.ValueSpec)
		if !ok || group.Tok == token.VAR && value.Type != nil {
			return false
		}
		return len(value.Values) == 0 || slices.ContainsFunc(value.Values, computed)
	})
}

// typedConstant reports whether decl gives any of its constants a type. A constant that repeats
// such a line has no value, and unstubbable reports it.
func typedConstant(decl ast.Decl) bool {
	group, ok := decl.(*ast.GenDecl)
	return ok && group.Tok == token.CONST && slices.ContainsFunc(group.Specs, func(spec ast.Spec) bool {
		return spec.(*ast.ValueSpec).Type != nil
	})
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
	return result{Package: file.Name.Name, Symbols: names, Unstubbable: req.Path == "" && unstubbable(file.Decls[0]),
		TypedConstant: req.Path == "" && typedConstant(file.Decls[0])}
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
