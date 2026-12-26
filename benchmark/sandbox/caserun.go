// Command caserun builds source trees and runs oracle cases against them
// inside the admission sandbox. It receives case arguments and input only;
// expected output stays with the caller, which compares what this reports.
//
// Usage: caserun JOBDIR. JOBDIR holds job.json, trees/NAME/ and the case
// input files job.json names. One JSON line per tree goes to standard output.
package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"hash"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"runtime"
	"syscall"
	"time"
)

// outputLimit ends a case whose output is absurdly large.
const outputLimit = 256 * 1024 * 1024

type job struct {
	Trees []struct {
		Name  string `json:"name"`
		Tests bool   `json:"tests"` // also run the tree's own Go tests
	} `json:"trees"`
	Cases []struct {
		ID      string   `json:"id"`
		Args    []string `json:"args"`
		Stdin   string   `json:"stdin"` // file under JOBDIR
		Timeout int      `json:"timeout_seconds"`
	} `json:"cases"`
}

type stream struct {
	SHA256 string `json:"sha256"`
	Bytes  int64  `json:"bytes"`
}

type caseResult struct {
	ID       string `json:"id"`
	Exit     int    `json:"exit"`
	TimedOut bool   `json:"timed_out"`
	Failed   string `json:"failed,omitempty"` // the case could not be run
	Stdout   stream `json:"stdout"`
	Stderr   stream `json:"stderr"`
	PeakKiB  int64  `json:"peak_rss_kib"`
}

type treeResult struct {
	Tree   string       `json:"tree"`
	Built  bool         `json:"built"`
	Tests  *bool        `json:"tests,omitempty"`
	Failed string       `json:"failed,omitempty"` // a build or test could not run
	Cases  []caseResult `json:"cases"`
}

type capture struct {
	hash     hash.Hash
	total    int64
	exceeded bool
}

func newCapture() *capture { return &capture{hash: sha256.New()} }

func (c *capture) Write(p []byte) (int, error) {
	if c.total+int64(len(p)) > outputLimit {
		c.exceeded = true
		return 0, fmt.Errorf("output limit")
	}
	c.hash.Write(p)
	c.total += int64(len(p))
	return len(p), nil
}

func (c *capture) result() stream {
	return stream{SHA256: hex.EncodeToString(c.hash.Sum(nil)), Bytes: c.total}
}

// scopeCommand gives a command its own process group so cancellation reaches descendants.
// WaitDelay also bounds a wait for inherited pipes after the command exits.
func scopeCommand(cmd *exec.Cmd) {
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.WaitDelay = time.Second
	cmd.Cancel = func() error {
		err := syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL)
		if errors.Is(err, syscall.ESRCH) {
			return os.ErrProcessDone
		}
		return err
	}
}

func goCommand(parent context.Context, dir string, timeout time.Duration, args ...string) (bool, error) {
	ctx, cancel := context.WithTimeout(parent, timeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, "go", args...)
	scopeCommand(cmd)
	cmd.Dir = dir
	cmd.Env = append(os.Environ(),
		"GOTOOLCHAIN=local", "GOENV=off", "GOWORK=off", "GOPROXY=off", "GOSUMDB=off", "CGO_ENABLED=0",
		"GOFLAGS=-mod=readonly")
	// Build and test output can quote a solution, so it is not passed on.
	err := cmd.Run()
	if ctx.Err() != nil {
		return false, ctx.Err()
	}
	var exitErr *exec.ExitError
	if errors.As(err, &exitErr) && exitErr.ExitCode() >= 0 {
		return false, nil // completed with a compile error or failing test
	}
	return err == nil, err
}

// binaryName is what every tree builds to, in a directory of its own.
const binaryName = "solution"

