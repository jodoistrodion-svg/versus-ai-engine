export const IPC_CHANNELS = {
  AGENT_HEALTH: 'versus:agent:health',
  AGENT_SPECS: 'versus:agent:specs',
  WORKSPACE_LIST: 'versus:workspace:list',
  WORKSPACE_REGISTER: 'versus:workspace:register',
  WORKSPACE_REMOVE: 'versus:workspace:remove',
  WORKSPACE_PICK_DIR: 'versus:workspace:pickDir',
  SECRET_STORE: 'versus:secret:store',
  SECRET_HAS: 'versus:secret:has',
  SECRET_DELETE: 'versus:secret:delete',
  AUDIT_LIST: 'versus:audit:list',
  GATEWAY_HEALTH: 'versus:gateway:health',
  GATEWAY_PROVIDERS: 'versus:gateway:providers',
  GATEWAY_MODELS: 'versus:gateway:models',
  GATEWAY_SET_ADDR: 'versus:gateway:setAddr',
  CHAT_START_STREAM: 'versus:chat:startStream',
  CHAT_CANCEL_STREAM: 'versus:chat:cancelStream',
  TOOL_EXECUTE: 'versus:tool:execute',
  PERMISSION_DECIDE: 'versus:permission:decide',
  RAG_INDEX: 'versus:rag:index',
  RAG_STATUS: 'versus:rag:status',
  RAG_QUERY: 'versus:rag:query',
  BROWSER_RUN: 'versus:browser:run',
  WEB_SEARCH: 'versus:search:web',
  AUTH_START_OAUTH: 'versus:auth:startOAuth',
  AUTH_EXCHANGE_CODE: 'versus:auth:exchangeCode',
  AUTH_LOGIN_PASSWORD: 'versus:auth:loginPassword',
  AUTH_REGISTER_PASSWORD: 'versus:auth:registerPassword',
  AUTH_REFRESH: 'versus:auth:refresh',
  AUTH_GET_USER: 'versus:auth:getUser',
  AUTH_LOGOUT: 'versus:auth:logout',
  SYNC_MESSAGES: 'versus:sync:messages',
  SHELL_OPEN_EXTERNAL: 'versus:shell:openExternal',
  UPDATER_RESTART: 'versus:updater:restart',

  EVT_AGENT_EVENT: 'versus:evt:agent',
  EVT_CHAT_STREAM: 'versus:evt:chatStream',
  EVT_TOOL_EVENT: 'versus:evt:tool',
  EVT_PERMISSION_PROMPT: 'versus:evt:permissionPrompt',
  EVT_RAG_PROGRESS: 'versus:evt:ragProgress',
  EVT_AUTH_CALLBACK: 'versus:evt:authCallback',
  EVT_UPDATE_STATUS: 'versus:evt:updateStatus'
} as const;

export interface AgentHealthDTO {
  service: string;
  version: string;
  status: string;
  uptimeSeconds: number;
  metadata: Record<string, string>;
}

export interface SystemSpecsDTO {
  os: string;
  arch: string;
  hostname: string;
  username: string;
  cpuCores: number;
  ramTotalBytes: number;
  ramFreeBytes: number;
  agentVersion: string;
  runtime: string;
}

export interface WorkspaceDTO {
  id: string;
  name: string;
  rootPath: string;
  ragEnabled: boolean;
  createdAtUnix: number;
  updatedAtUnix: number;
}

export interface AuditEventDTO {
  id: string;
  timestampUnix: number;
  workspaceId: string;
  sessionId: string;
  toolKind: number;
  target: string;
  payloadJson: string;
  decision: number;
  outcome: string;
  errorMessage: string;
  durationMs: number;
}

export interface ProviderSummaryDTO {
  id: number;
  slug: string;
  name: string;
  tier: string;
  protocol: string;
  defaultModel: string;
  hasKey: boolean;
  circuitState: string;
  failures: number;
  successes: number;
}

export interface ModelDescriptorDTO {
  id: string;
  ownedBy: string;
  object: string;
}

export interface GatewayHealthDTO {
  service: string;
  version: string;
  status: string;
  uptimeSeconds: number;
  federationHealthy: boolean;
  federationTotalProviders: number;
  federationStatus: string;
  address: string;
}

