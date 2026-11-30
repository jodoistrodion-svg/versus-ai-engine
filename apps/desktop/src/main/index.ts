import crypto from 'node:crypto';
import http from 'node:http';
import { app, BrowserWindow, Menu, shell } from 'electron';
import fs from 'node:fs';
import path from 'node:path';
import {
  IPC_CHANNELS,
  type AuthCallbackDTO,
  type PermissionPromptDTO,
  type RagIndexProgressDTO,
  type UpdateStatusDTO
} from '../shared/ipc';
import { LocalAgentSupervisor, resolveLocalAgentBinary } from './agentSupervisor';
import { CloudGatewayBridge } from './gatewayClient';
import {
  completeOAuthCodeExchange,
  isAllowedExternalUrl,
  registerIpcHandlers,
  restoreGatewaySessionFromVault
} from './ipcHandlers';
import { AppUpdaterManager } from './updater';

const isSmokeTest = process.argv.includes('--smoke-test');
const isUpdaterTest = process.argv.includes('--updater-test');
const isHeadlessTest = isSmokeTest || isUpdaterTest;

app.setName('Versus AI');
app.setPath(
  'userData',
  isHeadlessTest
    ? path.join(app.getPath('temp'), `versus-headless-userdata-${process.pid}`)
    : path.join(app.getPath('appData'), 'Versus AI v3')
);
Menu.setApplicationMenu(null);

let mainWindow: BrowserWindow | null = null;
let supervisor: LocalAgentSupervisor | null = null;
let gateway: CloudGatewayBridge | null = null;
let updater: AppUpdaterManager | null = null;
let shutdownPromise: Promise<void> | null = null;
let cleanupCompleted = false;

function registerDeepLinks(): void {
  for (const scheme of ['versusai', 'versus']) {
    if (process.defaultApp && process.argv.length >= 2) {
      app.setAsDefaultProtocolClient(scheme, process.execPath, [path.resolve(process.argv[1])]);
    } else {
      app.setAsDefaultProtocolClient(scheme);
    }
  }
}

