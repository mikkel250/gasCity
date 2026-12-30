// Trusted Go source helper for mutants.py. It lists small changes to source
// lines, and never builds or runs the source it reads.
package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"go/ast"
	"go/parser"
	"go/token"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
)

// The longest piece of source quoted in a report.
const quoteLimit = 200

type mutant struct {
	File     string `json:"file"`
	Line     int    `json:"line"`
	Column   int    `json:"column"`
	Function string `json:"function"` // empty outside a function
	Operator string `json:"operator"`
	Before   string `json:"before"`
	After    string `json:"after"` // empty for a deleted statement
	Source   string `json:"source"`
	// The line of the declaration it is in, which tells apart functions of the same name.
	Declaration int `json:"declaration"`
	// The edit itself: these bytes of the file are replaced.
	Start       int    `json:"start"`
	End         int    `json:"end"`
	Replacement string `json:"replacement"`
}

type function struct {
	File string `json:"file"`
	Line int    `json:"line"` // of the declaration
	Name string `json:"function"`
}

type result struct {
	Files     []string   `json:"files"`     // changed files that go test compiles here
	Functions []function `json:"functions"` // those with a changed line in their code
	Mutants   []mutant   `json:"mutants"`
}

// The arguments are the directories with the new tree and with the Go files of
// the old one. Standard input is what `go list -json` says about the new tree.
func main() {
	found := result{Files: []string{}, Functions: []function{}, Mutants: []mutant{}}
	if err := found.add(os.Args[1], os.Args[2]); err != nil {
		fmt.Fprintln(os.Stderr, "mutate:", err)
		os.Exit(1)
	}
	if err := json.NewEncoder(os.Stdout).Encode(found); err != nil {
		os.Exit(1)
	}
}

func (found *result) add(after, before string) error {
	names := []string{}
	for packages := json.NewDecoder(os.Stdin); ; {
		var listed struct {
			Dir     string
			GoFiles []string
		}
		if err := packages.Decode(&listed); errors.Is(err, io.EOF) {
			break
		} else if err != nil {
			return err
		}
		for _, name := range listed.GoFiles {
			name, err := filepath.Rel(after, filepath.Join(listed.Dir, name))
			if err != nil {
				return err
			}
			names = append(names, name)
		}
	}
	sort.Strings(names)
	for _, name := range names {
		path := filepath.Join(after, name)
		source, err := os.ReadFile(path)
		if err != nil {
			return err
		}
		if old, err := os.ReadFile(filepath.Join(before, name)); err == nil && bytes.Equal(old, source) {
			continue
		}
		changed, err := changedLines(filepath.Join(before, name), path)
		if err != nil {
			return err
		}
		fset := token.NewFileSet()
		file, err := parser.ParseFile(fset, path, source, parser.SkipObjectResolution)
		if err != nil {
			return err // the suite passed, so it compiles
		}
		m := &mutator{fset: fset, name: name, source: source, changed: changed}
		m.file(file)
		sort.SliceStable(m.mutants, func(i, j int) bool {
			a, b := m.mutants[i], m.mutants[j]
			if a.Line != b.Line {
				return a.Line < b.Line
			}
			return a.Column < b.Column
		})
		found.Files = append(found.Files, name)
		found.Functions = append(found.Functions, m.functions...)
		found.Mutants = append(found.Mutants, m.mutants...)
	}
	return nil
}

// changedLines returns the numbers of the lines of after that diff calls new.
func changedLines(before, after string) (map[int]bool, error) {
	if _, err := os.Stat(before); errors.Is(err, fs.ErrNotExist) {
		before = os.DevNull
	}
	output, err := exec.Command("diff", "--text", "--old-line-format=", "--unchanged-line-format=",
		"--new-line-format=%dn\n", before, after).Output()
	// Status 1 means that the files differ.
	var exit *exec.ExitError
	if err != nil && !(errors.As(err, &exit) && exit.ExitCode() == 1) {
		return nil, fmt.Errorf("diff: %w", err)
	}
	lines := map[int]bool{}
	for _, field := range strings.Fields(string(output)) {
		line, err := strconv.Atoi(field)
		if err != nil {
			return nil, err
		}
		lines[line] = true
	}
	return lines, nil
}

type mutator struct {
	fset      *token.FileSet
	name      string
	source    []byte
	changed   map[int]bool
	function  function // the declaration being read
	functions []function
	mutants   []mutant
}

func (m *mutator) offset(pos token.Pos) int {
	return m.fset.PositionFor(pos, false).Offset // not moved by a //line comment
}

func (m *mutator) text(node ast.Node) string {
	return string(m.source[m.offset(node.Pos()):m.offset(node.End())])
}

// add records the mutant that replaces the source from start to end, if at is on a changed line.
func (m *mutator) add(operator string, at, start, end token.Pos, replacement, before, after string) {
	position := m.fset.PositionFor(at, false)
	if !m.changed[position.Line] {
		return
	}
	line := m.source[position.Offset-position.Column+1:]
	if end := bytes.IndexByte(line, '\n'); end >= 0 {
		line = line[:end]
	}
	m.mutants = append(m.mutants, mutant{
		File: m.name, Line: position.Line, Column: position.Column, Function: m.function.Name, Operator: operator,
		Before: quote(before), After: quote(after), Source: quote(strings.TrimSpace(string(line))),
		Declaration: m.function.Line, Start: m.offset(start), End: m.offset(end), Replacement: replacement,
	})
}

