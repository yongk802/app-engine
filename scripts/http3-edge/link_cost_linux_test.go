//go:build linux && arm64 && appengine_linkmeter && appengine_schedtrial && appengine_staticbatch && appengine_staticlease && appengine_h3identity && !appengine_deliveryprofile && !appengine_readreuse

package main

import (
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"runtime/pprof"
	"sync/atomic"
	"testing"
	"time"

	"golang.org/x/net/ipv4"
	"golang.org/x/sys/unix"
)

// Only an explicit cross-compiled test executable in the private guest.
// The socket counter and the CPU profile are collected in different runs.
var linkMeasure string
var writes struct {
	calls, bytes, gso, batched, datagrams, failed atomic.Uint64
}

type observedUDP struct {
	*net.UDPConn
	reader *ipv4.PacketConn
}

// Linux quic-go v0.67.0 supplies eight slots to ipv4.PacketConn.
// Count the returned messages, without retaining addresses or data.
var reads struct {
	batches, messages atomic.Uint64
	sizes             [8]atomic.Uint64
	failed, stopping  atomic.Bool
	interrupted       atomic.Uint64
}
var fill struct {
	active                         atomic.Int64
	overlap, large, short, atLimit atomic.Uint64
}

// The transport interrupts its last ReadBatch by setting the read
// deadline to now. Linux can report -1 with that deadline error.
func (c observedUDP) SetReadDeadline(t time.Time) error {
	reads.stopping.Store(!t.IsZero() && !t.After(time.Now()))
	return c.UDPConn.SetReadDeadline(t)
}

func (c observedUDP) ReadBatch(m []ipv4.Message, flags int) (int, error) {
	n, err := c.reader.ReadBatch(m, flags)
	if len(m) != len(reads.sizes) || reads.interrupted.Load() != 0 {
		reads.failed.Store(true)
	} else if (n == -1 || n == 0) && reads.stopping.Load() && errors.Is(err, os.ErrDeadlineExceeded) {
		reads.interrupted.Add(1)
	} else if n <= 0 || n > len(reads.sizes) || err != nil {
		reads.failed.Store(true)
	} else if n > 0 {
		reads.batches.Add(1)
		reads.messages.Add(uint64(n))
		reads.sizes[n-1].Add(1)
	}
	return n, err
}

func observeListener(network, address string) (net.PacketConn, error) {
	if linkMeasure != "socket" || network != "udp4" || !loopbackAddress(address, false) {
		return nil, errors.New("unexpected socket probe")
	}
	c, err := net.ListenPacket(network, address)
	if err != nil {
		return nil, err
	}
	return observedUDP{c.(*net.UDPConn), ipv4.NewPacketConn(c)}, nil
}

// Inspect only the outbound segmentation size. Preserve the exact provider
// call and propagate errors without retry. No addresses or packet content.
func (c observedUDP) WriteMsgUDP(b, oob []byte, addr *net.UDPAddr) (int, int, error) {
	if fill.active.Add(1) > 1 {
		fill.overlap.Add(1)
	}
	n, control, err := c.UDPConn.WriteMsgUDP(b, oob, addr)
	fill.active.Add(-1)
	if err != nil || n != len(b) || n == 0 {
		writes.failed.Add(1)
		return n, control, err
	}
	size := 0
	for len(oob) > 0 {
		hdr, data, rest, parseErr := unix.ParseOneSocketControlMessage(oob)
		if parseErr != nil || len(rest) >= len(oob) {
			writes.failed.Add(1)
			break
		}
		if hdr.Level == unix.IPPROTO_UDP && hdr.Type == unix.UDP_SEGMENT {
			if size != 0 || len(data) != 2 {
				writes.failed.Add(1)
				break
			}
			size = int(binary.NativeEndian.Uint16(data))
			if size == 0 {
				writes.failed.Add(1)
			}
		}
		oob = rest
	}
	segments := 1
	if size > 0 {
		writes.gso.Add(1)
		if cap(b) == 20*1024 {
			fill.large.Add(1)
		}
		// Only full final segments qualify for appending another.
		// No room is necessary but not sufficient for a larger
		// buffer to help. The pacer or ECN could still end a batch.
		if n%size != 0 {
			fill.short.Add(1)
		} else if cap(b) == 20*1024 && n+size > cap(b) {
			fill.atLimit.Add(1)
		}
		segments = (n + size - 1) / size
		if segments > 1 {
			writes.batched.Add(1)
		}
	}
	writes.calls.Add(1)
	writes.bytes.Add(uint64(n))
	writes.datagrams.Add(uint64(segments))
	return n, control, err
}

