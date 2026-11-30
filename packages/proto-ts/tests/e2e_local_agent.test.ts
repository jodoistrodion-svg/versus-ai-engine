import assert from 'node:assert/strict';
import { spawn, ChildProcess } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import readline from 'node:readline';
import WebSocket from 'ws';

import {
  AgentProto,
  CommonProto,
  LocalAgentServiceClient,
  grpc,
} from '../src';

interface ReadyPayload {
  event: string;
  grpc_addr: string;
  ws_addr: string;
  ws_url: string;
  token: string;
  pid: number;
}

function callUnary<Req, Res>(
  fn: (req: Req, md: grpc.Metadata, cb: (err: grpc.ServiceError | null, res: Res) => void) => void,
  req: Req,
  md: grpc.Metadata
): Promise<Res> {
  return new Promise((resolve, reject) => {
    fn(req, md, (err, res) => {
      if (err) reject(err);
      else resolve(res);
    });
  });
}

function findRepoRoot(startDir: string): string {
  let cur = startDir;
  for (let i = 0; i < 8; i++) {
    if (fs.existsSync(path.join(cur, 'go.mod'))) {
      return cur;
    }
    const parent = path.dirname(cur);
    if (parent === cur) break;
    cur = parent;
  }
  throw new Error(`Could not locate repo root containing go.mod from ${startDir}`);
}

