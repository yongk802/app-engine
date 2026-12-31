//go:build !appengine_h3identity || !appengine_staticlease || appengine_readreuse

package main

const h3Identity = false
