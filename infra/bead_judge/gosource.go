// Trusted Go source helper for judge.py. It parses and generates source, and
// never runs code from a commit.
package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"go/ast"
	"go/constant"
	"go/format"
	"go/parser"
	"go/token"
	"go/types"
	"maps"
	"os"
	"sort"
	"strconv"
	"strings"
)

func main() {
	commands := map[string]func() (any, error){"inspect": inspect, "stubs": stubs, "contract": contract, "ranges": ranges, "probe": probe}
	if len(os.Args) != 2 || commands[os.Args[1]] == nil {
		fatal(errors.New("usage: gosource inspect|stubs|contract|ranges|probe"))
	}
	result, err := commands[os.Args[1]]()
	if err == nil {
		err = json.NewEncoder(os.Stdout).Encode(result)
	}
	if err != nil {
		fatal(err)
	}
}

func fatal(err error) {
	fmt.Fprintln(os.Stderr, "gosource:", err)
	os.Exit(1)
}

func input(request any) error {
	return json.NewDecoder(os.Stdin).Decode(request)
}

type inspection struct {
	Error         string   `json:"error"`         // syntax error
	Formatted     bool     `json:"formatted"`     // gofmt would not change it
	Functions     []string `json:"functions"`     // top-level functions; only these can be tests
	Skip          string   `json:"skip"`          // position of a Skip selector
	Unconditional string   `json:"unconditional"` // position of a failure no result can avoid
}

func inspect() (any, error) {
	var sources map[string]string
	if err := input(&sources); err != nil {
		return nil, err
	}
	results := map[string]inspection{}
	for path, source := range sources {
		files := token.NewFileSet()
		file, err := parser.ParseFile(files, path, source, parser.SkipObjectResolution)
		if err != nil {
			results[path] = inspection{Error: err.Error()}
			continue
		}
		result := inspection{Functions: []string{}}
		formatted, err := format.Source([]byte(source))
		result.Formatted = err == nil && string(formatted) == source
		for _, decl := range file.Decls {
			if fn, ok := decl.(*ast.FuncDecl); ok && fn.Recv == nil {
				result.Functions = append(result.Functions, fn.Name.Name)
			}
		}
		position := func(pos token.Pos) string {
			if !pos.IsValid() {
				return ""
			}
			return files.PositionFor(pos, false).String()
		}
		// Refuse the selector even if it is unreachable or stored in a variable.
		ast.Inspect(file, func(n ast.Node) bool {
			if sel, ok := n.(*ast.SelectorExpr); ok && result.Skip == "" {
				switch sel.Sel.Name {
				case "Skip", "Skipf", "SkipNow":
					result.Skip = position(sel.Sel.Pos())
				}
			}
			return true
		})
		result.Unconditional = position(unconditionalFailure(file))
		results[path] = result
	}
	return results, nil
}

// unconditionalFailure finds a test that fails whatever the code under test
// returns, because it reaches a failure call without branching on a value.
// It reads the statements of one file and proves nothing: a test it does not
// report may still be unable to pass.
func unconditionalFailure(file *ast.File) token.Pos {
	failing := map[string]token.Pos{} // functions in this file that always fail
	packages := map[string]bool{}     // names the file gives its imports
	for _, spec := range file.Imports {
		name := strings.Trim(spec.Path.Value, "\"`")
		name = name[strings.LastIndex(name, "/")+1:]
		if spec.Name != nil {
			name = spec.Name.Name
		}
		packages[name] = true
	}
	for changed := true; changed; {
		changed = false
		for _, decl := range file.Decls {
			fn, ok := decl.(*ast.FuncDecl)
			if !ok || fn.Recv != nil || fn.Body == nil || failing[fn.Name.Name].IsValid() {
				continue
			}
			path := path{failing: failing, packages: packages, literals: map[string]bool{}, assigned: assignments(fn.Body)}
			if pos := path.block(fn.Body.List); pos.IsValid() {
				failing[fn.Name.Name] = pos
				changed = true
			}
		}
	}
	first := token.NoPos
	for name, pos := range failing {
		if strings.HasPrefix(name, "Test") && (first == token.NoPos || pos < first) {
			first = pos
		}
	}
	return first
}

