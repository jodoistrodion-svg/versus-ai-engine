import path from 'node:path';
import { fileURLToPath } from 'node:url';
import type { BrowserWindow, IpcMainInvokeEvent } from 'electron';

export function assertTrustedIpcSender(
  event: IpcMainInvokeEvent,
  win: BrowserWindow | null,
  devServerUrl: string | undefined,
  expectedRendererFilePath: string,
  platform: NodeJS.Platform = process.platform
): void {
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
    const expectedPath = path.resolve(expectedRendererFilePath);
    const normalize = (value: string): string => (platform === 'win32' ? value.toLowerCase() : value);
    if (normalize(actualPath) === normalize(expectedPath)) return;
  } catch {
    // Reject non-file URLs and malformed file URLs.
  }
  throw new Error('Rejected IPC call from an unexpected renderer file');
}
