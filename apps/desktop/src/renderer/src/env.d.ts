/// <reference types="vite/client" />
import type { VersusDesktopAPI } from '../../shared/ipc';

declare global {
  interface Window {
    versusAPI: VersusDesktopAPI;
  }
}

export {};