// path follows the statements that always run in one function body.
type path struct {
	failing  map[string]token.Pos
	packages map[string]bool // imported packages: slog.Error fails no test
	literals map[string]bool // local names holding a nonempty composite literal
	assigned map[string]int  // how often the function sets each name
	left     bool            // an earlier branch may have left this path
}

// assignments counts how often a function body sets each name. A name set twice may hold
// its literal on one branch only, so it is not followed as a nonempty table.
func assignments(body *ast.BlockStmt) map[string]int {
	counts := map[string]int{}
	ast.Inspect(body, func(n ast.Node) bool {
		switch n := n.(type) {
		case *ast.AssignStmt:
			for _, name := range n.Lhs {
				if ident, ok := name.(*ast.Ident); ok {
					counts[ident.Name]++
				}
			}
		case *ast.ValueSpec:
			for _, name := range n.Names {
				counts[name.Name]++
			}
		}
		return true
	})
	return counts
}

func (p *path) block(list []ast.Stmt) token.Pos {
	for _, stmt := range list {
		if pos := p.stmt(stmt); pos.IsValid() {
			return pos
		}
	}
	return token.NoPos
}

func (p *path) stmt(stmt ast.Stmt) token.Pos {
	if p.left {
		return token.NoPos
	}
	switch stmt := stmt.(type) {
	case *ast.ExprStmt:
		return p.call(stmt.X)
	case *ast.DeferStmt: // Nothing the test does later cancels it.
		return p.call(stmt.Call)
	case *ast.BlockStmt:
		return p.block(stmt.List)
	case *ast.LabeledStmt:
		return p.stmt(stmt.Stmt)
	case *ast.AssignStmt:
		for i, name := range stmt.Lhs {
			if ident, ok := name.(*ast.Ident); ok && len(stmt.Lhs) == len(stmt.Rhs) {
				p.literals[ident.Name] = nonemptyLiteral(stmt.Rhs[i]) && p.assigned[ident.Name] == 1
			}
		}
	case *ast.DeclStmt:
		if decl, ok := stmt.Decl.(*ast.GenDecl); ok && decl.Tok == token.VAR {
			for _, spec := range decl.Specs {
				value := spec.(*ast.ValueSpec)
				for i, name := range value.Names {
					p.literals[name.Name] = len(value.Names) == len(value.Values) && nonemptyLiteral(value.Values[i]) &&
						p.assigned[name.Name] == 1
				}
			}
		}
	case *ast.IfStmt:
		body, other := p.branch(stmt.Body), token.NoPos
		if stmt.Else != nil {
			other = p.branch(stmt.Else)
		}
		// A constant condition picks its branch. Otherwise both branches must fail.
		if value, constant := constantCondition(stmt.Cond); constant && !value || !constant && !other.IsValid() {
			body = other
		}
		if body.IsValid() {
			return body
		}
	case *ast.ForStmt:
		if value, constant := constantCondition(stmt.Cond); stmt.Cond == nil || constant && value {
			if pos := p.branch(stmt.Body); pos.IsValid() {
				return pos
			}
		}
	case *ast.RangeStmt:
		ident, ok := stmt.X.(*ast.Ident)
		if nonemptyLiteral(stmt.X) || ok && p.literals[ident.Name] {
			if pos := p.branch(stmt.Body); pos.IsValid() {
				return pos
			}
		}
	}
	p.left = leaves(stmt, true, true)
	return token.NoPos
}

// branch follows a nested statement without ending the enclosing path. The
// statement may not run, so what it assigns is not known to that path.
func (p *path) branch(stmt ast.Stmt) token.Pos {
	nested := *p
	nested.literals = maps.Clone(p.literals)
	return nested.stmt(stmt)
}

func (p *path) call(expr ast.Expr) token.Pos {
	call, ok := expr.(*ast.CallExpr)
	if !ok {
		return token.NoPos
	}
	body := func(expr ast.Expr) token.Pos {
		if fn, ok := expr.(*ast.FuncLit); ok {
			return p.branch(fn.Body)
		}
		return token.NoPos
	}
	switch fun := call.Fun.(type) {
	case *ast.Ident:
		if p.failing[fun.Name].IsValid() {
			return call.Pos()
		}
	case *ast.FuncLit:
		return body(fun)
	case *ast.SelectorExpr:
		if receiver, ok := fun.X.(*ast.Ident); !ok || p.packages[receiver.Name] {
			return token.NoPos
		}
		switch fun.Sel.Name {
		case "Error", "Errorf", "Fatal", "Fatalf", "Fail", "FailNow":
			return call.Pos()
		case "Run":
			if len(call.Args) == 2 {
				return body(call.Args[1])
			}
		}
	}
	return token.NoPos
}

