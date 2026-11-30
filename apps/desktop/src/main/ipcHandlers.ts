import crypto from 'node:crypto';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { dialog, ipcMain, shell, type BrowserWindow, type IpcMainInvokeEvent } from 'electron';
import {
  IPC_CHANNELS,
  type AuthStatusDTO,
  type BrowserActionInput,
  type ChatStartStreamInput,
  type ExecuteToolInput,
  type PermissionDecisionValue,
  type SyncMessageDTO,
  type WebSearchInput
} from '../shared/ipc';
import type { LocalAgentSupervisor } from './agentSupervisor';
import {
  DEFAULT_VPS_PUBLIC_URL,
  type CloudGatewayBridge
} from './gatewayClient';

const DEFAULT_GOOGLE_CLIENT_ID = '899399887072-biibpnl6863rjrjn7ianvhujbn7lmf97.apps.googleusercontent.com';

export interface IPCHandlerDeps {
  supervisor: LocalAgentSupervisor;
  gateway: CloudGatewayBridge;
  getWindow: () => BrowserWindow | null;
  onRequestUpdateRestart: () => boolean;
}

const AUTH_SECRET_NS = 'auth';

function assertTrustedIpcSender(event: IpcMainInvokeEvent, getWindow: () => BrowserWindow | null): void {
  const win = getWindow();
  const frame = event.senderFrame;
  if (
    !win ||
    win.isDestroyed() ||
    event.sender !== win.webContents ||
    !frame ||
    frame !== win.webContents.mainFrame
  ) {
    throw new Error('Rejected IPC call from an untrusted renderer');
  }

  const devServerUrl = process.env['ELECTRON_RENDERER_URL'];
  if (devServerUrl) {
    try {
      const expected = new URL(devServerUrl);
      const actual = new URL(frame.url);
      if (actual.origin === expected.origin && actual.pathname === expected.pathname) return;
    } catch {
      // Reject malformed or non-URL renderer locations below.
    }
    throw new Error('Rejected IPC call from an unexpected renderer URL');
  }

  try {
    const actualPath = path.resolve(fileURLToPath(frame.url));
    const expectedPath = path.resolve(__dirname, '../renderer/index.html');
    const normalize = (value: string): string =>
      process.platform === 'win32' ? value.toLowerCase() : value;
    if (normalize(actualPath) === normalize(expectedPath)) return;
  } catch {
    // Reject non-file URLs and malformed file URLs.
  }
  throw new Error('Rejected IPC call from an unexpected renderer file');
}

function assertNonEmptyString(val: unknown, field: string): string {
  if (typeof val !== 'string' || !val.trim()) {
    throw new Error(`${field} must be a non-empty string`);
  }
  return val.trim();
}

export function isAllowedExternalUrl(rawUrl: string): boolean {
  try {
    const parsed = new URL(rawUrl);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:';
  } catch {
    return false;
  }
}

export async function restoreGatewaySessionFromVault(
  supervisor: LocalAgentSupervisor,
  gateway: CloudGatewayBridge
): Promise<AuthStatusDTO> {
  try {
    const accSec = await supervisor.getSecret(AUTH_SECRET_NS, 'access_token');
    const refSec = await supervisor.getSecret(AUTH_SECRET_NS, 'refresh_token');
    if (accSec.found && accSec.value) {
      gateway.setAccessToken(accSec.value);
      try {
        const user = await gateway.getCurrentUser();
        return { authenticated: true, user };
      } catch {
        // Access token expired or invalid; fall through to refresh token rotation
      }
    }
    if (refSec.found && refSec.value) {
      const pair = await gateway.refreshSession(refSec.value);
      await supervisor.storeSecret(AUTH_SECRET_NS, 'access_token', pair.accessToken);
      await supervisor.storeSecret(AUTH_SECRET_NS, 'refresh_token', pair.refreshToken);
      return {
        authenticated: true,
        user: pair.user,
        accessExpiresAtUnix: pair.accessExpiresAtUnix
      };
    }
  } catch {
    gateway.setAccessToken('');
  }
  return { authenticated: false, user: null };
}