async function run(): Promise<void> {
  const repoRoot = findRepoRoot(__dirname);
  const binName = process.platform === 'win32' ? 'local-agent.exe' : 'local-agent';
  const binaryPath = path.join(repoRoot, 'bin', binName);
  assert.ok(fs.existsSync(binaryPath), `Compiled Go binary not found at ${binaryPath}`);

  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'versus-ts-e2e-data-'));
  const workspaceDir = fs.mkdtempSync(path.join(os.tmpdir(), 'versus-ts-e2e-ws-'));

  let proc: ChildProcess | null = null;
  let client: LocalAgentServiceClient | null = null;
  let ws: WebSocket | null = null;

  try {
    proc = spawn(
      binaryPath,
      ['--grpc-addr', '127.0.0.1:0', '--ws-addr', '127.0.0.1:0', '--data-dir', dataDir],
      { stdio: ['ignore', 'pipe', 'pipe'] }
    );

    const ready = await new Promise<ReadyPayload>((resolve, reject) => {
      const timeout = setTimeout(() => reject(new Error('Timed out waiting for local-agent ready JSON')), 10000);
      const rl = readline.createInterface({ input: proc!.stdout! });
      let stderrBuf = '';
      proc!.stderr!.on('data', (d) => {
        stderrBuf += d.toString();
      });
      proc!.once('exit', (code) => {
        clearTimeout(timeout);
        reject(new Error(`local-agent exited prematurely (${code}): ${stderrBuf}`));
      });
      rl.on('line', (line) => {
        try {
          const parsed = JSON.parse(line) as ReadyPayload;
          if (parsed.event === 'ready') {
            clearTimeout(timeout);
            rl.close();
            resolve(parsed);
          }
        } catch {
          // ignore non-JSON log lines
        }
      });
    });

    assert.ok(ready.grpc_addr.startsWith('127.0.0.1:'), `unexpected grpc_addr: ${ready.grpc_addr}`);
    assert.ok(ready.token.length >= 32, 'expected >= 32-char session token');

    client = new LocalAgentServiceClient(ready.grpc_addr, grpc.credentials.createInsecure());
    const emptyMd = new grpc.Metadata();
    const authMd = new grpc.Metadata();
    authMd.set('authorization', `Bearer ${ready.token}`);

    // 1. Public Health RPC succeeds and confirms SQLite WAL + Windows DPAPI
    const health = await callUnary<CommonProto.HealthRequest, CommonProto.HealthResponse>(
      (r, m, cb) => client!.health(r, m, cb),
      {},
      emptyMd
    );
    assert.equal(health.status, 'healthy');
    assert.equal(health.metadata['sqlite_journal_mode'], 'wal');
    if (process.platform === 'win32') {
      assert.equal(health.metadata['secrets_backend'], 'windows-dpapi');
    }

    // 2. Protected RPC without token rejects with UNAUTHENTICATED
    await assert.rejects(
      callUnary<AgentProto.GetSystemSpecsRequest, AgentProto.SystemSpecsResponse>(
        (r, m, cb) => client!.getSystemSpecs(r, m, cb),
        {},
        emptyMd
      ),
      (err: grpc.ServiceError) => err.code === grpc.status.UNAUTHENTICATED
    );

    // 3. Authenticated GetSystemSpecs returns real host metrics
    const specs = await callUnary<AgentProto.GetSystemSpecsRequest, AgentProto.SystemSpecsResponse>(
      (r, m, cb) => client!.getSystemSpecs(r, m, cb),
      {},
      authMd
    );
    assert.ok(specs.cpuCores > 0, 'cpuCores must be > 0');
    assert.ok(specs.ramTotalBytes > 0, 'ramTotalBytes must be > 0');
    assert.equal(specs.runtime, 'go-native-local-agent');

    // 4. Open authenticated WebSocket and wait for live workspace.registered event triggered via TS gRPC!
    ws = new WebSocket(ready.ws_url, {
      headers: { Authorization: `Bearer ${ready.token}` },
    });

    const receivedFrames: Array<Record<string, unknown>> = [];
    await new Promise<void>((resolve, reject) => {
      ws!.once('error', reject);
      ws!.on('message', (raw) => {
        const parsed = JSON.parse(raw.toString()) as Record<string, unknown>;
        receivedFrames.push(parsed);
        if (parsed.type === 'connected') resolve();
      });
    });

    const wsEventPromise = new Promise<Record<string, unknown>>((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error('Timed out waiting for WS workspace.registered event')), 5000);
      ws!.on('message', (raw) => {
        const parsed = JSON.parse(raw.toString()) as Record<string, unknown>;
        if (parsed.topic === 'workspace.registered') {
          clearTimeout(timer);
          resolve(parsed);
        }
      });
    });

    const workspace = await callUnary<AgentProto.RegisterWorkspaceRequest, CommonProto.Workspace>(
      (r, m, cb) => client!.registerWorkspace(r, m, cb),
      { name: 'ts-e2e-workspace', rootPath: workspaceDir, ragEnabled: true },
      authMd
    );
    assert.ok(workspace.id.length > 0);
    assert.equal(workspace.name, 'ts-e2e-workspace');

    const wsEvt = await wsEventPromise;
    assert.equal(wsEvt.topic, 'workspace.registered');

    // 5. OS Keychain / DPAPI secret roundtrip over TS gRPC <-> Go binary
    const secretPayload = Buffer.from('ts-grpc-oauth-refresh-token-value', 'utf8');
    const storeRes = await callUnary<AgentProto.StoreSecretRequest, AgentProto.StoreSecretResponse>(
      (r, m, cb) => client!.storeSecret(r, m, cb),
      { namespace: 'oauth', key: 'google_refresh', value: secretPayload },
      authMd
    );
    assert.equal(storeRes.stored, true);

    const getRes = await callUnary<AgentProto.GetSecretRequest, AgentProto.GetSecretResponse>(
      (r, m, cb) => client!.getSecret(r, m, cb),
      { namespace: 'oauth', key: 'google_refresh' },
      authMd
    );
    assert.equal(getRes.found, true);
    assert.equal(Buffer.from(getRes.value).toString('utf8'), 'ts-grpc-oauth-refresh-token-value');

    console.log(
      `PASS: TS @grpc/grpc-js + ws <-> compiled ${binName} (grpc=${ready.grpc_addr}, backend=${storeRes.backend}, cores=${specs.cpuCores})`
    );
  } finally {
    if (ws && ws.readyState === WebSocket.OPEN) ws.close();
    if (client) client.close();
    if (proc && proc.exitCode === null) {
      const exited = new Promise<void>((resolve) => {
        proc!.once('exit', () => resolve());
        setTimeout(() => resolve(), 3000);
      });
      proc.kill();
      await exited;
    }
    fs.rmSync(dataDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
    fs.rmSync(workspaceDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
  }
}

run().catch((err) => {
  console.error('E2E FAILED:', err);
  process.exit(1);
});