func nonemptyLiteral(expr ast.Expr) bool {
	literal, ok := expr.(*ast.CompositeLit)
	return ok && len(literal.Elts) > 0
}

// constantCondition evaluates conditions such as true and 1 == 2 that use no
// value from the test. Any name but true and false makes a condition variable.
func constantCondition(expr ast.Expr) (value, ok bool) {
	if expr == nil {
		return false, false
	}
	result, err := types.Eval(token.NewFileSet(), nil, token.NoPos, types.ExprString(expr))
	if err != nil || result.Value == nil || result.Value.Kind() != constant.Bool {
		return false, false
	}
	return constant.BoolVal(result.Value), true
}

// leaves reports whether stmt may skip the statements after it.
func leaves(node ast.Node, breaks, continues bool) bool {
	found := false
	ast.Inspect(node, func(n ast.Node) bool {
		if found || n == nil {
			return false
		}
		inner := func(body *ast.BlockStmt, continues bool) bool {
			found = found || leaves(body, false, continues)
			return false
		}
		switch n := n.(type) {
		case *ast.FuncLit:
			return false
		case *ast.ReturnStmt:
			found = true
		case *ast.BranchStmt:
			found = n.Label != nil || n.Tok == token.GOTO || n.Tok == token.BREAK && breaks ||
				n.Tok == token.CONTINUE && continues
		case *ast.ForStmt:
			return inner(n.Body, false)
		case *ast.RangeStmt:
			return inner(n.Body, false)
		case *ast.SwitchStmt:
			return inner(n.Body, continues)
		case *ast.TypeSwitchStmt:
			return inner(n.Body, continues)
		case *ast.SelectStmt:
			return inner(n.Body, continues)
		}
		return !found
	})
	return found
}

// planned is a request to write a file from a package's planned declarations.
type planned struct {
	Package      string
	Declarations []string
	Sources      []string            // package files whose imports name the packages used
	Known        map[string][]string // package name to import paths, used when no source imports it
}

// write parses each declaration, lets emit print source for it, and returns a
// file that imports every package the printed nodes name.
func (request *planned) write(emit func(decl ast.Decl, print func(format string, nodes ...any)) error) (any, error) {
	if err := input(request); err != nil {
		return nil, err
	}
	imports := map[string]string{}
	for _, source := range request.Sources {
		file, err := parser.ParseFile(token.NewFileSet(), "", source, parser.ImportsOnly)
		if err != nil {
			return nil, err
		}
		for _, spec := range file.Imports {
			path, err := strconv.Unquote(spec.Path.Value)
			if err != nil {
				return nil, err
			}
			name := path[strings.LastIndex(path, "/")+1:]
			if spec.Name != nil {
				name = spec.Name.Name
			}
			if imports[name] == "" {
				imports[name] = path
			}
		}
	}
	used := map[string]bool{}
	var body bytes.Buffer
	for _, declaration := range request.Declarations {
		files := token.NewFileSet()
		file, err := parser.ParseFile(files, "", "package p\n"+declaration+"\n", parser.SkipObjectResolution)
		if err != nil {
			return nil, err
		}
		var failed error
		print := func(text string, nodes ...any) {
			printed := make([]any, len(nodes))
			for i, node := range nodes {
				ast.Inspect(node.(ast.Node), func(n ast.Node) bool {
					if sel, ok := n.(*ast.SelectorExpr); ok {
						if ident, ok := sel.X.(*ast.Ident); ok {
							used[ident.Name] = true
						}
					}
					return true
				})
				var source bytes.Buffer
				if err := format.Node(&source, files, node); err != nil && failed == nil {
					failed = err
				}
				printed[i] = source.String()
			}
			fmt.Fprintf(&body, text, printed...)
		}
		for _, decl := range file.Decls {
			if err := emit(decl, print); err != nil {
				return nil, fmt.Errorf("%s: %w", declaration, err)
			}
			if failed != nil {
				return nil, failed
			}
		}
	}
	var source bytes.Buffer
	fmt.Fprintf(&source, "package %s\n", request.Package)
	names := []string{}
	for name := range used {
		names = append(names, name)
	}
	sort.Strings(names)
	for _, name := range names {
		path := imports[name]
		if path == "" && len(request.Known[name]) == 1 {
			path = request.Known[name][0]
		}
		if path == "" {
			return nil, fmt.Errorf("cannot tell which package %q is", name)
		}
		fmt.Fprintf(&source, "import %s %q\n", name, path)
	}
	source.Write(body.Bytes())
	return source.String(), nil
}

