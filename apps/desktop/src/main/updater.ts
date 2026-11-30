import fs from 'node:fs';
import path from 'node:path';
import { EventEmitter } from 'node:events';
import { app, type BrowserWindow } from 'electron';
import {
  NsisUpdater,
  autoUpdater,
  type AppUpdater,
  type ProgressInfo,
  type UpdateDownloadedEvent,
  type UpdateInfo
} from 'electron-updater';
import { IPC_CHANNELS, type UpdateStatusDTO } from '../shared/ipc';

export interface AppUpdaterOptions {
  feedUrl?: string;
  updateConfigPath?: string;
  autoDownload?: boolean;
  autoInstallOnAppQuit?: boolean;
  forceDevUpdateConfig?: boolean;
  getWindow?: () => BrowserWindow | null;
  onBeforeQuitAndInstall?: () => void;
  onExecuteQuitAndInstall?: (isSilent: boolean, isForceRunAfter: boolean) => void;
}

export const DEFAULT_UPDATE_FEED_URL = 'https://versus69.duckdns.org/updates';

/**
 * Coordinates background `electron-updater` checks/downloads and forwards typed
 * update lifecycle transitions over Electron IPC to the renderer `UpdateBanner`.
 */
export class AppUpdaterManager extends EventEmitter {
  private readonly updater: AppUpdater;
  private readonly getWindow?: () => BrowserWindow | null;
  private readonly onBeforeQuitAndInstall?: () => void;
  private readonly onExecuteQuitAndInstall?: (isSilent: boolean, isForceRunAfter: boolean) => void;

  private status: UpdateStatusDTO = { state: 'idle' };
  private latestVersion?: string;
  private latestReleaseDate?: string;
  private checkInFlight: Promise<UpdateStatusDTO> | null = null;

  constructor(options: AppUpdaterOptions = {}) {
    super();
    this.getWindow = options.getWindow;
    this.onBeforeQuitAndInstall = options.onBeforeQuitAndInstall;
    this.onExecuteQuitAndInstall = options.onExecuteQuitAndInstall;

    const overrideUrl = (options.feedUrl ?? process.env.VERSUS_UPDATE_URL ?? '').trim();

    if (overrideUrl) {
      const customUpdater = new NsisUpdater({ provider: 'generic', url: overrideUrl });
      customUpdater.forceDevUpdateConfig = options.forceDevUpdateConfig ?? true;
      this.updater = customUpdater;
    } else {
      if (typeof app?.isPackaged === 'boolean' && !app.isPackaged && options.forceDevUpdateConfig) {
        autoUpdater.forceDevUpdateConfig = true;
        autoUpdater.setFeedURL({ provider: 'generic', url: DEFAULT_UPDATE_FEED_URL });
      }
      this.updater = autoUpdater;
    }

    if (options.updateConfigPath) {
      this.updater.updateConfigPath = options.updateConfigPath;
    }

    this.updater.autoDownload = options.autoDownload ?? true;
    this.updater.autoInstallOnAppQuit = options.autoInstallOnAppQuit ?? true;
    this.updater.allowDowngrade = false;
    this.updater.disableWebInstaller = false;
    const logUpdater = (level: string, msg: unknown): void => {
      try {
        const logDir = app?.getPath?.('userData');
        if (!logDir) return;
        fs.mkdirSync(logDir, { recursive: true });
        fs.appendFileSync(
          path.join(logDir, 'updater.log'),
          `[${new Date().toISOString()}] [${level}] ${msg instanceof Error ? msg.message : String(msg)}\n`
        );
      } catch {
        // Ignore silent updater log failures
      }
    };
    this.updater.logger = {
      info: () => {},
      warn: (msg: unknown) => logUpdater('WARN', msg),
      error: (msg: unknown) => logUpdater('ERROR', msg),
      debug: () => {}
    };

    this.wireUpdaterEvents();
  }

  private wireUpdaterEvents(): void {
    this.updater.on('checking-for-update', () => {
      this.publishStatus({ state: 'checking' });
    });

    this.updater.on('update-available', (info: UpdateInfo) => {
      this.latestVersion = info.version;
      this.latestReleaseDate = info.releaseDate;
      this.publishStatus({
        state: 'available',
        version: info.version,
        releaseDate: info.releaseDate,
        percent: 0
      });
    });

    this.updater.on('update-not-available', (info: UpdateInfo) => {
      this.latestVersion = info.version;
      this.publishStatus({
        state: 'not-available',
        version: info.version
      });
    });

    this.updater.on('download-progress', (progress: ProgressInfo) => {
      this.publishStatus({
        state: 'downloading',
        version: this.latestVersion,
        releaseDate: this.latestReleaseDate,
        percent: Number.isFinite(progress.percent) ? Number(progress.percent.toFixed(1)) : 0,
        bytesPerSecond: progress.bytesPerSecond,
        transferred: progress.transferred,
        total: progress.total
      });
    });

    this.updater.on('update-downloaded', (evt: UpdateDownloadedEvent) => {
      this.latestVersion = evt.version;
      this.latestReleaseDate = evt.releaseDate;
      this.publishStatus({
        state: 'downloaded',
        version: evt.version,
        releaseDate: evt.releaseDate,
        percent: 100
      });
    });

    this.updater.on('error', (err: Error) => {
      this.publishStatus({
        state: 'error',
        version: this.latestVersion,
        error: err instanceof Error ? err.message : String(err)
      });
    });
  }

  private publishStatus(next: UpdateStatusDTO): void {
    this.status = next;
    this.emit('status', next);
    const win = this.getWindow?.();
    if (win && !win.isDestroyed()) {
      win.webContents.send(IPC_CHANNELS.EVT_UPDATE_STATUS, next);
    }
  }

  public getStatus(): UpdateStatusDTO {
    return { ...this.status };
  }

  public async checkForUpdatesInBackground(): Promise<UpdateStatusDTO> {
    const isDevDisabled =
      typeof app?.isPackaged === 'boolean' &&
      !app.isPackaged &&
      !this.updater.forceDevUpdateConfig;
    if (isDevDisabled) {
      return this.getStatus();
    }

    if (this.checkInFlight) {
      return this.checkInFlight;
    }

    this.checkInFlight = (async () => {
      try {
        const result = await this.updater.checkForUpdates();
        if (result?.downloadPromise) {
          await result.downloadPromise;
        }
        return this.getStatus();
      } catch (err) {
        if (this.status.state !== 'error') {
          this.publishStatus({
            state: 'error',
            version: this.latestVersion,
            error: err instanceof Error ? err.message : String(err)
          });
        }
        return this.getStatus();
      } finally {
        this.checkInFlight = null;
      }
    })();

    return this.checkInFlight;
  }

  public quitAndInstall(isSilent = false, isForceRunAfter = true): boolean {
    if (this.status.state !== 'downloaded') {
      return false;
    }
    try {
      this.onBeforeQuitAndInstall?.();
    } catch {
      // Proceed to installer even if agent process already terminated
    }
    if (this.onExecuteQuitAndInstall) {
      this.onExecuteQuitAndInstall(isSilent, isForceRunAfter);
      return true;
    }
    setImmediate(() => {
      this.updater.quitAndInstall(isSilent, isForceRunAfter);
    });
    return true;
  }
}
