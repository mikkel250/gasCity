// Parses Go syntax only; it never loads packages or compiles checkout code.
package main

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"go/ast"
	"go/build"
	"go/parser"
	"go/token"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"time"
)

type request struct {
	Path        string
	Declaration string
	// Sources asks for the place in Path of every declaration, imports aside, and whether workers build Path.
	Sources bool
	// Found is a declaration copied from a commit. The request then asks which names in Declaration it
	// declares as planned.
	Found string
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
	Built         bool     `json:"built,omitempty"`
	Matches       []string `json:"matches,omitempty"`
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

// digest gives parts of any length a name of fixed length, so that comparing code nested to any depth
// takes time and memory in proportion to its source.
func digest(parts ...string) string {
	return fmt.Sprintf("%x", sha256.Sum256(fmt.Appendf(nil, "%q", parts)))
}

// predeclared names one type in two ways.
var predeclared = map[string]string{"byte": "uint8", "rune": "int32"}

// form returns the digest of a syntax tree. It visits each node once and drops only what callers can't
// see: layout, parentheses, parameter names, and the order of an interface's methods.
func form(node any) string {
	value := reflect.ValueOf(node)
	if !value.IsValid() || (value.Kind() == reflect.Pointer || value.Kind() == reflect.Slice) && value.IsNil() {
		return digest("nil")
	}
	switch node := node.(type) {
	case token.Pos: // Some tokens, such as the ... of a call, are recorded only as a position.
		return digest(fmt.Sprint(node.IsValid()))
	case *ast.ParenExpr:
		return form(node.X)
	case *ast.Ident:
		if node.Name == "any" {
			return digest("interface")
		}
		if name, ok := predeclared[node.Name]; ok {
			return digest("name", name)
		}
		return digest("name", node.Name)
	case *ast.FuncType:
		return digest("func", digest(fields(node.TypeParams, true)...), digest(fields(node.Params, false)...),
			digest(fields(node.Results, false)...))
	case *ast.StructType:
		return digest(append([]string{"struct"}, fields(node.Fields, true)...)...)
	case *ast.InterfaceType:
		methods := fields(node.Methods, true)
		slices.Sort(methods)
		return digest(append([]string{"interface"}, methods...)...)
	}
	var parts []string
	switch value.Kind() {
	case reflect.Pointer:
		return form(value.Elem().Interface())
	case reflect.Slice:
		for i := range value.Len() {
			parts = append(parts, form(value.Index(i).Interface()))
		}
	case reflect.Struct:
		parts = append(parts, value.Type().Name())
		for i := range value.NumField() {
			parts = append(parts, form(value.Field(i).Interface()))
		}
	default:
		return digest(fmt.Sprint(value))
	}
	return digest(parts...)
}

// fields returns the form of every field on its own, so (a, b int) equals (a int, b int).
func fields(list *ast.FieldList, named bool) []string {
	var forms []string
	if list == nil {
		return nil
	}
	for _, field := range list.List {
		typ, tag := form(field.Type), form(field.Tag)
		if len(field.Names) == 0 {
			forms = append(forms, digest(typ, tag))
		}
		for _, name := range field.Names {
			if named {
				forms = append(forms, digest(name.Name, typ, tag))
			} else {
				forms = append(forms, digest(typ, tag))
			}
		}
	}
	return forms
}

// planned is one name's declaration in a form that can be compared.
type planned struct {
	form    string
	pointer bool              // The receiver is a pointer.
	members map[string]member // of a struct type
}

type member struct {
	typ, tag string
	embedded bool
}

func members(list *ast.FieldList) map[string]member {
	found := map[string]member{}
	for _, field := range list.List {
		entry := member{typ: form(field.Type), embedded: len(field.Names) == 0}
		if field.Tag != nil {
			entry.tag = field.Tag.Value
		}
		if entry.embedded {
			found[embeddedName(field.Type)] = entry
		}
		for _, name := range field.Names {
			if name.Name != "_" { // Nothing can use it.
				found[name.Name] = entry
			}
		}
	}
	return found
}

func embeddedName(expr ast.Expr) string {
	if pointer, ok := expr.(*ast.StarExpr); ok {
		expr = pointer.X
	}
	if imported, ok := expr.(*ast.SelectorExpr); ok {
		return imported.Sel.Name
	}
	return receiverName(expr)
}

// valueType returns the type that a variable gets from its value, or nil if the value alone doesn't show it.
func valueType(expr ast.Expr) ast.Expr {
	switch expr := expr.(type) {
	case *ast.ParenExpr:
		return valueType(expr.X)
	case *ast.UnaryExpr:
		if !computed(expr) {
			return valueType(expr.X)
		}
	case *ast.BasicLit:
		return ast.NewIdent(map[token.Token]string{token.INT: "int", token.FLOAT: "float64", token.IMAG: "complex128",
			token.CHAR: "rune", token.STRING: "string"}[expr.Kind])
	case *ast.Ident:
		if !computed(expr) {
			return ast.NewIdent("bool")
		}
	case *ast.CallExpr: // The usual way to declare a variable planned as an error.
		if fun, ok := expr.Fun.(*ast.SelectorExpr); ok {
			if name, ok := fun.X.(*ast.Ident); ok && slices.Contains([]string{"errors.New", "fmt.Errorf"}, name.Name+"."+fun.Sel.Name) {
				return ast.NewIdent("error")
			}
		}
	}
	return nil
}

// forms returns the comparable declaration of every name in decl that wanted accepts, and spends no time
// on the others. A constant that repeats the line above it gets that line's type and value, and one
// whose value uses iota also gets its number.
func forms(decl ast.Decl, wanted func(name string) bool) map[string]planned {
	found := map[string]planned{}
	switch decl := decl.(type) {
	case *ast.FuncDecl:
		names := declarationNames(decl)
		if !slices.ContainsFunc(names, wanted) {
			break
		}
		entry := planned{form: digest("func", form(decl.Type))}
		if decl.Recv != nil && len(decl.Recv.List) == 1 {
			receiver := ast.Unparen(decl.Recv.List[0].Type)
			if pointer, ok := receiver.(*ast.StarExpr); ok {
				entry.pointer, receiver = true, pointer.X
			}
			entry.form = digest("method", form(receiver), form(decl.Type))
		}
		for _, name := range names {
			found[name] = entry
		}
	case *ast.GenDecl:
		var repeated *ast.ValueSpec
		for number, spec := range decl.Specs {
			switch spec := spec.(type) {
			case *ast.TypeSpec:
				if !wanted(spec.Name.Name) {
					continue
				}
				kind := digest("type", form(spec.Assign), digest(fields(spec.TypeParams, true)...))
				if structure, ok := spec.Type.(*ast.StructType); ok {
					found[spec.Name.Name] = planned{form: digest(kind, "struct"), members: members(structure.Fields)}
				} else {
					found[spec.Name.Name] = planned{form: digest(kind, form(spec.Type))}
				}
			case *ast.ValueSpec:
				values := spec
				if decl.Tok == token.CONST && spec.Type == nil && len(spec.Values) == 0 && repeated != nil {
					values = repeated
				}
				repeated = values
				for i, name := range spec.Names {
					if wanted(name.Name) {
						found[name.Name] = planned{form: valueForm(decl.Tok, values, i, number)}
					}
				}
			}
		}
	}
	return found
}

// valueForm compares a variable by its type if the declaration shows one. A caller sees a constant's
// value too, and only the same value is sure to give a variable the same type if no type is shown.
func valueForm(kind token.Token, spec *ast.ValueSpec, i, number int) string {
	paired := len(spec.Values) == len(spec.Names)
	if kind == token.VAR {
		typ := spec.Type
		if typ == nil && paired {
			typ = valueType(spec.Values[i])
		}
		if typ != nil {
			return digest("var", form(typ))
		}
	}
	if !paired { // One call that gives several values, or a value that is missing.
		return digest(kind.String(), form(spec.Type), form(spec.Values), fmt.Sprint(i))
	}
	parts := []string{kind.String(), form(spec.Type), form(spec.Values[i])}
	if usesIota(spec.Values[i]) {
		parts = append(parts, fmt.Sprint(number))
	}
	return digest(parts...)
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

// provides reports whether code written against want also compiles against entry, as far as syntax
// shows. Like the bead judge, it lets a struct have more fields, a planned field be an embedded one,
// and a method planned on a pointer have a value receiver.
func (entry planned) provides(want planned) bool {
	if entry.form != want.form || entry.pointer && !want.pointer {
		return false
	}
	for name, field := range want.members {
		have, ok := entry.members[name]
		if !ok || have.typ != field.typ || field.tag != "" && have.tag != field.tag || field.embedded && !have.embedded {
			return false
		}
	}
	return true
}

// matches returns the planned names that found declares as planned. It compares only syntax, so it leaves
// out a name whose type is spelled in another way.
func matches(plan, found ast.Decl) []string {
	wanted := forms(plan, func(string) bool { return true })
	var names []string
	for name, entry := range forms(found, func(name string) bool { _, ok := wanted[name]; return ok }) {
		if entry.provides(wanted[name]) {
			names = append(names, name)
		}
	}
	slices.Sort(names)
	return names
}

// workerBuilds reports whether the build that workers and the bead judge use includes a file: Linux
// without cgo. A file for only one of the processors they may have does not count.
func workerBuilds(path string) (bool, error) {
	for _, processor := range []string{"amd64", "arm64"} {
		context := build.Context{GOOS: "linux", GOARCH: processor, Compiler: "gc", ReleaseTags: build.Default.ReleaseTags}
		if included, err := context.MatchFile(filepath.Dir(path), filepath.Base(path)); err != nil || !included {
			return false, err
		}
	}
	return true, nil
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
		if checked.Built, err = workerBuilds(req.Path); err != nil {
			return result{Error: err.Error()}
		}
	}
	if req.Found != "" {
		found, err := parser.ParseFile(token.NewFileSet(), "", "package p\n"+req.Found+"\n", parser.SkipObjectResolution)
		if err != nil {
			return result{Error: err.Error()}
		}
		checked.Matches = matches(file.Decls[0], found.Decls[0])
	}
	return checked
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
