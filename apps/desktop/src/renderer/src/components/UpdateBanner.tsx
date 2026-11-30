import React from 'react';
import type { UpdateStatusDTO } from '../../../shared/ipc';

interface Props {
  status: UpdateStatusDTO;
  onRestart: () => void;
}

export const UpdateBanner: React.FC<Props> = ({ status, onRestart }) => {
  // Never surface updater progress, idle state, or network/TLS errors in the UI;
  // only show a subtle legacy-styled Russian prompt once an update is downloaded and ready.
  if (status.state !== 'downloaded') {
    return null;
  }

  return (
    <div className="fixed top-4 right-4 z-50 glass-card flex items-center gap-3 px-4 py-2.5 rounded-2xl border border-[#D4EC98]/35 text-xs shadow-2xl animate-fade-in">
      <span className="w-2 h-2 rounded-full bg-[#D4EC98] flex-shrink-0" />
      <span className="text-gray-200">
        Доступно обновление{status.version ? ` v${status.version}` : ''}
      </span>
      <button
        type="button"
        onClick={onRestart}
        className="px-3 py-1 rounded-xl bg-[#D4EC98] hover:bg-[#c6e282] text-[#090A0B] font-semibold transition active:scale-95"
      >
        Перезапустить для обновления
      </button>
    </div>
  );
};
