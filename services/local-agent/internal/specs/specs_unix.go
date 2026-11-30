//go:build !windows

package specs

import (
	"bufio"
	"os"
	"strconv"
	"strings"
)

func readMemoryBytes() (total uint64, free uint64) {
	f, err := os.Open("/proc/meminfo")
	if err != nil {
		return 0, 0
	}
	defer f.Close()

	var memFree uint64
	scanner := bufio.NewScanner(f)
	for scanner.Scan() {
		fields := strings.Fields(scanner.Text())
		if len(fields) < 2 {
			continue
		}
		valKB, err := strconv.ParseUint(fields[1], 10, 64)
		if err != nil {
			continue
		}
		switch fields[0] {
		case "MemTotal:":
			total = valKB * 1024
		case "MemAvailable:":
			free = valKB * 1024
		case "MemFree:":
			memFree = valKB * 1024
		}
	}
	if free == 0 {
		free = memFree
	}
	return total, free
}
