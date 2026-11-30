import React from 'react';
import type { PermissionDecisionValue, PermissionPromptDTO } from '../../../shared/ipc';

interface Props {
  prompt: PermissionPromptDTO | null;
  onDecide: (id: string, decision: PermissionDecisionValue) => void;
}

export const PermissionModal: React.FC<Props> = ({ prompt, onDecide }) => {
  if (!prompt) return null;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-sm p-4">
      <div className="glass-card w-full max-w-lg rounded-2xl p-6 animate-fade-in">
        <h3 className="text-base font-semibold text-white">Запрос разрешения на действие</h3>
        <div className="mt-3 space-y-2 text-xs text-gray-300">
          <div>
            <span className="text-gray-400">Инструмент: </span>
            <span className="font-mono text-[#D4EC98]">{prompt.toolKind}</span>
          </div>
          <div>
            <span className="text-gray-400">Цель: </span>
            <span className="font-mono break-all text-white">{prompt.target}</span>
          </div>
          {prompt.payloadPreview && (
            <pre className="max-h-40 overflow-auto rounded-xl bg-[#090A0B]/90 border border-white/10 p-3 font-mono text-[11px] text-gray-300 custom-scroll">
              {prompt.payloadPreview}
            </pre>
          )}
        </div>
        <div className="mt-5 flex flex-wrap justify-end gap-2 text-xs">
          <button
            type="button"
            onClick={() => onDecide(prompt.permissionRequestId, 'DENY')}
            className="px-3.5 py-2 rounded-xl border border-red-500/40 bg-red-500/15 text-red-200 hover:bg-red-500/25 transition"
          >
            Отклонить
          </button>
          <button
            type="button"
            onClick={() => onDecide(prompt.permissionRequestId, 'ALLOW_SESSION')}
            className="px-3.5 py-2 rounded-xl border border-white/15 bg-white/10 text-white hover:bg-white/15 transition"
          >
            Разрешить на сессию
          </button>
          <button
            type="button"
            onClick={() => onDecide(prompt.permissionRequestId, 'ALLOW_ONCE')}
            className="px-3.5 py-2 rounded-xl bg-[#D4EC98] hover:bg-[#c6e282] text-[#090A0B] font-semibold transition shadow-lg shadow-[#D4EC98]/15"
          >
            Разрешить
          </button>
        </div>
      </div>
    </div>
  );
};
