import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const repositoryRoot = path.resolve(scriptDir, '../../..');

const targets = {
  win32: { goos: 'windows', binary: 'local-agent.exe' },
  linux: { goos: 'linux', binary: 'local-agent-linux-amd64' }
};

const target = targets[process.platform];
if (!target || process.arch !== 'x64') {
  console.error(
    `Unsupported Local Agent build host: ${process.platform}/${process.arch}. ` +
    'Supported hosts are Windows x64 and Linux x64.'
  );
  process.exit(1);
}

const outputDir = path.join(repositoryRoot, 'bin');
const outputPath = path.join(outputDir, target.binary);
fs.mkdirSync(outputDir, { recursive: true });

const env = {
  ...process.env,
  GOOS: target.goos,
  GOARCH: 'amd64',
  CGO_ENABLED: '0'
};

console.log(`[local-agent-build] Building ${target.goos}/amd64 from repository root.`);
console.log(`[local-agent-build] Output: ${path.relative(repositoryRoot, outputPath)}`);

const result = spawnSync(
  'go',
  ['build', '-trimpath', '-ldflags=-s -w', '-o', outputPath, './services/local-agent/cmd/local-agent'],
  {
    cwd: repositoryRoot,
    env,
    encoding: 'utf8',
    windowsHide: true,
    maxBuffer: 10 * 1024 * 1024
  }
);

if (result.stdout) process.stdout.write(result.stdout);
if (result.stderr) process.stderr.write(result.stderr);

if (result.error) {
  console.error(`[local-agent-build] Could not execute Go toolchain: ${result.error.message}`);
  process.exit(1);
}
if (result.status !== 0) {
  console.error(`[local-agent-build] Go build failed with exit code ${result.status ?? 'unknown'}.`);
  process.exit(result.status ?? 1);
}
if (!fs.existsSync(outputPath) || fs.statSync(outputPath).size === 0) {
  console.error('[local-agent-build] Go reported success but the output binary is missing or empty.');
  process.exit(1);
}

console.log(`[local-agent-build] PASS (${fs.statSync(outputPath).size} bytes).`);