// stubs writes planned declarations that compile but return zero values.
func stubs() (any, error) {
	return new(planned).write(func(decl ast.Decl, print func(string, ...any)) error {
		if err := zero(decl); err != nil {
			return err
		}
		print("%s\n", decl)
		return nil
	})
}

// contract writes blank declarations that compile only if the package declares
// each planned name with the planned type, as a variable or constant where the
// plan says so, so that code written against the plan compiles. A struct may
// have more fields than planned, and a literal must be able to set the planned
// ones. If there are none to set, see also ranges. Any other type must have the
// planned underlying type. Generic declarations are not checked, and a value
// planned without a type may have any.
func contract() (any, error) {
	return new(planned).write(func(decl ast.Decl, print func(string, ...any)) error {
		if fn, ok := decl.(*ast.FuncDecl); ok {
			signature := &ast.FuncType{Params: unnamed(fn.Type.Params), Results: unnamed(fn.Type.Results)}
			switch {
			case fn.Type.TypeParams != nil:
			case fn.Recv == nil:
				print("var _ %s = %s\n", signature, fn.Name)
			default:
				receiver := fn.Recv.List[0].Type
				if pointer, ok := receiver.(*ast.StarExpr); ok {
					receiver = pointer.X
				}
				if _, ok := receiver.(*ast.Ident); ok { // Not a generic type.
					signature.Params.List = append(unnamed(fn.Recv).List, signature.Params.List...)
					print("var _ %s = (%s).%s\n", signature, fn.Recv.List[0].Type, fn.Name)
				}
			}
			return nil
		}
		group := decl.(*ast.GenDecl)
		for _, spec := range group.Specs {
			switch spec := spec.(type) {
			case *ast.ValueSpec:
				for _, name := range spec.Names {
					if name.Name == "_" {
						continue
					}
					switch {
					case group.Tok == token.CONST && spec.Type == nil:
						print("const _ = %s\n", name)
					case group.Tok == token.CONST:
						// A constant has no address, so a variable takes its type. For an untyped constant
						// that is its default type, which code such as n := Name gets too.
						print("const _ %s = %s\n", spec.Type, name)
						print("var _ = func() *%s { value := %s; return &value }\n", spec.Type, name)
					case spec.Type == nil: // Only a variable has an address.
						print("var _ = &%s\n", name)
					default:
						print("var _ *%s = &%s\n", spec.Type, name)
					}
				}
			case *ast.TypeSpec:
				if spec.TypeParams != nil {
					continue
				}
				planned, ok := spec.Type.(*ast.StructType)
				if !ok {
					// Pointers convert only between types with the same underlying type, so an
					// interface has exactly the planned methods.
					print("var _ = (*%s)((*%s)(nil))\n", spec.Type, spec.Name)
					continue
				}
				// A literal cannot set a field promoted through an embedded pointer, nor, before Go 1.27,
				// any promoted field. Without planned fields it still shows a type that takes a literal:
				// a struct, a map, a slice or an array.
				literal, set := "var _ = %s{", []any{spec.Name}
				for _, field := range planned.Fields.List {
					names := field.Names
					if len(names) == 0 {
						names = []*ast.Ident{embedded(field.Type)}
					}
					for _, name := range names {
						if name != nil && name.Name != "_" {
							print("var _ *%s = &new(%s).%s\n", field.Type, spec.Name, name)
							literal, set = literal+"%s: *new(%s), ", append(set, name, field.Type)
						}
					}
				}
				print(literal+"}\n", set...)
			}
		}
		return nil
	})
}

