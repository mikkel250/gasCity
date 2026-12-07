package main

import (
	"bytes"
	"testing"
)

func TestRun(t *testing.T) {
	tests := []struct {
		name   string
		args   []string
		status int
		out    string
		errOut string
	}{
		{name: "valid code", args: []string{"AB-123"}, out: "AB-123\n"},
		{name: "malformed code", args: []string{"AB-12"}, status: 1, errOut: "invalid catalog code: expected AA-123\n"},
		{name: "missing argument", status: 2, errOut: "usage: catalog-check CODE\n"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			var out, errOut bytes.Buffer
			status := run(tt.args, &out, &errOut)
			if status != tt.status || out.String() != tt.out || errOut.String() != tt.errOut {
				t.Fatalf("got (%d, %q, %q), want (%d, %q, %q)", status, &out, &errOut, tt.status, tt.out, tt.errOut)
			}
		})
	}
}
