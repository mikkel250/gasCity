package cli

import (
	"errors"
	"io"
	"strings"
	"testing"
)

const sample = `# receiving
2026-03-01T10:00:00Z RECV AB-123 40 W1 ref=po-7
2026-03-01T11:30:00Z MOVE AB-123 15 W1>W2

2026-03-02T09:00:00Z HOLD AB-123 5 W2 id=h1 note="check seal"
2026-03-02T10:00:00Z RECV CD-456 9 W2
2026-03-02T11:00:00Z SHIP CD-456 9 W2 ref=so-1
`

const usageLine = "usage: stockroom COMMAND [ARGUMENTS] < LOG\n"

// run executes one command line over a log.
func run(log string, args ...string) (stdout, stderr string, status int) {
	var out, errOut strings.Builder
	status = Run(args, strings.NewReader(log), &out, &errOut)
	return out.String(), errOut.String(), status
}

func TestCommandsOnACleanLog(t *testing.T) {
	tests := []struct {
		args string
		want string
	}{
		{"check", "applied=5 diagnostics=0\n"},
		{"balance", "AB-123 W1 25 0 25\nAB-123 W2 15 5 10\nCD-456 W2 0 0 0\n"},
		{"balance --wh W2", "AB-123 W2 15 5 10\nCD-456 W2 0 0 0\n"},
		{"balance --sku AB-123", "AB-123 W1 25 0 25\nAB-123 W2 15 5 10\n"},
		{"balance --wh W2 --sku AB-123", "AB-123 W2 15 5 10\n"},
		{"balance --sku ZZ-999", ""},
		{"history AB-123", "2026-03-01T10:00:00Z RECV W1 +40 40 0\n" +
			"2026-03-01T11:30:00Z MOVE W1 -15 25 0\n" +
			"2026-03-01T11:30:00Z MOVE W2 +15 15 0\n" +
			"2026-03-02T09:00:00Z HOLD W2 0 15 5\n"},
		{"find wh=W2 qty>=9", "3: 2026-03-01T11:30:00Z MOVE AB-123 15 W1>W2\n" +
			"6: 2026-03-02T10:00:00Z RECV CD-456 9 W2\n7: 2026-03-02T11:00:00Z SHIP CD-456 9 W2 ref=so-1\n"},
		{"find id=h1", "5: 2026-03-02T09:00:00Z HOLD AB-123 5 W2 id=h1 note=\"check seal\"\n"},
		{"find --count sku=AB-123", "3\n"},
		{"find kind=ADJUST", ""},
		{"find --count kind=ADJUST", "0\n"},
		{"report", "2026-03-01 AB-123 received=0 shipped=0 adjusted=0 moved=15\n" +
			"2026-03-01 AB-123 received=40 shipped=0 adjusted=0 moved=0 ref=po-7\n" +
			"2026-03-02 CD-456 received=9 shipped=0 adjusted=0 moved=0\n" +
			"2026-03-02 CD-456 received=0 shipped=9 adjusted=0 moved=0 ref=so-1\n"},
		{"report --format text", "2026-03-01 AB-123 received=0 shipped=0 adjusted=0 moved=15\n" +
			"2026-03-01 AB-123 received=40 shipped=0 adjusted=0 moved=0 ref=po-7\n" +
			"2026-03-02 CD-456 received=9 shipped=0 adjusted=0 moved=0\n" +
			"2026-03-02 CD-456 received=0 shipped=9 adjusted=0 moved=0 ref=so-1\n"},
		{"report --format csv", "period,sku,ref,received,shipped,adjusted,moved,notes\n" +
			"2026-03-01,AB-123,,0,0,0,15,\n" +
			"2026-03-01,AB-123,po-7,40,0,0,0,\n" +
			"2026-03-02,CD-456,,9,0,0,0,\n" +
			"2026-03-02,CD-456,so-1,0,9,0,0,\n"},
	}
	for _, tt := range tests {
		stdout, stderr, status := run(sample, strings.Fields(tt.args)...)
		if stdout != tt.want || stderr != "" || status != 0 {
			t.Errorf("%s: status %d, stderr %q, stdout\n%s\nwant\n%s", tt.args, status, stderr, stdout, tt.want)
		}
	}
}

func TestEmptyLog(t *testing.T) {
	for args, want := range map[string]string{
		"check":               "applied=0 diagnostics=0\n",
		"balance":             "",
		"find kind=RECV":      "",
		"report":              "",
		"report --format csv": "period,sku,ref,received,shipped,adjusted,moved,notes\n",
	} {
		if stdout, stderr, status := run("", strings.Fields(args)...); stdout != want || stderr != "" || status != 0 {
			t.Errorf("%s: status %d, stdout %q, stderr %q", args, status, stdout, stderr)
		}
	}
}

func TestSyntaxDiagnosticsExitOne(t *testing.T) {
	log := "2026-03-01T10:00:00Z RECV AB-123 40 W1\noops\n2026-03-01T10:00:01Z RECV AB-123 zero W1\n"
	stdout, stderr, status := run(log, "check")
	if want := "line 2: expected at least 5 fields\nline 3: bad quantity \"zero\"\n"; stderr != want {
		t.Errorf("stderr = %q, want %q", stderr, want)
	}
	if stdout != "applied=1 diagnostics=2\n" || status != 1 {
		t.Errorf("stdout %q, status %d", stdout, status)
	}
}

