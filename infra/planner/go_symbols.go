// Parses Go syntax only; it never loads packages or compiles checkout code.
package main

import (
	"bytes"
	"encoding/json"
	"go/ast"
	"go/build/constraint"
	"go/format"
	"go/parser"
	"go/token"
	"os"
	"slices"
	"strconv"
	"time"
)

type request struct {
	Path        string
	Declaration string
	// Sources asks for the place in Path of every declaration, imports aside.
	Sources bool
	// Print asks for the text of Declaration in the layout of Go's own printer. Printing nested code can
	// take far longer than parsing it, so the caller limits the length.
	Print bool
}

// source is where one declaration stands in its file. Lines count from 1 and include the last, and
// Start and End are byte offsets. The lines include the doc comment and body. The offsets include
// neither, so a function's offsets hold its signature. A group in parentheses is one declaration.
type source struct {
	Kind      string   `json:"kind"`
	Symbols   []string `json:"symbols"`
	FirstLine int      `json:"first_line"`
	LastLine  int      `json:"last_line"`
	Start     int      `json:"start"`
	End       int      `json:"end"`
}

type result struct {
	Package string   `json:"package,omitempty"`
	Symbols []string `json:"symbols"`
	// AlwaysBuilt marks a file that every build of its package includes, unless its name or directory rules it out.
	AlwaysBuilt bool `json:"always_built,omitempty"`
	// Unstubbable marks a declaration that the bead judge could write no zero-value stub of.
	Unstubbable bool `json:"unstubbable,omitempty"`
	// TypedConstant marks a constant declaration that states a type, which the bead judge cannot check.
	TypedConstant bool     `json:"typed_constant,omitempty"`
	Sources       []source `json:"sources,omitempty"`
	Kind          string   `json:"kind,omitempty"`
	Printed       string   `json:"printed,omitempty"`
	Error         string   `json:"error,omitempty"`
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

// alwaysBuilt reports whether file has no build constraint and no cgo, so that no build setting leaves it out.
// It takes any comment in the form of a constraint before the package clause for one, also where Go would not.
func alwaysBuilt(file *ast.File) bool {
	if file.Name.Name == "documentation" { // Go ignores such a file.
		return false
	}
	for _, spec := range file.Imports {
		if path, _ := strconv.Unquote(spec.Path.Value); path == "C" {
			return false
		}
	}
	for _, group := range file.Comments {
		for _, comment := range group.List {
			if comment.Pos() < file.Package && (constraint.IsGoBuild(comment.Text) || constraint.IsPlusBuild(comment.Text)) {
				return false
			}
		}
	}
	return true
}

// declarationKind returns the keyword that decl starts with.
func declarationKind(decl ast.Decl) string {
	if group, ok := decl.(*ast.GenDecl); ok {
		return group.Tok.String()
	}
	return token.FUNC.String()
}

// sources places every declaration that declares a name. //line comments don't change the lines.
func sources(files *token.FileSet, file *ast.File) []source {
	var found []source
	for _, decl := range file.Decls {
		names := declarationNames(decl)
		if len(names) == 0 {
			continue
		}
		first, end := decl.Pos(), decl.End()
		switch decl := decl.(type) {
		case *ast.FuncDecl:
			end = decl.Type.End()
			if decl.Doc != nil {
				first = decl.Doc.Pos()
			}
		case *ast.GenDecl:
			if decl.Doc != nil {
				first = decl.Doc.Pos()
			}
		}
		found = append(found, source{
			Kind:      declarationKind(decl),
			Symbols:   names,
			FirstLine: files.PositionFor(first, false).Line,
			LastLine:  files.PositionFor(decl.End()-1, false).Line,
			Start:     files.PositionFor(decl.Pos(), false).Offset,
			End:       files.PositionFor(end, false).Offset,
		})
	}
	return found
}

// printed returns a declaration without its comments. The empty file set hides the source's line breaks,
// so the same code always gets the same layout.
func printed(decl ast.Decl) (string, error) {
	var text bytes.Buffer
	err := format.Node(&text, token.NewFileSet(), decl)
	return text.String(), err
}

func inspect(req request) result {
	var input any
	if req.Path == "" {
		input = "package p\n" + req.Declaration + "\n"
	}
	files, mode := token.NewFileSet(), parser.SkipObjectResolution
	if req.Path != "" {
		mode |= parser.ParseComments // For the build constraints and doc comments.
	}
	file, err := parser.ParseFile(files, req.Path, input, mode)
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
	found := result{Package: file.Name.Name, Symbols: names, Unstubbable: req.Path == "" && unstubbable(file.Decls[0]),
		TypedConstant: req.Path == "" && typedConstant(file.Decls[0]), AlwaysBuilt: req.Path != "" && alwaysBuilt(file)}
	if req.Sources {
		found.Sources = sources(files, file)
	}
	if req.Path == "" {
		found.Kind = declarationKind(file.Decls[0])
	}
	if req.Print {
		if found.Printed, err = printed(file.Decls[0]); err != nil {
			return result{Error: err.Error()}
		}
	}
	return found
}

// stopWithParent ends this program when `go run` does. A caller that gives up kills only `go run`.
func stopWithParent() {
	parent := os.Getppid()
	for os.Getppid() == parent {
		time.Sleep(100 * time.Millisecond)
	}
	os.Exit(1)
}

func main() {
	go stopWithParent()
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