func runCase(parent context.Context, binaryDir, jobDir string, args []string, stdin string, timeout int) caseResult {
	var result caseResult
	input, err := os.Open(filepath.Join(jobDir, filepath.FromSlash(stdin)))
	if err != nil {
		result.Failed = "input"
		return result
	}
	defer input.Close()
	ctx, cancel := context.WithTimeout(parent, time.Duration(timeout)*time.Second)
	defer cancel()
	stdout, stderr := newCapture(), newCapture()
	cmd := exec.CommandContext(ctx, "./"+binaryName, args...)
	scopeCommand(cmd)
	cmd.Env = []string{} // the program must not depend on its environment
	cmd.Dir = binaryDir
	// Hide *os.File so exec copies into a pipe instead of passing a seekable descriptor.
	cmd.Stdin, cmd.Stdout, cmd.Stderr = struct{ io.Reader }{input}, stdout, stderr
	err = cmd.Run()
	result.TimedOut = ctx.Err() != nil
	result.Stdout, result.Stderr = stdout.result(), stderr.result()
	if cmd.ProcessState == nil {
		result.Failed = "start"
		return result
	}
	result.Exit = cmd.ProcessState.ExitCode()
	if usage, ok := cmd.ProcessState.SysUsage().(*syscall.Rusage); ok {
		result.PeakKiB = int64(usage.Maxrss)
		if runtime.GOOS == "darwin" { // reported in bytes there
			result.PeakKiB /= 1024
		}
	}
	var exitErr *exec.ExitError
	switch {
	case result.TimedOut:
	case stdout.exceeded || stderr.exceeded:
		result.Failed = "output limit"
	case errors.Is(err, exec.ErrWaitDelay):
		_ = cmd.Cancel()
		result.Failed = "output pipes"
	case result.Exit < 0:
		result.Failed = "killed"
	case err != nil && !errors.As(err, &exitErr):
		result.Failed = "execution"
	}
	return result
}

func main() {
	if len(os.Args) != 2 {
		fmt.Fprintln(os.Stderr, "usage: caserun JOBDIR")
		os.Exit(2)
	}
	jobDir, err := filepath.Abs(os.Args[1])
	if err != nil {
		fmt.Fprintln(os.Stderr, "caserun:", err)
		os.Exit(2)
	}
	data, err := os.ReadFile(filepath.Join(jobDir, "job.json"))
	var j job
	if err == nil {
		err = json.Unmarshal(data, &j)
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "caserun:", err)
		os.Exit(2)
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	err = runJob(ctx, jobDir, j)
	stop()
	if err != nil {
		fmt.Fprintln(os.Stderr, "caserun:", err)
		os.Exit(2)
	}
}

func runJob(ctx context.Context, jobDir string, j job) error {
	out := json.NewEncoder(os.Stdout)
	for _, tree := range j.Trees {
		if err := ctx.Err(); err != nil {
			return err
		}
		result := treeResult{Tree: tree.Name, Cases: []caseResult{}}
		source := filepath.Join(jobDir, "trees", tree.Name)
		binaryDir := filepath.Join(jobDir, "bin", tree.Name)
		built, err := goCommand(ctx, source, 5*time.Minute, "build", "-trimpath", "-buildvcs=false", "-o", filepath.Join(binaryDir, binaryName), ".")
		result.Built = built
		if err != nil {
			result.Failed = "build: " + err.Error()
		} else if built && tree.Tests {
			passed, err := goCommand(ctx, source, 5*time.Minute, "test", "-count=1", "./...")
			result.Tests = &passed
			if err != nil {
				result.Failed = "test: " + err.Error()
			}
		}
		if built && result.Failed == "" {
			for _, c := range j.Cases {
				if err := ctx.Err(); err != nil {
					return err
				}
				r := runCase(ctx, binaryDir, jobDir, c.Args, c.Stdin, c.Timeout)
				r.ID = c.ID
				result.Cases = append(result.Cases, r)
			}
		}
		fmt.Fprintf(os.Stderr, "caserun: %s built=%v cases=%d\n", tree.Name, built, len(result.Cases))
		if err := out.Encode(result); err != nil {
			return err
		}
	}
	return ctx.Err()
}
