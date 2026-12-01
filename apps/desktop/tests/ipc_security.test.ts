import assert from 'node:assert/strict';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import type { BrowserWindow, IpcMainInvokeEvent } from 'electron';
import { assertTrustedIpcSender } from '../src/main/ipcSecurity';

function fixture(frameUrl: string, destroyed = false) {
  const frame = { url: frameUrl };
  const webContents = { mainFrame: frame };
  const win = {
    isDestroyed: () => destroyed,
    webContents
  } as unknown as BrowserWindow;
  const event = {
    sender: webContents,
    senderFrame: frame
  } as unknown as IpcMainInvokeEvent;
  return { event, win, frame, webContents };
}

function run(): void {
  const dev = fixture('http://localhost:5173/#/chat');
  assert.doesNotThrow(() =>
    assertTrustedIpcSender(dev.event, dev.win, 'http://localhost:5173/', '/unused/index.html')
  );

  const wrongDevOrigin = fixture('http://evil.example/#/chat');
  assert.throws(
    () => assertTrustedIpcSender(wrongDevOrigin.event, wrongDevOrigin.win, 'http://localhost:5173/', '/unused/index.html'),
    /unexpected renderer URL/
  );

  const wrongDevPath = fixture('http://localhost:5173/other');
  assert.throws(
    () => assertTrustedIpcSender(wrongDevPath.event, wrongDevPath.win, 'http://localhost:5173/', '/unused/index.html'),
    /unexpected renderer URL/
  );

  const rendererPath = path.resolve('/opt/versus/out/renderer/index.html');
  const packaged = fixture(pathToFileURL(rendererPath).toString());
  assert.doesNotThrow(() =>
    assertTrustedIpcSender(packaged.event, packaged.win, undefined, rendererPath, 'linux')
  );

  const otherFile = fixture(pathToFileURL(path.resolve('/opt/versus/secret.html')).toString());
  assert.throws(
    () => assertTrustedIpcSender(otherFile.event, otherFile.win, undefined, rendererPath, 'linux'),
    /unexpected renderer file/
  );

  const subframe = fixture('http://localhost:5173/');
  const childFrame = { url: 'http://localhost:5173/iframe' };
  const subframeEvent = { ...subframe.event, senderFrame: childFrame } as IpcMainInvokeEvent;
  assert.throws(
    () => assertTrustedIpcSender(subframeEvent, subframe.win, 'http://localhost:5173/', rendererPath),
    /untrusted renderer/
  );

  const destroyed = fixture('http://localhost:5173/', true);
  assert.throws(
    () => assertTrustedIpcSender(destroyed.event, destroyed.win, 'http://localhost:5173/', rendererPath),
    /untrusted renderer/
  );

  const wrongSender = fixture('http://localhost:5173/');
  const forgedEvent = { ...wrongSender.event, sender: {} } as IpcMainInvokeEvent;
  assert.throws(
    () => assertTrustedIpcSender(forgedEvent, wrongSender.win, 'http://localhost:5173/', rendererPath),
    /untrusted renderer/
  );

  console.log('PASS: trusted IPC sender/frame and dev/packaged renderer URL checks');
}

run();
