// Trusted Go source helper for judge.py. It parses and generates source, and
// never runs code from a commit.
package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"go/ast"
	"go/format"
	"go/parser"
	"go/token"
	"os"
	"sort"
	"strconv"
	"strings"
)

func main() {
	commands := map[string]func() (any, error){"inspect": inspect, "stubs": stubs, "probe": probe}
	if len(os.Args) != 2 || commands[os.Args[1]] == nil {
		fatal(errors.New("usage: gosource inspect|stubs|probe"))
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
	Error         string `json:"error"`         // syntax error
	Formatted     bool   `json:"formatted"`     // gofmt would not change it
	Skip          string `json:"skip"`          // position of a Skip selector
	Unconditional string `json:"unconditional"` // position of a failure no result can avoid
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
		var result inspection
		formatted, err := format.Source([]byte(source))
		result.Formatted = err == nil && string(formatted) == source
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
func unconditionalFailure(file *ast.File) token.Pos {
	failing := map[string]token.Pos{} // functions in this file that always fail
	for changed := true; changed; {
		changed = false
		for _, decl := range file.Decls {
			fn, ok := decl.(*ast.FuncDecl)
			if !ok || fn.Recv != nil || fn.Body == nil || failing[fn.Name.Name].IsValid() {
				continue
			}
			path := path{failing: failing, literals: map[string]bool{}}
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
	literals map[string]bool // local names holding a nonempty composite literal
	left     bool            // an earlier branch may have left this path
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
	case *ast.BlockStmt:
		return p.block(stmt.List)
	case *ast.LabeledStmt:
		return p.stmt(stmt.Stmt)
	case *ast.AssignStmt:
		for i, name := range stmt.Lhs {
			if ident, ok := name.(*ast.Ident); ok && len(stmt.Lhs) == len(stmt.Rhs) {
				p.literals[ident.Name] = nonemptyLiteral(stmt.Rhs[i])
			}
		}
	case *ast.IfStmt:
		body, other := p.branch(stmt.Body), token.NoPos
		if stmt.Else != nil {
			other = p.branch(stmt.Else)
		}
		if body.IsValid() && (alwaysTrue(stmt.Cond) || other.IsValid()) {
			return body
		}
	case *ast.ForStmt:
		if stmt.Cond == nil || alwaysTrue(stmt.Cond) {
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

// branch follows a nested statement without ending the enclosing path.
func (p *path) branch(stmt ast.Stmt) token.Pos {
	nested := *p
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
		if _, ok := fun.X.(*ast.Ident); !ok {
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

// alwaysTrue recognizes conditions such as true and 1 == 1 that use no value
// from the test. It treats every constant comparison as true.
func alwaysTrue(expr ast.Expr) bool {
	constant := true
	ast.Inspect(expr, func(n ast.Node) bool {
		switch n := n.(type) {
		case nil, *ast.BasicLit, *ast.BinaryExpr, *ast.ParenExpr:
		case *ast.Ident:
			constant = constant && n.Name == "true"
		default:
			constant = false
		}
		return constant
	})
	return constant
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

// stubs writes planned declarations that compile but return zero values.
func stubs() (any, error) {
	var request struct {
		Package      string
		Declarations []string
		Sources      []string            // package files whose imports name the packages used
		Known        map[string][]string // package name to import paths, used when no source imports it
	}
	if err := input(&request); err != nil {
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
		for _, decl := range file.Decls {
			if err := zero(decl); err != nil {
				return nil, fmt.Errorf("%s: %w", declaration, err)
			}
			ast.Inspect(decl, func(n ast.Node) bool {
				if sel, ok := n.(*ast.SelectorExpr); ok {
					if ident, ok := sel.X.(*ast.Ident); ok {
						used[ident.Name] = true
					}
				}
				return true
			})
			if err := format.Node(&body, files, decl); err != nil {
				return nil, err
			}
			body.WriteString("\n")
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
		for _, expr := range value.Values {
			literal, ok := expr.(*ast.BasicLit)
			if !ok {
				return errors.New("no zero value for an initializer that is not a literal")
			}
			literal.Value = map[token.Token]string{token.INT: "0", token.FLOAT: "0.0", token.IMAG: "0i",
				token.CHAR: `'\x00'`, token.STRING: `""`}[literal.Kind]
		}
	}
	return nil
}

// probe rewrites a command so that the given argument lists print fixed text
// and exit with a fixed status. Other argument lists are unaffected. It covers
// main and any function shaped like run(args []string, out, errOut io.Writer) int.
func probe() (any, error) {
	var request struct {
		Sources map[string]string
		Suffix  string
		Args    [][]string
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
	io.WriteString(out, %[3]q)
	io.WriteString(errOut, %[4]q)
	return %[5]d
}

func judgeMain%[1]s() {
	if judgeMatch%[1]s(os.Args[1:]) {
		os.Exit(judgeWrite%[1]s(os.Stdout, os.Stderr))
	}
}
`, request.Suffix, request.Args, request.Stdout, request.Stderr, request.Status)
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