export interface ChatMessageInput {
  role: 'system' | 'user' | 'assistant';
  content: string;
  name?: string;
}

export interface RagChunkDTO {
  chunkId: string;
  workspaceId: string;
  filePath: string;
  startLine: number;
  endLine: number;
  symbolName: string;
  language: string;
  content: string;
  score: number;
  bm25Score: number;
  vectorScore: number;
}

export interface ChatStartStreamInput {
  requestId: string;
  model: string;
  messages: ChatMessageInput[];
  sessionId: string;
  workspaceId?: string;
  clientEnv?: string;
  temperature?: number;
  maxTokens?: number;
  ragContext?: RagChunkDTO[];
}

export interface ChatStreamEventDTO {
  requestId: string;
  model: string;
  providerSlug: string;
  deltaContent: string;
  finishReason: string;
  done: boolean;
  error?: string;
}

export type PermissionDecisionValue = 'ALLOW_ONCE' | 'ALLOW_SESSION' | 'DENY';

export type ToolKindName =
  | 'FS_READ'
  | 'FS_WRITE'
  | 'FS_DELETE'
  | 'SHELL_EXEC'
  | 'BROWSER_NAVIGATE'
  | 'BROWSER_ACTION'
  | 'WEB_SEARCH';

export interface BrowserActionInput {
  sessionId?: string;
  workspaceId?: string;
  action: 'navigate' | 'extract' | 'scrape' | 'screenshot' | 'click' | 'evaluate';
  url: string;
  selector?: string;
  script?: string;
  timeoutSeconds?: number;
}

export interface BrowserActionResultDTO {
  title: string;
  finalUrl: string;
  textContent: string;
  htmlSnippet: string;
  screenshotPngBase64: string;
  evalResultJson: string;
}

export interface WebSearchInput {
  query: string;
  maxResults?: number;
  engines?: string[];
  language?: string;
}

export interface WebSearchHitDTO {
  title: string;
  url: string;
  snippet: string;
  engine: string;
  publishedAt: string;
}

export interface WebSearchResultDTO {
  query: string;
  providerUsed: string;
  results: WebSearchHitDTO[];
  durationMs: number;
}

export interface ExecuteToolInput {
  workspaceId: string;
  sessionId: string;
  toolKind: ToolKindName;
  target?: string;
  command?: string;
  args?: string[];
  fileContent?: string;
  timeoutSeconds?: number;
}

export interface ToolExecutionEventDTO {
  executionId: string;
  status: string;
  permissionRequestId: string;
  stdoutChunk: string;
  stderrChunk: string;
  exitCode: number;
  errorMessage: string;
  timestampUnix: number;
}

export interface PermissionPromptDTO {
  permissionRequestId: string;
  sessionId: string;
  workspaceId: string;
  toolKind: string;
  target: string;
  payloadPreview: string;
}

export interface RagStatusDTO {
  available: boolean;
  state: string;
  watcherActive: boolean;
  message?: string;
  indexedFiles: number;
  indexedChunks: number;
  lastIndexedUnix: number;
}

export interface RagIndexProgressDTO {
  workspaceId: string;
  state: string;
  filesScanned: number;
  filesIndexed: number;
  chunksIndexed: number;
  currentFile: string;
}

export interface RagQueryResultDTO {
  available: boolean;
  message?: string;
  chunks: RagChunkDTO[];
  durationMs: number;
}

export interface AgentEventDTO {
  eventId: string;
  topic: string;
  sessionId: string;
  timestampUnix: number;
  payloadJson: string;
}

export interface UserProfileDTO {
  id: string;
  email: string;
  displayName: string;
  avatarUrl: string;
  role: string;
  dailyTokenQuota: number;
  dailyTokensUsed: number;
}

export interface AuthStatusDTO {
  authenticated: boolean;
  user: UserProfileDTO | null;
  accessExpiresAtUnix?: number;
}

export interface SyncMessageDTO {
  id: string;
  sessionId: string;
  role: string;
  content: string;
  model: string;
  createdAtUnix: number;
}

export interface AuthCallbackDTO {
  provider: string;
  code?: string;
  state?: string;
  email?: string;
  user?: string;
  avatar?: string;
  error?: string;
  rawUrl?: string;
  profile?: UserProfileDTO;
}

