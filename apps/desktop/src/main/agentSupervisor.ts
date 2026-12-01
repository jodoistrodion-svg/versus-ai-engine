import { execFileSync, spawn, type ChildProcess } from 'node:child_process';
import crypto from 'node:crypto';
import { EventEmitter } from 'node:events';
import fs from 'node:fs';
import path from 'node:path';
import readline from 'node:readline';
import {
  AgentProto,
  CommonProto,
  LocalAgentServiceClient,
  grpc
} from '@versus/proto-ts';
import WebSocket from 'ws';
import type {
  AgentEventDTO,
  AgentHealthDTO,
  AuditEventDTO,
  BrowserActionInput,
  BrowserActionResultDTO,
  ExecuteToolInput,
  PermissionDecisionValue,
  PermissionPromptDTO,
  RagIndexProgressDTO,
  RagQueryResultDTO,
  RagStatusDTO,
  SystemSpecsDTO,
  ToolExecutionEventDTO,
  WorkspaceDTO
} from '../shared/ipc';

interface ReadyPayload {
  event: string;
  service: string;
  version: string;
  pid: number;
  grpc_addr: string;
  ws_addr: string;
  ws_url: string;
  token_source?: string;
}

export interface SupervisorOptions {
  binaryPath: string;
  dataDir: string;
  startupTimeoutMs?: number;
}

function callUnary<Req, Res>(
  invoke: (req: Req, md: grpc.Metadata, cb: (err: grpc.ServiceError | null, res: Res) => void) => void,
  req: Req,
  md: grpc.Metadata
): Promise<Res> {
  return new Promise<Res>((resolve, reject) => {
    invoke(req, md, (err, res) => {
      if (err) reject(err);
      else resolve(res);
    });
  });
}

export function resolveLocalAgentBinary(isPackaged: boolean, resourcesPath: string): string {
  const envOverride = (process.env.VERSUS_LOCAL_AGENT_BIN || '').trim();
  if (envOverride) return envOverride;
  const binName = process.platform === 'win32' ? 'local-agent.exe' : 'local-agent-linux-amd64';
  if (isPackaged) {
    return path.join(resourcesPath, 'bin', binName);
  }
  const devBinName = process.platform === 'win32' ? 'local-agent.exe' : 'local-agent-linux-amd64';
  const candidates = [
    path.resolve(__dirname, '../../../bin', devBinName),
    path.resolve(__dirname, '../../../../bin', devBinName),
    path.resolve(process.cwd(), '../../bin', devBinName),
    path.resolve(process.cwd(), 'bin', devBinName)
  ];
  for (const cand of candidates) {
    if (fs.existsSync(cand)) return cand;
  }
  return candidates[0];
}

export class LocalAgentSupervisor extends EventEmitter {
  private readonly opts: SupervisorOptions;
  private child: ChildProcess | null = null;
  private childPid: number | null = null;
  private spawnArgs: string[] = [];
  private token = '';
  private grpcAddr = '';
  private wsUrl = '';
  private client: LocalAgentServiceClient | null = null;
  private ws: WebSocket | null = null;
  private stopping = false;
  private reconnectTimer: NodeJS.Timeout | null = null;

  constructor(opts: SupervisorOptions) {
    super();
    this.opts = opts;
  }

  public getChildPid(): number | null {
    return this.childPid;
  }

  public getSpawnArgs(): readonly string[] {
    return [...this.spawnArgs];
  }

  public getAddresses(): { grpcAddr: string; wsUrl: string } {
    return { grpcAddr: this.grpcAddr, wsUrl: this.wsUrl };
  }

  private authMetadata(): grpc.Metadata {
    const md = new grpc.Metadata();
    md.set('authorization', `Bearer ${this.token}`);
    return md;
  }

