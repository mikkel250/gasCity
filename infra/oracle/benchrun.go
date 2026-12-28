// Command benchrun runs one benchmark oracle case against a prebuilt program
// inside the oracle's case container. It receives arguments and input only.
// Expected output, case names and requirements stay with bench.py on the host,
// which compares what this reports.
//
// It has two roles, in two processes with different users, so that the program
// under test cannot signal, trace, limit or write to the one that measures it:
//
//	benchrun         the container's first process. It reads one frame on
//	                 standard input, owns the program's pipes, and reports.
//	benchrun launch  started by `docker exec` as the program's user, in the
//	                 directory that holds the program as ./program. It takes
//	                 the pipes and arguments from the first process over a
//	                 socket, starts the program and passes on how it ended.
//
// A frame is:
//
//	{"args":[...],"timeout_seconds":N,"stdin_bytes":M}\n
//	M bytes of input for the program
//	SHA-256 of the two parts above, as 64 hex digits, then \n
//
// Standard output gets five lines: "ready" once `benchrun launch` may be
// started, "starting" once the launcher is ready to start the program,
// "accepted" once it is about to, one JSON line for the case, and the SHA-256
// of that line. The first three are the same for every case. The first process
// then exits, which ends every process the case left in the container.
//
// The case's time is counted from "starting". Until then no program exists, so
// the launcher has a time of its own to get there, and if it does not, the
// first process ends with no result at all: there is no program to blame.
//
// The launcher starts the program only when the first process has answered
// that line: by then the host has been told and the case's timer is running,
// so no program runs unmeasured. The answer has ackWait to arrive. If it is
// late, or does not come, the launcher starts nothing and ends, and there is
// no result either: the time that had been running was not the program's.
//
// The last thing the launcher does before it starts the program is to say that
// it accepted the answer: to the host, by writing "accepted" to the container's
// standard output itself, and then to the first process. Without that, no time
// that ran out and no silence is put down to the program, here or on the host.
// No program exists yet, so none can forge it, hold it back or keep it from
// arriving, and a program that is out of time cannot make it look as if it had
// never started. What cannot be seen is a launcher that stalls or is ended
// between saying it and starting the program: that is taken for the program.
//
// The program runs as the launcher's user, so it can end the launcher or stop
// it. It cannot make it say anything: the launcher gives up being traceable
// before the program exists. A launcher that is gone once it has accepted the
// answer is a case that was killed, and one that is stopped is a case that ran
// out of time.
package main

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"hash"
	"io"
	"net"
	"os"
	"os/exec"
	"runtime"
	"strconv"
	"sync"
	"syscall"
	"time"
)

const (
	// outputLimit ends a case whose output is absurdly large.
	outputLimit = 256 * 1024 * 1024
	// headerLimit is the longest frame header. bench.py refuses a suite that would need more.
	headerLimit = 1024 * 1024
	// programName is the program under test, in the launcher's working directory.
	// It is fixed so that nothing benchrun is given can choose what it runs.
	programName = "program"
	// socketName is in the abstract namespace of the container's own network
	// namespace: the container has no directory a socket file could go in.
	socketName = "@gascity-benchrun"
	// reportLimit is more than the launcher's report can come to.
	reportLimit = 4096
	// launchWait bounds the wait for `docker exec` to start the launcher and for
	// the launcher to say it is starting the program. None of it is the case's time.
	launchWait = 30 * time.Second
	// ackWait bounds the launcher's wait for the first process to answer that.
	// The case's timer is running by then, so this is the most of a case's time
	// that can pass before its program exists. It is less than any case's timeout.
	ackWait = 500 * time.Millisecond
	// ack is that answer.
	ack = 'A'
	// pipeWait bounds the wait for output pipes a descendant still holds after the program exits.
	pipeWait = time.Second
	// peakFile is the most memory the container's control group has held, in
	// bytes: every process in it and the kernel memory charged to them.
	peakFile = "/sys/fs/cgroup/memory.peak"
	// spareThreads is more than this process has blocked in system calls at once.
	spareThreads = 8
	// prctl(2) options that package syscall does not name.
	prSetTHPDisable, prGetTHPDisable = 41, 42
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
	PeakKiB  int64  `json:"peak_kib"`
}

// starting is what the launcher says first, when it is ready to start the program.
type starting struct {
	Starting bool `json:"starting"`
}

// acceptance is what the launcher says when it was answered in time, just before it starts the program.
type acceptance struct {
	Accepted bool `json:"accepted"`
}

