// Command benchrun runs benchmark oracle cases against one prebuilt program
// inside the oracle's case container. It receives arguments and input only.
// Expected output, case names and requirements stay with bench.py on the host,
// which compares what this reports.
//
// Usage: benchrun, started in the directory that holds the program as
// ./program. Standard input is a sequence of frames:
//
//	{"args":[...],"timeout_seconds":N,"stdin_bytes":M}\n
//	M bytes of input for the program
//	SHA-256 of the two parts above, as 64 hex digits, then \n
//
// One JSON line per case goes to standard output, followed by the SHA-256 of
// those lines. Each case is a separate process.
package main

import (
	"bufio"
	"bytes"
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
	"runtime"
	"syscall"
	"time"
)

const (
	// outputLimit ends a case whose output is absurdly large.
	outputLimit = 256 * 1024 * 1024
	headerLimit = 1024 * 1024
	// programName is the program under test, in benchrun's working directory.
	// It is fixed so that nothing benchrun is given can choose what it runs.
	programName = "program"
)

type request struct {
	Args    []string `json:"args"`
	Timeout int      `json:"timeout_seconds"`
	Stdin   int64    `json:"stdin_bytes"`
}

type stream struct {
	SHA256 string `json:"sha256"`
	Bytes  int64  `json:"bytes"`
}

type result struct {
	Exit     int    `json:"exit"`
	TimedOut bool   `json:"timed_out"`
	Failed   string `json:"failed,omitempty"` // the case did not run to a normal end
	Stdout   stream `json:"stdout"`
	Stderr   stream `json:"stderr"`
	PeakKiB  int64  `json:"peak_rss_kib"`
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

// readRequest returns the next frame's header line and its decoded form, or io.EOF at a clean end of input.
func readRequest(in *bufio.Reader) ([]byte, request, error) {
	var req request
	line, err := in.ReadSlice('\n')
	if err == io.EOF && len(line) == 0 {
		return nil, req, io.EOF
	}
	if err != nil {
		return nil, req, fmt.Errorf("incomplete or oversized header")
	}
	line = bytes.Clone(line) // the next read reuses the buffer
	decoder := json.NewDecoder(bytes.NewReader(line))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&req); err != nil || req.Args == nil || req.Timeout <= 0 || req.Stdin < 0 {
		return nil, req, fmt.Errorf("invalid header")
	}
	return line, req, nil
}

// runCase runs the program once. It always consumes the whole frame, so the next one starts in the right place.
func runCase(header []byte, req request, in *bufio.Reader) (result, error) {
	var res result
	digest := sha256.New()
	digest.Write(header)
	input := &io.LimitedReader{R: io.TeeReader(in, digest), N: req.Stdin}
	ctx, cancel := context.WithTimeout(context.Background(), time.Duration(req.Timeout)*time.Second)
	defer cancel()
	stdout, stderr := newCapture(), newCapture()
	cmd := exec.CommandContext(ctx, "./"+programName, req.Args...)
	// A process group of its own, so that a timeout also reaches descendants.
	// WaitDelay bounds the wait for pipes a descendant still holds after the program exits.
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.WaitDelay = time.Second
	cmd.Cancel = func() error {
		err := syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL)
		if errors.Is(err, syscall.ESRCH) {
			return os.ErrProcessDone
		}
		return err
	}
	cmd.Env = []string{} // the program must not depend on its environment
	// The input is not an *os.File, so the program reads it from a pipe it cannot rewind.
	cmd.Stdin, cmd.Stdout, cmd.Stderr = input, stdout, stderr
	err := cmd.Run()
	res.TimedOut = ctx.Err() != nil
	res.Stdout, res.Stderr = stdout.result(), stderr.result()
	var exitErr *exec.ExitError
	switch {
	case cmd.ProcessState == nil:
		res.Failed = "start"
	case res.TimedOut:
	case stdout.exceeded || stderr.exceeded:
		res.Failed = "output limit"
	case errors.Is(err, exec.ErrWaitDelay):
		res.Failed = "output pipes"
	case cmd.ProcessState.ExitCode() < 0:
		res.Failed = "killed"
	case err != nil && !errors.As(err, &exitErr):
		res.Failed = "execution"
	}
	if cmd.ProcessState != nil {
		res.Exit = cmd.ProcessState.ExitCode()
		if usage, ok := cmd.ProcessState.SysUsage().(*syscall.Rusage); ok {
			res.PeakKiB = int64(usage.Maxrss)
			if runtime.GOOS == "darwin" { // reported in bytes there
				res.PeakKiB /= 1024
			}
		}
	}
	endStragglers()
	// A program may exit without reading all of its input. The rest still belongs to this frame.
	if _, err := io.Copy(io.Discard, input); err != nil || input.N != 0 {
		return res, fmt.Errorf("incomplete input")
	}
	want := make([]byte, sha256.Size*2+1)
	if _, err := io.ReadFull(in, want); err != nil {
		return res, fmt.Errorf("incomplete frame")
	}
	if string(want) != hex.EncodeToString(digest.Sum(nil))+"\n" {
		res.Failed = "input" // not what the host sent, so the result says nothing about the program
	}
	return res, nil
}

// endStragglers kills and reaps whatever a case left running, so it cannot disturb a later case.
// It acts only as the container's first process, where "every other process" means the cases' leftovers.
func endStragglers() {
	if os.Getpid() != 1 {
		return
	}
	_ = syscall.Kill(-1, syscall.SIGKILL)
	for {
		if _, err := syscall.Wait4(-1, nil, 0, nil); err != nil && !errors.Is(err, syscall.EINTR) {
			return // ECHILD: nothing is left
		}
	}
}

func run(in *bufio.Reader, out io.Writer) error {
	sent := sha256.New()
	out = io.MultiWriter(out, sent)
	for {
		header, req, err := readRequest(in)
		if err == io.EOF {
			break
		}
		if err != nil {
			return err
		}
		res, err := runCase(header, req, in)
		if err != nil {
			return err
		}
		line, err := json.Marshal(res)
		if err != nil {
			return err
		}
		if _, err := out.Write(append(line, '\n')); err != nil {
			return err
		}
	}
	_, err := fmt.Fprintf(out, "%s\n", hex.EncodeToString(sent.Sum(nil)))
	return err
}

func main() {
	if len(os.Args) != 1 {
		fmt.Fprintln(os.Stderr, "usage: benchrun, in the directory that holds ./program")
		os.Exit(2)
	}
	if err := run(bufio.NewReaderSize(os.Stdin, headerLimit), os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, "benchrun:", err)
		os.Exit(2)
	}
}
