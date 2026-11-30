package specs

import (
	"os"
	"os/user"
	"runtime"

	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
)

// Collect gathers real host hardware and OS telemetry without shelling out.
func Collect(agentVersion string) *versusv1.SystemSpecsResponse {
	hostname, _ := os.Hostname()
	username := ""
	if cur, err := user.Current(); err == nil && cur != nil {
		username = cur.Username
	}
	totalMem, freeMem := readMemoryBytes()

	return &versusv1.SystemSpecsResponse{
		Os:            runtime.GOOS,
		Arch:          runtime.GOARCH,
		Hostname:      hostname,
		Username:      username,
		CpuCores:      int32(runtime.NumCPU()),
		RamTotalBytes: totalMem,
		RamFreeBytes:  freeMem,
		AgentVersion:  agentVersion,
		Runtime:       "go-native-local-agent",
	}
}
