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

	"golang.org/x/sys/unix"
)

// Only an explicit cross-compiled test executable in the private guest.
// The socket counter and the CPU profile are collected in different runs.
var linkMeasure string
var writes struct {
	calls, bytes, gso, batched, datagrams, failed atomic.Uint64
}

type observedUDP struct{ *net.UDPConn }

func observeListener(network, address string) (net.PacketConn, error) {
	if linkMeasure != "socket" || network != "udp4" || !loopbackAddress(address, false) {
		return nil, errors.New("unexpected socket probe")
	}
	c, err := net.ListenPacket(network, address)
	if err != nil {
		return nil, err
	}
	return observedUDP{c.(*net.UDPConn)}, nil
}

// Inspect only the outbound segmentation size. Preserve the exact provider
// call and propagate errors without retry. No addresses or packet content.
func (c observedUDP) WriteMsgUDP(b, oob []byte, addr *net.UDPAddr) (int, int, error) {
	n, control, err := c.UDPConn.WriteMsgUDP(b, oob, addr)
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
			err = json.NewEncoder(meter).Encode(map[string]uint64{
				"calls": writes.calls.Load(), "bytes": writes.bytes.Load(), "gso": writes.gso.Load(),
				"batched": writes.batched.Load(), "datagrams": writes.datagrams.Load(), "errors": writes.failed.Load(),
			})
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
