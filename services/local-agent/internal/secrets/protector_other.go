//go:build !windows

package secrets

import (
	"crypto/aes"
	"crypto/cipher"
	"crypto/rand"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
)

type aesFileProtector struct {
	masterKey []byte
}

func newPlatformProtector(dataDir string) (Protector, error) {
	if err := os.MkdirAll(dataDir, 0o700); err != nil {
		return nil, fmt.Errorf("create secret key dir: %w", err)
	}
	keyPath := filepath.Join(dataDir, ".master.key")
	key, err := os.ReadFile(keyPath)
	if errors.Is(err, os.ErrNotExist) {
		key = make([]byte, 32)
		if _, err := io.ReadFull(rand.Reader, key); err != nil {
			return nil, fmt.Errorf("generate master key: %w", err)
		}
		if err := os.WriteFile(keyPath, key, 0o600); err != nil {
			return nil, fmt.Errorf("persist master key: %w", err)
		}
	} else if err != nil {
		return nil, fmt.Errorf("read master key: %w", err)
	}
	if len(key) != 32 {
		return nil, errors.New("corrupted master key length")
	}
	return &aesFileProtector{masterKey: key}, nil
}

func (a *aesFileProtector) Backend() string {
	return "aes256gcm-keyfile"
}

func (a *aesFileProtector) deriveSubkey(entropy []byte) []byte {
	h := sha256.New()
	h.Write(a.masterKey)
	h.Write(entropy)
	return h.Sum(nil)
}

func (a *aesFileProtector) Protect(entropy []byte, plaintext []byte) ([]byte, error) {
	block, err := aes.NewCipher(a.deriveSubkey(entropy))
	if err != nil {
		return nil, err
	}
	gcm, err := cipher.NewGCM(block)
	if err != nil {
		return nil, err
	}
	nonce := make([]byte, gcm.NonceSize())
	if _, err := io.ReadFull(rand.Reader, nonce); err != nil {
		return nil, err
	}
	return gcm.Seal(nonce, nonce, plaintext, entropy), nil
}

func (a *aesFileProtector) Unprotect(entropy []byte, ciphertext []byte) ([]byte, error) {
	block, err := aes.NewCipher(a.deriveSubkey(entropy))
	if err != nil {
		return nil, err
	}
	gcm, err := cipher.NewGCM(block)
	if err != nil {
		return nil, err
	}
	if len(ciphertext) < gcm.NonceSize() {
		return nil, errors.New("ciphertext too short")
	}
	nonce := ciphertext[:gcm.NonceSize()]
	body := ciphertext[gcm.NonceSize():]
	return gcm.Open(nil, nonce, body, entropy)
}
