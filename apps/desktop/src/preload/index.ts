import { contextBridge, ipcRenderer, type IpcRendererEvent } from 'electron';
import {
  IPC_CHANNELS,
  type AgentEventDTO,
  type AuthCallbackDTO,
  type ChatStreamEventDTO,
  type PermissionPromptDTO,
  type RagIndexProgressDTO,
  type ToolExecutionEventDTO,
  type UpdateStatusDTO,
  type VersusDesktopAPI
} from '../shared/ipc';

function subscribe<T>(channel: string, cb: (payload: T) => void): () => void {
  const listener = (_event: IpcRendererEvent, payload: T): void => {
    cb(payload);
  };
  ipcRenderer.on(channel, listener);
  return () => {
    ipcRenderer.removeListener(channel, listener);
  };
}

const versusAPI: VersusDesktopAPI = {
  getAgentHealth: () => ipcRenderer.invoke(IPC_CHANNELS.AGENT_HEALTH),
  getSystemSpecs: () => ipcRenderer.invoke(IPC_CHANNELS.AGENT_SPECS),
  listWorkspaces: () => ipcRenderer.invoke(IPC_CHANNELS.WORKSPACE_LIST),
  registerWorkspace: (input) => ipcRenderer.invoke(IPC_CHANNELS.WORKSPACE_REGISTER, input),
  removeWorkspace: (id) => ipcRenderer.invoke(IPC_CHANNELS.WORKSPACE_REMOVE, id),
  pickDirectory: () => ipcRenderer.invoke(IPC_CHANNELS.WORKSPACE_PICK_DIR),
  storeSecret: (input) => ipcRenderer.invoke(IPC_CHANNELS.SECRET_STORE, input),
  hasSecret: (input) => ipcRenderer.invoke(IPC_CHANNELS.SECRET_HAS, input),
  deleteSecret: (input) => ipcRenderer.invoke(IPC_CHANNELS.SECRET_DELETE, input),
  listAuditEvents: (input) => ipcRenderer.invoke(IPC_CHANNELS.AUDIT_LIST, input),

  getGatewayHealth: () => ipcRenderer.invoke(IPC_CHANNELS.GATEWAY_HEALTH),
  listProviders: () => ipcRenderer.invoke(IPC_CHANNELS.GATEWAY_PROVIDERS),
  listModels: () => ipcRenderer.invoke(IPC_CHANNELS.GATEWAY_MODELS),
  setGatewayAddress: (address) => ipcRenderer.invoke(IPC_CHANNELS.GATEWAY_SET_ADDR, address),

  startChatStream: (input) => ipcRenderer.invoke(IPC_CHANNELS.CHAT_START_STREAM, input),
  cancelChatStream: (requestId) => ipcRenderer.invoke(IPC_CHANNELS.CHAT_CANCEL_STREAM, requestId),
  executeTool: (input) => ipcRenderer.invoke(IPC_CHANNELS.TOOL_EXECUTE, input),
  decidePermission: (input) => ipcRenderer.invoke(IPC_CHANNELS.PERMISSION_DECIDE, input),
  indexWorkspace: (input) => ipcRenderer.invoke(IPC_CHANNELS.RAG_INDEX, input),
  getRagStatus: (workspaceId) => ipcRenderer.invoke(IPC_CHANNELS.RAG_STATUS, workspaceId),
  queryRag: (input) => ipcRenderer.invoke(IPC_CHANNELS.RAG_QUERY, input),
  runBrowserAction: (input) => ipcRenderer.invoke(IPC_CHANNELS.BROWSER_RUN, input),
  webSearch: (input) => ipcRenderer.invoke(IPC_CHANNELS.WEB_SEARCH, input),

  startOAuth: (provider) => ipcRenderer.invoke(IPC_CHANNELS.AUTH_START_OAUTH, provider),
  exchangeOAuthCode: (input) => ipcRenderer.invoke(IPC_CHANNELS.AUTH_EXCHANGE_CODE, input),
  loginPassword: (input) => ipcRenderer.invoke(IPC_CHANNELS.AUTH_LOGIN_PASSWORD, input),
  registerPassword: (input) => ipcRenderer.invoke(IPC_CHANNELS.AUTH_REGISTER_PASSWORD, input),
  refreshAuthSession: () => ipcRenderer.invoke(IPC_CHANNELS.AUTH_REFRESH),
  getCurrentUser: () => ipcRenderer.invoke(IPC_CHANNELS.AUTH_GET_USER),
  logout: () => ipcRenderer.invoke(IPC_CHANNELS.AUTH_LOGOUT),
  syncMessages: (input) => ipcRenderer.invoke(IPC_CHANNELS.SYNC_MESSAGES, input),
  openExternal: (url) => ipcRenderer.invoke(IPC_CHANNELS.SHELL_OPEN_EXTERNAL, url),
  restartToUpdate: () => ipcRenderer.invoke(IPC_CHANNELS.UPDATER_RESTART),

  onAgentEvent: (cb) => subscribe<AgentEventDTO>(IPC_CHANNELS.EVT_AGENT_EVENT, cb),
  onChatStream: (cb) => subscribe<ChatStreamEventDTO>(IPC_CHANNELS.EVT_CHAT_STREAM, cb),
  onToolEvent: (cb) => subscribe<ToolExecutionEventDTO>(IPC_CHANNELS.EVT_TOOL_EVENT, cb),
  onPermissionPrompt: (cb) => subscribe<PermissionPromptDTO>(IPC_CHANNELS.EVT_PERMISSION_PROMPT, cb),
  onRagProgress: (cb) => subscribe<RagIndexProgressDTO>(IPC_CHANNELS.EVT_RAG_PROGRESS, cb),
  onAuthCallback: (cb) => subscribe<AuthCallbackDTO>(IPC_CHANNELS.EVT_AUTH_CALLBACK, cb),
  onUpdateStatus: (cb) => subscribe<UpdateStatusDTO>(IPC_CHANNELS.EVT_UPDATE_STATUS, cb)
};

contextBridge.exposeInMainWorld('versusAPI', versusAPI);
