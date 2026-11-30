package secrets_test

import (
	"bytes"
	"context"
	"testing"

	"github.com/versus-ai/versus/services/local-agent/internal/secrets"
	"github.com/versus-ai/versus/services/local-agent/internal/storage"
)

func TestVaultEdgeCasesAndNamespaceIsolation(t *testing.T) {
	dir := t.TempDir()
	store, err := storage.Open(dir)
	if err != nil {
		t.Fatalf("open store: %v", err)
	}
	defer store.Close()

	vault, err := secrets.NewVault(store, dir)
	if err != nil {
		t.Fatalf("new vault: %v", err)
	}

	ctx := context.Background()

	// Empty key must fail.
	if _, err := vault.Store(ctx, "auth", "   ", []byte("val")); err == nil {
		t.Fatal("expected error for blank key")
	}

	// Empty byte slice value must round-trip cleanly without nil-pointer crash in DPAPI.
	if _, err := vault.Store(ctx, "", "empty_secret", []byte{}); err != nil {
		t.Fatalf("store empty secret: %v", err)
	}
	got, _, found, err := vault.Get(ctx, "default", "empty_secret")
	if err != nil || !found || len(got) != 0 {
		t.Fatalf("empty secret mismatch: found=%v len=%d err=%v", found, len(got), err)
	}

	// Binary payload with NUL bytes round-trips identically.
	bin := []byte{0x00, 0xFF, 0x10, 0x00, 0xDE, 0xAD, 0xBE, 0xEF}
	if _, err := vault.Store(ctx, "nsA", "k1", bin); err != nil {
		t.Fatalf("store binary secret: %v", err)
	}
	gotBin, _, found, err := vault.Get(ctx, "nsA", "k1")
	if err != nil || !found || !bytes.Equal(gotBin, bin) {
		t.Fatalf("binary roundtrip failed: found=%v err=%v", found, err)
	}

	// Namespace isolation: key in nsA must not be visible in nsB.
	_, _, foundB, err := vault.Get(ctx, "nsB", "k1")
	if err != nil || foundB {
		t.Fatalf("expected namespace isolation, got found=%v err=%v", foundB, err)
	}

	// Cross-key ciphertext transplant MUST fail decryption due to per-(namespace,key) entropy binding!
	rawCipher, backend, ok, err := store.GetEncryptedSecret(ctx, "nsA", "k1")
	if err != nil || !ok {
		t.Fatalf("fetch raw cipher: ok=%v err=%v", ok, err)
	}
	if err := store.PutEncryptedSecret(ctx, "nsB", "k1", rawCipher, backend); err != nil {
		t.Fatalf("transplant cipher: %v", err)
	}
	if _, _, _, err := vault.Get(ctx, "nsB", "k1"); err == nil {
		t.Fatal("SECURITY FAILURE: transplanted ciphertext decrypted under wrong namespace/key entropy")
	}
}
