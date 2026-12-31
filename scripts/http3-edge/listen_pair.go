package main

import (
	"errors"
	"net"
	"syscall"
)

// TCP port zero is independent of UDP port allocation. Reserve the
// pair before the private readiness request or serving either protocol.
// A configured port is never substituted, even if only UDP is busy.
const maxPortChoices = 8

func bindFrontend(address string, udp bool, packet func(string, string) (net.PacketConn, error)) (net.Listener, net.PacketConn, error) {
	if !loopbackAddress(address, true) {
		return nil, nil, errors.New("invalid loopback listener")
	}
	for attempt := 1; ; attempt++ {
		tcp, err := net.Listen("tcp4", address)
		if err != nil {
			return nil, nil, errors.New("TCP listener unavailable")
		}
		if !udp {
			return tcp, nil, nil
		}
		socket, err := packet("udp4", tcp.Addr().String())
		if err == nil {
			return tcp, socket, nil
		}
		if tcp.Close() != nil {
			return nil, nil, errors.New("could not release candidate TCP listener")
		}
		if address != loopback+":0" || !errors.Is(err, syscall.EADDRINUSE) || attempt == maxPortChoices {
			return nil, nil, errors.New("UDP listener unavailable")
		}
	}
}
