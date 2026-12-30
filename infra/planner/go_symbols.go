// Parses Go syntax only; it never loads packages or compiles checkout code.
package main

import (
	"encoding/json"
	"fmt"
	"go/ast"
	"go/parser"
	"go/token"
	"os"
	"reflect"
	"slices"
	"strings"
)

type request struct {
	Path        string
	Declaration string
	// Sources asks for the place in Path of every declaration, imports aside.
	Sources bool
	// Found holds declarations copied from a commit. The request then asks whether together they give
	// each name in Declaration the declaration that was planned for it.
	Found []string
}

// source is where one declaration stands in its file. Lines count from 1 and include the last, and
// Start and End are byte offsets. The lines include the doc comment and body. The offsets include
// neither, so a function's offsets hold its signature. A group in parentheses is one declaration.
type source struct {
	Symbols   []string `json:"symbols"`
	FirstLine int      `json:"first_line"`
	LastLine  int      `json:"last_line"`
	Start     int      `json:"start"`
	End       int      `json:"end"`
}

type result struct {
	Package string   `json:"package,omitempty"`
	Symbols []string `json:"symbols"`
	// Unstubbable marks a declaration that the bead judge could write no zero-value stub of.
	Unstubbable bool `json:"unstubbable,omitempty"`
	// TypedConstant marks a constant declaration that states a type, which the bead judge cannot check.
	TypedConstant bool     `json:"typed_constant,omitempty"`
	Sources       []source `json:"sources,omitempty"`
	Matches       bool     `json:"matches,omitempty"`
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
			Symbols:   names,
			FirstLine: files.PositionFor(first, false).Line,
			LastLine:  files.PositionFor(decl.End()-1, false).Line,
			Start:     files.PositionFor(decl.Pos(), false).Offset,
			End:       files.PositionFor(end, false).Offset,
		})
	}
	return found
}

// dump writes a syntax tree without its positions, so layout doesn't count. ast.Fprint would write
// a type that two fields share as a reference to its first use.
func dump(node any) string {
	var text strings.Builder
	var write func(value reflect.Value)
	write = func(value reflect.Value) {
		switch value.Kind() {
		case reflect.Invalid:
			text.WriteString("nil")
		case reflect.Interface, reflect.Pointer:
			write(value.Elem())
		case reflect.Slice:
			text.WriteString("[")
			for i := range value.Len() {
				write(value.Index(i))
				text.WriteString(",")
			}
			text.WriteString("]")
		case reflect.Struct:
			text.WriteString(value.Type().Name() + "{")
			for i := range value.NumField() {
				if value.Field(i).Type() != reflect.TypeFor[token.Pos]() {
					write(value.Field(i))
					text.WriteString(",")
				}
			}
			text.WriteString("}")
		default:
			fmt.Fprintf(&text, "%q", fmt.Sprint(value))
		}
	}
	write(reflect.ValueOf(node))
	return text.String()
}

// split gives every field one name, or none if the names are dropped.
func split(fields *ast.FieldList, keepNames bool) {
	if fields == nil {
		return
	}
	var list []*ast.Field
	for _, field := range fields.List {
		if len(field.Names) == 0 {
			list = append(list, field)
		}
		for _, name := range field.Names {
			single := &ast.Field{Type: field.Type, Tag: field.Tag}
			if keepNames {
				single.Names = []*ast.Ident{name}
			}
			list = append(list, single)
		}
	}
	fields.List = list
}

// normalize removes what a caller can't see: the names of parameters and results, and whether
// neighbors share a type, as in (a, b int).
func normalize(node ast.Node) {
	ast.Inspect(node, func(node ast.Node) bool {
		switch node := node.(type) {
		case *ast.FuncType:
			split(node.TypeParams, true)
			split(node.Params, false)
			split(node.Results, false)
		case *ast.StructType:
			split(node.Fields, true)
		}
		return true
	})
}

// planned is one name's declaration in a form that can be compared.
type planned struct {
	form   string
	fields []string // of a struct type
}

