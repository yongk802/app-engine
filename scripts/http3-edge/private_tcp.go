package main

import (
	"context"
	"errors"
	"net"
)

// dialBackhaul is shared by the private readiness probe and both request
// pools. Require the option before the first write, including the TLS hello.
func dialBackhaul(ctx context.Context, dialer *net.Dialer, address string) (*net.TCPConn, error) {
	conn, err := dialer.DialContext(ctx, "tcp4", address)
	if err != nil {
		return nil, err
	}
	tcp, ok := conn.(*net.TCPConn)
	if !ok || tcp.SetNoDelay(true) != nil {
		conn.Close()
		return nil, errors.New("could not configure private TCP socket")
	}
	return tcp, nil
}