// ranges writes, for each type planned as a struct without fields or with only
// blank ones, a file that ranges over a value of it. No Go construct accepts every struct and nothing
// else, so contract cannot ask for one. Of the types that contract lets
// through, a map, a slice and an array can be ranged over and a struct cannot:
// the type is a struct if its file does not compile.
func ranges() (any, error) {
	var request planned
	if err := input(&request); err != nil {
		return nil, err
	}
	sources := map[string]string{} // by type name
	for _, declaration := range request.Declarations {
		file, err := parser.ParseFile(token.NewFileSet(), "", "package p\n"+declaration+"\n", parser.SkipObjectResolution)
		if err != nil {
			return nil, err
		}
		for _, decl := range file.Decls { // Not the types inside a function literal.
			group, ok := decl.(*ast.GenDecl)
			if !ok {
				continue
			}
			for _, spec := range group.Specs {
				spec, ok := spec.(*ast.TypeSpec)
				if !ok || spec.TypeParams != nil {
					continue
				}
				if planned, ok := spec.Type.(*ast.StructType); ok && onlyBlank(planned.Fields) {
					sources[spec.Name.Name] = fmt.Sprintf("package %s\n\nfunc _(value %s) {\n\tfor range value {\n\t}\n}\n",
						request.Package, spec.Name.Name)
				}
			}
		}
	}
	return sources, nil
}

// onlyBlank reports whether every field is named _, as it is when there are none.
func onlyBlank(fields *ast.FieldList) bool {
	for _, field := range fields.List {
		if len(field.Names) == 0 { // An embedded field.
			return false
		}
		for _, name := range field.Names {
			if name.Name != "_" {
				return false
			}
		}
	}
	return true
}

// embedded returns the field name of an embedded type, or nil for a generic one.
func embedded(expr ast.Expr) *ast.Ident {
	switch expr := expr.(type) {
	case *ast.StarExpr:
		return embedded(expr.X)
	case *ast.SelectorExpr:
		return expr.Sel
	case *ast.Ident:
		return expr
	}
	return nil
}

// unnamed returns the parameters or results as one unnamed field each.
func unnamed(fields *ast.FieldList) *ast.FieldList {
	list := &ast.FieldList{}
	if fields == nil {
		return list
	}
	for _, field := range fields.List {
		for range max(1, len(field.Names)) {
			list.List = append(list.List, &ast.Field{Type: field.Type})
		}
	}
	return list
}

func zero(decl ast.Decl) error {
	if fn, ok := decl.(*ast.FuncDecl); ok {
		result := &ast.ReturnStmt{}
		if fn.Type.Results != nil {
			for _, field := range fn.Type.Results.List {
				if len(field.Names) == 0 { // Named results already hold zero values.
					result.Results = append(result.Results, &ast.StarExpr{X: &ast.CallExpr{
						Fun: ast.NewIdent("new"), Args: []ast.Expr{field.Type}}})
				}
			}
		}
		fn.Body = &ast.BlockStmt{List: []ast.Stmt{result}}
		return nil
	}
	group := decl.(*ast.GenDecl)
	for _, spec := range group.Specs {
		value, ok := spec.(*ast.ValueSpec)
		if !ok {
			continue // A type has no behavior to remove.
		}
		if group.Tok == token.VAR && value.Type != nil {
			value.Values = nil
			continue
		}
		if len(value.Values) == 0 {
			return errors.New("no zero value for a constant without a literal")
		}
		for i, expr := range value.Values {
			literal := zeroLiteral(expr)
			if literal == nil {
				return errors.New("no zero value for an initializer that is not a literal")
			}
			value.Values[i] = literal
		}
	}
	return nil
}

