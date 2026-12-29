// The C interface of Poolhouse's Tailscale node, built with -buildmode=c-shared and loaded into the pool node.
//
// A function that fails returns -1 (or NULL) and, when `error` is not NULL, sets *error to the reason. Every string returned
// belongs to the caller, who frees it with ph_tail_free.
package main

// #include <stdlib.h>
import "C"

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"os"
	"time"
	"unsafe"

	"poolhouse.local/tail/tail"
)

const (
	failed   = -1
	timedOut = -2
)

func main() {}

func report(into **C.char, err error) {
	if into != nil {
		*into = C.CString(err.Error())
	}
}

func text(into **C.char, value any, err error) *C.char {
	if err == nil {
		var out []byte
		if out, err = json.Marshal(value); err == nil {
			return C.CString(string(out))
		}
	}
	report(into, err)
	return nil
}

func number(into **C.char, thing io.Closer, err error) C.longlong {
	if err != nil {
		report(into, err)
		return failed
	}
	return C.longlong(tail.Hold(thing))
}

func done(into **C.char, err error) C.int {
	if err != nil {
		report(into, err)
		return failed
	}
	return 0
}

func within(milliseconds C.int) (context.Context, context.CancelFunc) {
	return context.WithTimeout(context.Background(), time.Duration(milliseconds)*time.Millisecond)
}

//export ph_tail_start
func ph_tail_start(dir, device, control, authKey *C.char, failure **C.char) C.longlong {
	node, err := tail.Start(C.GoString(dir), C.GoString(device), C.GoString(control), C.GoString(authKey))
	return number(failure, node, err)
}

//export ph_tail_status
func ph_tail_status(node C.longlong, failure **C.char) *C.char {
	n, err := tail.Held[*tail.Node](int64(node))
	if err != nil {
		return text(failure, nil, err)
	}
	ctx, cancel := within(10_000)
	defer cancel()
	status, err := n.Status(ctx)
	return text(failure, status, err)
}

//export ph_tail_sign_in
func ph_tail_sign_in(node C.longlong, milliseconds C.int, failure **C.char) *C.char {
	n, err := tail.Held[*tail.Node](int64(node))
	if err != nil {
		return text(failure, nil, err)
	}
	ctx, cancel := within(milliseconds)
	defer cancel()
	status, err := n.SignIn(ctx)
	return text(failure, status, err)
}

//export ph_tail_sign_out
func ph_tail_sign_out(node C.longlong, failure **C.char) C.int {
	n, err := tail.Held[*tail.Node](int64(node))
	if err != nil {
		return done(failure, err)
	}
	ctx, cancel := within(20_000)
	defer cancel()
	return done(failure, n.SignOut(ctx))
}

//export ph_tail_listen
func ph_tail_listen(node C.longlong, port C.int, failure **C.char) C.longlong {
	n, err := tail.Held[*tail.Node](int64(node))
	if err != nil {
		return number(failure, nil, err)
	}
	listener, err := n.Listen(int(port))
	return number(failure, listener, err)
}

// ph_tail_accept waits for the next connection; closing the listener ends the wait.
//
//export ph_tail_accept
func ph_tail_accept(listener C.longlong, failure **C.char) C.longlong {
	l, err := tail.Held[net.Listener](int64(listener))
	if err != nil {
		return number(failure, nil, err)
	}
	conn, err := l.Accept()
	return number(failure, conn, err)
}

//export ph_tail_dial
func ph_tail_dial(node C.longlong, address *C.char, milliseconds C.int, failure **C.char) C.longlong {
	n, err := tail.Held[*tail.Node](int64(node))
	if err != nil {
		return number(failure, nil, err)
	}
	ctx, cancel := within(milliseconds)
	defer cancel()
	conn, err := n.Dial(ctx, C.GoString(address))
	return number(failure, conn, err)
}

//export ph_tail_caller
func ph_tail_caller(node, connection C.longlong, failure **C.char) *C.char {
	n, err := tail.Held[*tail.Node](int64(node))
	if err != nil {
		return text(failure, nil, err)
	}
	conn, err := tail.Held[net.Conn](int64(connection))
	if err != nil {
		return text(failure, nil, err)
	}
	ctx, cancel := within(10_000)
	defer cancel()
	caller, err := n.Caller(ctx, conn)
	return text(failure, caller, err)
}

// ph_tail_read returns the bytes read, 0 at the end of the stream, -2 when the deadline passed.
//
//export ph_tail_read
func ph_tail_read(connection C.longlong, buffer unsafe.Pointer, length C.int, failure **C.char) C.int {
	conn, err := tail.Held[net.Conn](int64(connection))
	if err != nil || length <= 0 {
		return done(failure, errors.Join(err, errors.New("nothing can be read")))
	}
	n, err := conn.Read(unsafe.Slice((*byte)(buffer), int(length)))
	if n > 0 || errors.Is(err, io.EOF) {
		return C.int(n)
	}
	return ended(failure, err)
}

// ph_tail_write returns the bytes written, all of them unless it fails; -2 when the deadline passed.
//
//export ph_tail_write
func ph_tail_write(connection C.longlong, buffer unsafe.Pointer, length C.int, failure **C.char) C.int {
	conn, err := tail.Held[net.Conn](int64(connection))
	if err != nil || length < 0 {
		return done(failure, errors.Join(err, errors.New("nothing can be written")))
	}
	n, err := conn.Write(unsafe.Slice((*byte)(buffer), int(length)))
	if err != nil {
		return ended(failure, err)
	}
	return C.int(n)
}

func ended(into **C.char, err error) C.int {
	if err == nil {
		return 0
	}
	report(into, err)
	var waited net.Error
	if errors.Is(err, os.ErrDeadlineExceeded) || errors.As(err, &waited) && waited.Timeout() {
		return timedOut
	}
	return failed
}

// ph_tail_deadline sets how long from now a read and a write may take, in milliseconds; 0 is no limit.
//
//export ph_tail_deadline
func ph_tail_deadline(connection C.longlong, read, write C.int, failure **C.char) C.int {
	conn, err := tail.Held[net.Conn](int64(connection))
	if err != nil {
		return done(failure, err)
	}
	from := func(milliseconds C.int) time.Time {
		if milliseconds <= 0 {
			return time.Time{}
		}
		return time.Now().Add(time.Duration(milliseconds) * time.Millisecond)
	}
	return done(failure, errors.Join(conn.SetReadDeadline(from(read)), conn.SetWriteDeadline(from(write))))
}

// ph_tail_close closes a node, a listener or a connection.
//
//export ph_tail_close
func ph_tail_close(handle C.longlong, failure **C.char) C.int {
	return done(failure, tail.Release(int64(handle)))
}

//export ph_tail_set_interfaces
func ph_tail_set_interfaces(given *C.char, failure **C.char) C.int {
	return done(failure, tail.SetInterfaces([]byte(C.GoString(given))))
}

//export ph_tail_interfaces
func ph_tail_interfaces(failure **C.char) *C.char {
	out, err := tail.Interfaces()
	if err != nil {
		report(failure, err)
		return nil
	}
	return C.CString(string(out))
}

//export ph_tail_free
func ph_tail_free(owned *C.char) { C.free(unsafe.Pointer(owned)) }