export async function completeOAuthCodeExchange(
  supervisor: LocalAgentSupervisor,
  gateway: CloudGatewayBridge,
  input: {
    provider?: 'google';
    code: string;
    state?: string;
    codeVerifier?: string;
    redirectUri?: string;
  }
): Promise<AuthStatusDTO> {
  const code = assertNonEmptyString(input?.code, 'code');

  // State, PKCE verifier and redirect URI are created together by AUTH_START_OAUTH.
  // None may be supplied or bypassed by the renderer/deep-link callback.
  const [storedState, storedVerifier, storedRedirect] = await Promise.all([
    supervisor.getSecret(AUTH_SECRET_NS, 'oauth_state'),
    supervisor.getSecret(AUTH_SECRET_NS, 'pkce_verifier'),
    supervisor.getSecret(AUTH_SECRET_NS, 'redirect_uri')
  ]);

  if (!storedState.found || !storedState.value) {
    throw new Error('Missing OAuth CSRF state in OS Keychain/DPAPI Vault');
  }
  const providedState = (input?.state || '').trim();
  const expectedStateBytes = Buffer.from(storedState.value, 'utf8');
  const providedStateBytes = Buffer.from(providedState, 'utf8');
  if (
    expectedStateBytes.length !== providedStateBytes.length ||
    !crypto.timingSafeEqual(expectedStateBytes, providedStateBytes)
  ) {
    throw new Error('OAuth CSRF state mismatch');
  }

  if (!storedVerifier.found || !storedVerifier.value) {
    throw new Error('Missing PKCE code_verifier in OS Keychain/DPAPI Vault');
  }
  const suppliedVerifier = (input?.codeVerifier || '').trim();
  if (suppliedVerifier && suppliedVerifier !== storedVerifier.value) {
    throw new Error('OAuth PKCE verifier mismatch');
  }
  const verifier = storedVerifier.value;

  if (!storedRedirect.found || !storedRedirect.value) {
    throw new Error('Missing OAuth redirect URI in OS Keychain/DPAPI Vault');
  }
  const suppliedRedirect = (input?.redirectUri || '').trim();
  if (suppliedRedirect && suppliedRedirect !== storedRedirect.value) {
    throw new Error('OAuth redirect URI mismatch');
  }
  const redirectUri = storedRedirect.value;

  // Fail closed: do not exchange the authorization code unless the one-time
  // OAuth transaction has been consumed successfully from the OS vault.
  await Promise.all([
    supervisor.deleteSecret(AUTH_SECRET_NS, 'pkce_verifier'),
    supervisor.deleteSecret(AUTH_SECRET_NS, 'oauth_state'),
    supervisor.deleteSecret(AUTH_SECRET_NS, 'redirect_uri')
  ]);

  const pair = await gateway.exchangeOAuthCode({
    provider: input?.provider || 'google',
    code,
    codeVerifier: verifier,
    redirectUri,
    deviceName: `versus-desktop-${process.platform}`
  });

  // Tokens persist strictly in OS-native DPAPI/Keychain Vault (never plaintext files or renderer localStorage).
  await supervisor.storeSecret(AUTH_SECRET_NS, 'access_token', pair.accessToken);
  await supervisor.storeSecret(AUTH_SECRET_NS, 'refresh_token', pair.refreshToken);

  return {
    authenticated: true,
    user: pair.user,
    accessExpiresAtUnix: pair.accessExpiresAtUnix
  };
}

