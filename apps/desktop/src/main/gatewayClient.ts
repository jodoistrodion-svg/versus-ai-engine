import https from 'node:https';
import http from 'node:http';
import {
  CloudGatewayServiceClient,
  CommonProto,
  GatewayProto,
  grpc
} from '@versus/proto-ts';
import type {
  ChatStartStreamInput,
  ChatStreamEventDTO,
  GatewayHealthDTO,
  ModelDescriptorDTO,
  ProviderSummaryDTO,
  SyncMessageDTO,
  UserProfileDTO,
  WebSearchInput,
  WebSearchResultDTO
} from '../shared/ipc';

export const DEFAULT_VPS_GRPC_ADDR = 'versus69.duckdns.org:443';
export const DEFAULT_VPS_PUBLIC_URL = 'https://versus69.duckdns.org';

// Pinned self-signed TLS public certificate served by VPS 144.31.157.170:443 Nginx
export const VPS_TLS_CERT_PEM = [
  '-----BEGIN CERTIFICATE-----',
  'MIIBmDCCAT6gAwIBAgIUIJoHLiCgFq7p7uJ7O3gPRs8ZBK4wCgYIKoZIzj0EAwIw',
  'GTEXMBUGA1UEAwwOMTQ0LjMxLjE1Ny4xNzAwHhcNMjYxMTIxMDgzODEyWhcNMjcx',
  'MTIxMDgzODEyWjAZMRcwFQYDVQQDDA4xNDQuMzEuMTU3LjE3MDBZMBMGByqGSM49',
  'AgEGCCqGSM49AwEHA0IABFsRTGtIS82Bxt4hlX+y57M3yRomSTAgFrXvnS4TnhaS',
  'Qq33sH8bkeICgYUSKUw3eTRmAJmp+wYqVt0RwW0ytq+jZDBiMB0GA1UdDgQWBBQ+',
  '2yvb/cTUytnAjAb0k4w5VaipRDAfBgNVHSMEGDAWgBQ+2yvb/cTUytnAjAb0k4w5',
  'VaipRDAPBgNVHRMBAf8EBTADAQH/MA8GA1UdEQQIMAaHBJAfnaowCgYIKoZIzj0E',
  'AwIDSAAwRQIhAM8LerQgznBE24nf1w0CqS5BtX3vG4/a2iSHldigmKQTAiB/ATYD',
  'gy3/qvO6T6D5yY2JONr6FscqPQjZGIUUG285Zg==',
  '-----END CERTIFICATE-----'
].join('\n');

export interface AuthTokenPairResult {
  accessToken: string;
  refreshToken: string;
  accessExpiresAtUnix: number;
  refreshExpiresAtUnix: number;
  user: UserProfileDTO;
}

