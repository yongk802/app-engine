//go:build !appengine_cellh3

package main

import "crypto/x509"

const enableH3 = false

func openH3(cell, *x509.CertPool) connection { panic("HTTP/3 cells require the diagnostic build") }
