//go:build !linux

package main

import (
	"errors"
	"net"
)

func setCreditSocketLimits(_ *net.Dialer) error {
	return errors.New("credit experiment requires the isolated Linux verifier")
}