export function registerIpcHandlers(deps: IPCHandlerDeps): void {
  const { supervisor, gateway, getWindow, onRequestUpdateRestart } = deps;
  const handle = (
    channel: string,
    listener: (event: IpcMainInvokeEvent, ...args: any[]) => unknown
  ): void => {
    ipcMain.handle(channel, (event, ...args) => {
      assertTrustedIpcSender(event, getWindow);
      return listener(event, ...args);
    });
  };

  handle(IPC_CHANNELS.AGENT_HEALTH, () => supervisor.health());
  handle(IPC_CHANNELS.AGENT_SPECS, () => supervisor.getSystemSpecs());
  handle(IPC_CHANNELS.WORKSPACE_LIST, () => supervisor.listWorkspaces());

  handle(IPC_CHANNELS.WORKSPACE_REGISTER, (_e, input: { name: string; rootPath: string; ragEnabled: boolean }) => {
    const name = assertNonEmptyString(input?.name, 'name');
    const rootPath = assertNonEmptyString(input?.rootPath, 'rootPath');
    return supervisor.registerWorkspace(name, rootPath, Boolean(input?.ragEnabled));
  });

  handle(IPC_CHANNELS.WORKSPACE_REMOVE, (_e, id: string) => {
    return supervisor.removeWorkspace(assertNonEmptyString(id, 'id'));
  });

  handle(IPC_CHANNELS.WORKSPACE_PICK_DIR, async () => {
    const win = getWindow();
    const res = win
      ? await dialog.showOpenDialog(win, { properties: ['openDirectory'] })
      : await dialog.showOpenDialog({ properties: ['openDirectory'] });
    if (res.canceled || res.filePaths.length === 0) {
      return { canceled: true, path: null };
    }
    return { canceled: false, path: res.filePaths[0] };
  });

  handle(IPC_CHANNELS.SECRET_STORE, (_e, input: { namespace: string; key: string; value: string }) => {
    const ns = assertNonEmptyString(input?.namespace, 'namespace');
    const key = assertNonEmptyString(input?.key, 'key');
    const val = assertNonEmptyString(input?.value, 'value');
    return supervisor.storeSecret(ns, key, val);
  });

  handle(IPC_CHANNELS.SECRET_HAS, (_e, input: { namespace: string; key: string }) => {
    const ns = assertNonEmptyString(input?.namespace, 'namespace');
    const key = assertNonEmptyString(input?.key, 'key');
    return supervisor.hasSecret(ns, key);
  });

  handle(IPC_CHANNELS.SECRET_DELETE, (_e, input: { namespace: string; key: string }) => {
    const ns = assertNonEmptyString(input?.namespace, 'namespace');
    const key = assertNonEmptyString(input?.key, 'key');
    return supervisor.deleteSecret(ns, key);
  });

  handle(IPC_CHANNELS.AUDIT_LIST, (_e, input?: { workspaceId?: string; sessionId?: string; limit?: number; offset?: number }) => {
    const limit = typeof input?.limit === 'number' && input.limit > 0 && input.limit <= 500 ? input.limit : 50;
    const offset = typeof input?.offset === 'number' && input.offset >= 0 ? input.offset : 0;
    return supervisor.listAuditEvents(input?.workspaceId || '', input?.sessionId || '', limit, offset);
  });

  handle(IPC_CHANNELS.GATEWAY_HEALTH, () => gateway.health());
  handle(IPC_CHANNELS.GATEWAY_PROVIDERS, () => gateway.listProviders());
  handle(IPC_CHANNELS.GATEWAY_MODELS, () => gateway.listModels());
  handle(IPC_CHANNELS.GATEWAY_SET_ADDR, (_e, addr: string) => {
    return { address: gateway.setAddress(assertNonEmptyString(addr, 'address')) };
  });

  handle(IPC_CHANNELS.CHAT_START_STREAM, async (_e, input: ChatStartStreamInput) => {
    const requestId = assertNonEmptyString(input?.requestId, 'requestId');
    if (!Array.isArray(input?.messages) || input.messages.length === 0) {
      throw new Error('messages must be a non-empty array');
    }

    let ragContext = input.ragContext;
    if (!ragContext || ragContext.length === 0) {
      const lastUserMsg = [...input.messages].reverse().find((m) => m.role === 'user' && m.content.trim());
      if (lastUserMsg && input.workspaceId !== 'none') {
        try {
          const allWs = await supervisor.listWorkspaces();
          const targets = input.workspaceId
            ? allWs.filter((w) => w.id === input.workspaceId && w.ragEnabled)
            : allWs.filter((w) => w.ragEnabled);

          const collected: NonNullable<ChatStartStreamInput['ragContext']> = [];
          for (const ws of targets.slice(0, 3)) {
            const st = await supervisor.getRagStatus(ws.id);
            if (!st.available || st.indexedChunks <= 0) continue;
            const res = await supervisor.queryRag(ws.id, lastUserMsg.content.trim(), 5);
            if (res.chunks.length > 0) {
              collected.push(...res.chunks);
            }
          }
          collected.sort((a, b) => b.score - a.score);
          if (collected.length > 0) {
            ragContext = collected.slice(0, 6);
          }
        } catch {
          // Do not block chat if no workspace has embeddings configured yet
        }
      }
    }

    gateway.startChatStream({ ...input, requestId, ragContext }, (evt) => {
      const win = getWindow();
      if (win && !win.isDestroyed()) {
        win.webContents.send(IPC_CHANNELS.EVT_CHAT_STREAM, evt);
      }
    });
    return { accepted: true };
  });

  handle(IPC_CHANNELS.CHAT_CANCEL_STREAM, (_e, requestId: string) => {
    return { canceled: gateway.cancelChatStream(assertNonEmptyString(requestId, 'requestId')) };
  });

  handle(IPC_CHANNELS.TOOL_EXECUTE, async (_e, input: ExecuteToolInput) => {
    const isWebTool =
      input?.toolKind === 'BROWSER_NAVIGATE' ||
      input?.toolKind === 'BROWSER_ACTION' ||
      input?.toolKind === 'WEB_SEARCH';
    const workspaceId = isWebTool
      ? (input?.workspaceId || '').trim()
      : assertNonEmptyString(input?.workspaceId, 'workspaceId');
    const sessionId = assertNonEmptyString(input?.sessionId || 'desktop-main', 'sessionId');
    if (
      ![
        'FS_READ',
        'FS_WRITE',
        'FS_DELETE',
        'SHELL_EXEC',
        'BROWSER_NAVIGATE',
        'BROWSER_ACTION',
        'WEB_SEARCH'
      ].includes(input?.toolKind)
    ) {
      throw new Error('Invalid toolKind');
    }
    const events = await supervisor.executeTool({ ...input, workspaceId, sessionId }, (evt) => {
      const win = getWindow();
      if (win && !win.isDestroyed()) {
        win.webContents.send(IPC_CHANNELS.EVT_TOOL_EVENT, evt);
      }
    });
    return { events };
  });

  handle(
    IPC_CHANNELS.PERMISSION_DECIDE,
    (_e, input: { permissionRequestId: string; decision: PermissionDecisionValue; reason?: string }) => {
      const id = assertNonEmptyString(input?.permissionRequestId, 'permissionRequestId');
      if (!['ALLOW_ONCE', 'ALLOW_SESSION', 'DENY'].includes(input?.decision)) {
        throw new Error('Invalid permission decision');
      }
      return supervisor.submitPermissionDecision(id, input.decision, input?.reason || '');
    }
  );

  handle(IPC_CHANNELS.RAG_INDEX, (_e, input: { workspaceId: string; forceRebuild?: boolean }) => {
    const workspaceId = assertNonEmptyString(input?.workspaceId, 'workspaceId');
    return supervisor.indexWorkspace(workspaceId, Boolean(input?.forceRebuild), (evt) => {
      const win = getWindow();
      if (win && !win.isDestroyed()) {
        win.webContents.send(IPC_CHANNELS.EVT_RAG_PROGRESS, evt);
      }
    });
  });

  handle(IPC_CHANNELS.RAG_STATUS, (_e, workspaceId: string) => {
    return supervisor.getRagStatus(assertNonEmptyString(workspaceId, 'workspaceId'));
  });

  handle(IPC_CHANNELS.RAG_QUERY, (_e, input: { workspaceId: string; query: string; topK?: number }) => {
    return supervisor.queryRag(
      assertNonEmptyString(input?.workspaceId, 'workspaceId'),
      assertNonEmptyString(input?.query, 'query'),
      input?.topK ?? 8
    );
  });

  handle(IPC_CHANNELS.BROWSER_RUN, (_e, input: BrowserActionInput) => {
    const url = assertNonEmptyString(input?.url, 'url');
    return supervisor.runBrowserAction({ ...input, url });
  });

  handle(IPC_CHANNELS.WEB_SEARCH, (_e, input: WebSearchInput) => {
    const query = assertNonEmptyString(input?.query, 'query');
    return gateway.webSearch({ ...input, query });
  });

  handle(IPC_CHANNELS.AUTH_START_OAUTH, async (_e, provider: 'google') => {
    if (provider !== 'google') {
      throw new Error('Unsupported OAuth provider');
    }
    const clientId = (process.env.GOOGLE_CLIENT_ID || DEFAULT_GOOGLE_CLIENT_ID).trim();
    const publicGatewayHttp = (process.env.VERSUS_PUBLIC_URL || DEFAULT_VPS_PUBLIC_URL).trim().replace(/\/+$/, '');
    const verifier = crypto.randomBytes(32).toString('base64url');
    const challenge = crypto.createHash('sha256').update(verifier).digest('base64url');
    const state = crypto.randomBytes(24).toString('base64url');
    const redirectUri = `${publicGatewayHttp}/auth/google/callback`;

    await supervisor.storeSecret(AUTH_SECRET_NS, 'pkce_verifier', verifier);
    await supervisor.storeSecret(AUTH_SECRET_NS, 'oauth_state', state);
    await supervisor.storeSecret(AUTH_SECRET_NS, 'redirect_uri', redirectUri);

    const authUrl = new URL((process.env.VERSUS_GOOGLE_AUTH_URL || 'https://accounts.google.com/o/oauth2/v2/auth').trim());
    authUrl.searchParams.set('client_id', clientId);
    authUrl.searchParams.set('redirect_uri', redirectUri);
    authUrl.searchParams.set('response_type', 'code');
    authUrl.searchParams.set('scope', 'openid email profile');
    authUrl.searchParams.set('state', state);
    authUrl.searchParams.set('code_challenge', challenge);
    authUrl.searchParams.set('code_challenge_method', 'S256');
    await shell.openExternal(authUrl.toString());
    return { started: true, authorizeUrl: authUrl.toString() };
  });

  handle(
    IPC_CHANNELS.AUTH_EXCHANGE_CODE,
    (_e, input: { provider?: 'google'; code: string; state?: string; codeVerifier?: string; redirectUri?: string }) => {
      return completeOAuthCodeExchange(supervisor, gateway, input);
    }
  );

  handle(
    IPC_CHANNELS.AUTH_LOGIN_PASSWORD,
    async (_e, input: { login: string; password: string }) => {
      const login = assertNonEmptyString(input?.login, 'login');
      const password = assertNonEmptyString(input?.password, 'password');
      const pair = await gateway.loginWithPassword(login, password, `versus-desktop-${process.platform}`);
      await supervisor.storeSecret(AUTH_SECRET_NS, 'access_token', pair.accessToken);
      await supervisor.storeSecret(AUTH_SECRET_NS, 'refresh_token', pair.refreshToken);
      return {
        authenticated: true,
        user: pair.user,
        accessExpiresAtUnix: pair.accessExpiresAtUnix
      };
    }
  );

  handle(
    IPC_CHANNELS.AUTH_REGISTER_PASSWORD,
    async (_e, input: { username: string; email: string; password: string }) => {
      const username = assertNonEmptyString(input?.username, 'username');
      const email = assertNonEmptyString(input?.email, 'email');
      const password = assertNonEmptyString(input?.password, 'password');
      const pair = await gateway.registerWithPassword(
        username,
        email,
        password,
        `versus-desktop-${process.platform}`
      );
      await supervisor.storeSecret(AUTH_SECRET_NS, 'access_token', pair.accessToken);
      await supervisor.storeSecret(AUTH_SECRET_NS, 'refresh_token', pair.refreshToken);
      return {
        authenticated: true,
        user: pair.user,
        accessExpiresAtUnix: pair.accessExpiresAtUnix
      };
    }
  );

  handle(IPC_CHANNELS.AUTH_REFRESH, async () => {
    const refSec = await supervisor.getSecret(AUTH_SECRET_NS, 'refresh_token');
    if (!refSec.found || !refSec.value) {
      return { authenticated: false, user: null };
    }
    try {
      const pair = await gateway.refreshSession(refSec.value);
      await supervisor.storeSecret(AUTH_SECRET_NS, 'access_token', pair.accessToken);
      await supervisor.storeSecret(AUTH_SECRET_NS, 'refresh_token', pair.refreshToken);
      return {
        authenticated: true,
        user: pair.user,
        accessExpiresAtUnix: pair.accessExpiresAtUnix
      };
    } catch {
      gateway.setAccessToken('');
      await supervisor.deleteSecret(AUTH_SECRET_NS, 'access_token').catch(() => {});
      await supervisor.deleteSecret(AUTH_SECRET_NS, 'refresh_token').catch(() => {});
      return { authenticated: false, user: null };
    }
  });

  handle(IPC_CHANNELS.AUTH_GET_USER, async () => {
    if (gateway.getAccessToken()) {
      try {
        const user = await gateway.getCurrentUser();
        return { authenticated: true, user };
      } catch {
        // Fallback to vault restore/refresh
      }
    }
    return restoreGatewaySessionFromVault(supervisor, gateway);
  });

  handle(IPC_CHANNELS.AUTH_LOGOUT, async () => {
    const refSec = await supervisor.getSecret(AUTH_SECRET_NS, 'refresh_token').catch(() => ({ found: false, value: '' }));
    if (gateway.getAccessToken()) {
      await gateway.revokeSession(refSec.found ? refSec.value : '', false).catch(() => {});
    }
    gateway.setAccessToken('');
    await supervisor.deleteSecret(AUTH_SECRET_NS, 'access_token').catch(() => {});
    await supervisor.deleteSecret(AUTH_SECRET_NS, 'refresh_token').catch(() => {});
    return { loggedOut: true };
  });

  handle(
    IPC_CHANNELS.SYNC_MESSAGES,
    (_e, input: { sessionId: string; sinceUnix?: number; pushMessages?: SyncMessageDTO[] }) => {
      return gateway.syncMessages({
        sessionId: assertNonEmptyString(input?.sessionId || 'desktop-main', 'sessionId'),
        sinceUnix: input?.sinceUnix ?? 0,
        pushMessages: input?.pushMessages ?? []
      });
    }
  );

  handle(IPC_CHANNELS.SHELL_OPEN_EXTERNAL, async (_e, rawUrl: string) => {
    const urlStr = assertNonEmptyString(rawUrl, 'url');
    if (!isAllowedExternalUrl(urlStr)) {
      throw new Error('Blocked external URL protocol');
    }
    await shell.openExternal(urlStr);
    return { opened: true };
  });

  handle(IPC_CHANNELS.UPDATER_RESTART, () => {
    return { triggered: onRequestUpdateRestart() };
  });
}
