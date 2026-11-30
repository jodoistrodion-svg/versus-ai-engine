import React, { useEffect, useState } from 'react';
import type { ProviderSummaryDTO } from '../../../shared/ipc';

type FilterType = 'ALL' | 'FREE' | 'PAID';

export const ProvidersPanel: React.FC = () => {
  const [providers, setProviders] = useState<ProviderSummaryDTO[]>([]);
  const [filter, setFilter] = useState<FilterType>('ALL');
  const [loading, setLoading] = useState(true);
  const [keyModalSlug, setKeyModalSlug] = useState<{ slug: string; name: string } | null>(null);
  const [keyInput, setKeyInput] = useState('');
  const [notice, setNotice] = useState<string | null>(null);

  const refresh = async (): Promise<void> => {
    try {
      const list = await window.versusAPI.listProviders();
      setProviders(list.providers || []);
    } catch {
      // Errors handled gracefully without raw IP/gRPC diagnostics in UI
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void refresh();
  }, []);

  const totalCount = providers.length || 203;
  const activeCount = providers.filter((p) => p.hasKey).length;
  const openCircuitCount = providers.filter((p) => p.circuitState === 'CLOSED' && p.hasKey).length;

  const filtered = providers.filter((p) => {
    if (filter === 'FREE') return p.tier.toLowerCase().includes('free') || p.tier === 'A';
    if (filter === 'PAID') return !p.tier.toLowerCase().includes('free') && p.tier !== 'A';
    return true;
  });

  const handleSaveKey = async (e: React.FormEvent): Promise<void> => {
    e.preventDefault();
    if (!keyModalSlug || !keyInput.trim()) return;
    await window.versusAPI.storeSecret({
      namespace: 'providers',
      key: keyModalSlug.slug,
      value: keyInput.trim()
    });
    setNotice(`Ключ для «${keyModalSlug.name}» сохранён в DPAPI-хранилище`);
    setTimeout(() => setNotice(null), 2600);
    setKeyModalSlug(null);
    setKeyInput('');
    await refresh();
  };

  const handleDeleteKey = async (p: ProviderSummaryDTO): Promise<void> => {
    await window.versusAPI.deleteSecret({ namespace: 'providers', key: p.slug });
    setNotice(`Ключ для «${p.name}» удалён`);
    setTimeout(() => setNotice(null), 2200);
    await refresh();
  };

  return (
    <div className="w-full h-full flex flex-col overflow-hidden p-4 md:p-8 animate-fade-in">
      <div className="w-full max-w-6xl mx-auto flex flex-col h-full gap-4">
        {/* Header (1:1 legacy onboarding dashboard) */}
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 pb-4 border-b border-white/10 flex-shrink-0">
          <div>
            <h2 className="text-xl md:text-2xl font-bold text-white flex items-center gap-2">
              <span className="w-2.5 h-2.5 rounded-full bg-[#D4EC98] animate-ping" />
              Автономное подключение провайдеров
            </h2>
            <p className="text-xs text-gray-400 mt-1">
              Централизованный шлюз федерации {totalCount} провайдеров. DPAPI-хранилище ключей и автоматический онбординг.
            </p>
          </div>
          {notice && (
            <div className="px-3.5 py-2 rounded-xl bg-[#D4EC98]/15 border border-[#D4EC98]/30 text-[#D4EC98] text-xs font-medium">
              {notice}
            </div>
          )}
        </div>

        {/* Stats Bar */}
        <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-6 gap-2.5 flex-shrink-0">
          <div className="glass-card p-3 rounded-2xl flex flex-col items-center justify-center text-center">
            <span className="text-xs text-gray-400">Всего</span>
            <span className="text-lg font-bold text-white">{totalCount}</span>
          </div>
          <div className="glass-card p-3 rounded-2xl flex flex-col items-center justify-center text-center border-[#D4EC98]/30">
            <span className="text-xs text-[#D4EC98]">Активно</span>
            <span className="text-lg font-bold text-[#D4EC98]">{activeCount}</span>
          </div>
          <div className="glass-card p-3 rounded-2xl flex flex-col items-center justify-center text-center border-amber-500/30">
            <span className="text-xs text-amber-400">Готово</span>
            <span className="text-lg font-bold text-amber-400">{openCircuitCount}</span>
          </div>
          <div className="glass-card p-3 rounded-2xl flex flex-col items-center justify-center text-center">
            <span className="text-xs text-blue-400">Бесплатные</span>
            <span className="text-lg font-bold text-blue-400">
              {providers.filter((p) => p.tier.toLowerCase().includes('free')).length}
            </span>
          </div>
          <div className="glass-card p-3 rounded-2xl flex flex-col items-center justify-center text-center">
            <span className="text-xs text-purple-400">Другие</span>
            <span className="text-lg font-bold text-purple-400">
              {providers.filter((p) => !p.tier.toLowerCase().includes('free')).length}
            </span>
          </div>
          <div className="glass-card p-3 rounded-2xl flex flex-col items-center justify-center text-center">
            <span className="text-xs text-emerald-400">В Vault DPAPI</span>
            <span className="text-lg font-bold text-emerald-400">{activeCount}</span>
          </div>
        </div>

        {/* Filter tabs */}
        <div className="flex items-center gap-1.5 overflow-x-auto pb-1 flex-shrink-0 text-xs">
          <button
            type="button"
            onClick={() => setFilter('ALL')}
            className={`px-3 py-1.5 rounded-xl font-medium transition ${
              filter === 'ALL' ? 'bg-white/10 text-white' : 'bg-white/5 text-gray-400 hover:bg-white/10'
            }`}
          >
            Все ({totalCount})
          </button>
          <button
            type="button"
            onClick={() => setFilter('FREE')}
            className={`px-3 py-1.5 rounded-xl font-medium transition ${
              filter === 'FREE' ? 'bg-white/10 text-white' : 'bg-white/5 text-gray-400 hover:bg-white/10'
            }`}
          >
            Бесплатные
          </button>
          <button
            type="button"
            onClick={() => setFilter('PAID')}
            className={`px-3 py-1.5 rounded-xl font-medium transition ${
              filter === 'PAID' ? 'bg-white/10 text-white' : 'bg-white/5 text-gray-400 hover:bg-white/10'
            }`}
          >
            Коммерческие / API
          </button>
        </div>

        {/* Provider List Table Container */}
        <div className="flex-1 overflow-y-auto glass-card rounded-2xl border border-white/10 custom-scroll relative">
          <div className="divide-y divide-white/5">
            {loading ? (
              <div className="p-8 text-center text-gray-400 text-sm">Загрузка данных онбординга...</div>
            ) : filtered.length === 0 ? (
              <div className="p-8 text-center text-gray-400 text-sm">Нет провайдеров в данной категории.</div>
            ) : (
              filtered.map((p) => (
                <div
                  key={p.slug}
                  className="p-4 flex flex-col md:flex-row md:items-center justify-between gap-3 hover:bg-white/[0.02] transition"
                >
                  <div>
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="font-semibold text-white text-sm">{p.name}</span>
                      <span className="text-xs text-gray-500 font-mono">({p.slug})</span>
                      {p.hasKey ? (
                        <span className="px-2 py-0.5 rounded text-[11px] font-semibold bg-[#D4EC98]/20 text-[#D4EC98] border border-[#D4EC98]/40">
                          ✓ ПОДКЛЮЧЕН
                        </span>
                      ) : (
                        <span className="px-2 py-0.5 rounded text-[11px] font-medium bg-gray-500/10 text-gray-400">
                          без ключа
                        </span>
                      )}
                    </div>
                    <div className="text-xs text-gray-400 mt-1 flex flex-wrap items-center gap-x-3 gap-y-1">
                      <span>Модель: {p.defaultModel}</span>
                      <span className="text-gray-500">Протокол: {p.protocol}</span>
                    </div>
                  </div>

                  <div className="flex items-center gap-1.5 flex-wrap flex-shrink-0">
                    <button
                      type="button"
                      onClick={() => {
                        setKeyModalSlug({ slug: p.slug, name: p.name });
                        setKeyInput('');
                      }}
                      className="p-2 rounded-xl bg-white/5 hover:bg-white/10 text-[#D4EC98] text-xs font-medium transition"
                      title="Ввести API-ключ в Vault"
                    >
                      🔑 Ключ
                    </button>
                    {p.hasKey && (
                      <button
                        type="button"
                        onClick={() => handleDeleteKey(p)}
                        className="p-2 rounded-xl bg-red-500/10 hover:bg-red-500/20 text-red-300 text-xs font-medium transition"
                        title="Удалить ключ из Vault"
                      >
                        🗑️
                      </button>
                    )}
                  </div>
                </div>
              ))
            )}
          </div>
        </div>
      </div>

      {/* Inline legacy key prompt modal (Chromium sandbox forbids window.prompt) */}
      {keyModalSlug && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-sm p-4">
          <form onSubmit={handleSaveKey} className="glass-card w-full max-w-md rounded-2xl p-6 space-y-4 animate-fade-in">
            <h3 className="text-base font-semibold text-white">Ключ для {keyModalSlug.name}</h3>
            <p className="text-xs text-gray-400">
              Ключ шифруется локально через Windows DPAPI и не покидает ваше устройство.
            </p>
            <input
              type="password"
              required
              autoFocus
              value={keyInput}
              onChange={(e) => setKeyInput(e.target.value)}
              placeholder="Вставьте API-ключ..."
              className="glass-input w-full px-3.5 py-2.5 rounded-xl text-sm"
            />
            <div className="flex justify-end gap-2 text-xs">
              <button
                type="button"
                onClick={() => setKeyModalSlug(null)}
                className="px-3.5 py-2 rounded-xl bg-white/10 hover:bg-white/15 text-white transition"
              >
                Отмена
              </button>
              <button
                type="submit"
                className="px-4 py-2 rounded-xl bg-[#D4EC98] hover:bg-[#c6e282] text-[#090A0B] font-semibold transition"
              >
                Сохранить в Vault
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
};
