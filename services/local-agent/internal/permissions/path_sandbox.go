package permissions

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
)

var (
	ErrEmptyTarget       = errors.New("target path must not be empty")
	ErrPathOutsideRoot   = errors.New("path escapes approved workspace root")
	ErrSymlinkEscape     = errors.New("symlink or junction resolves outside approved workspace root")
	ErrDeleteRootDenied  = errors.New("refusing to delete approved workspace root directory")
)

// ResolveInsideWorkspace canonicalizes both workspaceRoot and rawTarget (resolving symlinks/junctions
// and normalizing `..` segments) and verifies that the resolved path resides strictly within workspaceRoot.
// When rawTarget does not yet exist (e.g., creating a new file or nested subdirectories), the nearest
// existing ancestor is canonicalized via EvalSymlinks and the non-existent suffix is re-joined cleanly.
func ResolveInsideWorkspace(workspaceRoot, rawTarget string) (canonicalRoot string, canonicalTarget string, err error) {
	rootTrim := strings.TrimSpace(workspaceRoot)
	if rootTrim == "" {
		return "", "", errors.New("workspace root must not be empty")
	}
	absRoot, err := filepath.Abs(rootTrim)
	if err != nil {
		return "", "", fmt.Errorf("invalid workspace root: %w", err)
	}
	evalRoot, err := filepath.EvalSymlinks(absRoot)
	if err != nil {
		return "", "", fmt.Errorf("resolve workspace root symlinks: %w", err)
	}
	evalRoot = filepath.Clean(evalRoot)

	targetTrim := strings.TrimSpace(rawTarget)
	if targetTrim == "" {
		return "", "", ErrEmptyTarget
	}

	var candidate string
	if filepath.IsAbs(targetTrim) {
		candidate = filepath.Clean(targetTrim)
	} else {
		candidate = filepath.Clean(filepath.Join(evalRoot, targetTrim))
	}

	// Fast-path check before symlink resolution.
	if !isWithinBase(evalRoot, candidate) {
		return "", "", fmt.Errorf("%w: %s", ErrPathOutsideRoot, rawTarget)
	}

	evalTarget, err := evalSymlinksAllowMissing(candidate)
	if err != nil {
		return "", "", fmt.Errorf("canonicalize target path: %w", err)
	}

	if !isWithinBase(evalRoot, evalTarget) {
		return "", "", fmt.Errorf("%w: %s -> %s", ErrSymlinkEscape, rawTarget, evalTarget)
	}

	return evalRoot, evalTarget, nil
}

func evalSymlinksAllowMissing(target string) (string, error) {
	cleaned := filepath.Clean(target)
	if resolved, err := resolveAllLinks(cleaned); err == nil {
		return filepath.Clean(resolved), nil
	} else if !os.IsNotExist(err) {
		return "", err
	}

	// Walk up until an existing ancestor is found, canonicalize it, then append remaining segments.
	var missingParts []string
	cur := cleaned
	for {
		parent := filepath.Dir(cur)
		if parent == cur {
			return "", fmt.Errorf("no existing ancestor found for %s", target)
		}
		missingParts = append(missingParts, filepath.Base(cur))
		cur = parent
		if resolved, err := resolveAllLinks(cur); err == nil {
			out := filepath.Clean(resolved)
			for i := len(missingParts) - 1; i >= 0; i-- {
				part := missingParts[i]
				if part == ".." {
					return "", ErrPathOutsideRoot
				}
				out = filepath.Join(out, part)
			}
			return filepath.Clean(out), nil
		} else if !os.IsNotExist(err) {
			return "", err
		}
	}
}

// resolveAllLinks walks every path component and resolves both POSIX/Windows symlinks
// and Windows NTFS directory junctions (which filepath.EvalSymlinks alone can miss).
func resolveAllLinks(p string) (string, error) {
	if _, err := os.Lstat(p); err != nil {
		return "", err
	}
	cur := filepath.Clean(p)
	for depth := 0; depth < 32; depth++ {
		vol := filepath.VolumeName(cur)
		rest := strings.TrimPrefix(cur, vol)
		parts := strings.Split(strings.Trim(rest, string(filepath.Separator)), string(filepath.Separator))

		built := vol
		if strings.HasPrefix(rest, string(filepath.Separator)) {
			built += string(filepath.Separator)
		}
		rewrote := false
		for i, part := range parts {
			if part == "" || part == "." {
				continue
			}
			built = filepath.Join(built, part)
			if linkTarget, err := os.Readlink(built); err == nil {
				if !filepath.IsAbs(linkTarget) {
					linkTarget = filepath.Join(filepath.Dir(built), linkTarget)
				}
				remaining := filepath.Join(parts[i+1:]...)
				if remaining != "" {
					cur = filepath.Clean(filepath.Join(linkTarget, remaining))
				} else {
					cur = filepath.Clean(linkTarget)
				}
				rewrote = true
				break
			}
		}
		if !rewrote {
			if evaled, err := filepath.EvalSymlinks(cur); err == nil {
				return filepath.Clean(evaled), nil
			}
			return filepath.Clean(cur), nil
		}
	}
	return "", errors.New("too many levels of symbolic links or junctions")
}

func isWithinBase(baseDir, target string) bool {
	if runtime.GOOS == "windows" {
		baseVol := filepath.VolumeName(baseDir)
		tgtVol := filepath.VolumeName(target)
		if !strings.EqualFold(baseVol, tgtVol) {
			return false
		}
	}
	rel, err := filepath.Rel(baseDir, target)
	if err != nil {
		return false
	}
	if rel == "." {
		return true
	}
	if rel == ".." || strings.HasPrefix(rel, ".."+string(filepath.Separator)) {
		return false
	}
	return true
}
