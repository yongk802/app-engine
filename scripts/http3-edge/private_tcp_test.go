//go:build linux || darwin

package main

import (
	"context"
	"net"
	"testing"
	"time"

	"golang.org/x/sys/unix"
)

func TestPrivateDialPolicy(t *testing.T) {
	server, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer server.Close()
	ctx, stop := context.WithTimeout(t.Context(), time.Second)
	defer stop()
	conn, err := dialBackhaul(ctx, &net.Dialer{}, server.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	raw, err := conn.SyscallConn()
	if err != nil {
		t.Fatal(err)
	}
	value := 0
	var readErr error
	err = raw.Control(func(fd uintptr) {
		value, readErr = unix.GetsockoptInt(int(fd), unix.IPPROTO_TCP, unix.TCP_NODELAY)
	})
	if err != nil || readErr != nil || value == 0 {
		t.Fatalf("private TCP_NODELAY readback %d, %v, %v", value, err, readErr)
	}
}