type boundedMeter struct {
	w      io.Writer
	left   int
	failed bool
}

func (w *boundedMeter) Write(b []byte) (int, error) {
	if w.failed || len(b) > w.left {
		w.failed = true
		return 0, io.ErrShortWrite
	}
	n, err := w.w.Write(b)
	w.left -= n
	w.failed = err != nil || n != len(b)
	return n, err
}

func measureLink() error {
	exe, err := os.Executable()
	if err != nil || exe != "/tmp/study/bin/one" || os.Geteuid() != 65534 || studyProcs != "1" {
		return errors.New("unexpected guest")
	}
	dir, err := os.Lstat("/tmp/study")
	if err != nil || !dir.IsDir() || dir.Mode().Perm() != 0700 {
		return errors.New("unexpected scratch")
	}
	file, err := os.OpenFile("/tmp/study/edge.meter", os.O_CREATE|os.O_WRONLY|os.O_EXCL, 0600)
	if err != nil {
		return err
	}
	meter := &boundedMeter{w: file, left: 4 << 20}
	switch linkMeasure {
	case "cpu":
		if err = pprof.StartCPUProfile(meter); err == nil {
			err = serveStdio()
			pprof.StopCPUProfile()
		}
	case "socket":
		if err = serveStdio(); err == nil {
			if reads.failed.Load() || fill.active.Load() != 0 {
				err = errors.New("unexpected batch observation")
				break
			}
			row := map[string]uint64{
				"calls": writes.calls.Load(), "bytes": writes.bytes.Load(), "gso": writes.gso.Load(),
				"batched": writes.batched.Load(), "datagrams": writes.datagrams.Load(), "errors": writes.failed.Load(),
				"receives": reads.batches.Load(), "messages": reads.messages.Load(),
				"interrupted": reads.interrupted.Load(),
				"overlap":     fill.overlap.Load(), "gso_20k": fill.large.Load(),
				"short_tail": fill.short.Load(), "no_room": fill.atLimit.Load(),
			}
			for i := range reads.sizes {
				row[fmt.Sprintf("rx_%d", i+1)] = reads.sizes[i].Load()
			}
			err = json.NewEncoder(meter).Encode(row)
		}
	default:
		err = errors.New("invalid probe")
	}
	if meter.failed {
		err = io.ErrShortWrite
	}
	return errors.Join(err, file.Close())
}

func TestMain(m *testing.M) {
	if len(os.Args) != 1 || os.Args[0] != "/tmp/study/bin/one" {
		os.Exit(m.Run())
	}
	if measureLink() != nil {
		fmt.Fprintln(os.Stderr, "private edge measurement failed")
		os.Exit(1)
	}
}

func TestReadBatchShutdown(t *testing.T) {
	t.Cleanup(func() {
		reads.interrupted.Store(0)
		reads.failed.Store(false)
		reads.stopping.Store(false)
	})
	c, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	observer := observedUDP{c, ipv4.NewPacketConn(c)}
	msgs := make([]ipv4.Message, 8)
	for i := range msgs {
		msgs[i].Buffers = [][]byte{make([]byte, 1452)}
		msgs[i].OOB = make([]byte, 128)
	}
	done := make(chan error, 1)
	go func() {
		time.Sleep(20 * time.Millisecond)
		done <- observer.SetReadDeadline(time.Now())
	}()
	n, readErr := observer.ReadBatch(msgs, 0)
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	t.Logf("receive count %d, shutdown deadline %v", n, errors.Is(readErr, os.ErrDeadlineExceeded))
	if !errors.Is(readErr, os.ErrDeadlineExceeded) || n > 0 || reads.failed.Load() || reads.batches.Load() != 0 || reads.interrupted.Load() != 1 {
		t.Fatal("interrupted read counted as an invalid message batch")
	}
}
