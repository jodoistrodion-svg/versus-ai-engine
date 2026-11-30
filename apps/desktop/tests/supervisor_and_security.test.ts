import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import { execFileSync, spawn } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import readline from 'node:readline';

import { LocalAgentSupervisor } from '../src/main/agentSupervisor';
import { CloudGatewayBridge } from '../src/main/gatewayClient';

function isPidAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

async function waitForPidExit(pid: number, timeoutMs: number): Promise<boolean> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (!isPidAlive(pid)) return true;
    await new Promise((r) => setTimeout(r, 100));
  }
  return !isPidAlive(pid);
}

function getFreePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.listen(0, '127.0.0.1', () => {
      const addr = srv.address();
      if (!addr || typeof addr === 'string') {
        srv.close();
        reject(new Error('failed to allocate free port'));
        return;
      }
      const port = addr.port;
      srv.close(() => resolve(port));
    });
  });
}

async function run(): Promise<void> {
  const desktopRoot = path.resolve(__dirname, '../..');
  const repoRoot = path.resolve(desktopRoot, '../..');
  const agentBin = path.join(repoRoot, 'bin', process.platform === 'win32' ? 'local-agent.exe' : 'local-agent-linux-amd64');
  const gatewayBin = path.join(repoRoot, 'bin', process.platform === 'win32' ? 'cloud-gateway.exe' : 'cloud-gateway-linux-amd64');

  assert.ok(fs.existsSync(agentBin), `Missing compiled local-agent binary at ${agentBin}`);
  assert.ok(fs.existsSync(gatewayBin), `Missing compiled cloud-gateway binary at ${gatewayBin}`);

  // 1. Static Electron security & sandbox verification
  const mainSrc = fs.readFileSync(path.join(desktopRoot, 'src/main/index.ts'), 'utf8');
  assert.ok(/contextIsolation:\s*true/.test(mainSrc), 'Main must enforce contextIsolation: true');
  assert.ok(/nodeIntegration:\s*false/.test(mainSrc), 'Main must enforce nodeIntegration: false');
  assert.ok(/sandbox:\s*true/.test(mainSrc), 'Main must enforce sandbox: true');

  const preloadSrc = fs.readFileSync(path.join(desktopRoot, 'src/preload/index.ts'), 'utf8');
  assert.ok(!/exposeInMainWorld\([^,]+,\s*ipcRenderer/.test(preloadSrc), 'Preload must never expose raw ipcRenderer');

  const rendererHtml = fs.readFileSync(path.join(desktopRoot, 'src/renderer/index.html'), 'utf8');
  assert.ok(rendererHtml.includes("connect-src 'none'"), 'Renderer CSP must enforce connect-src none (IPC only)');

  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'versus-phase2-sup-'));
  const wsDir = fs.mkdtempSync(path.join(os.tmpdir(), 'versus-phase2-ws-'));

  // Boot live Python federation bridge (handles real /v1/embeddings and /v1/chat/completions)
  const fedPort = await getFreePort();
  const fedProc = spawn(
    'python',
    ['-m', 'uvicorn', 'versus_ai_engine.server:app', '--host', '127.0.0.1', '--port', String(fedPort), '--log-level', 'warning'],
    { cwd: repoRoot, stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true }
  );
  const waitFederationReady = async (): Promise<void> => {
    const deadline = Date.now() + 25000;
    while (Date.now() < deadline) {
      try {
        const res = await fetch(`http://127.0.0.1:${fedPort}/health`);
        if (res.ok) return;
      } catch {
        // retry
      }
      await new Promise((r) => setTimeout(r, 250));
    }
    throw new Error(`Timed out waiting for Python federation at 127.0.0.1:${fedPort}`);
  };
  await waitFederationReady();

  const prevEmbUrl = process.env.VERSUS_EMBEDDINGS_URL;
  process.env.VERSUS_EMBEDDINGS_URL = `http://127.0.0.1:${fedPort}/v1/embeddings`;

  // Boot local JS-rendered HTTP fixture server for Phase 5 Headless Browser E2E
  const browserTestSrv = http.createServer((_req, res) => {
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
    res.end(`<!doctype html><html><head><title>Versus Phase 5 Electron E2E</title></head><body><div id="out">pending</div><script>document.getElementById('out').textContent='ELECTRON_PHASE5_DOM_8821';</script></body></html>`);
  });
  await new Promise<void>((resolve) => browserTestSrv.listen(0, '127.0.0.1', () => resolve()));
  const bAddr = browserTestSrv.address();
  if (!bAddr || typeof bAddr === 'string') throw new Error('failed to bind phase5 browser test server');
  const browserTestUrl = `http://127.0.0.1:${bAddr.port}/`;
  const prevAllowLoopback = process.env.VERSUS_BROWSER_ALLOW_LOOPBACK_ORIGINS;
  process.env.VERSUS_BROWSER_ALLOW_LOOPBACK_ORIGINS = `http://127.0.0.1:${bAddr.port}`;

  const supervisor = new LocalAgentSupervisor({ binaryPath: agentBin, dataDir });

  try {
    // 2. Start supervisor & assert token NOT in spawn args or OS process CommandLine
    await supervisor.start();
    const pid = supervisor.getChildPid();
    assert.ok(pid && pid > 0, 'Expected live local-agent PID');

    const args = supervisor.getSpawnArgs();
    assert.ok(args.includes('--token-stdin'), 'Supervisor must pass --token-stdin');
    assert.ok(!args.some((a) => a.startsWith('--token=')), 'CLI args must NEVER contain --token=...');
    assert.ok(!args.includes('--token'), 'CLI args must NEVER include --token');

    if (process.platform === 'win32') {
      const cmdLine = execFileSync(
        'powershell.exe',
        ['-NoProfile', '-Command', `(Get-CimInstance Win32_Process -Filter "ProcessId=${pid}").CommandLine`],
        { encoding: 'utf8', windowsHide: true }
      ).trim();
      assert.ok(cmdLine.includes('--token-stdin'), `Expected --token-stdin in Win32 CommandLine, got: ${cmdLine}`);
      assert.ok(!cmdLine.includes('--token '), 'Win32 CommandLine leaked --token flag');
    }

    // 3. Real gRPC + WebSocket event roundtrip
    const wsEventPromise = new Promise<string>((resolve, reject) => {
      const t = setTimeout(() => reject(new Error('Timed out waiting for agentEvent workspace.registered')), 5000);
      supervisor.on('agentEvent', (evt) => {
        if (evt.topic === 'workspace.registered') {
          clearTimeout(t);
          resolve(evt.topic);
        }
      });
    });

    const health = await supervisor.health();
    assert.equal(health.status, 'healthy');
    assert.equal(health.metadata.sqlite_journal_mode, 'wal');

    const specs = await supervisor.getSystemSpecs();
    assert.ok(specs.cpuCores > 0);

    const wsCreated = await supervisor.registerWorkspace('phase2-int', wsDir, true);
    assert.ok(wsCreated.id);
    const topic = await wsEventPromise;
    assert.equal(topic, 'workspace.registered');

    const rag = await supervisor.getRagStatus(wsCreated.id);
    assert.equal(rag.available, true);
    assert.equal(rag.state, 'IDLE');

    // Phase 4 E2E: write Go + TS files, index via live gRPC stream + semantic embeddings, query Hybrid RRF
    fs.writeFileSync(
      path.join(wsDir, 'constants.go'),
      `package config\n\n// GetPhase4Token exposes the sentinel constant.\nconst VERSUS_PHASE4_MAGIC_CONST = "OMEGA_7749"\n`,
      'utf8'
    );
    fs.writeFileSync(
      path.join(wsDir, 'session.ts'),
      `export function describeWorkspaceSentinel(): string {\n  return 'OMEGA_7749 sentinel identifier for RAG retrieval';\n}\n`,
      'utf8'
    );

    const ragProgressStates: string[] = [];
    const postIndexStatus = await supervisor.indexWorkspace(wsCreated.id, true, (ev) => {
      ragProgressStates.push(ev.state);
    });
    assert.equal(postIndexStatus.state, 'READY');
    assert.ok(postIndexStatus.indexedFiles >= 2, `Expected >=2 indexedFiles, got ${postIndexStatus.indexedFiles}`);
    assert.ok(postIndexStatus.indexedChunks >= 2, `Expected >=2 indexedChunks, got ${postIndexStatus.indexedChunks}`);
    assert.equal(postIndexStatus.watcherActive, true, 'Expected background watcherActive: true');
    assert.ok(ragProgressStates.includes('READY'), `Expected READY in progress states, got ${ragProgressStates}`);

    const ragQueryRes = await supervisor.queryRag(wsCreated.id, 'VERSUS_PHASE4_MAGIC_CONST OMEGA_7749', 5);
    assert.equal(ragQueryRes.available, true);
    assert.ok(ragQueryRes.chunks.length >= 1, 'Expected at least 1 hybrid RAG chunk');
    assert.ok(ragQueryRes.chunks[0].score > 0, 'Expected positive RRF score');
    assert.ok(ragQueryRes.chunks[0].bm25Score > 0, 'Expected positive BM25 score');
    assert.ok(ragQueryRes.chunks[0].vectorScore > 0, 'Expected positive semantic vector cosine score');
    assert.ok(
      ragQueryRes.chunks.some((c) => c.content.includes('OMEGA_7749')),
      'Expected retrieved chunk to contain OMEGA_7749'
    );

    // DPAPI secret roundtrip through supervisor
    const storeRes = await supervisor.storeSecret('phase2', 'test_key', 'dpapi-secret-xyz');
    assert.equal(storeRes.stored, true);
    const hasRes = await supervisor.hasSecret('phase2', 'test_key');
    assert.equal(hasRes.found, true);
    const delRes = await supervisor.deleteSecret('phase2', 'test_key');
    assert.equal(delRes.deleted, true);

    // 3b. Phase 3 Sandboxed Tool Execution + WS Permission Prompt + SQLite WAL Audit Log
    const permHandled = new Promise<void>((resolve, reject) => {
      const t = setTimeout(() => reject(new Error('Timed out waiting for permissionPrompt')), 5000);
      supervisor.once('permissionPrompt', async (prompt) => {
        try {
          clearTimeout(t);
          const decRes = await supervisor.submitPermissionDecision(prompt.permissionRequestId, 'ALLOW_ONCE', 'e2e-approve');
          assert.equal(decRes.accepted, true);
          resolve();
        } catch (err) {
          reject(err);
        }
      });
    });

    const writeEvts = await supervisor.executeTool({
      workspaceId: wsCreated.id,
      sessionId: 'phase3-e2e',
      toolKind: 'FS_WRITE',
      target: 'sandbox/demo.txt',
      fileContent: 'phase3-verified-content'
    });
    await permHandled;
    assert.equal(writeEvts[writeEvts.length - 1].status, 'COMPLETED');

    const readEvts = await supervisor.executeTool({
      workspaceId: wsCreated.id,
      sessionId: 'phase3-e2e',
      toolKind: 'FS_READ',
      target: 'sandbox/demo.txt'
    });
    assert.equal(readEvts[readEvts.length - 1].status, 'COMPLETED');
    assert.ok(readEvts.some((e) => e.stdoutChunk.includes('phase3-verified-content')));

    // Traversal & disallowed command must be rejected and audited
    await assert.rejects(
      supervisor.executeTool({
        workspaceId: wsCreated.id,
        sessionId: 'phase3-e2e',
        toolKind: 'FS_READ',
        target: '../outside.txt'
      })
    );
    await assert.rejects(
      supervisor.executeTool({
        workspaceId: wsCreated.id,
        sessionId: 'phase3-e2e',
        toolKind: 'SHELL_EXEC',
        command: 'cmd',
        args: ['/c', 'dir']
      })
    );

    const audits = await supervisor.listAuditEvents(wsCreated.id, 'phase3-e2e', 20, 0);
    assert.ok(audits.length >= 4, `Expected >= 4 persisted audit events, got ${audits.length}`);
    assert.ok(audits.some((a) => a.outcome === 'DENIED_POLICY'), 'Expected DENIED_POLICY audit record');
    assert.ok(audits.some((a) => a.outcome === 'COMPLETED'), 'Expected COMPLETED audit record');

    // 3c. Phase 5 Headless Browser SSRF Blocking + Permission-Approved JS Render & Screenshot
    await assert.rejects(
      supervisor.runBrowserAction({
        sessionId: 'phase5-e2e',
        workspaceId: wsCreated.id,
        action: 'navigate',
        url: 'http://169.254.169.254/latest/meta-data/',
        timeoutSeconds: 10
      })
    );

    const browserPermHandled = new Promise<void>((resolve, reject) => {
      const t = setTimeout(() => reject(new Error('Timed out waiting for Phase 5 browser permissionPrompt')), 5000);
      supervisor.once('permissionPrompt', async (prompt) => {
        try {
          clearTimeout(t);
          const decRes = await supervisor.submitPermissionDecision(prompt.permissionRequestId, 'ALLOW_ONCE', 'phase5-e2e-approve');
          assert.equal(decRes.accepted, true);
          resolve();
        } catch (err) {
          reject(err);
        }
      });
    });

    const browserRes = await supervisor.runBrowserAction({
      sessionId: 'phase5-e2e',
      workspaceId: wsCreated.id,
      action: 'screenshot',
      url: browserTestUrl,
      timeoutSeconds: 20
    });
    await browserPermHandled;
    assert.ok(
      browserRes.textContent.includes('ELECTRON_PHASE5_DOM_8821'),
      `Expected JS-rendered ELECTRON_PHASE5_DOM_8821, got: ${browserRes.textContent}`
    );
    const ssBuf = Buffer.from(browserRes.screenshotPngBase64, 'base64');
    assert.ok(
      ssBuf.subarray(0, 8).equals(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a])) && ssBuf.length > 500,
      `Expected valid PNG screenshot bytes, got len=${ssBuf.length}`
    );

    const browserAudits = await supervisor.listAuditEvents(wsCreated.id, 'phase5-e2e', 20, 0);
    assert.ok(browserAudits.some((a) => a.outcome === 'DENIED_POLICY'), 'Expected DENIED_POLICY browser SSRF audit');
    assert.ok(browserAudits.some((a) => a.outcome === 'COMPLETED'), 'Expected COMPLETED browser audit');

    // 4. CloudGatewayBridge E2E: Local RSA-2048 OIDC/JWKS + PKCE + EdDSA JWT lockdown + DPAPI token Vault + PostgreSQL sync + RAG Chat + WebSearch
    const oidcClientId = 'desktop-e2e-google-client';
    const { publicKey: rsaPub, privateKey: rsaPriv } = crypto.generateKeyPairSync('rsa', { modulusLength: 2048 });
    const rsaJwk = rsaPub.export({ format: 'jwk' }) as Record<string, unknown>;
    rsaJwk.kid = 'node-oidc-kid-1';
    rsaJwk.alg = 'RS256';
    rsaJwk.use = 'sig';

    const pkceVerifier = crypto.randomBytes(32).toString('base64url');
    const pkceChallenge = crypto.createHash('sha256').update(pkceVerifier).digest('base64url');
    const oidcSrv = http.createServer((req, res) => {
      if (req.url === '/jwks') {
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ keys: [rsaJwk] }));
        return;
      }
      if (req.url === '/token' && req.method === 'POST') {
        let raw = '';
        req.on('data', (c) => {
          raw += c.toString();
        });
        req.on('end', () => {
          const form = new URLSearchParams(raw);
          const gotVerifier = form.get('code_verifier') || '';
          const gotChallenge = crypto.createHash('sha256').update(gotVerifier).digest('base64url');
          if (form.get('client_id') !== oidcClientId || gotChallenge !== pkceChallenge) {
            res.writeHead(400, { 'Content-Type': 'application/json' });
            res.end(JSON.stringify({ error: 'invalid_grant' }));
            return;
          }
          const now = Math.floor(Date.now() / 1000);
          const hdrB = Buffer.from(JSON.stringify({ alg: 'RS256', typ: 'JWT', kid: 'node-oidc-kid-1' })).toString('base64url');
          const payB = Buffer.from(
            JSON.stringify({
              iss: 'https://accounts.google.com',
              aud: oidcClientId,
              sub: 'desktop-e2e-google-sub-1',
              email: 'desktop.e2e@example.com',
              email_verified: true,
              name: 'Desktop E2E',
              iat: now,
              nbf: now,
              exp: now + 300
            })
          ).toString('base64url');
          const sigB = crypto.createSign('RSA-SHA256').update(`${hdrB}.${payB}`).sign(rsaPriv).toString('base64url');
          res.writeHead(200, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ id_token: `${hdrB}.${payB}.${sigB}`, token_type: 'Bearer', expires_in: 300 }));
        });
        return;
      }
      res.writeHead(404);
      res.end();
    });
    await new Promise<void>((resolve) => oidcSrv.listen(0, '127.0.0.1', () => resolve()));
    const oidcAddr = oidcSrv.address();
    if (!oidcAddr || typeof oidcAddr === 'string') throw new Error('failed to bind OIDC test server');
    const oidcBase = `http://127.0.0.1:${oidcAddr.port}`;

    const gwGrpcPort = await getFreePort();
    const gwHttpPort = await getFreePort();
    const pgDsn = (process.env.VERSUS_TEST_POSTGRES_DSN || 'postgres://postgres@127.0.0.1:5432/versus_cloud?sslmode=disable').trim();
    const gwProc = spawn(
      gatewayBin,
      [
        '--grpc-addr',
        `127.0.0.1:${gwGrpcPort}`,
        '--http-addr',
        `127.0.0.1:${gwHttpPort}`,
        '--federation-url',
        `http://127.0.0.1:${fedPort}`,
        '--postgres-dsn',
        pgDsn
      ],
      {
        stdio: ['ignore', 'pipe', 'pipe'],
        env: {
          ...process.env,
          GOOGLE_CLIENT_ID: oidcClientId,
          GOOGLE_CLIENT_SECRET: 'desktop-e2e-secret',
          VERSUS_GOOGLE_TOKEN_URL: `${oidcBase}/token`,
          VERSUS_GOOGLE_JWKS_URL: `${oidcBase}/jwks`
        },
        windowsHide: true
      }
    );
    try {
      await new Promise<void>((resolve, reject) => {
        const t = setTimeout(() => reject(new Error('Timed out waiting for cloud-gateway startup')), 8000);
        const onOut = (d: Buffer): void => {
          if (d.toString().includes('gRPC listening') || d.toString().includes(`127.0.0.1:${gwGrpcPort}`)) {
            clearTimeout(t);
            resolve();
          }
        };
        gwProc.stdout?.on('data', onOut);
        gwProc.stderr?.on('data', onOut);
      });

      const gwBridge = new CloudGatewayBridge(`127.0.0.1:${gwGrpcPort}`);
      const gwHealth = await gwBridge.health();
      assert.equal(gwHealth.service, 'versus-cloud-gateway');
      assert.equal(gwHealth.status, 'healthy');
      assert.equal(gwHealth.federationHealthy, true);

      // Verify full lockdown: unauthenticated gRPC & HTTP endpoints reject BEFORE OAuth exchange
      await assert.rejects(gwBridge.listProviders());
      await assert.rejects(gwBridge.webSearch({ query: 'unauthenticated' }));
      const unauthHttp = await fetch(`http://127.0.0.1:${gwHttpPort}/v1/models`);
      assert.equal(unauthHttp.status, 401);

      // Exchange OAuth PKCE code -> JWKS verified -> EdDSA access + rotating refresh issued -> saved in DPAPI Vault
      const pair1 = await gwBridge.exchangeOAuthCode({
        provider: 'google',
        code: 'auth-code-desktop-e2e',
        codeVerifier: pkceVerifier,
        redirectUri: `http://127.0.0.1:${gwHttpPort}/auth/google/callback`,
        deviceName: 'integration-suite'
      });
      assert.ok(pair1.accessToken && pair1.refreshToken);
      assert.equal(pair1.user.email, 'desktop.e2e@example.com');

      await supervisor.storeSecret('auth', 'access_token', pair1.accessToken);
      await supervisor.storeSecret('auth', 'refresh_token', pair1.refreshToken);
      const vaultFiles = fs.readdirSync(dataDir);
      assert.ok(vaultFiles.some((f) => f.endsWith('.db')), `Expected SQLite vault file in ${dataDir}, got ${vaultFiles}`);
      for (const entry of vaultFiles) {
        const full = path.join(dataDir, entry);
        if (!fs.statSync(full).isFile()) continue;
        const rawBytes = fs.readFileSync(full);
        assert.equal(
          rawBytes.includes(Buffer.from(pair1.refreshToken, 'utf8')),
          false,
          `DPAPI Vault file ${entry} must never store raw refresh_token in plaintext`
        );
        assert.equal(
          rawBytes.includes(Buffer.from(pair1.accessToken, 'utf8')),
          false,
          `DPAPI Vault file ${entry} must never store raw access_token in plaintext`
        );
      }

      const me = await gwBridge.getCurrentUser();
      assert.equal(me.id, pair1.user.id);

      const synced = await gwBridge.syncMessages({
        sessionId: 'phase6-e2e',
        pushMessages: [
          {
            id: `msg-${Date.now()}`,
            sessionId: 'phase6-e2e',
            role: 'user',
            content: 'hello postgresql sync',
            model: 'auto',
            createdAtUnix: Math.floor(Date.now() / 1000)
          }
        ]
      });
      assert.ok(synced.messages.some((m) => m.content === 'hello postgresql sync'));

      // Stream completion through Gateway with retrieved RAG context chunks + authenticated JWT
      const chatText = await new Promise<string>((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error('Timed out waiting for CloudGateway RAG chat stream')), 45000);
        let acc = '';
        gwBridge.startChatStream(
          {
            requestId: 'phase4-rag-chat-e2e',
            model: 'auto',
            sessionId: 'phase4-e2e',
            clientEnv: 'desktop',
            messages: [
              {
                role: 'user',
                content: 'Based on the provided local workspace RAG context, reply with the exact string value of VERSUS_PHASE4_MAGIC_CONST.'
              }
            ],
            ragContext: ragQueryRes.chunks
          },
          (evt) => {
            if (evt.error) {
              clearTimeout(timer);
              reject(new Error(`CloudGateway chat stream error: ${evt.error}`));
              return;
            }
            acc += evt.deltaContent;
            if (evt.done) {
              clearTimeout(timer);
              resolve(acc);
            }
          }
        );
      });
      assert.ok(chatText.trim().length > 0, 'Expected non-empty streamed chat response');
      assert.ok(
        chatText.includes('OMEGA_7749'),
        `Expected live LLM response to echo OMEGA_7749 from injected RAG context, got: ${chatText}`
      );

      // Phase 5 Live Cascading WebSearch authenticated via JWT
      const searchRes = await gwBridge.webSearch({ query: 'golang grpc protocol buffers', maxResults: 3 });
      assert.ok(searchRes.providerUsed.length > 0, 'Expected live search providerUsed');
      assert.ok(searchRes.results.length >= 1, 'Expected >=1 live web search hit');
      assert.ok(searchRes.results[0].url.startsWith('http'), `Expected http URL in search hit: ${searchRes.results[0].url}`);

      // Phase 6 Refresh token rotation & replay detection
      const pair2 = await gwBridge.refreshSession(pair1.refreshToken);
      assert.notEqual(pair2.refreshToken, pair1.refreshToken);
      await assert.rejects(gwBridge.refreshSession(pair1.refreshToken));
      await assert.rejects(gwBridge.refreshSession(pair2.refreshToken));

      gwBridge.close();
    } finally {
      if (gwProc.exitCode === null) gwProc.kill('SIGKILL');
      await new Promise<void>((resolve) => oidcSrv.close(() => resolve())).catch(() => {});
    }

    // 5. Normal supervisor.stop() leaves zero zombie processes
    await supervisor.stop();
    const exitedCleanly = await waitForPidExit(pid, 4000);
    assert.equal(exitedCleanly, true, `Zombie local-agent PID ${pid} still alive after supervisor.stop()`);

    // 6. Hard crash (SIGKILL parent) triggers Go stdin EOF watchdog -> zero zombie!
    const crashDataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'versus-phase2-crash-'));
    try {
      const parentHelperScript = `
        const { spawn } = require('child_process');
        const c = spawn(${JSON.stringify(agentBin)}, ['--grpc-addr','127.0.0.1:0','--ws-addr','127.0.0.1:0','--data-dir',${JSON.stringify(crashDataDir)},'--token-stdin'], { stdio: ['pipe','pipe','pipe'] });
        c.stdin.write('0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\\n');
        c.stdout.on('data', d => {
          const s = d.toString();
          if (s.includes('"event":"ready"')) {
            console.log(JSON.stringify({ childPid: c.pid }));
          }
        });
        setInterval(() => {}, 10000);
      `;
      const parentProc = spawn(process.execPath, ['-e', parentHelperScript], { stdio: ['ignore', 'pipe', 'pipe'] });
      const childPidFromHelper = await new Promise<number>((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error('Crash helper timed out')), 8000);
        const rl = readline.createInterface({ input: parentProc.stdout! });
        rl.on('line', (line) => {
          try {
            const p = JSON.parse(line) as { childPid?: number };
            if (p.childPid) {
              clearTimeout(timer);
              rl.close();
              resolve(p.childPid);
            }
          } catch {
            // ignore
          }
        });
      });

      assert.equal(isPidAlive(childPidFromHelper), true);
      parentProc.kill('SIGKILL');
      const diedAfterCrash = await waitForPidExit(childPidFromHelper, 5000);
      assert.equal(diedAfterCrash, true, `Zombie local-agent PID ${childPidFromHelper} survived parent SIGKILL`);
    } finally {
      fs.rmSync(crashDataDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
    }

    console.log(
      `PASS: Supervisor + Stdin Token + Zero-Zombie + Phase 4 RAG + Phase 5 Headless Browser SSRF & Search + Phase 6 OAuth PKCE/JWKS/JWT/Postgres verified (pid=${pid}, specs=${specs.cpuCores}cores, ragFiles=${postIndexStatus.indexedFiles})`
    );
  } finally {
    if (prevEmbUrl === undefined) delete process.env.VERSUS_EMBEDDINGS_URL;
    else process.env.VERSUS_EMBEDDINGS_URL = prevEmbUrl;
    if (prevAllowLoopback === undefined) delete process.env.VERSUS_BROWSER_ALLOW_LOOPBACK_ORIGINS;
    else process.env.VERSUS_BROWSER_ALLOW_LOOPBACK_ORIGINS = prevAllowLoopback;
    await supervisor.stop().catch(() => {});
    if (fedProc.exitCode === null) fedProc.kill('SIGKILL');
    await new Promise<void>((resolve) => browserTestSrv.close(() => resolve())).catch(() => {});
    fs.rmSync(dataDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
    fs.rmSync(wsDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
  }
}

run().catch((err) => {
  console.error('PHASE2 INTEGRATION TEST FAILED:', err);
  process.exit(1);
});