  public async start(): Promise<void> {
    if (this.child && this.child.exitCode === null) {
      return;
    }
    if (!fs.existsSync(this.opts.binaryPath)) {
      throw new Error(`local-agent binary not found at ${this.opts.binaryPath}`);
    }
    fs.mkdirSync(this.opts.dataDir, { recursive: true });

    this.stopping = false;
    this.token = crypto.randomBytes(32).toString('hex');
    this.spawnArgs = [
      '--grpc-addr', '127.0.0.1:0',
      '--ws-addr', '127.0.0.1:0',
      '--data-dir', this.opts.dataDir,
      '--token-stdin'
    ];

    const childEnv: NodeJS.ProcessEnv = { ...process.env };
    delete childEnv.VERSUS_AGENT_TOKEN;

    const child = spawn(this.opts.binaryPath, this.spawnArgs, {
      stdio: ['pipe', 'pipe', 'pipe'],
      env: childEnv,
      windowsHide: true
    });
    this.child = child;
    this.childPid = child.pid ?? null;

    if (!child.stdin || !child.stdout || !child.stderr) {
      throw new Error('local-agent stdio pipes missing');
    }

    // Write token over stdin and KEEP stdin open as a parent-death watchdog pipe.
    child.stdin.write(`${this.token}\n`, 'utf8');

    const timeoutMs = this.opts.startupTimeoutMs ?? 12000;
    const ready = await new Promise<ReadyPayload>((resolve, reject) => {
      let settled = false;
      let stderrBuf = '';
      const rl = readline.createInterface({ input: child.stdout! });

      const timer = setTimeout(() => {
        if (settled) return;
        settled = true;
        rl.close();
        reject(new Error(`Timed out waiting for local-agent ready (${timeoutMs}ms): ${stderrBuf}`));
      }, timeoutMs);

      child.stderr!.on('data', (chunk: Buffer) => {
        stderrBuf = (stderrBuf + chunk.toString('utf8')).slice(-4000);
      });

      child.once('exit', (code, signal) => {
        this.childPid = null;
        if (!settled) {
          settled = true;
          clearTimeout(timer);
          rl.close();
          reject(new Error(`local-agent exited before ready (code=${code}, signal=${signal}): ${stderrBuf}`));
        } else if (!this.stopping) {
          this.emit('unexpected-exit', { code, signal });
        }
      });

      rl.on('line', (line) => {
        try {
          const parsed = JSON.parse(line) as ReadyPayload;
          if (parsed.event === 'ready') {
            settled = true;
            clearTimeout(timer);
            rl.close();
            resolve(parsed);
          }
        } catch {
          // Ignore non-JSON startup log lines
        }
      });
    });

    if (!ready.grpc_addr.startsWith('127.0.0.1:') || !ready.ws_url.startsWith('ws://127.0.0.1:')) {
      await this.stop();
      throw new Error(`local-agent reported non-loopback address: grpc=${ready.grpc_addr} ws=${ready.ws_url}`);
    }

    this.grpcAddr = ready.grpc_addr;
    this.wsUrl = ready.ws_url;
    this.client = new LocalAgentServiceClient(this.grpcAddr, grpc.credentials.createInsecure());

    // The child emits its ready payload immediately after binding listeners, while
    // grpc.Server.Serve runs in a separate goroutine. Do not expose a started
    // supervisor until the gRPC channel has actually reached READY.
    try {
      await new Promise<void>((resolve, reject) => {
        const deadline = new Date(Date.now() + (this.opts.startupTimeoutMs ?? 12000));
        this.ensureClient().waitForReady(deadline, (err) => {
          if (err) {
            reject(new Error(`local-agent gRPC did not become ready at ${this.grpcAddr}: ${err.message}`));
          } else {
            resolve();
          }
        });
      });
    } catch (err) {
      await this.stop();
      throw err;
    }

    this.connectWebSocket();
  }

