package permissions

import (
	"errors"
	"fmt"
	"path/filepath"
	"regexp"
	"strings"
)

var (
	ErrShellMetaChars   = errors.New("shell metacharacters and command chaining are prohibited")
	ErrCommandDenied    = errors.New("command blocked by security denylist")
	ErrCommandNotAllow  = errors.New("command is not on the authorized allowlist")
	ErrCommandArgDenied = errors.New("command argument blocked by security policy")
)

var dangerousShellMetaRe = regexp.MustCompile(`[;&|` + "`" + `<>\r\n]|\$\(`)

// deniedExecutables blocks destructive system binaries, privilege tools, and shell wrappers
// (no silent shell-interpreter bypasses; tools must invoke typed executables directly).
var deniedExecutables = map[string]bool{
	"format": true, "format.com": true,
	"diskpart": true, "shutdown": true, "reboot": true,
	"mkfs": true, "fdisk": true, "dd": true,
	"vssadmin": true, "bcdedit": true, "wbadmin": true,
	"reg": true, "regedit": true, "sc": true,
	"net": true, "netsh": true, "takeown": true,
	"icacls": true, "cacls": true, "cipher": true,
	"certutil": true, "bitsadmin": true, "wmic": true,
	"mshta": true, "rundll32": true, "regsvr32": true,
	"rm": true, "del": true, "erase": true, "rmdir": true, "rd": true,
	"cmd": true, "cmd.exe": true,
	"sh": true, "bash": true, "zsh": true, "fish": true,
	"powershell": true, "powershell.exe": true, "pwsh": true, "pwsh.exe": true,
	"sudo": true, "su": true, "chown": true, "chmod": true,
}

// allowedExecutables defines the explicit allowlist of authorized developer/inspection binaries.
var allowedExecutables = map[string]bool{
	"go":       true,
	"git":      true,
	"node":     true,
	"npm":      true,
	"npx":      true,
	"python":   true,
	"python3":  true,
	"pytest":   true,
	"tsc":      true,
	"eslint":   true,
	"prettier": true,
	"rg":       true,
	"grep":     true,
	"find":     true,
	"ls":       true,
	"cat":      true,
	"head":     true,
	"tail":     true,
	"echo":     true,
	"pwd":      true,
	"which":    true,
	"where":    true,
	"cargo":    true,
	"rustc":    true,
	"cmake":    true,
	"make":     true,
	"protoc":   true,
}

// ValidateShellCommand enforces strict allowlist/denylist validation on command + args
// without shell interpolation.
func ValidateShellCommand(command string, args []string) (string, []string, error) {
	cmd := strings.TrimSpace(command)
	if cmd == "" {
		return "", nil, errors.New("command must not be empty")
	}
	if dangerousShellMetaRe.MatchString(cmd) {
		return "", nil, fmt.Errorf("%w: %s", ErrShellMetaChars, cmd)
	}
	// Reject whitespace in command itself (must pass args as typed array).
	if strings.ContainsAny(cmd, " \t") {
		return "", nil, errors.New("command must be an executable name only; pass parameters via args")
	}

	base := strings.ToLower(filepath.Base(cmd))
	baseNoExt := strings.TrimSuffix(base, ".exe")
	if deniedExecutables[base] || deniedExecutables[baseNoExt] {
		return "", nil, fmt.Errorf("%w: %s", ErrCommandDenied, base)
	}
	if !allowedExecutables[base] && !allowedExecutables[baseNoExt] {
		return "", nil, fmt.Errorf("%w: %s", ErrCommandNotAllow, base)
	}

	cleanArgs := make([]string, len(args))
	for i, a := range args {
		if strings.ContainsAny(a, "\r\n\x00") {
			return "", nil, fmt.Errorf("%w: control characters in arg", ErrCommandArgDenied)
		}
		// Block git arbitrary code execution flags.
		if baseNoExt == "git" {
			lowerA := strings.ToLower(strings.TrimSpace(a))
			if strings.HasPrefix(lowerA, "--exec=") || lowerA == "--exec" ||
				strings.Contains(lowerA, "core.fsmonitor") ||
				strings.Contains(lowerA, "core.sshcommand") ||
				strings.Contains(lowerA, "uploadpack=") {
				return "", nil, fmt.Errorf("%w: unsafe git flag %q", ErrCommandArgDenied, a)
			}
		}
		cleanArgs[i] = a
	}

	return cmd, cleanArgs, nil
}