// zeroLiteral returns the zero value of a literal's kind, or nil for any other
// expression. Signs, negations and parentheses around a literal are dropped.
func zeroLiteral(expr ast.Expr) ast.Expr {
	switch expr := expr.(type) {
	case *ast.ParenExpr:
		return zeroLiteral(expr.X)
	case *ast.UnaryExpr:
		if expr.Op == token.ADD || expr.Op == token.SUB || expr.Op == token.NOT {
			return zeroLiteral(expr.X)
		}
	case *ast.Ident:
		if expr.Name == "true" || expr.Name == "false" {
			return ast.NewIdent("false")
		}
	case *ast.BasicLit:
		return &ast.BasicLit{Kind: expr.Kind, Value: map[token.Token]string{token.INT: "0", token.FLOAT: "0.0",
			token.IMAG: "0i", token.CHAR: `'\x00'`, token.STRING: `""`}[expr.Kind]}
	}
	return nil
}

// probe rewrites a command so that the given argument lists print fixed text
// and exit with a fixed status, after creating the marker file to show that
// they were given. Other argument lists are unaffected. It covers main and any
// function shaped like run(args []string, out, errOut io.Writer) int.
func probe() (any, error) {
	var request struct {
		Sources map[string]string
		Suffix  string
		Args    [][]string
		Marker  string
		Status  int
		Stdout  string
		Stderr  string
	}
	if err := input(&request); err != nil {
		return nil, err
	}
	mains := 0
	for path, source := range request.Sources {
		files := token.NewFileSet()
		file, err := parser.ParseFile(files, path, source, parser.SkipObjectResolution)
		if err != nil {
			return nil, err
		}
		for i := len(file.Decls) - 1; i >= 0; i-- { // Backward, so earlier offsets stay valid.
			fn, ok := file.Decls[i].(*ast.FuncDecl)
			if !ok || fn.Recv != nil || fn.Body == nil {
				continue
			}
			call := ""
			if fn.Name.Name == "main" {
				mains++
				call = "judgeMain" + request.Suffix + "();"
			} else if args, writers, ok := commandShape(fn.Type); ok {
				call = fmt.Sprintf("if judgeMatch%[1]s(%[2]s) { return judgeWrite%[1]s(%[3]s) };",
					request.Suffix, args, strings.Join(writers, ", "))
			}
			offset := files.PositionFor(fn.Body.Lbrace, false).Offset + 1
			source = source[:offset] + call + source[offset:]
		}
		request.Sources[path] = source
	}
	if mains != 1 {
		return nil, fmt.Errorf("found %d main functions", mains)
	}
	request.Sources["judge_probe_"+request.Suffix+".go"] = fmt.Sprintf(`package main

import (
	"io"
	"os"
	"slices"
)

func judgeMatch%[1]s(args []string) bool {
	return slices.ContainsFunc(%#[2]v, func(want []string) bool { return slices.Equal(args, want) })
}

func judgeWrite%[1]s(out, errOut io.Writer) int {
	os.WriteFile(%[6]q, nil, 0o600)
	io.WriteString(out, %[3]q)
	io.WriteString(errOut, %[4]q)
	return %[5]d
}

func judgeMain%[1]s() {
	if judgeMatch%[1]s(os.Args[1:]) {
		os.Exit(judgeWrite%[1]s(os.Stdout, os.Stderr))
	}
}
`, request.Suffix, request.Args, request.Stdout, request.Stderr, request.Status, request.Marker)
	return request.Sources, nil
}

func commandShape(fn *ast.FuncType) (args string, writers []string, ok bool) {
	if fn.TypeParams != nil || fn.Results == nil || fn.Results.NumFields() != 1 {
		return "", nil, false
	}
	if result, isIdent := fn.Results.List[0].Type.(*ast.Ident); !isIdent || result.Name != "int" {
		return "", nil, false
	}
	for _, field := range fn.Params.List {
		for _, name := range field.Names {
			switch typ := field.Type.(type) {
			case *ast.ArrayType:
				if element, isIdent := typ.Elt.(*ast.Ident); isIdent && typ.Len == nil && element.Name == "string" {
					if args != "" || name.Name == "_" {
						return "", nil, false
					}
					args = name.Name
				}
			case *ast.SelectorExpr:
				if pkg, isIdent := typ.X.(*ast.Ident); isIdent && pkg.Name == "io" && typ.Sel.Name == "Writer" {
					writers = append(writers, name.Name)
				}
			}
		}
	}
	ok = args != "" && len(writers) == 2 && writers[0] != "_" && writers[1] != "_"
	return args, writers, ok
}
