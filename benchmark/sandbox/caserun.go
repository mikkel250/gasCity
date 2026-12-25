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
	"fmt"
	"hash"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"syscall"
	"time"
)

// keepLimit is the most output returned in full. Longer output is reported
// by hash and size only.
const keepLimit = 64 * 1024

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
	Text   []byte `json:"text,omitempty"` // base64 in JSON; absent above keepLimit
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
	Tree  string       `json:"tree"`
	Built bool         `json:"built"`
	Tests *bool        `json:"tests,omitempty"`
	Cases []caseResult `json:"cases"`
}

// capture hashes everything written to it and keeps the first keepLimit bytes.
type capture struct {
	hash  hash.Hash
	kept  []byte
	total int64
}

func newCapture() *capture { return &capture{hash: sha256.New()} }

func (c *capture) Write(p []byte) (int, error) {
	if c.total+int64(len(p)) > outputLimit {
		return 0, fmt.Errorf("output limit")
	}
	c.hash.Write(p)
	c.total += int64(len(p))
	if room := keepLimit + 1 - len(c.kept); room > 0 {
		c.kept = append(c.kept, p[:min(room, len(p))]...)
	}
	return len(p), nil
}

func (c *capture) result() stream {
	s := stream{SHA256: hex.EncodeToString(c.hash.Sum(nil)), Bytes: c.total}
	if c.total <= keepLimit {
		s.Text = c.kept
	}
	return s
}

func goCommand(dir string, timeout time.Duration, args ...string) bool {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, "go", args...)
	cmd.Dir = dir
	cmd.Env = append(os.Environ(),
		"GOTOOLCHAIN=local", "GOENV=off", "GOWORK=off", "GOPROXY=off", "GOSUMDB=off", "CGO_ENABLED=0",
		"GOFLAGS=-mod=readonly")
	// Build and test output can quote a solution, so it is not passed on.
	return cmd.Run() == nil
}

// binaryName is what every tree builds to, in a directory of its own.
const binaryName = "solution"

func runCase(binaryDir, jobDir string, args []string, stdin string, timeout int) caseResult {
	var result caseResult
	input, err := os.Open(filepath.Join(jobDir, filepath.FromSlash(stdin)))
	if err != nil {
		result.Failed = "input"
		return result
	}
	defer input.Close()
	ctx, cancel := context.WithTimeout(context.Background(), time.Duration(timeout)*time.Second)
	defer cancel()
	stdout, stderr := newCapture(), newCapture()
	cmd := exec.CommandContext(ctx, "./"+binaryName, args...)
	cmd.Env = []string{} // the program must not depend on its environment
	cmd.Dir = binaryDir
	cmd.Stdin, cmd.Stdout, cmd.Stderr = input, stdout, stderr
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
	if err != nil && result.Exit < 0 && !result.TimedOut {
		result.Failed = "killed"
	}
	return result
}

func main() {
	if len(os.Args) != 2 {
		fmt.Fprintln(os.Stderr, "usage: caserun JOBDIR")
		os.Exit(2)
	}
	jobDir := os.Args[1]
	data, err := os.ReadFile(filepath.Join(jobDir, "job.json"))
	var j job
	if err == nil {
		err = json.Unmarshal(data, &j)
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "caserun:", err)
		os.Exit(2)
	}
	out := json.NewEncoder(os.Stdout)
	for _, tree := range j.Trees {
		result := treeResult{Tree: tree.Name, Cases: []caseResult{}}
		source := filepath.Join(jobDir, "trees", tree.Name)
		binaryDir := filepath.Join(jobDir, "bin", tree.Name)
		result.Built = goCommand(source, 5*time.Minute, "build", "-trimpath", "-buildvcs=false", "-o", filepath.Join(binaryDir, binaryName), ".")
		if result.Built && tree.Tests {
			passed := goCommand(source, 5*time.Minute, "test", "-count=1", "./...")
			result.Tests = &passed
		}
		if result.Built {
			for _, c := range j.Cases {
				r := runCase(binaryDir, jobDir, c.Args, c.Stdin, c.Timeout)
				r.ID = c.ID
				result.Cases = append(result.Cases, r)
			}
		}
		fmt.Fprintf(os.Stderr, "caserun: %s built=%v cases=%d\n", tree.Name, result.Built, len(result.Cases))
		if err := out.Encode(result); err != nil {
			fmt.Fprintln(os.Stderr, "caserun:", err)
			os.Exit(2)
		}
	}
}