  private connectWebSocket(): void {
    if (this.stopping || !this.wsUrl) return;
    if (this.ws) {
      try {
        this.ws.removeAllListeners();
        this.ws.close();
      } catch {
        // ignore
      }
      this.ws = null;
    }

    const ws = new WebSocket(this.wsUrl, {
      headers: { Authorization: `Bearer ${this.token}` }
    });
    this.ws = ws;

    ws.on('message', (raw: WebSocket.RawData) => {
      try {
        const frame = JSON.parse(raw.toString('utf8')) as Record<string, unknown>;
        if (frame.type === 'event' || (typeof frame.topic === 'string' && frame.type !== 'connected')) {
          let payloadJson = '{}';
          if (typeof frame.payload_json === 'string') {
            payloadJson = frame.payload_json;
          } else if (typeof frame.payloadJson === 'string') {
            payloadJson = frame.payloadJson;
          } else if (frame.payload && typeof frame.payload === 'object') {
            payloadJson = JSON.stringify(frame.payload);
          }

          const evt: AgentEventDTO = {
            eventId: String(frame.event_id ?? frame.eventId ?? ''),
            topic: String(frame.topic ?? ''),
            sessionId: String(frame.session_id ?? frame.sessionId ?? ''),
            timestampUnix: Number(frame.timestamp_unix ?? frame.timestampUnix ?? Math.floor(Date.now() / 1000)),
            payloadJson
          };
          this.emit('agentEvent', evt);

          if (evt.topic === 'permission.requested') {
            try {
              const p = JSON.parse(evt.payloadJson) as Record<string, unknown>;
              const prompt: PermissionPromptDTO = {
                permissionRequestId: String(p.permission_request_id ?? p.permissionRequestId ?? ''),
                sessionId: String(p.session_id ?? evt.sessionId),
                workspaceId: String(p.workspace_id ?? ''),
                toolKind: String(p.tool_kind ?? ''),
                target: String(p.target ?? ''),
                payloadPreview: String(p.payload_preview ?? '')
              };
              if (prompt.permissionRequestId) {
                this.emit('permissionPrompt', prompt);
              }
            } catch {
              // ignore malformed payload
            }
          } else if (evt.topic === 'rag.progress' && evt.payloadJson) {
            try {
              const p = JSON.parse(evt.payloadJson) as Record<string, unknown>;
              const progress: RagIndexProgressDTO = {
                workspaceId: String(p.workspace_id ?? p.workspaceId ?? ''),
                state: String(p.state ?? ''),
                filesScanned: Number(p.files_scanned ?? p.filesScanned ?? 0),
                filesIndexed: Number(p.files_indexed ?? p.filesIndexed ?? 0),
                chunksIndexed: Number(p.chunks_indexed ?? p.chunksIndexed ?? 0),
                currentFile: String(p.current_file ?? p.currentFile ?? '')
              };
              if (progress.workspaceId) {
                this.emit('ragProgress', progress);
              }
            } catch {
              // ignore malformed payload
            }
          }
        }
      } catch {
        // ignore non-JSON frame
      }
    });

    ws.on('close', () => {
      if (!this.stopping && this.child && this.child.exitCode === null) {
        if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
        this.reconnectTimer = setTimeout(() => this.connectWebSocket(), 1000);
      }
    });

    ws.on('error', () => {
      // Handled via close reconnect logic
    });
  }

  private ensureClient(): LocalAgentServiceClient {
    if (!this.client) {
      throw new Error('local-agent gRPC client not connected');
    }
    return this.client;
  }

  public async health(): Promise<AgentHealthDTO> {
    const res = await callUnary<CommonProto.HealthRequest, CommonProto.HealthResponse>(
      (r, m, cb) => this.ensureClient().health(r, m, cb),
      {},
      new grpc.Metadata()
    );
    return {
      service: res.service,
      version: res.version,
      status: res.status,
      uptimeSeconds: res.uptimeSeconds,
      metadata: res.metadata || {}
    };
  }

  public async getSystemSpecs(): Promise<SystemSpecsDTO> {
    const res = await callUnary<AgentProto.GetSystemSpecsRequest, AgentProto.SystemSpecsResponse>(
      (r, m, cb) => this.ensureClient().getSystemSpecs(r, m, cb),
      {},
      this.authMetadata()
    );
    return {
      os: res.os,
      arch: res.arch,
      hostname: res.hostname,
      username: res.username,
      cpuCores: res.cpuCores,
      ramTotalBytes: res.ramTotalBytes,
      ramFreeBytes: res.ramFreeBytes,
      agentVersion: res.agentVersion,
      runtime: res.runtime
    };
  }

  public async listWorkspaces(): Promise<WorkspaceDTO[]> {
    const res = await callUnary<AgentProto.ListWorkspacesRequest, AgentProto.ListWorkspacesResponse>(
      (r, m, cb) => this.ensureClient().listWorkspaces(r, m, cb),
      {},
      this.authMetadata()
    );
    return (res.workspaces || []).map((w) => ({
      id: w.id,
      name: w.name,
      rootPath: w.rootPath,
      ragEnabled: w.ragEnabled,
      createdAtUnix: w.createdAtUnix,
      updatedAtUnix: w.updatedAtUnix
    }));
  }