export function formatGatewayErrorRu(err: unknown): string {
  const raw = err instanceof Error ? err.message : String(err || '');
  const lower = raw.toLowerCase();
  if (lower.includes('unauthenticated') || lower.includes('missing or invalid authorization') || lower.includes('jwt')) {
    return 'Требуется вход в аккаунт.';
  }
  if (lower.includes('quota')) {
    return 'Превышен дневной лимит запросов.';
  }
  if (lower.includes('invalid login or password')) {
    return 'Неверный логин или пароль.';
  }
  if (lower.includes('already exists')) {
    return 'Пользователь с таким логином или email уже существует.';
  }
  if (
    lower.includes('econnrefused') ||
    lower.includes('unavailable') ||
    lower.includes('no connection established') ||
    lower.includes('etimedout') ||
    lower.includes('enotfound')
  ) {
    return 'Сервер Versus временно недоступен. Попробуйте позже.';
  }
  return raw.split('Resolution note:')[0].trim() || 'Ошибка соединения с сервером Versus.';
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

function isLoopbackAddr(addr: string): boolean {
  const lower = addr.toLowerCase();
  return lower.startsWith('127.0.0.1:') || lower.startsWith('localhost:') || lower.startsWith('[::1]:');
}

function createGrpcClient(address: string): CloudGatewayServiceClient {
  if (isLoopbackAddr(address)) {
    return new CloudGatewayServiceClient(address, grpc.credentials.createInsecure());
  }
  if (address.startsWith('144.31.157.170:')) {
    return new CloudGatewayServiceClient(
      address,
      grpc.credentials.createSsl(Buffer.from(VPS_TLS_CERT_PEM)),
      { 'grpc.ssl_target_name_override': '144.31.157.170' }
    );
  }
  return new CloudGatewayServiceClient(address, grpc.credentials.createSsl());
}

function resolveHttpBaseUrl(grpcAddr: string): string {
  const envUrl = (process.env.VERSUS_PUBLIC_URL || process.env.VERSUS_GATEWAY_URL || '').trim().replace(/\/+$/, '');
  if (envUrl) return envUrl;
  if (isLoopbackAddr(grpcAddr)) {
    const host = grpcAddr.split(':')[0];
    const httpPort = (process.env.VERSUS_GATEWAY_HTTP_PORT || '50062').trim();
    return `http://${host}:${httpPort}`;
  }
  const hostOnly = grpcAddr.split(':')[0];
  return hostOnly === '144.31.157.170' ? DEFAULT_VPS_PUBLIC_URL : `https://${hostOnly}`;
}

async function postJsonAuth(baseUrl: string, pathName: string, body: Record<string, unknown>): Promise<AuthTokenPairResult> {
  const target = new URL(pathName, baseUrl.endsWith('/') ? baseUrl : `${baseUrl}/`);
  const payload = Buffer.from(JSON.stringify(body), 'utf8');

  return new Promise<AuthTokenPairResult>((resolve, reject) => {
    const isHttps = target.protocol === 'https:';
    const mod = isHttps ? https : http;
    const reqOpts: https.RequestOptions = {
      method: 'POST',
      hostname: target.hostname,
      port: target.port || (isHttps ? 443 : 80),
      path: target.pathname + target.search,
      headers: {
        'Content-Type': 'application/json',
        'Content-Length': String(payload.length)
      },
      timeout: 15000
    };
    if (isHttps && target.hostname === '144.31.157.170') {
      reqOpts.ca = VPS_TLS_CERT_PEM;
    }

    const req = mod.request(reqOpts, (res) => {
      const chunks: Buffer[] = [];
      res.on('data', (c: Buffer) => chunks.push(c));
      res.on('end', () => {
        const rawText = Buffer.concat(chunks).toString('utf8');
        let parsed: Record<string, unknown> = {};
        try {
          parsed = rawText ? (JSON.parse(rawText) as Record<string, unknown>) : {};
        } catch {
          // ignore invalid JSON
        }
        const statusCode = res.statusCode ?? 500;
        if (statusCode < 200 || statusCode >= 300) {
          const errStr = String(parsed.error || parsed.detail || `HTTP ${statusCode}`);
          reject(new Error(formatGatewayErrorRu(errStr)));
          return;
        }
        const u = (parsed.user || {}) as Record<string, unknown>;
        resolve({
          accessToken: String(parsed.access_token || parsed.accessToken || ''),
          refreshToken: String(parsed.refresh_token || parsed.refreshToken || ''),
          accessExpiresAtUnix: Number(parsed.access_expires_at_unix ?? parsed.accessExpiresAtUnix ?? 0),
          refreshExpiresAtUnix: Number(parsed.refresh_expires_at_unix ?? parsed.refreshExpiresAtUnix ?? 0),
          user: {
            id: String(u.id || ''),
            email: String(u.email || ''),
            displayName: String(u.display_name || u.displayName || ''),
            avatarUrl: String(u.avatar_url || u.avatarUrl || ''),
            role: String(u.role || 'user'),
            dailyTokenQuota: Number(u.daily_token_quota ?? u.dailyTokenQuota ?? 0),
            dailyTokensUsed: Number(u.daily_tokens_used ?? u.dailyTokensUsed ?? 0)
          }
        });
      });
    });

    req.on('error', (err) => reject(new Error(formatGatewayErrorRu(err))));
    req.on('timeout', () => {
      req.destroy();
      reject(new Error('Сервер Versus не отвечает. Попробуйте позже.'));
    });
    req.write(payload);
    req.end();
  });
}

function mapUserProfile(u?: GatewayProto.UserProfile | null): UserProfileDTO {
  return {
    id: u?.id || '',
    email: u?.email || '',
    displayName: u?.displayName || '',
    avatarUrl: u?.avatarUrl || '',
    role: u?.role || 'user',
    dailyTokenQuota: Number(u?.dailyTokenQuota ?? 0),
    dailyTokensUsed: Number(u?.dailyTokensUsed ?? 0)
  };
}

export class CloudGatewayBridge {
  private address: string;
  private client: CloudGatewayServiceClient;
  private accessToken = '';
  private activeStreams = new Map<string, grpc.ClientReadableStream<GatewayProto.ChatCompletionChunk>>();

  constructor(address?: string) {
    this.address = (address || process.env.VERSUS_GATEWAY_GRPC_ADDR || DEFAULT_VPS_GRPC_ADDR).trim();
    this.client = createGrpcClient(this.address);
  }

  public getAddress(): string {
    return this.address;
  }

  public setAddress(newAddress: string): string {
    const clean = newAddress.trim();
    if (!clean) throw new Error('Gateway address must not be empty');
    this.close();
    this.address = clean;
    this.client = createGrpcClient(this.address);
    return this.address;
  }

  public setAccessToken(token: string): void {
    this.accessToken = (token || '').trim();
  }

  public getAccessToken(): string {
    return this.accessToken;
  }

  private authMetadata(): grpc.Metadata {
    const md = new grpc.Metadata();
    if (this.accessToken) {
      md.set('authorization', `Bearer ${this.accessToken}`);
    }
    return md;
  }

  public async health(): Promise<GatewayHealthDTO> {
    const res = await callUnary<CommonProto.HealthRequest, GatewayProto.GatewayHealthResponse>(
      (r, m, cb) => this.client.health(r, m, cb),
      {},
      new grpc.Metadata()
    );
    return {
      service: res.service,
      version: res.version,
      status: res.status,
      uptimeSeconds: res.uptimeSeconds,
      federationHealthy: res.federationHealthy,
      federationTotalProviders: res.federationTotalProviders,
      federationStatus: res.federationStatus,
      address: this.address
    };
  }

  public async loginWithPassword(login: string, password: string, deviceName: string): Promise<AuthTokenPairResult> {
    const pair = await postJsonAuth(resolveHttpBaseUrl(this.address), '/auth/login', {
      login,
      password,
      device_name: deviceName
    });
    this.setAccessToken(pair.accessToken);
    return pair;
  }

  public async registerWithPassword(
    username: string,
    email: string,
    password: string,
    deviceName: string
  ): Promise<AuthTokenPairResult> {
    const pair = await postJsonAuth(resolveHttpBaseUrl(this.address), '/auth/register', {
      username,
      email,
      password,
      device_name: deviceName
    });
    this.setAccessToken(pair.accessToken);
    return pair;
  }

  public async exchangeOAuthCode(input: {
    provider?: string;
    code: string;
    codeVerifier: string;
    redirectUri: string;
    deviceName?: string;
  }): Promise<AuthTokenPairResult> {
    const res = await callUnary<GatewayProto.ExchangeOAuthCodeRequest, GatewayProto.AuthTokenPair>(
      (r, m, cb) => this.client.exchangeOAuthCode(r, m, cb),
      {
        provider: input.provider || 'google',
        code: input.code,
        codeVerifier: input.codeVerifier,
        redirectUri: input.redirectUri,
        deviceName: input.deviceName || 'versus-desktop'
      },
      new grpc.Metadata()
    );
    this.setAccessToken(res.accessToken);
    return {
      accessToken: res.accessToken,
      refreshToken: res.refreshToken,
      accessExpiresAtUnix: Number(res.accessExpiresAtUnix ?? 0),
      refreshExpiresAtUnix: Number(res.refreshExpiresAtUnix ?? 0),
      user: mapUserProfile(res.user)
    };
  }

  public async refreshSession(refreshToken: string): Promise<AuthTokenPairResult> {
    const res = await callUnary<GatewayProto.RefreshSessionRequest, GatewayProto.AuthTokenPair>(
      (r, m, cb) => this.client.refreshSession(r, m, cb),
      { refreshToken },
      new grpc.Metadata()
    );
    this.setAccessToken(res.accessToken);
    return {
      accessToken: res.accessToken,
      refreshToken: res.refreshToken,
      accessExpiresAtUnix: Number(res.accessExpiresAtUnix ?? 0),
      refreshExpiresAtUnix: Number(res.refreshExpiresAtUnix ?? 0),
      user: mapUserProfile(res.user)
    };
  }

  public async revokeSession(refreshToken: string, revokeAll = false): Promise<{ revoked: boolean }> {
    const res = await callUnary<GatewayProto.RevokeSessionRequest, GatewayProto.RevokeSessionResponse>(
      (r, m, cb) => this.client.revokeSession(r, m, cb),
      { refreshToken, revokeAll },
      this.authMetadata()
    );
    this.setAccessToken('');
    return { revoked: res.revoked };
  }

  public async getCurrentUser(): Promise<UserProfileDTO> {
    const res = await callUnary<GatewayProto.GetCurrentUserRequest, GatewayProto.UserProfile>(
      (r, m, cb) => this.client.getCurrentUser(r, m, cb),
      {},
      this.authMetadata()
    );
    return mapUserProfile(res);
  }

  public async syncMessages(input: {
    sessionId: string;
    sinceUnix?: number;
    pushMessages?: SyncMessageDTO[];
  }): Promise<{ messages: SyncMessageDTO[]; serverTimeUnix: number }> {
    const res = await callUnary<GatewayProto.SyncMessagesRequest, GatewayProto.SyncMessagesResponse>(
      (r, m, cb) => this.client.syncMessages(r, m, cb),
      {
        sessionId: input.sessionId,
        sinceUnix: input.sinceUnix ?? 0,
        pushMessages: (input.pushMessages || []).map((m) => ({
          id: m.id,
          sessionId: m.sessionId,
          role: m.role,
          content: m.content,
          model: m.model,
          createdAtUnix: m.createdAtUnix
        }))
      },
      this.authMetadata()
    );
    return {
      messages: (res.messages || []).map((m) => ({
        id: m.id,
        sessionId: m.sessionId,
        role: m.role,
        content: m.content,
        model: m.model,
        createdAtUnix: Number(m.createdAtUnix ?? 0)
      })),
      serverTimeUnix: Number(res.serverTimeUnix ?? 0)
    };
  }

  public async listProviders(): Promise<{ total: number; providers: ProviderSummaryDTO[] }> {
    const res = await callUnary<GatewayProto.ListProvidersRequest, GatewayProto.ListProvidersResponse>(
      (r, m, cb) => this.client.listProviders(r, m, cb),
      {},
      this.authMetadata()
    );
    return {
      total: res.total,
      providers: (res.providers || []).map((p) => ({
        id: p.id,
        slug: p.slug,
        name: p.name,
        tier: p.tier,
        protocol: p.protocol,
        defaultModel: p.defaultModel,
        hasKey: p.hasKey,
        circuitState: p.circuitState,
        failures: p.failures,
        successes: p.successes
      }))
    };
  }

  public async listModels(): Promise<ModelDescriptorDTO[]> {
    const res = await callUnary<GatewayProto.ListModelsRequest, GatewayProto.ListModelsResponse>(
      (r, m, cb) => this.client.listModels(r, m, cb),
      {},
      this.authMetadata()
    );
    return (res.models || []).map((m) => ({
      id: m.id,
      ownedBy: m.ownedBy,
      object: m.object
    }));
  }

  public startChatStream(input: ChatStartStreamInput, onEvent: (evt: ChatStreamEventDTO) => void): void {
    this.cancelChatStream(input.requestId);

    const stream = this.client.streamChatCompletion(
      {
        model: input.model || 'auto',
        messages: input.messages.map((m) => ({
          role: m.role,
          content: m.content,
          name: m.name || ''
        })),
        temperature: input.temperature ?? 0.2,
        maxTokens: input.maxTokens ?? 4096,
        clientEnv: input.clientEnv || 'desktop',
        sessionId: input.sessionId || 'default',
        ragContext: input.ragContext || []
      },
      this.authMetadata()
    );

    this.activeStreams.set(input.requestId, stream);

    stream.on('data', (chunk: GatewayProto.ChatCompletionChunk) => {
      onEvent({
        requestId: input.requestId,
        model: chunk.model,
        providerSlug: chunk.providerSlug,
        deltaContent: chunk.deltaContent,
        finishReason: chunk.finishReason,
        done: chunk.done
      });
    });

    stream.on('error', (err: grpc.ServiceError) => {
      this.activeStreams.delete(input.requestId);
      if (err.code === grpc.status.CANCELLED) {
        onEvent({
          requestId: input.requestId,
          model: input.model,
          providerSlug: '',
          deltaContent: '',
          finishReason: 'cancelled',
          done: true
        });
        return;
      }
      onEvent({
        requestId: input.requestId,
        model: input.model,
        providerSlug: '',
        deltaContent: '',
        finishReason: 'error',
        done: true,
        error: formatGatewayErrorRu(err.details || err.message)
      });
    });

    stream.on('end', () => {
      this.activeStreams.delete(input.requestId);
    });
  }

  public cancelChatStream(requestId: string): boolean {
    const stream = this.activeStreams.get(requestId);
    if (!stream) return false;
    stream.cancel();
    this.activeStreams.delete(requestId);
    return true;
  }

  public async webSearch(input: WebSearchInput): Promise<WebSearchResultDTO> {
    const res = await callUnary<GatewayProto.WebSearchRequest, GatewayProto.WebSearchResponse>(
      (r, m, cb) => this.client.webSearch(r, m, cb),
      {
        query: input.query,
        maxResults: input.maxResults ?? 8,
        engines: input.engines ?? [],
        language: input.language ?? ''
      },
      this.authMetadata()
    );
    return {
      query: res.query,
      providerUsed: res.providerUsed,
      results: (res.results || []).map((r) => ({
        title: r.title,
        url: r.url,
        snippet: r.snippet,
        engine: r.engine,
        publishedAt: r.publishedAt
      })),
      durationMs: res.durationMs
    };
  }

  public close(): void {
    for (const [id, stream] of this.activeStreams.entries()) {
      try {
        stream.cancel();
      } catch {
        // ignore
      }
      this.activeStreams.delete(id);
    }
    try {
      this.client.close();
    } catch {
      // ignore
    }
  }
}
