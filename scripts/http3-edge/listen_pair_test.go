package main

import (
	"context"
	"net"
	"syscall"
	"testing"
)

func TestBindFrontendReselectsOnlyBusyEphemeralUDP(t *testing.T) {
	calls := 0
	var previous string
	listen := func(network, address string) (net.PacketConn, error) {
		calls++
		if network != "udp4" || !loopbackAddress(address, false) {
			t.Fatal("unexpected address")
		}
		if calls == 1 {
			previous = address
			return nil, &net.OpError{Op: "listen", Net: network, Err: syscall.EADDRINUSE}
		}
		return net.ListenPacket(network, address)
	}
	l, p, err := bindFrontend(loopback+":0", true, listen)
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	defer p.Close()
	if calls < 2 || calls > maxPortChoices || l.Addr().String() != p.LocalAddr().String() {
		t.Fatal("port selection mismatch")
	}
	if previous != l.Addr().String() {
		tcp, e := net.Listen("tcp4", previous)
		if e != nil {
			t.Fatal("old candidate listener not released")
		}
		tcp.Close()
	}
}

func TestBindFrontendFailsClosedAndBoundsSelection(t *testing.T) {
	for _, trial := range []struct {
		cause error
		want  int
	}{
		{syscall.EADDRINUSE, 8}, {context.Canceled, 1}, {syscall.EACCES, 1},
	} {
		var attempts []string
		l, p, err := bindFrontend(loopback+":0", true, func(_, address string) (net.PacketConn, error) {
			attempts = append(attempts, address)
			return nil, trial.cause
		})
		if err == nil || l != nil || p != nil || len(attempts) != trial.want {
			t.Fatal("unexpected listener fallback")
		}
		for _, addr := range attempts {
			test, err := net.Listen("tcp4", addr)
			if err != nil {
				t.Fatal("candidate leak")
			}
			test.Close()
		}
	}
	if _, _, err := bindFrontend("0.0.0.0:0", true, nil); err == nil {
		t.Fatal("non-loopback bind accepted")
	}
	tcp, sock, err := bindFrontend(loopback+":0", false, nil)
	if err != nil || sock != nil {
		t.Fatal("tcp-only launch failed")
	}
	tcp.Close()
}

func TestBindFrontendHonorsExactPortWithUDPConflict(t *testing.T) {
	l, occupied, err := bindFrontend(loopback+":0", true, net.ListenPacket)
	if err != nil {
		t.Fatal(err)
	}
	defer occupied.Close()
	address := l.Addr().String()
	l.Close()
	attempts := 0
	tcp, udp, err := bindFrontend(address, true, func(network, actual string) (net.PacketConn, error) {
		attempts++
		if actual != address {
			t.Fatal("silently moved to another port")
		}
		return net.ListenPacket(network, actual)
	})
	if tcp != nil || udp != nil || err == nil || attempts != 1 || err.Error() != "UDP listener unavailable" {
		t.Fatal("fixed port conflict must stop startup")
	}
	check, err := net.Listen("tcp4", address)
	if err != nil {
		t.Fatal("TCP listener retained on conflict")
	}
	check.Close()
}

func TestBindFrontendOccupiedTCPStopsBeforeUDP(t *testing.T) {
	occupied, err := net.Listen("tcp4", loopback+":0")
	if err != nil {
		t.Fatal(err)
	}
	defer occupied.Close()
	l, p, err := bindFrontend(occupied.Addr().String(), true, nil)
	if l != nil || p != nil || err == nil || err.Error() != "TCP listener unavailable" {
		t.Fatal("unexpected startup on reserved port")
	}
}