export function parseDeepLinkPayload(rawUrl: string): AuthCallbackDTO | null {
  try {
    const cleaned = rawUrl.trim().replace(/^["']|["']$/g, '');
    if (!cleaned.startsWith('versusai://') && !cleaned.startsWith('versus://')) {
      return null;
    }
    const u = new URL(cleaned);
    return {
      provider: 'google',
      code: u.searchParams.get('code') || undefined,
      state: u.searchParams.get('state') || undefined,
      email: u.searchParams.get('email') || undefined,
      user: u.searchParams.get('user') || undefined,
      avatar: u.searchParams.get('avatar') || undefined,
      error: u.searchParams.get('error') || undefined,
      rawUrl: cleaned
    };
  } catch {
    return null;
  }
}

function forwardDeepLink(rawUrl: string): void {
  const payload = parseDeepLinkPayload(rawUrl);
  if (!payload || !mainWindow || mainWindow.isDestroyed()) return;
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.focus();

  if (payload.code && supervisor && gateway) {
    void completeOAuthCodeExchange(supervisor, gateway, {
      provider: 'google',
      code: payload.code,
      state: payload.state
    })
      .then((res) => {
        if (mainWindow && !mainWindow.isDestroyed()) {
          mainWindow.webContents.send(IPC_CHANNELS.EVT_AUTH_CALLBACK, {
            ...payload,
            code: undefined,
            email: res.user?.email || payload.email,
            user: res.user?.displayName || payload.user,
            avatar: res.user?.avatarUrl || payload.avatar,
            profile: res.user || undefined
          });
        }
      })
      .catch((err) => {
        if (mainWindow && !mainWindow.isDestroyed()) {
          mainWindow.webContents.send(IPC_CHANNELS.EVT_AUTH_CALLBACK, {
            ...payload,
            code: undefined,
            error: err instanceof Error ? err.message : String(err)
          });
        }
      });
    return;
  }

  mainWindow.webContents.send(IPC_CHANNELS.EVT_AUTH_CALLBACK, payload);
}

async function shutdownAll(): Promise<void> {
  if (cleanupCompleted) return;
  if (!shutdownPromise) {
    shutdownPromise = (async () => {
      try {
        gateway?.close();
      } catch {
        // ignore
      }
      if (supervisor) {
        await supervisor.stop();
      }
      cleanupCompleted = true;
    })();
  }
  await shutdownPromise;
}

function forceCleanupSync(): void {
  try {
    gateway?.close();
  } catch {
    // ignore
  }
  try {
    supervisor?.forceKillSync();
  } catch {
    // ignore
  }
  cleanupCompleted = true;
}

function resolveWindowIconPath(): string | undefined {
  const candidates =
    process.platform === 'win32'
      ? [
          path.join(process.resourcesPath || '', 'icon.ico'),
          path.join(app.getAppPath(), 'resources', 'icon.ico'),
          path.resolve(__dirname, '../../resources/icon.ico'),
          path.join(process.resourcesPath || '', 'icon.png'),
          path.resolve(__dirname, '../../resources/icon.png')
        ]
      : [
          path.join(process.resourcesPath || '', 'icon.png'),
          path.join(app.getAppPath(), 'resources', 'icon.png'),
          path.resolve(__dirname, '../../resources/icon.png')
        ];
  return candidates.find((p) => p && fs.existsSync(p));
}

async function createMainWindow(): Promise<BrowserWindow> {
  const iconPath = resolveWindowIconPath();
  const win = new BrowserWindow({
    width: 1220,
    height: 820,
    minWidth: 900,
    minHeight: 620,
    show: !isHeadlessTest,
    autoHideMenuBar: true,
    backgroundColor: '#090A0B',
    title: 'Versus — Intelligence Federation',
    icon: iconPath,
    webPreferences: {
      preload: path.join(__dirname, '../preload/index.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
      allowRunningInsecureContent: false
    }
  });
  win.setMenuBarVisibility(false);
  win.removeMenu();

  win.webContents.setWindowOpenHandler(({ url }) => {
    if (isAllowedExternalUrl(url)) {
      shell.openExternal(url).catch(() => {});
    }
    return { action: 'deny' };
  });

  win.webContents.on('will-navigate', (event, targetUrl) => {
    const devServerUrl = process.env['ELECTRON_RENDERER_URL'];
    if (devServerUrl && targetUrl.startsWith(devServerUrl)) return;
    if (targetUrl.startsWith('file://')) return;
    event.preventDefault();
  });

  win.on('closed', () => {
    if (mainWindow === win) {
      mainWindow = null;
    }
  });

  // Publish the BrowserWindow before loading the renderer so its first IPC calls
  // can be authenticated against the active main frame.
  mainWindow = win;
  try {
    const devUrl = process.env['ELECTRON_RENDERER_URL'];
    if (!app.isPackaged && devUrl) {
      await win.loadURL(devUrl);
    } else {
      await win.loadFile(path.join(__dirname, '../renderer/index.html'));
    }
  } catch (error) {
    if (mainWindow === win) mainWindow = null;
    win.destroy();
    throw error;
  }

  return win;
}

async function runSmokeTest(win: BrowserWindow): Promise<void> {
  const probeScript = `(async () => {
    const cspViolations = [];
    document.addEventListener('securitypolicyviolation', (e) => {
      cspViolations.push({ directive: e.violatedDirective, blockedURI: e.blockedURI });
    });
    const hasAPI = typeof window.versusAPI === 'object' && window.versusAPI !== null;
    const nodeExposed = typeof window.require !== 'undefined' || typeof window.process !== 'undefined';
    const health = await window.versusAPI.getAgentHealth();
    const specs = await window.versusAPI.getSystemSpecs();
    const rag = await window.versusAPI.getRagStatus('smoke-ws');
    await new Promise((r) => setTimeout(r, 350));
    const videos = Array.from(document.querySelectorAll('video.video-bg')).map((v) => ({
      src: v.currentSrc || v.querySelector('source')?.getAttribute('src') || '',
      error: v.error ? v.error.code : 0
    }));
    const imgs = Array.from(document.querySelectorAll('img')).map((img) => ({
      src: img.getAttribute('src') || '',
      complete: img.complete,
      naturalWidth: img.naturalWidth
    }));
    const hasGooFilter = Boolean(document.getElementById('goo') && document.getElementById('dotgoo'));
    const hasGlassSidebar = Boolean(document.querySelector('.sidebar-container'));
    const hasChatInputPill = Boolean(document.querySelector('.chat-input-pill'));
    const hasLegacyLogin = Boolean(document.getElementById('stepLogin') && document.getElementById('stepRegister') && document.getElementById('stepDialog'));
    const htmlSnapshot = document.documentElement.innerHTML;
    const forbiddenStrings = [
      'windows-dpapi',
      'Workspaces / RAG',
      'Audit & Events',
      'Sandboxed Tool Runner',
      'Auto-update error',
      'Cloud Gateway gRPC',
      'OAuth Sign In',
      'RAG: auto',
      'Model: auto (Federation)'
    ].filter((s) => htmlSnapshot.includes(s));
    return {
      hasAPI,
      nodeExposed,
      health,
      specs,
      rag,
      cspViolations,
      videos,
      imgs,
      hasGooFilter,
      hasGlassSidebar,
      hasChatInputPill,
      hasLegacyLogin,
      forbiddenStrings
    };
  })()`;

  const res = (await win.webContents.executeJavaScript(probeScript)) as {
    hasAPI: boolean;
    nodeExposed: boolean;
    health: { status: string; metadata: Record<string, string> };
    specs: { cpuCores: number; runtime: string };
    rag: { available: boolean; state: string; watcherActive: boolean };
    cspViolations: Array<{ directive: string; blockedURI: string }>;
    videos: Array<{ src: string; error: number }>;
    imgs: Array<{ src: string; complete: boolean; naturalWidth: number }>;
    hasGooFilter: boolean;
    hasGlassSidebar: boolean;
    hasChatInputPill: boolean;
    hasLegacyLogin: boolean;
    forbiddenStrings: string[];
  };

  if (!res.hasAPI) throw new Error('window.versusAPI missing in sandboxed renderer');
  if (res.nodeExposed) throw new Error('Node primitives leaked into renderer despite sandbox: true');
  if (res.health.status !== 'healthy') throw new Error(`unexpected health: ${res.health.status}`);
  if (res.health.metadata.sqlite_journal_mode !== 'wal') throw new Error('SQLite WAL not reported');
  if (res.specs.cpuCores <= 0) throw new Error('SystemSpecs cpuCores invalid');
  if (!res.rag.available || res.rag.state !== 'IDLE') {
    throw new Error(`Expected live IDLE RAG state in Phase 4, got available=${res.rag.available} state=${res.rag.state}`);
  }
  if (res.cspViolations.length > 0) {
    throw new Error(`CSP violations detected: ${JSON.stringify(res.cspViolations)}`);
  }
  if (res.videos.length < 2 || res.videos.some((v) => !v.src || v.error !== 0)) {
    throw new Error(`Legacy background videos failed to load: ${JSON.stringify(res.videos)}`);
  }
  if (res.imgs.length < 1 || res.imgs.some((i) => !i.complete || i.naturalWidth <= 0)) {
    throw new Error(`Legacy icon/images failed to load: ${JSON.stringify(res.imgs)}`);
  }
  if (!res.hasGooFilter || !res.hasGlassSidebar || !res.hasChatInputPill || !res.hasLegacyLogin) {
    throw new Error('Missing ported legacy UI DOM structure (#stepLogin / #stepDialog / .sidebar-container / .chat-input-pill / #goo)');
  }
  if (res.forbiddenStrings.length > 0) {
    throw new Error(`Forbidden dev UI strings leaked into DOM: ${JSON.stringify(res.forbiddenStrings)}`);
  }
  if (Menu.getApplicationMenu() !== null || win.isMenuBarVisible()) {
    throw new Error('Native Electron menu bar must be completely removed/hidden');
  }

  const childPid = supervisor?.getChildPid() ?? null;
  console.log(JSON.stringify({ event: 'SMOKE_TEST_PASS', childPid, ...res }));
}

async function runUpdaterTest(
  win: BrowserWindow,
  setActiveUpdater: (next: AppUpdaterManager) => void
): Promise<void> {
  const payload = crypto.randomBytes(65536);
  const validSha512 = crypto.createHash('sha512').update(payload).digest('base64');
  const invalidSha512 = crypto.createHash('sha512').update(Buffer.from('tampered')).digest('base64');
  const testVersion = `99.${Math.floor(Date.now() / 1000) % 10000}.0`;
  const artifactName = `Versus-AI-Setup-${testVersion}.exe`;
  let serveInvalidHash = false;

  const updateServer = http.createServer((req, res) => {
    const reqUrl = req.url || '/';
    if (reqUrl.startsWith('/updates/latest.yml')) {
      const sha = serveInvalidHash ? invalidSha512 : validSha512;
      const yml = [
        `version: ${testVersion}`,
        'files:',
        `  - url: ${artifactName}`,
        `    sha512: ${sha}`,
        `    size: ${payload.length}`,
        `path: ${artifactName}`,
        `sha512: ${sha}`,
        `releaseDate: '${new Date().toISOString()}'`
      ].join('\n');
      res.writeHead(200, { 'Content-Type': 'text/yaml; charset=utf-8', Connection: 'close' });
      res.end(yml);
      return;
    }
    if (reqUrl.startsWith(`/updates/${artifactName}`)) {
      res.writeHead(200, {
        'Content-Type': 'application/octet-stream',
        'Content-Length': String(payload.length),
        Connection: 'close'
      });
      res.end(payload);
      return;
    }
    res.writeHead(404, { Connection: 'close' });
    res.end('not found');
  });

  await new Promise<void>((resolve) => updateServer.listen(0, '127.0.0.1', resolve));
  const addr = updateServer.address();
  if (!addr || typeof addr === 'string') {
    throw new Error('Failed to bind local update HTTP server');
  }
  const feedUrl = `http://127.0.0.1:${addr.port}/updates`;
  const tempUpdateCfgPath = path.join(app.getPath('temp'), `versus-dev-update-${process.pid}.yml`);
  fs.writeFileSync(
    tempUpdateCfgPath,
    `provider: generic\nurl: ${feedUrl}\nupdaterCacheDirName: versus-ai-updater-test-${process.pid}\n`,
    'utf8'
  );

  try {
    // 1. Verify tampered SHA-512 is rejected by real NsisUpdater
    serveInvalidHash = true;
    const tamperStates: UpdateStatusDTO[] = [];
    const tamperUpdater = new AppUpdaterManager({
      feedUrl,
      updateConfigPath: tempUpdateCfgPath,
      forceDevUpdateConfig: true,
      autoDownload: true
    });
    tamperUpdater.on('status', (st: UpdateStatusDTO) => tamperStates.push(st));
    const tamperResult = await tamperUpdater.checkForUpdatesInBackground();
    if (tamperResult.state !== 'error' && !tamperStates.some((s) => s.state === 'error')) {
      throw new Error(`Expected SHA-512 mismatch to enter error state, got: ${JSON.stringify(tamperStates)}`);
    }

    // 2. Verify valid NsisUpdater background check -> download -> downloaded -> UI Restart to Update button
    serveInvalidHash = false;
    const observedStates: string[] = [];
    let beforeQuitCalled = false;
    let quitInstallArgs: { isSilent: boolean; isForceRunAfter: boolean } | null = null;

    const liveUpdater = new AppUpdaterManager({
      feedUrl,
      updateConfigPath: tempUpdateCfgPath,
      forceDevUpdateConfig: true,
      autoDownload: true,
      autoInstallOnAppQuit: true,
      getWindow: () => win,
      onBeforeQuitAndInstall: () => {
        beforeQuitCalled = true;
        supervisor?.forceKillSync();
      },
      onExecuteQuitAndInstall: (isSilent, isForceRunAfter) => {
        quitInstallArgs = { isSilent, isForceRunAfter };
      }
    });
    setActiveUpdater(liveUpdater);
    liveUpdater.on('status', (st: UpdateStatusDTO) => observedStates.push(st.state));

    const finalStatus = await liveUpdater.checkForUpdatesInBackground();
    if (finalStatus.state !== 'downloaded' || finalStatus.version !== testVersion) {
      throw new Error(`Expected downloaded state v${testVersion}, got: ${JSON.stringify({ finalStatus, observedStates })}`);
    }
    for (const requiredState of ['checking', 'available', 'downloaded']) {
      if (!observedStates.includes(requiredState)) {
        throw new Error(`Missing updater transition "${requiredState}" in ${JSON.stringify(observedStates)}`);
      }
    }

    // 3. Verify UpdateBanner.tsx renders "Restart to Update" via IPC and clicking it triggers quitAndInstall()
    const bannerResult = (await win.webContents.executeJavaScript(`(async () => {
      for (let i = 0; i < 40; i++) {
        const btns = Array.from(document.querySelectorAll('button'));
        const restartBtn = btns.find((b) => (b.textContent || '').includes('Перезапустить для обновления'));
        if (restartBtn) {
          const text = document.body.innerText;
          restartBtn.click();
          await new Promise((r) => setTimeout(r, 150));
          return { found: true, hasReadyText: text.includes(${JSON.stringify(`v${testVersion}`)}) };
        }
        await new Promise((r) => setTimeout(r, 50));
      }
      return { found: false, hasReadyText: false };
    })()`)) as { found: boolean; hasReadyText: boolean };

    if (!bannerResult.found || !bannerResult.hasReadyText) {
      throw new Error(`UpdateBanner DOM did not display v99.0.0 Restart to Update button: ${JSON.stringify(bannerResult)}`);
    }
    if (!beforeQuitCalled || !quitInstallArgs) {
      throw new Error(`quitAndInstall hook did not fire after clicking Restart to Update (beforeQuit=${beforeQuitCalled})`);
    }

    console.log(
      JSON.stringify({
        event: 'UPDATER_TEST_PASS',
        feedUrl,
        observedStates,
        finalStatus,
        bannerResult,
        beforeQuitCalled,
        quitInstallArgs
      })
    );
  } finally {
    try {
      updateServer.closeAllConnections?.();
      updateServer.close();
    } catch {
      // ignore
    }
    try {
      fs.rmSync(tempUpdateCfgPath, { force: true });
    } catch {
      // ignore
    }
    const localCacheDir = path.join(process.env.LOCALAPPDATA || app.getPath('temp'), `versus-ai-updater-test-${process.pid}`);
    try {
      fs.rmSync(localCacheDir, { recursive: true, force: true });
    } catch {
      // ignore
    }
  }
}

const gotSingleInstanceLock = isHeadlessTest ? true : app.requestSingleInstanceLock();
if (!gotSingleInstanceLock) {
  app.quit();
} else {
  if (!isHeadlessTest) {
    registerDeepLinks();
    app.on('second-instance', (_event, argv) => {
      if (mainWindow) {
        if (mainWindow.isMinimized()) mainWindow.restore();
        mainWindow.show();
        mainWindow.focus();
      }
      const deepLink = argv.find((a) => typeof a === 'string' && (a.startsWith('versusai://') || a.startsWith('versus://')));
      if (deepLink) forwardDeepLink(deepLink);
    });
  }

  app.on('open-url', (event, urlStr) => {
    event.preventDefault();
    forwardDeepLink(urlStr);
  });

  app.on('window-all-closed', () => {
    void shutdownAll().finally(() => {
      app.quit();
    });
  });

  app.on('before-quit', (event) => {
    if (!cleanupCompleted) {
      event.preventDefault();
      void shutdownAll().finally(() => {
        app.quit();
      });
    }
  });

  app.on('will-quit', () => {
    forceCleanupSync();
  });

  process.on('exit', () => {
    forceCleanupSync();
  });
  process.on('SIGINT', () => {
    forceCleanupSync();
    process.exit(0);
  });
  process.on('SIGTERM', () => {
    forceCleanupSync();
    process.exit(0);
  });
  process.on('uncaughtException', (err) => {
    console.error('[Versus Main] uncaughtException:', err);
    forceCleanupSync();
    process.exit(1);
  });
  process.on('unhandledRejection', (reason) => {
    console.error('[Versus Main] unhandledRejection:', reason);
    forceCleanupSync();
    process.exit(1);
  });

  app.whenReady().then(async () => {
    const dataDir = isHeadlessTest
      ? path.join(app.getPath('temp'), `versus-smoke-agent-${process.pid}`)
      : path.join(app.getPath('userData'), 'local-agent');

    supervisor = new LocalAgentSupervisor({
      binaryPath: resolveLocalAgentBinary(app.isPackaged, process.resourcesPath),
      dataDir
    });
    gateway = new CloudGatewayBridge();
    updater = new AppUpdaterManager({
      getWindow: () => mainWindow,
      onBeforeQuitAndInstall: () => {
        forceCleanupSync();
      }
    });

    supervisor.on('agentEvent', (evt) => {
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.send(IPC_CHANNELS.EVT_AGENT_EVENT, evt);
      }
    });

    supervisor.on('permissionPrompt', (prompt: PermissionPromptDTO) => {
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.send(IPC_CHANNELS.EVT_PERMISSION_PROMPT, prompt);
      }
    });

    supervisor.on('ragProgress', (progress: RagIndexProgressDTO) => {
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.send(IPC_CHANNELS.EVT_RAG_PROGRESS, progress);
      }
    });

    await supervisor.start();
    if (!isHeadlessTest) {
      void restoreGatewaySessionFromVault(supervisor, gateway);
    }

    registerIpcHandlers({
      supervisor,
      gateway,
      getWindow: () => mainWindow,
      onRequestUpdateRestart: () => updater?.quitAndInstall() ?? false
    });

    const win = await createMainWindow();

    if (isSmokeTest || isUpdaterTest) {
      let exitCode = 0;
      try {
        if (isSmokeTest) {
          await runSmokeTest(win);
        } else {
          await runUpdaterTest(win, (next) => {
            updater = next;
          });
        }
      } catch (err) {
        console.error(isSmokeTest ? 'SMOKE_TEST_FAIL:' : 'UPDATER_TEST_FAIL:', err);
        exitCode = 1;
      } finally {
        win.destroy();
        await shutdownAll();
        try {
          fs.rmSync(dataDir, { recursive: true, force: true });
          fs.rmSync(app.getPath('userData'), { recursive: true, force: true });
        } catch {
          // ignore
        }
        forceCleanupSync();
        app.exit(exitCode);
        process.exit(exitCode);
      }
      return;
    }

    if (app.isPackaged || process.env.VERSUS_ENABLE_UPDATER === '1') {
      void updater.checkForUpdatesInBackground();
    }

    const initialDeepLink = process.argv.find((a) => typeof a === 'string' && (a.startsWith('versusai://') || a.startsWith('versus://')));
    if (initialDeepLink) {
      forwardDeepLink(initialDeepLink);
    }

    app.on('activate', () => {
      if (BrowserWindow.getAllWindows().length === 0) {
        void createMainWindow();
      }
    });
  }).catch((err) => {
    console.error('[Versus Main] startup error:', err);
    forceCleanupSync();
    app.exit(1);
  });
}