export interface UpdateStatusDTO {
  state: 'idle' | 'checking' | 'available' | 'not-available' | 'downloading' | 'downloaded' | 'error';
  version?: string;
  percent?: number;
  bytesPerSecond?: number;
  transferred?: number;
  total?: number;
  releaseDate?: string;
  error?: string;
}

export interface VersusDesktopAPI {
  getAgentHealth(): Promise<AgentHealthDTO>;
  getSystemSpecs(): Promise<SystemSpecsDTO>;
  listWorkspaces(): Promise<WorkspaceDTO[]>;
  registerWorkspace(input: { name: string; rootPath: string; ragEnabled: boolean }): Promise<WorkspaceDTO>;
  removeWorkspace(id: string): Promise<{ removed: boolean }>;
  pickDirectory(): Promise<{ canceled: boolean; path: string | null }>;
  storeSecret(input: { namespace: string; key: string; value: string }): Promise<{ stored: boolean; backend: string }>;
  hasSecret(input: { namespace: string; key: string }): Promise<{ found: boolean; backend: string }>;
  deleteSecret(input: { namespace: string; key: string }): Promise<{ deleted: boolean }>;
  listAuditEvents(input: { workspaceId?: string; sessionId?: string; limit?: number; offset?: number }): Promise<AuditEventDTO[]>;

  getGatewayHealth(): Promise<GatewayHealthDTO>;
  listProviders(): Promise<{ total: number; providers: ProviderSummaryDTO[] }>;
  listModels(): Promise<ModelDescriptorDTO[]>;
  setGatewayAddress(address: string): Promise<{ address: string }>;

  startChatStream(input: ChatStartStreamInput): Promise<{ accepted: boolean }>;
  cancelChatStream(requestId: string): Promise<{ canceled: boolean }>;
  executeTool(input: ExecuteToolInput): Promise<{ events: ToolExecutionEventDTO[] }>;
  decidePermission(input: { permissionRequestId: string; decision: PermissionDecisionValue; reason?: string }): Promise<{ accepted: boolean }>;
  indexWorkspace(input: { workspaceId: string; forceRebuild?: boolean }): Promise<RagStatusDTO>;
  getRagStatus(workspaceId: string): Promise<RagStatusDTO>;
  queryRag(input: { workspaceId: string; query: string; topK?: number }): Promise<RagQueryResultDTO>;
  runBrowserAction(input: BrowserActionInput): Promise<BrowserActionResultDTO>;
  webSearch(input: WebSearchInput): Promise<WebSearchResultDTO>;

  startOAuth(provider: 'google'): Promise<{ started: boolean; message?: string; authorizeUrl?: string }>;
  exchangeOAuthCode(input: { provider?: 'google'; code: string; state?: string; codeVerifier?: string; redirectUri?: string }): Promise<AuthStatusDTO>;
  loginPassword(input: { login: string; password: string }): Promise<AuthStatusDTO>;
  registerPassword(input: { username: string; email: string; password: string }): Promise<AuthStatusDTO>;
  refreshAuthSession(): Promise<AuthStatusDTO>;
  getCurrentUser(): Promise<AuthStatusDTO>;
  logout(): Promise<{ loggedOut: boolean }>;
  syncMessages(input: { sessionId: string; sinceUnix?: number; pushMessages?: SyncMessageDTO[] }): Promise<{ messages: SyncMessageDTO[]; serverTimeUnix: number }>;
  openExternal(url: string): Promise<{ opened: boolean }>;
  restartToUpdate(): Promise<{ triggered: boolean }>;

  onAgentEvent(cb: (evt: AgentEventDTO) => void): () => void;
  onChatStream(cb: (evt: ChatStreamEventDTO) => void): () => void;
  onToolEvent(cb: (evt: ToolExecutionEventDTO) => void): () => void;
  onPermissionPrompt(cb: (evt: PermissionPromptDTO) => void): () => void;
  onRagProgress(cb: (evt: RagIndexProgressDTO) => void): () => void;
  onAuthCallback(cb: (evt: AuthCallbackDTO) => void): () => void;
  onUpdateStatus(cb: (evt: UpdateStatusDTO) => void): () => void;
}