  public async registerWorkspace(name: string, rootPath: string, ragEnabled: boolean): Promise<WorkspaceDTO> {
    const w = await callUnary<AgentProto.RegisterWorkspaceRequest, CommonProto.Workspace>(
      (r, m, cb) => this.ensureClient().registerWorkspace(r, m, cb),
      { name, rootPath, ragEnabled },
      this.authMetadata()
    );
    return {
      id: w.id,
      name: w.name,
      rootPath: w.rootPath,
      ragEnabled: w.ragEnabled,
      createdAtUnix: w.createdAtUnix,
      updatedAtUnix: w.updatedAtUnix
    };
  }

  public async removeWorkspace(id: string): Promise<{ removed: boolean }> {
    const res = await callUnary<AgentProto.RemoveWorkspaceRequest, AgentProto.RemoveWorkspaceResponse>(
      (r, m, cb) => this.ensureClient().removeWorkspace(r, m, cb),
      { id },
      this.authMetadata()
    );
    return { removed: res.removed };
  }

  public async storeSecret(namespace: string, key: string, value: string): Promise<{ stored: boolean; backend: string }> {
    const res = await callUnary<AgentProto.StoreSecretRequest, AgentProto.StoreSecretResponse>(
      (r, m, cb) => this.ensureClient().storeSecret(r, m, cb),
      { namespace, key, value: Buffer.from(value, 'utf8') },
      this.authMetadata()
    );
    return { stored: res.stored, backend: res.backend };
  }

  public async getSecret(namespace: string, key: string): Promise<{ found: boolean; value: string; backend: string }> {
    const res = await callUnary<AgentProto.GetSecretRequest, AgentProto.GetSecretResponse>(
      (r, m, cb) => this.ensureClient().getSecret(r, m, cb),
      { namespace, key },
      this.authMetadata()
    );
    return {
      found: res.found,
      value: res.found ? Buffer.from(res.value).toString('utf8') : '',
      backend: res.backend
    };
  }

  public async hasSecret(namespace: string, key: string): Promise<{ found: boolean; backend: string }> {
    const res = await callUnary<AgentProto.GetSecretRequest, AgentProto.GetSecretResponse>(
      (r, m, cb) => this.ensureClient().getSecret(r, m, cb),
      { namespace, key },
      this.authMetadata()
    );
    return { found: res.found, backend: res.backend };
  }

  public async deleteSecret(namespace: string, key: string): Promise<{ deleted: boolean }> {
    const res = await callUnary<AgentProto.DeleteSecretRequest, AgentProto.DeleteSecretResponse>(
      (r, m, cb) => this.ensureClient().deleteSecret(r, m, cb),
      { namespace, key },
      this.authMetadata()
    );
    return { deleted: res.deleted };
  }

  public async listAuditEvents(workspaceId = '', sessionId = '', limit = 50, offset = 0): Promise<AuditEventDTO[]> {
    const res = await callUnary<AgentProto.ListAuditEventsRequest, AgentProto.ListAuditEventsResponse>(
      (r, m, cb) => this.ensureClient().listAuditEvents(r, m, cb),
      { workspaceId, sessionId, limit, offset },
      this.authMetadata()
    );
    return (res.events || []).map((e) => ({
      id: e.id,
      timestampUnix: e.timestampUnix,
      workspaceId: e.workspaceId,
      sessionId: e.sessionId,
      toolKind: e.toolKind,
      target: e.target,
      payloadJson: e.payloadJson,
      decision: e.decision,
      outcome: e.outcome,
      errorMessage: e.errorMessage,
      durationMs: e.durationMs
    }));
  }