func TestLedgerDiagnosticsExitOne(t *testing.T) {
	log := "2026-03-01T10:00:02Z RECV AB-123 4 W1\n2026-03-01T10:00:03Z SHIP AB-123 5 W1\n2026-03-01T10:00:01Z SHIP AB-123 1 W1\n"
	stdout, stderr, status := run(log, "balance")
	want := "line 2: insufficient stock: AB-123 at W1 has 4 available, need 5\nline 3: timestamp before line 1\n"
	if stderr != want {
		t.Errorf("stderr = %q, want %q", stderr, want)
	}
	if stdout != "AB-123 W1 4 0 4\n" || status != 1 {
		t.Errorf("stdout %q, status %d", stdout, status)
	}
}

func TestSyntaxDiagnosticsPrecedeLedgerDiagnostics(t *testing.T) {
	log := "2026-03-01T10:00:00Z SHIP AB-123 1 W1\noops\n"
	stdout, stderr, status := run(log, "check")
	want := "line 2: expected at least 5 fields\nline 1: insufficient stock: AB-123 at W1 has 0 available, need 1\n"
	if stdout != "applied=0 diagnostics=2\n" || stderr != want || status != 1 {
		t.Errorf("status %d, stdout %q, stderr %q", status, stdout, stderr)
	}
}

func TestHistoryOfUnknownSKU(t *testing.T) {
	stdout, stderr, status := run(sample, "history", "ZZ-999")
	if stdout != "" || stderr != "stockroom: no events for ZZ-999\n" || status != 3 {
		t.Errorf("status %d, stdout %q, stderr %q", status, stdout, stderr)
	}
	// A diagnostic outranks "not found".
	stdout, stderr, status = run("oops\n", "history", "ZZ-999")
	if stdout != "" || stderr != "line 1: expected at least 5 fields\nstockroom: no events for ZZ-999\n" || status != 1 {
		t.Errorf("status %d, stdout %q, stderr %q", status, stdout, stderr)
	}
}

func TestHelp(t *testing.T) {
	stdout, stderr, status := run("oops\n", "help")
	if stdout != usageLine+"commands: check balance history find report help\n" || stderr != "" || status != 0 {
		t.Errorf("status %d, stdout %q, stderr %q", status, stdout, stderr)
	}
}

type failingWriter struct{}

func (failingWriter) Write([]byte) (int, error) { return 0, errors.New("test write failed") }

func TestOutputWriteFailure(t *testing.T) {
	for _, args := range [][]string{{"help"}, {"report"}, {"report", "--format", "csv"}} {
		t.Run(strings.Join(args, " "), func(t *testing.T) {
			var stderr strings.Builder
			status := Run(args, strings.NewReader(sample), failingWriter{}, &stderr)
			if status != ExitDiagnostics || stderr.String() != "stockroom: write error: test write failed\n" {
				t.Fatalf("status %d, stderr %q", status, stderr.String())
			}
		})
	}
	if status := Run(nil, strings.NewReader(""), io.Discard, failingWriter{}); status != ExitUsage {
		t.Fatalf("failed diagnostic write changed usage exit status to %d", status)
	}
}

// failingReader fails the test if the program reads standard input.
type failingReader struct{ t *testing.T }

func (r failingReader) Read([]byte) (int, error) {
	r.t.Error("standard input was read")
	return 0, nil
}

func TestUsageErrors(t *testing.T) {
	tests := []struct {
		args []string
		want string
	}{
		{nil, "missing command"},
		{[]string{"stock"}, `unknown command "stock"`},
		{[]string{"check", "now"}, "check takes no arguments"},
		{[]string{"help", "me"}, "help takes no arguments"},
		{[]string{"balance", "--bogus"}, `unknown argument "--bogus"`},
		{[]string{"balance", "AB-123"}, `unknown argument "AB-123"`},
		{[]string{"balance", "--sku"}, "--sku needs a SKU"},
		{[]string{"balance", "--sku", "ab-1"}, `bad sku "ab-1"`},
		{[]string{"balance", "--wh"}, "--wh needs a warehouse"},
		{[]string{"balance", "--wh", "w1"}, `bad warehouse "w1"`},
		{[]string{"balance", "--wh", "W1", "--wh", "W2"}, `duplicate flag "--wh"`},
		{[]string{"history"}, "history needs one SKU"},
		{[]string{"history", "AB-123", "CD-456"}, "history needs one SKU"},
		{[]string{"history", "widget"}, `bad sku "widget"`},
		{[]string{"find"}, "find needs a query"},
		{[]string{"find", "--count"}, "find needs a query"},
		{[]string{"report", "--bogus"}, `unknown argument "--bogus"`},
		{[]string{"report", "--format"}, "--format needs text or csv"},
		{[]string{"report", "--format", "xml"}, "--format needs text or csv"},
		{[]string{"report", "--format=csv"}, `unknown argument "--format=csv"`},
		{[]string{"report", "--format", "csv", "--format", "text"}, `duplicate flag "--format"`},
	}
	for _, tt := range tests {
		var out, errOut strings.Builder
		status := Run(tt.args, failingReader{t}, &out, &errOut)
		if want := "stockroom: " + tt.want + "\n" + usageLine; errOut.String() != want || out.String() != "" || status != 2 {
			t.Errorf("%q: status %d, stdout %q, stderr %q, want stderr %q", tt.args, status, out.String(), errOut.String(), want)
		}
	}
}

func TestQueryErrorsAreUsageErrors(t *testing.T) {
	for _, query := range []string{"colour=red", "kind", "qty~5"} {
		var out, errOut strings.Builder
		status := Run([]string{"find", query}, failingReader{t}, &out, &errOut)
		stderr := errOut.String()
		if !strings.HasPrefix(stderr, "stockroom: query: ") || !strings.HasSuffix(stderr, "\n"+usageLine) || out.String() != "" || status != 2 {
			t.Errorf("find %q: status %d, stdout %q, stderr %q", query, status, out.String(), stderr)
		}
	}
}
