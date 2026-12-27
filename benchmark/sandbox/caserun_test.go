package main

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestRunCaseStdinIsAPipe(t *testing.T) {
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, binaryName), []byte("#!/bin/sh\ntest -p /dev/fd/0 && cat\n"), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "input"), []byte("test input\n"), 0600); err != nil {
		t.Fatal(err)
	}
	result := runCase(context.Background(), dir, dir, nil, "input", 5)
	want := newCapture()
	_, _ = want.Write([]byte("test input\n"))
	if result.Exit != 0 || result.Failed != "" || result.TimedOut || result.Stdout != want.result() {
		t.Fatalf("expected the input bytes on a pipe, got %+v", result)
	}
}

func TestRunCaseReportsOutputLimit(t *testing.T) {
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, binaryName), []byte("#!/bin/sh\nexec yes\n"), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "input"), nil, 0600); err != nil {
		t.Fatal(err)
	}
	result := runCase(context.Background(), dir, dir, nil, "input", 10)
	if result.Failed != "output limit" || result.TimedOut {
		t.Fatalf("expected output limit, got %+v", result)
	}
}

func TestGoCommandDistinguishesFailedExitAndInfrastructure(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	dir := t.TempDir()
	if passed, err := goCommand(ctx, dir, time.Second, "not-a-real-subcommand"); passed || err != nil {
		t.Fatalf("expected completed nonzero exit, got %v, %v", passed, err)
	}
	if passed, err := goCommand(ctx, filepath.Join(dir, "missing"), time.Second, "version"); passed || err == nil {
		t.Fatalf("expected start error, got %v, %v", passed, err)
	}
	cancel()
	if passed, err := goCommand(ctx, dir, time.Second, "version"); passed || !errors.Is(err, context.Canceled) {
		t.Fatalf("expected cancellation, got %v, %v", passed, err)
	}
}

func TestRunCaseBoundsInheritedOutput(t *testing.T) {
	for _, tc := range []struct {
		name, script string
		wait         int
		timedOut     bool
		failed       string
	}{
		{"deadline", "sleep 30 & wait", 1, true, ""},
		{"parent exited", "sleep 30 & exit 0", 10, false, "output pipes"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			dir := t.TempDir()
			if err := os.WriteFile(filepath.Join(dir, binaryName), []byte("#!/bin/sh\n"+tc.script+"\n"), 0700); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(filepath.Join(dir, "input"), nil, 0600); err != nil {
				t.Fatal(err)
			}
			start := time.Now()
			result := runCase(context.Background(), dir, dir, nil, "input", tc.wait)
			if result.TimedOut != tc.timedOut || result.Failed != tc.failed || time.Since(start) >= 8*time.Second {
				t.Fatalf("result %+v after %v; want timed_out=%v, failed=%q within 8s", result, time.Since(start), tc.timedOut, tc.failed)
			}
		})
	}
}