  public async submitPermissionDecision(
    permissionRequestId: string,
    decision: PermissionDecisionValue,
    reason = ''
  ): Promise<{ accepted: boolean }> {
    const protoDecision =
      decision === 'ALLOW_ONCE'
        ? CommonProto.PermissionDecisionKind.PERMISSION_DECISION_KIND_ALLOW_ONCE
        : decision === 'ALLOW_SESSION'
          ? CommonProto.PermissionDecisionKind.PERMISSION_DECISION_KIND_ALLOW_SESSION
          : CommonProto.PermissionDecisionKind.PERMISSION_DECISION_KIND_DENY;

    const res = await callUnary<AgentProto.SubmitPermissionDecisionRequest, AgentProto.SubmitPermissionDecisionResponse>(
      (r, m, cb) => this.ensureClient().submitPermissionDecision(r, m, cb),
      { permissionRequestId, decision: protoDecision, reason },
      this.authMetadata()
    );
    return { accepted: res.accepted };
  }

  public executeTool(input: ExecuteToolInput, onEvent?: (evt: ToolExecutionEventDTO) => void): Promise<ToolExecutionEventDTO[]> {
    const toolKindMap: Record<ExecuteToolInput['toolKind'], CommonProto.ToolKind> = {
      FS_READ: CommonProto.ToolKind.TOOL_KIND_FS_READ,
      FS_WRITE: CommonProto.ToolKind.TOOL_KIND_FS_WRITE,
      FS_DELETE: CommonProto.ToolKind.TOOL_KIND_FS_DELETE,
      SHELL_EXEC: CommonProto.ToolKind.TOOL_KIND_SHELL_EXEC,
      BROWSER_NAVIGATE: CommonProto.ToolKind.TOOL_KIND_BROWSER_NAVIGATE,
      BROWSER_ACTION: CommonProto.ToolKind.TOOL_KIND_BROWSER_ACTION,
      WEB_SEARCH: CommonProto.ToolKind.TOOL_KIND_WEB_SEARCH
    };
    const protoKind = toolKindMap[input.toolKind];
    if (!protoKind) {
      return Promise.reject(new Error(`Unsupported toolKind: ${input.toolKind}`));
    }

    return new Promise<ToolExecutionEventDTO[]>((resolve, reject) => {
      const collected: ToolExecutionEventDTO[] = [];
      const stream = this.ensureClient().executeTool(
        {
          workspaceId: input.workspaceId,
          sessionId: input.sessionId || 'desktop-main',
          toolKind: protoKind,
          target: input.target || '',
          command: input.command || '',
          args: input.args || [],
          fileContent: Buffer.from(input.fileContent || '', 'utf8'),
          timeoutSeconds: input.timeoutSeconds ?? 30
        },
        this.authMetadata()
      );

      stream.on('data', (ev: AgentProto.ToolExecutionEvent) => {
        const dto: ToolExecutionEventDTO = {
          executionId: ev.executionId,
          status: ev.status,
          permissionRequestId: ev.permissionRequestId,
          stdoutChunk: ev.stdoutChunk,
          stderrChunk: ev.stderrChunk,
          exitCode: ev.exitCode,
          errorMessage: ev.errorMessage,
          timestampUnix: ev.timestampUnix
        };
        collected.push(dto);
        if (onEvent) onEvent(dto);
      });

      stream.on('error', (err: grpc.ServiceError) => {
        reject(err);
      });

      stream.on('end', () => {
        resolve(collected);
      });
    });
  }

  public async runBrowserAction(input: BrowserActionInput): Promise<BrowserActionResultDTO> {
    const res = await callUnary<AgentProto.BrowserActionRequest, AgentProto.BrowserActionResponse>(
      (r, m, cb) => this.ensureClient().runBrowserAction(r, m, cb),
      {
        sessionId: input.sessionId || 'desktop-main',
        workspaceId: input.workspaceId || '',
        action: input.action || 'navigate',
        url: input.url,
        selector: input.selector || '',
        script: input.script || '',
        timeoutSeconds: input.timeoutSeconds ?? 25
      },
      this.authMetadata()
    );
    return {
      title: res.title,
      finalUrl: res.finalUrl,
      textContent: res.textContent,
      htmlSnippet: res.htmlSnippet,
      screenshotPngBase64: res.screenshotPng ? Buffer.from(res.screenshotPng).toString('base64') : '',
      evalResultJson: res.evalResultJson
    };
  }

