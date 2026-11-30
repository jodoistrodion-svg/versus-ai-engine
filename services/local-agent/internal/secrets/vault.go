package secrets

import (
	"context"
	"errors"
	"fmt"
	"strings"

	"github.com/versus-ai/versus/services/local-agent/internal/storage"
)

// Protector encrypts and decrypts secret material using OS-native protection.
type Protector interface {
	Backend() string
	Protect(entropy []byte, plaintext []byte) ([]byte, error)
	Unprotect(entropy []byte, ciphertext []byte) ([]byte, error)
}

// Vault combines OS-native cryptographic protection (Windows DPAPI or AES-256-GCM keyfile on Unix)
// with durable local SQLite WAL persistence.
type Vault struct {
	store     *storage.Store
	protector Protector
}

func NewVault(store *storage.Store, dataDir string) (*Vault, error) {
	if store == nil {
		return nil, errors.New("storage store is required")
	}
	p, err := newPlatformProtector(dataDir)
	if err != nil {
		return nil, fmt.Errorf("init secret protector: %w", err)
	}
	return &Vault{
		store:     store,
		protector: p,
	}, nil
}

func (v *Vault) Backend() string {
	return v.protector.Backend()
}

func (v *Vault) Store(ctx context.Context, namespace, key string, value []byte) (string, error) {
	ns, k, err := normalizeKey(namespace, key)
	if err != nil {
		return "", err
	}
	entropy := []byte("versus-ai-secret-v1:" + ns + ":" + k)
	ciphertext, err := v.protector.Protect(entropy, value)
	if err != nil {
		return "", fmt.Errorf("protect secret: %w", err)
	}
	backend := v.protector.Backend()
	if err := v.store.PutEncryptedSecret(ctx, ns, k, ciphertext, backend); err != nil {
		return "", err
	}
	return backend, nil
}

func (v *Vault) Get(ctx context.Context, namespace, key string) ([]byte, string, bool, error) {
	ns, k, err := normalizeKey(namespace, key)
	if err != nil {
		return nil, "", false, err
	}
	ciphertext, backend, found, err := v.store.GetEncryptedSecret(ctx, ns, k)
	if err != nil || !found {
		return nil, backend, found, err
	}
	entropy := []byte("versus-ai-secret-v1:" + ns + ":" + k)
	plaintext, err := v.protector.Unprotect(entropy, ciphertext)
	if err != nil {
		return nil, backend, false, fmt.Errorf("unprotect secret: %w", err)
	}
	return plaintext, backend, true, nil
}

func (v *Vault) Delete(ctx context.Context, namespace, key string) (bool, error) {
	ns, k, err := normalizeKey(namespace, key)
	if err != nil {
		return false, err
	}
	return v.store.DeleteEncryptedSecret(ctx, ns, k)
}

func normalizeKey(namespace, key string) (string, string, error) {
	ns := strings.TrimSpace(namespace)
	k := strings.TrimSpace(key)
	if ns == "" {
		ns = "default"
	}
	if k == "" {
		return "", "", errors.New("secret key must not be empty")
	}
	if len(ns) > 128 || len(k) > 256 {
		return "", "", errors.New("secret namespace/key exceeds maximum length")
	}
	return ns, k, nil
}
