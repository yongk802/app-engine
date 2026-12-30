package main

import (
	"testing"
	"time"

	"github.com/quic-go/quic-go/qlog"
)

func TestOnlyPreRetryInitialAndPeerLimitsCount(t *testing.T) {
	counter := new(counter)
	initial := qlog.PacketSent{Header: qlog.PacketHeader{PacketType: qlog.PacketTypeInitial},
		Raw: qlog.RawInfo{Length: 1280}}
	retry := qlog.PacketReceived{Header: qlog.PacketHeader{PacketType: qlog.PacketTypeRetry},
		Raw: qlog.RawInfo{Length: 136}}
	counter.RecordEvent(initial)
	counter.RecordEvent(retry)
	counter.RecordEvent(initial)
	counter.RecordEvent(qlog.ParametersSet{
		Initiator: qlog.InitiatorRemote, MaxIdleTimeout: 30 * time.Second, InitialMaxStreamsBidi: 16,
		InitialMaxData: 384 << 10, InitialMaxStreamDataBidiLocal: 42, InitialMaxStreamDataBidiRemote: 128 << 10,
	})
	counter.RecordEvent(qlog.ParametersSet{Initiator: qlog.InitiatorLocal, InitialMaxStreamsBidi: 999})
	got := counter.snapshot()
	want := observations{InitialBytes: 1280, RetryBytes: 136, Retries: 1, RemoteSettings: 1,
		IdleMS: 30000, Streams: 16, MaxData: 384 << 10, StreamData: 128 << 10}
	if got != want {
		t.Fatalf("unexpected public counters: %+v", got)
	}
}
