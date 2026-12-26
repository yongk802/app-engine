package main

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"os"
	"sync"
	"sync/atomic"

	"github.com/quic-go/quic-go"
	"github.com/quic-go/quic-go/http3"
)

type labDatagrams struct {
	every          uint64
	clientToServer atomic.Uint64
	serverToClient atomic.Uint64
}

// Wrapping PacketConn deliberately uses single datagrams, so one dropped
// read/write represents one datagram rather than a GSO segment batch.
type labUDP struct {
	net.PacketConn
	counts *labDatagrams
}

func (s labUDP) ReadFrom(dst []byte) (int, net.Addr, error) {
	for {
		n, peer, err := s.PacketConn.ReadFrom(dst)
		if err != nil || s.counts.serverToClient.Add(1)%s.counts.every != 0 {
			return n, peer, err
		}
	}
}

func (s labUDP) WriteTo(src []byte, peer net.Addr) (int, error) {
	if s.counts.clientToServer.Add(1)%s.counts.every == 0 {
		return len(src), nil
	}
	return s.PacketConn.WriteTo(src, peer)
}

func (counts *labDatagrams) configure(transport *http3.Transport) func() {
	var lock sync.Mutex
	var closeSockets []func()
	transport.Dial = func(ctx context.Context, address string, tlsConfig *tls.Config, config *quic.Config) (*quic.Conn, error) {
		remote, err := net.ResolveUDPAddr("udp4", address)
		if err != nil || !remote.IP.IsLoopback() {
			return nil, errors.New("the impairment socket requires an IPv4 loopback peer")
		}
		packet, err := net.ListenPacket("udp4", "127.0.0.1:0")
		if err != nil {
			return nil, err
		}
		shim := &quic.Transport{Conn: labUDP{packet, counts}}
		closeSocket := func() { _ = shim.Close(); _ = packet.Close() }
		conn, err := shim.DialEarly(ctx, remote, tlsConfig, config)
		if err != nil {
			closeSocket()
			return nil, err
		}
		lock.Lock()
		closeSockets = append(closeSockets, closeSocket)
		lock.Unlock()
		return conn, nil
	}
	return func() {
		_ = transport.Close()
		for _, closeSocket := range closeSockets {
			closeSocket()
		}
	}
}

func (counts *labDatagrams) report() {
	tx, rx := counts.clientToServer.Load(), counts.serverToClient.Load()
	data, _ := json.Marshal(map[string]uint64{
		"drop_every":                 counts.every,
		"client_to_server_datagrams": tx,
		"server_to_client_datagrams": rx,
		"client_to_server_drops":     tx / counts.every,
		"server_to_client_drops":     rx / counts.every,
	})
	fmt.Fprintf(os.Stderr, "app-engine impairment %s\n", data)
}