func quote(text string) string {
	if len(text) > quoteLimit {
		text = text[:quoteLimit] + "..."
	}
	return strings.ToValidUTF8(text, "?")
}

func (m *mutator) file(file *ast.File) {
	for _, declaration := range file.Decls {
		m.function = function{File: m.name, Line: m.line(declaration)}
		if declared, ok := declaration.(*ast.FuncDecl); ok {
			m.function.Name = declared.Name.Name
			if declared.Recv != nil && len(declared.Recv.List) == 1 {
				m.function.Name = "(" + m.text(declared.Recv.List[0].Type) + ")." + m.function.Name
			}
		}
		if m.codeChanged(declaration) {
			m.functions = append(m.functions, m.function)
		}
		ast.Inspect(declaration, func(node ast.Node) bool {
			m.node(node)
			return true
		})
	}
}

func (m *mutator) line(node ast.Node) int {
	return m.fset.PositionFor(node.Pos(), false).Line
}

// codeChanged tells whether a part of a statement starts on a changed line: in
// a function, or in a function literal that a variable holds.
func (m *mutator) codeChanged(declaration ast.Node) bool {
	found := false
	ast.Inspect(declaration, func(node ast.Node) bool {
		block, ok := node.(*ast.BlockStmt)
		if !ok {
			return !found
		}
		for _, statement := range block.List {
			ast.Inspect(statement, func(part ast.Node) bool {
				found = found || part != nil && m.changed[m.line(part)]
				return !found
			})
		}
		return false
	})
	return found
}

var swaps = map[token.Token]struct {
	operator string
	to       token.Token
}{
	token.LSS: {"comparison", token.LEQ}, token.LEQ: {"comparison", token.LSS},
	token.GTR: {"comparison", token.GEQ}, token.GEQ: {"comparison", token.GTR},
	token.EQL: {"comparison", token.NEQ}, token.NEQ: {"comparison", token.EQL},
	token.LAND: {"logical", token.LOR}, token.LOR: {"logical", token.LAND},
	token.ADD: {"arithmetic", token.SUB}, token.SUB: {"arithmetic", token.ADD},
}

func (m *mutator) node(node ast.Node) {
	switch node := node.(type) {
	case *ast.BinaryExpr:
		if swap, ok := swaps[node.Op]; ok {
			// The spaces keep a+-b from becoming a--b.
			replacement := " " + swap.to.String() + " "
			end := node.OpPos + token.Pos(len(node.Op.String()))
			before := m.text(node)
			operator := m.offset(node.OpPos) - m.offset(node.Pos())
			after := before[:operator] + swap.to.String() + before[operator+len(node.Op.String()):]
			m.add(swap.operator, node.OpPos, node.OpPos, end, replacement, before, after)
		}
	case *ast.BasicLit:
		if node.Kind == token.INT {
			after := node.Value + " + 1"
			m.add("integer", node.Pos(), node.Pos(), node.End(), "("+after+")", node.Value, after)
		}
	case *ast.IfStmt:
		m.condition(node.Cond)
	case *ast.ForStmt:
		if node.Cond != nil {
			m.condition(node.Cond)
		}
	case *ast.SwitchStmt:
		if node.Tag == nil {
			for _, clause := range node.Body.List {
				for _, condition := range clause.(*ast.CaseClause).List {
					m.condition(condition)
				}
			}
		}
	case *ast.BlockStmt:
		m.statements(node.List)
	case *ast.CaseClause:
		m.statements(node.Body)
	case *ast.CommClause:
		m.statements(node.Body)
	}
}

// condition forces a condition, but keeps evaluating it: a variable used only
// there would otherwise be unused, and the mutant would not build.
func (m *mutator) condition(node ast.Expr) {
	text := m.text(node)
	m.add("condition", node.Pos(), node.Pos(), node.End(), "("+text+") || true", text, "true")
	m.add("condition", node.Pos(), node.Pos(), node.End(), "("+text+") && false", text, "false")
}

// statements deletes each simple statement. Compound ones are left to their
// parts, and declarations never build without the thing they declare.
func (m *mutator) statements(list []ast.Stmt) {
	for _, statement := range list {
		// Code that never runs does what deleted code does, and still counts as using its variables and imports.
		replacement := "if false { " + m.text(statement) + " }"
		switch node := statement.(type) {
		case *ast.ExprStmt, *ast.IncDecStmt, *ast.ReturnStmt, *ast.DeferStmt, *ast.GoStmt, *ast.SendStmt:
		case *ast.AssignStmt:
			if node.Tok == token.DEFINE {
				continue
			}
		case *ast.BranchStmt:
			if node.Tok == token.FALLTHROUGH { // not allowed inside an if
				replacement = ""
			}
		default:
			continue
		}
		m.add("delete statement", statement.Pos(), statement.Pos(), statement.End(), replacement, m.text(statement), "")
	}
}
