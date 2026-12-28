package tail

import (
	"errors"
	"io"
	"sync"
)

// The C interface names nodes, listeners and connections by number; a number is never reused.
var (
	held    sync.Mutex
	handles = map[int64]io.Closer{}
	last    int64
)

// Hold keeps thing and returns its number.
func Hold(thing io.Closer) int64 {
	held.Lock()
	defer held.Unlock()
	last++
	handles[last] = thing
	return last
}

// Held is what number names, when it is a T.
func Held[T any](number int64) (T, error) {
	held.Lock()
	defer held.Unlock()
	thing, ok := handles[number].(T)
	if !ok {
		var none T
		return none, errors.New("no such open handle")
	}
	return thing, nil
}

// Release closes what number names and forgets it; a call waiting on it ends.
func Release(number int64) error {
	held.Lock()
	thing, ok := handles[number]
	delete(handles, number)
	held.Unlock()
	if !ok {
		return errors.New("no such open handle")
	}
	return thing.Close()
}