  public async indexWorkspace(
    workspaceId: string,
    forceRebuild = false,
    onProgress?: (evt: RagIndexProgressDTO) => void
  ): Promise<RagStatusDTO> {
    await new Promise<void>((resolve, reject) => {
      const stream = this.ensureClient().indexWorkspace(
        { workspaceId, forceRebuild },
        this.authMetadata()
      );
      stream.on('data', (ev: AgentProto.RagIndexProgress) => {
        const dto: RagIndexProgressDTO = {
          workspaceId: ev.workspaceId,
          state: ev.state,
          filesScanned: ev.filesScanned,
          filesIndexed: ev.filesIndexed,
          chunksIndexed: ev.chunksIndexed,
          currentFile: ev.currentFile
        };
        if (onProgress) onProgress(dto);
      });
      stream.on('error', (err: grpc.ServiceError) => reject(err));
      stream.on('end', () => resolve());
    });
    return this.getRagStatus(workspaceId);
  }

  public async getRagStatus(workspaceId: string): Promise<RagStatusDTO> {
    const res = await callUnary<AgentProto.GetRagStatusRequest, AgentProto.RagStatusResponse>(
      (r, m, cb) => this.ensureClient().getRagStatus(r, m, cb),
      { workspaceId },
      this.authMetadata()
    );
    return {
      available: true,
      state: res.state,
      watcherActive: res.watcherActive,
      indexedFiles: res.indexedFiles,
      indexedChunks: res.indexedChunks,
      lastIndexedUnix: res.lastIndexedUnix
    };
  }

  public async queryRag(workspaceId: string, query: string, topK = 8): Promise<RagQueryResultDTO> {
    const res = await callUnary<AgentProto.QueryRagRequest, AgentProto.QueryRagResponse>(
      (r, m, cb) => this.ensureClient().queryRag(r, m, cb),
      { workspaceId, query, topK },
      this.authMetadata()
    );
    return {
      available: true,
      chunks: (res.chunks || []).map((c) => ({
        chunkId: c.chunkId,
        workspaceId: c.workspaceId,
        filePath: c.filePath,
        startLine: c.startLine,
        endLine: c.endLine,
        symbolName: c.symbolName,
        language: c.language,
        content: c.content,
        score: c.score,
        bm25Score: c.bm25Score,
        vectorScore: c.vectorScore
      })),
      durationMs: res.durationMs
    };
  }

  public async stop(): Promise<void> {
    this.stopping = true;
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    if (this.ws) {
      try {
        this.ws.removeAllListeners();
        this.ws.close();
      } catch {
        // ignore
      }
      this.ws = null;
    }
    if (this.client) {
      try {
        this.client.close();
      } catch {
        // ignore
      }
      this.client = null;
    }

    const child = this.child;
    if (!child) return;

    const pid = child.pid;
    if (child.exitCode === null) {
      const exited = new Promise<void>((resolve) => {
        const timer = setTimeout(() => resolve(), 2500);
        child.once('exit', () => {
          clearTimeout(timer);
          resolve();
        });
      });

      // Trigger EOF watchdog + SIGTERM
      try {
        child.stdin?.end();
      } catch {
        // ignore
      }
      try {
        child.kill('SIGTERM');
      } catch {
        // ignore
      }

      await exited;

      if (child.exitCode === null && pid) {
        this.killProcessTreeSync(pid);
      }
    }

    this.child = null;
    this.childPid = null;
  }

  public forceKillSync(): void {
    this.stopping = true;
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    try {
      this.ws?.close();
    } catch {
      // ignore
    }
    try {
      this.client?.close();
    } catch {
      // ignore
    }
    if (this.child && this.child.exitCode === null) {
      try {
        this.child.stdin?.destroy();
      } catch {
        // ignore
      }
      const pid = this.child.pid;
      if (pid) {
        this.killProcessTreeSync(pid);
      }
    }
    this.child = null;
    this.childPid = null;
  }

  private killProcessTreeSync(pid: number): void {
    if (process.platform === 'win32') {
      try {
        execFileSync('taskkill', ['/PID', String(pid), '/T', '/F'], { stdio: 'ignore', windowsHide: true });
      } catch {
        // Process already terminated
      }
      return;
    }
    try {
      process.kill(pid, 'SIGKILL');
    } catch {
      // Process already terminated
    }
  }
}
