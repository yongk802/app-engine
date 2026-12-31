//go:build darwin && appengine_deliverycpu && appengine_staticlease && appengine_staticbatch && appengine_h3identity && !appengine_deliveryprofile && !appengine_readreuse

package main

import (
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"runtime/pprof"
	"testing"
)

// An explicit go test -c build only. The ordinary edge binary neither
// imports this collector nor creates a diagnostic file or listener.
func TestMain(m *testing.M) {
	if len(os.Args) != 1 || filepath.Base(os.Args[0]) != "delivery-cpu.test" {
		os.Exit(m.Run())
	}
	if err := captureEdgeCPU(); err != nil {
		fmt.Fprintln(os.Stderr, "private CPU probe failed")
		os.Exit(1)
	}
}

type profileOutput struct {
	w      io.Writer
	left   int
	failed bool
}

func (w *profileOutput) Write(data []byte) (int, error) {
	if w.failed || len(data) > w.left {
		w.failed = true
		return 0, io.ErrShortWrite
	}
	n, err := w.w.Write(data)
	w.left -= n
	w.failed = err != nil || n != len(data)
	return n, err
}

func captureEdgeCPU() error {
	binary, err := os.Executable()
	if err != nil {
		return err
	}
	parent, err := os.Lstat(filepath.Dir(binary))
	if err != nil || !parent.IsDir() || parent.Mode().Perm() != 0700 ||
		!filepath.IsAbs(binary) || binary != os.Args[0] {
		return errors.New("expected private test directory")
	}
	f, err := os.OpenFile(binary+".pprof", os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return err
	}
	out := &profileOutput{w: f, left: 4 << 20}
	if err = pprof.StartCPUProfile(out); err != nil {
		_ = f.Close()
		return err
	}
	err = serveStdio()
	pprof.StopCPUProfile()
	closeErr := f.Close()
	if out.failed {
		return errors.New("incomplete CPU observation")
	}
	return errors.Join(err, closeErr)
}

func TestProfileWriterFailsClosed(t *testing.T) {
	p := &profileOutput{w: io.Discard, left: 2}
	if n, err := p.Write([]byte("ok")); n != 2 || err != nil || p.left != 0 {
		t.Fatal("short valid profile")
	}
	if n, err := p.Write([]byte("x")); n != 0 || err == nil || !p.failed {
		t.Fatal("accepted excess data")
	}
}
