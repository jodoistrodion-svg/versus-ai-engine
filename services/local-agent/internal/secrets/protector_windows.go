//go:build windows

package secrets

import (
	"fmt"
	"unsafe"

	"golang.org/x/sys/windows"
)

type dpapiProtector struct{}

func newPlatformProtector(_ string) (Protector, error) {
	return &dpapiProtector{}, nil
}

func (d *dpapiProtector) Backend() string {
	return "windows-dpapi"
}

func (d *dpapiProtector) Protect(entropy []byte, plaintext []byte) ([]byte, error) {
	inBlob := bytesToBlob(plaintext)
	entropyBlob := bytesToBlob(entropy)
	var outBlob windows.DataBlob

	desc, err := windows.UTF16PtrFromString("Versus AI Local Secret")
	if err != nil {
		return nil, err
	}

	if err := windows.CryptProtectData(
		inBlob,
		desc,
		entropyBlob,
		0,
		nil,
		windows.CRYPTPROTECT_UI_FORBIDDEN,
		&outBlob,
	); err != nil {
		return nil, fmt.Errorf("CryptProtectData: %w", err)
	}
	defer windows.LocalFree(windows.Handle(unsafe.Pointer(outBlob.Data)))

	if outBlob.Size == 0 || outBlob.Data == nil {
		return []byte{}, nil
	}
	out := make([]byte, outBlob.Size)
	copy(out, unsafe.Slice(outBlob.Data, outBlob.Size))
	return out, nil
}

func (d *dpapiProtector) Unprotect(entropy []byte, ciphertext []byte) ([]byte, error) {
	inBlob := bytesToBlob(ciphertext)
	entropyBlob := bytesToBlob(entropy)
	var outBlob windows.DataBlob

	if err := windows.CryptUnprotectData(
		inBlob,
		nil,
		entropyBlob,
		0,
		nil,
		windows.CRYPTPROTECT_UI_FORBIDDEN,
		&outBlob,
	); err != nil {
		return nil, fmt.Errorf("CryptUnprotectData: %w", err)
	}
	defer windows.LocalFree(windows.Handle(unsafe.Pointer(outBlob.Data)))

	if outBlob.Size == 0 || outBlob.Data == nil {
		return []byte{}, nil
	}
	out := make([]byte, outBlob.Size)
	copy(out, unsafe.Slice(outBlob.Data, outBlob.Size))
	return out, nil
}

func bytesToBlob(b []byte) *windows.DataBlob {
	if len(b) == 0 {
		var dummy byte
		return &windows.DataBlob{
			Size: 0,
			Data: &dummy,
		}
	}
	return &windows.DataBlob{
		Size: uint32(len(b)),
		Data: &b[0],
	}
}