// ending is what the launcher reports about the program.
type ending struct {
	Started bool `json:"started"`
	Exit    int  `json:"exit"`
	Signal  int  `json:"signal"` // nonzero if a signal ended it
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

// readRequest returns the frame's header line and its decoded form.
func readRequest(in *bufio.Reader) ([]byte, request, error) {
	var req request
	line, err := in.ReadSlice('\n')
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

// pipe returns a pipe whose `ours` end can be closed while a read or write on
// it is blocked, and whose `theirs` end blocks as a program expects.
func pipe(oursReads bool) (ours *os.File, theirs *os.File, err error) {
	var fds [2]int
	if err := syscall.Pipe2(fds[:], syscall.O_CLOEXEC); err != nil {
		return nil, nil, err
	}
	mine, other := fds[1], fds[0]
	if oursReads {
		mine, other = fds[0], fds[1]
	}
	if err := syscall.SetNonblock(mine, true); err != nil {
		return nil, nil, err
	}
	return os.NewFile(uintptr(mine), "ours"), os.NewFile(uintptr(other), "theirs"), nil
}

// keepThreads leaves this process with idle threads. The container's limit on
// processes counts threads, and the program can use up the rest of it: a Go
// program that cannot start a thread when it needs one is ended on the spot.
func keepThreads() {
	var held, release sync.WaitGroup
	held.Add(spareThreads)
	release.Add(1)
	done := make(chan struct{})
	for range spareThreads {
		go func() {
			runtime.LockOSThread() // each waits on a thread of its own
			held.Done()
			release.Wait()
			runtime.UnlockOSThread()
			done <- struct{}{}
		}()
	}
	held.Wait()
	release.Done()
	for range spareThreads {
		<-done
	}
}

// serve is the container's first process: it runs the one case on `in` and writes its result to `out`.
func serve(in *bufio.Reader, out *os.File) error {
	header, req, err := readRequest(in)
	if err != nil {
		return err
	}
	keepThreads()
	listener, err := net.ListenUnix("unix", &net.UnixAddr{Name: socketName, Net: "unix"})
	if err != nil {
		return err
	}
	stdinW, stdinR, err := pipe(false)
	if err != nil {
		return err
	}
	stdoutR, stdoutW, err := pipe(true)
	if err != nil {
		return err
	}
	stderrR, stderrW, err := pipe(true)
	if err != nil {
		return err
	}
	if _, err := io.WriteString(out, "ready\n"); err != nil {
		return err
	}
	// Only the launcher can connect: nothing else runs in the container yet,
	// and nothing is accepted after it.
	launchBy := time.Now().Add(launchWait)
	if err := listener.SetDeadline(launchBy); err != nil {
		return err
	}
	conn, err := listener.AcceptUnix()
	listener.Close()
	if err != nil {
		return fmt.Errorf("no launcher")
	}
	// The launcher takes what it is sent and answers within the same time.
	if err := conn.SetDeadline(launchBy); err != nil {
		return err
	}
	// The program's three pipes, and this process's own output for the launcher's one line to the host.
	rights := syscall.UnixRights(int(stdinR.Fd()), int(stdoutW.Fd()), int(stderrW.Fd()), int(out.Fd()))
	if _, _, err := conn.WriteMsgUnix([]byte{'F'}, rights, nil); err != nil {
		return err
	}
	// The header as it came, so that it is no longer than the one this process could read.
	if _, err := conn.Write(header); err != nil {
		return err
	}
	stdinR.Close()
	stdoutW.Close()
	stderrW.Close()
	// Nothing below is the program's doing until the launcher says that it has
	// accepted the answer. A launcher that is gone, late or says anything else
	// before that leaves no program to blame, and so no result.
	reports := json.NewDecoder(io.LimitReader(conn, reportLimit))
	var first starting
	if err := reports.Decode(&first); err != nil || !first.Starting {
		return fmt.Errorf("the launcher did not start the program")
	}
	if err := conn.SetDeadline(time.Time{}); err != nil {
		return err
	}
	// The host counts the case's time from this line, as this process does.
	if _, err := io.WriteString(out, "starting\n"); err != nil {
		return err
	}
	timer := time.NewTimer(time.Duration(req.Timeout) * time.Second)
	// Only now may the program exist: the launcher starts it when it has read this.
	if _, err := conn.Write([]byte{ack}); err != nil {
		return fmt.Errorf("the launcher did not start the program")
	}
	var res result
	accepted := make(chan bool, 1)
	go func() {
		var second acceptance
		err := reports.Decode(&second)
		accepted <- err == nil && second.Accepted
	}()
	var started bool
	select {
	case started = <-accepted:
	case <-timer.C:
		// This process may be the one that was late, so what the launcher had said by now still
		// counts. It can say nothing after this, and then it does not start the program.
		if err := conn.CloseRead(); err != nil {
			return err
		}
		started = <-accepted
		res.TimedOut = true
	}
	if !started {
		return fmt.Errorf("the launcher did not start the program")
	}

	digest := sha256.New()
	digest.Write(header)
	input := &io.LimitedReader{R: io.TeeReader(in, digest), N: req.Stdin}
	fed := make(chan error, 1)
	go func() {
		// A program may exit, or be cut off, without reading all of its input.
		// The rest still belongs to this frame.
		_, _ = io.Copy(stdinW, input)
		stdinW.Close()
		_, err := io.Copy(io.Discard, input)
		fed <- err
	}()
	stdout, stderr := newCapture(), newCapture()
	read := make(chan struct{}, 2)
	for _, pair := range []struct {
		from *os.File
		to   *capture
	}{{stdoutR, stdout}, {stderrR, stderr}} {
		go func() {
			_, _ = io.Copy(pair.to, pair.from)
			pair.from.Close() // past the limit, the program's next write fails
			read <- struct{}{}
		}()
	}
	ended := make(chan *ending, 1)
	go func() {
		var end ending
		if reports.Decode(&end) != nil {
			ended <- nil // the launcher is gone, or what it sent is not a report
			return
		}
		ended <- &end
	}()

	var end *ending
	closed, reported := 0, false
	for !reported && !res.TimedOut {
		select {
		case end = <-ended:
			reported = true
		case <-timer.C:
			// This process may not signal the program. Its own exit ends everything in the container.
			res.TimedOut = true
		case <-read:
			closed++
		}
	}
	// Output that a descendant still holds open after the program ended is not waited for long.
	grace := time.After(pipeWait)
	for waiting := reported; waiting && closed < 2; {
		select {
		case <-read:
			closed++
		case <-grace:
			waiting = false
		}
	}
	complete := closed == 2
	stdoutR.Close()
	stderrR.Close()
	for ; closed < 2; closed++ {
		<-read
	}
	res.Stdout, res.Stderr = stdout.result(), stderr.result()
	switch {
	case end != nil && !end.Started:
		res.Failed = "start"
	case res.TimedOut:
	case stdout.exceeded || stderr.exceeded:
		res.Failed = "output limit"
	case end == nil:
		res.Failed = "lost"
	case end.Signal != 0:
		res.Failed = "killed"
	case !complete:
		res.Failed = "output pipes"
	}
	res.Exit = -1
	if end != nil && end.Started && end.Signal == 0 {
		res.Exit = end.Exit
	}
	peak, err := os.ReadFile(peakFile)
	if err != nil {
		return err
	}
	bytesHeld, err := strconv.ParseInt(string(bytes.TrimSpace(peak)), 10, 64)
	if err != nil {
		return err
	}
	res.PeakKiB = (bytesHeld + 1023) / 1024

	stdinW.Close() // a program that never read its input must not hold up the rest of the frame
	if err := <-fed; err != nil || input.N != 0 {
		return fmt.Errorf("incomplete input")
	}
	want := make([]byte, sha256.Size*2+1)
	if _, err := io.ReadFull(in, want); err != nil {
		return fmt.Errorf("incomplete frame")
	}
	if string(want) != hex.EncodeToString(digest.Sum(nil))+"\n" {
		res.Failed = "input" // not what the host sent, so the result says nothing about the program
	}
	line, err := json.Marshal(res)
	if err != nil {
		return err
	}
	line = append(line, '\n')
	sent := sha256.Sum256(line)
	_, err = fmt.Fprintf(out, "%s%s\n", line, hex.EncodeToString(sent[:]))
	return err
}

// launch runs as the program's user: it starts the program on the pipes the first process hands over.
func launch() error {
	conn, err := net.DialUnix("unix", nil, &net.UnixAddr{Name: socketName, Net: "unix"})
	if err != nil {
		return err
	}
	defer conn.Close()
	marker, control := make([]byte, 1), make([]byte, syscall.CmsgSpace(4*4))
	n, controlN, _, _, err := conn.ReadMsgUnix(marker, control)
	if err != nil || n != 1 {
		return fmt.Errorf("no pipes")
	}
	messages, err := syscall.ParseSocketControlMessage(control[:controlN])
	if err != nil || len(messages) != 1 {
		return fmt.Errorf("no pipes")
	}
	fds, err := syscall.ParseUnixRights(&messages[0])
	if err != nil || len(fds) != 4 {
		return fmt.Errorf("no pipes")
	}
	in := bufio.NewReaderSize(conn, headerLimit)
	_, req, err := readRequest(in)
	if err != nil {
		return fmt.Errorf("no arguments")
	}
	// If the container runs out of memory, the kernel should end the program,
	// not the process that measures it. The program can undo this, and then
	// the host sees that the container's first process was the one ended.
	_ = os.WriteFile("/proc/self/oom_score_adj", []byte("1000"), 0)
	// From here on no process of this user can trace this one, read its
	// memory or take its socket, so what it reports is its own. The program
	// starts with this off again.
	if _, _, errno := syscall.RawSyscall(syscall.SYS_PRCTL, syscall.PR_SET_DUMPABLE, 0, 0); errno != 0 {
		return errno
	}
	cmd := exec.Command("./"+programName, req.Args...)
	cmd.Env = []string{} // the program must not depend on its environment
	files := []*os.File{os.NewFile(uintptr(fds[0]), "stdin"), os.NewFile(uintptr(fds[1]), "stdout"),
		os.NewFile(uintptr(fds[2]), "stderr")}
	host := os.NewFile(uintptr(fds[3]), "host")
	// The input is a pipe, which the program cannot rewind.
	cmd.Stdin, cmd.Stdout, cmd.Stderr = files[0], files[1], files[2]
	reports := json.NewEncoder(conn)
	// The first process answers when it has told the host and started the case's
	// timer. That timer has run for no longer than this wait.
	answerBy := time.Now().Add(ackWait)
	if err := conn.SetReadDeadline(answerBy); err != nil {
		return err
	}
	if err := reports.Encode(starting{Starting: true}); err != nil {
		return err
	}
	// A process that was held up can find the answer there long after it was due, so the clock decides.
	if answer, err := in.ReadByte(); err != nil || answer != ack || time.Now().After(answerBy) {
		return fmt.Errorf("not told to start the program in time")
	}
	// The host first: if this process gets no further, the first process gives no result.
	if _, err := host.WriteString("accepted\n"); err != nil {
		return err
	}
	host.Close() // the program must not get it
	if err := reports.Encode(acceptance{Accepted: true}); err != nil {
		return err
	}
	// Nothing goes between that and this.
	err = cmd.Start()
	for _, file := range files {
		file.Close() // so that the pipes end when the program and its descendants let go
	}
	var end ending
	if err == nil {
		end.Started = true
		_ = cmd.Wait()
		if status, ok := cmd.ProcessState.Sys().(syscall.WaitStatus); ok && status.Signaled() {
			end.Signal = int(status.Signal())
		}
		end.Exit = cmd.ProcessState.ExitCode()
	}
	return reports.Encode(end)
}

// withoutHugePages returns in a process that uses ordinary pages only, as will
// everything it starts. Where the kernel gives transparent huge pages to every
// process, each would otherwise hold megabytes it never asked for, and how many
// would depend on the host. The setting applies to memory mapped after it is
// made, so this program starts again under it.
func withoutHugePages() error {
	off, _, errno := syscall.RawSyscall6(syscall.SYS_PRCTL, prGetTHPDisable, 0, 0, 0, 0, 0)
	if errno != 0 {
		return errno
	}
	if off == 1 {
		return nil
	}
	if _, _, errno := syscall.RawSyscall6(syscall.SYS_PRCTL, prSetTHPDisable, 1, 0, 0, 0, 0); errno != 0 {
		return errno
	}
	// The arguments are written out for each of the two ways this program is
	// started, so that nothing it was given decides what is executed.
	if len(os.Args) == 2 && os.Args[1] == "launch" {
		return syscall.Exec("/proc/self/exe", []string{"benchrun", "launch"}, os.Environ())
	}
	if len(os.Args) == 1 {
		return syscall.Exec("/proc/self/exe", []string{"benchrun"}, os.Environ())
	}
	return nil // main refuses any other arguments
}

func main() {
	err := withoutHugePages()
	switch {
	case err != nil:
	case len(os.Args) == 1:
		err = serve(bufio.NewReaderSize(os.Stdin, headerLimit), os.Stdout)
	case len(os.Args) == 2 && os.Args[1] == "launch":
		err = launch()
	default:
		err = errors.New("usage: benchrun | benchrun launch, in the directory that holds ./program")
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "benchrun:", err)
		os.Exit(2)
	}
}