// forms returns the comparable declaration of every name in decl. A constant that repeats the line
// above it gets that line's type and value, and one whose value uses iota also gets its number.
func forms(decl ast.Decl) map[string]planned {
	normalize(decl)
	found := map[string]planned{}
	switch decl := decl.(type) {
	case *ast.FuncDecl:
		form := "func " + dump(decl.Type)
		if decl.Recv != nil {
			split(decl.Recv, false)
			form += dump(decl.Recv)
		}
		for _, name := range declarationNames(decl) {
			found[name] = planned{form: form}
		}
	case *ast.GenDecl:
		var repeated *ast.ValueSpec
		for number, spec := range decl.Specs {
			switch spec := spec.(type) {
			case *ast.TypeSpec:
				split(spec.TypeParams, true)
				entry := planned{form: "type " + dump(spec.TypeParams)}
				if spec.Assign.IsValid() {
					entry.form += "= "
				}
				if fields, ok := spec.Type.(*ast.StructType); ok {
					entry.form += "struct"
					for _, field := range fields.Fields.List {
						entry.fields = append(entry.fields, dump(field))
					}
				} else {
					entry.form += dump(spec.Type)
				}
				found[spec.Name.Name] = entry
			case *ast.ValueSpec:
				values := spec
				if decl.Tok == token.CONST && spec.Type == nil && len(spec.Values) == 0 && repeated != nil {
					values = repeated
				}
				repeated = values
				for i, name := range spec.Names {
					form := decl.Tok.String() + " " + dump(values.Type)
					switch {
					case decl.Tok == token.VAR && values.Type != nil:
						// The first value of a variable with a type is not part of what callers see.
					case len(values.Values) == len(spec.Names):
						form += dump(values.Values[i])
						if usesIota(values.Values[i]) {
							form += dump(number)
						}
					default: // One call that gives several values, or a value that is missing.
						form += dump(values.Values) + dump(i)
					}
					found[name.Name] = planned{form: form}
				}
			}
		}
	}
	return found
}

func usesIota(expr ast.Expr) bool {
	found := false
	ast.Inspect(expr, func(node ast.Node) bool {
		name, ok := node.(*ast.Ident)
		found = found || ok && name.Name == "iota"
		return !found
	})
	return found
}

// matches reports whether the found declarations give every planned name its planned declaration.
// Only the syntax is compared, so another spelling of the same type differs. As in the bead judge,
// a struct may have more fields than planned.
func matches(plan ast.Decl, found []ast.Decl) bool {
	have := map[string]planned{}
	for _, decl := range found {
		for name, entry := range forms(decl) {
			have[name] = entry
		}
	}
	for name, want := range forms(plan) {
		if name == "_" { // Go lets a package repeat it, and nothing can use it.
			continue
		}
		entry, ok := have[name]
		if !ok || entry.form != want.form || slices.ContainsFunc(want.fields, func(field string) bool {
			return !slices.Contains(entry.fields, field)
		}) {
			return false
		}
	}
	return true
}

func inspect(req request) result {
	var input any
	if req.Path == "" {
		input = "package p\n" + req.Declaration + "\n"
	}
	files, mode := token.NewFileSet(), parser.SkipObjectResolution
	if req.Sources {
		mode |= parser.ParseComments // For the doc comments.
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
	checked := result{Package: file.Name.Name, Symbols: names, Unstubbable: req.Path == "" && unstubbable(file.Decls[0]),
		TypedConstant: req.Path == "" && typedConstant(file.Decls[0])}
	if req.Sources {
		checked.Sources = sources(files, file)
	}
	if len(req.Found) > 0 {
		var found []ast.Decl
		for _, text := range req.Found {
			parsed, err := parser.ParseFile(token.NewFileSet(), "", "package p\n"+text+"\n", parser.SkipObjectResolution)
			if err != nil {
				return result{Error: "copied declaration: " + err.Error()}
			}
			found = append(found, parsed.Decls...)
		}
		checked.Matches = matches(file.Decls[0], found)
	}
	return checked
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
