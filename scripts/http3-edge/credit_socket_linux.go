//go:build linux

package main

import (
	"net"
	"syscall"

	"golang.org/x/sys/unix"
)

func setCreditSocketLimits(dialer *net.Dialer) error {
	dialer.Control = func(_, _ string, raw syscall.RawConn) error {
		var failure error
		err := raw.Control(func(fd uintptr) {
			for _, opt := range [][3]int{
				{unix.SOL_SOCKET, unix.SO_SNDBUF, creditQuantum},
				{unix.SOL_SOCKET, unix.SO_RCVBUF, creditQuantum},
				{unix.IPPROTO_TCP, unix.TCP_NOTSENT_LOWAT, creditQuantum / 2},
			} {
				if failure = unix.SetsockoptInt(int(fd), opt[0], opt[1], opt[2]); failure != nil {
					return
				}
			}
		})
		if err != nil {
			return err
		}
		return failure
	}
	return nil
}
