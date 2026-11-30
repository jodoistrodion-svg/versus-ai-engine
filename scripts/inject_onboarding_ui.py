import os
import re

tpl_path = r"C:\Users\bereb\Downloads\testproject\ai_hub_bot\versus_ai_engine\templates\index.html"
srv_path = r"C:\Users\bereb\Downloads\testproject\ai_hub_bot\versus_ai_engine\server.py"

with open(tpl_path, "r", encoding="utf-8") as f:
    tpl_content = f.read()

# Replace switchTab implementation to handle 'plugins'
old_switch_tab = """            } else {
                const activeBtnId = tab === 'files' ? 'navFiles' : (tab === 'projects' ? 'navProjects' : 'navPlugins');
                const btn = document.getElementById(activeBtnId);
                if (btn) {
                    btn.className = "nav-item flex items-center gap-3 w-full px-3 py-2.5 rounded-2xl text-sm font-medium transition text-white bg-white/10 hover:bg-white/15";
                }
                chatView.classList.add('hidden');
                emptyView.classList.remove('hidden');
            }"""

new_switch_tab = """            } else {
                const activeBtnId = tab === 'files' ? 'navFiles' : (tab === 'projects' ? 'navProjects' : 'navPlugins');
                const btn = document.getElementById(activeBtnId);
                if (btn) {
                    btn.className = "nav-item flex items-center gap-3 w-full px-3 py-2.5 rounded-2xl text-sm font-medium transition text-white bg-white/10 hover:bg-white/15";
                }
                chatView.classList.add('hidden');
                emptyView.classList.remove('hidden');
                if (tab === 'plugins') {
                    renderOnboardingDashboard();
                } else {
                    renderGenericEmptyTab(tab);
                }
            }"""

if old_switch_tab in tpl_content:
    tpl_content = tpl_content.replace(old_switch_tab, new_switch_tab)
    print("Replaced switchTab logic.")
else:
    print("Warning: old_switch_tab not found, checking if already replaced.")

# Add Onboarding dashboard functions before closing </script>
dashboard_js = """
        // ========================================================
        // AUTONOMOUS PROVIDER ONBOARDING DASHBOARD
        // ========================================================
        let onboardingProvidersCache = [];
        let onboardingCurrentFilter = 'ALL';

        function renderGenericEmptyTab(tabName) {
            const container = document.getElementById('emptyTabContainer');
            if (!container) return;
            container.className = "hidden w-full h-full flex flex-col items-center justify-center animate-fade-in p-6";
            container.innerHTML = `
                <div class="text-center">
                    <p class="text-sm font-medium text-gray-400 capitalize">${escapeHtml(tabName)}</p>
                </div>
            `;
            container.classList.remove('hidden');
        }

        async function renderOnboardingDashboard() {
            const container = document.getElementById('emptyTabContainer');
            if (!container) return;
            container.className = "w-full h-full flex flex-col overflow-hidden p-4 md:p-8 animate-fade-in";
            container.innerHTML = `
                <div class="w-full max-w-6xl mx-auto flex flex-col h-full gap-4">
                    <!-- Header -->
                    <div class="flex flex-col md:flex-row md:items-center justify-between gap-4 pb-4 border-b border-white/10 flex-shrink-0">
                        <div>
                            <h2 class="text-xl md:text-2xl font-bold text-white flex items-center gap-2">
                                <span class="w-2.5 h-2.5 rounded-full bg-[#D4EC98] animate-ping"></span>
                                Автономное подключение провайдеров
                            </h2>
                            <p class="text-xs text-gray-400 mt-1">
                                Централизованный шлюз федерации 203 провайдеров. DPAPI-хранилище ключей и автоматический онбординг.
                            </p>
                        </div>
                        <div class="flex items-center gap-2">
                            <button onclick="startBatchOnboarding('A')" class="px-4 py-2 rounded-xl bg-[#D4EC98] text-[#090A0B] text-xs font-semibold hover:bg-[#c6e282] active:scale-95 transition shadow-lg shadow-[#D4EC98]/20 flex items-center gap-1.5">
                                <svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polygon points="5 3 19 12 5 21 5 3"/></svg>
                                Авто-запуск Priority A (Бесплатные)
                            </button>
                            <button onclick="startBatchOnboarding('B')" class="px-4 py-2 rounded-xl bg-white/10 hover:bg-white/15 text-white text-xs font-medium active:scale-95 transition border border-white/10 flex items-center gap-1.5">
                                <svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M13 2L3 14h9l-1 8 10-12h-9l1-8z"/></svg>
                                Priority B (Email/OAuth)
                            </button>
                        </div>
                    </div>

                    <!-- Stats Bar -->
                    <div id="onboardingStatsBar" class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-6 gap-2.5 flex-shrink-0">
                        <div class="glass-card p-3 rounded-2xl flex flex-col items-center justify-center text-center">
                            <span class="text-xs text-gray-400">Всего</span>
                            <span class="text-lg font-bold text-white" id="statTotal">203</span>
                        </div>
                        <div class="glass-card p-3 rounded-2xl flex flex-col items-center justify-center text-center border-[#D4EC98]/30">
                            <span class="text-xs text-[#D4EC98]">Активно</span>
                            <span class="text-lg font-bold text-[#D4EC98]" id="statCompleted">0</span>
                        </div>
                        <div class="glass-card p-3 rounded-2xl flex flex-col items-center justify-center text-center border-amber-500/30">
                            <span class="text-xs text-amber-400">Нужен человек</span>
                            <span class="text-lg font-bold text-amber-400" id="statAwaiting">0</span>
                        </div>
                        <div class="glass-card p-3 rounded-2xl flex flex-col items-center justify-center text-center">
                            <span class="text-xs text-blue-400">В процессе</span>
                            <span class="text-lg font-bold text-blue-400" id="statInProgress">0</span>
                        </div>
                        <div class="glass-card p-3 rounded-2xl flex flex-col items-center justify-center text-center">
                            <span class="text-xs text-purple-400">Биллинг (D)</span>
                            <span class="text-lg font-bold text-purple-400" id="statBilling">0</span>
                        </div>
                        <div class="glass-card p-3 rounded-2xl flex flex-col items-center justify-center text-center">
                            <span class="text-xs text-emerald-400">В Vault DPAPI</span>
                            <span class="text-lg font-bold text-emerald-400" id="statVaultKeys">0</span>
                        </div>
                    </div>

                    <!-- Filter tabs -->
                    <div class="flex items-center gap-1.5 overflow-x-auto pb-1 flex-shrink-0 text-xs">
                        <button onclick="filterOnboardingList('ALL')" id="filterBtnALL" class="px-3 py-1.5 rounded-xl bg-white/10 text-white font-medium transition">Все (203)</button>
                        <button onclick="filterOnboardingList('A')" id="filterBtnA" class="px-3 py-1.5 rounded-xl bg-white/5 text-gray-400 font-medium hover:bg-white/10 transition">Priority A (Мгновенно)</button>
                        <button onclick="filterOnboardingList('B')" id="filterBtnB" class="px-3 py-1.5 rounded-xl bg-white/5 text-gray-400 font-medium hover:bg-white/10 transition">Priority B (Email/SMS)</button>
                        <button onclick="filterOnboardingList('C')" id="filterBtnC" class="px-3 py-1.5 rounded-xl bg-white/5 text-gray-400 font-medium hover:bg-white/10 transition">Priority C (Организации)</button>
                        <button onclick="filterOnboardingList('D')" id="filterBtnD" class="px-3 py-1.5 rounded-xl bg-white/5 text-gray-400 font-medium hover:bg-white/10 transition">Priority D (Платные)</button>
                        <button onclick="filterOnboardingList('AWAITING')" id="filterBtnAWAITING" class="px-3 py-1.5 rounded-xl bg-amber-500/10 text-amber-300 font-medium hover:bg-amber-500/20 transition">⚠️ Нужен человек</button>
                    </div>

                    <!-- Provider List Table Container -->
                    <div class="flex-1 overflow-y-auto glass-card rounded-2xl border border-white/10 custom-scroll relative">
                        <div id="onboardingListContent" class="divide-y divide-white/5">
                            <div class="p-8 text-center text-gray-400 text-sm">Загрузка данных онбординга...</div>
                        </div>
                    </div>
                </div>
            `;
            await refreshOnboardingData();
        }

        async function refreshOnboardingData() {
            try {
                const [summaryRes, provsRes] = await Promise.all([
                    fetch('/api/onboarding/summary'),
                    fetch('/api/onboarding/providers')
                ]);
                if (summaryRes.ok && provsRes.ok) {
                    const summary = await summaryRes.json();
                    const provsData = await provsRes.json();
                    onboardingProvidersCache = provsData.providers || [];

                    document.getElementById('statTotal').innerText = summary.total_providers || '203';
                    document.getElementById('statCompleted').innerText = summary.completed || '0';
                    document.getElementById('statAwaiting').innerText = summary.awaiting_human || '0';
                    document.getElementById('statInProgress').innerText = summary.in_progress || '0';
                    document.getElementById('statBilling').innerText = (summary.priorities && summary.priorities.D) || '0';
                    document.getElementById('statVaultKeys').innerText = summary.vault_stored_keys || '0';

                    renderFilteredOnboardingRows();
                }
            } catch (e) {
                console.error("Failed to refresh onboarding data", e);
            }
        }

        function filterOnboardingList(filter) {
            onboardingCurrentFilter = filter;
            ['ALL', 'A', 'B', 'C', 'D', 'AWAITING'].forEach(f => {
                const b = document.getElementById(`filterBtn${f}`);
                if (b) {
                    if (f === filter) {
                        b.className = "px-3 py-1.5 rounded-xl bg-white/10 text-white font-medium transition";
                    } else {
                        b.className = "px-3 py-1.5 rounded-xl bg-white/5 text-gray-400 font-medium hover:bg-white/10 transition";
                    }
                }
            });
            renderFilteredOnboardingRows();
        }

        function renderFilteredOnboardingRows() {
            const listEl = document.getElementById('onboardingListContent');
            if (!listEl) return;

            let filtered = onboardingProvidersCache;
            if (onboardingCurrentFilter === 'AWAITING') {
                filtered = filtered.filter(p => p.status === 'AWAITING_HUMAN');
            } else if (onboardingCurrentFilter !== 'ALL') {
                filtered = filtered.filter(p => p.priority === onboardingCurrentFilter);
            }

            if (!filtered || filtered.length === 0) {
                listEl.innerHTML = '<div class="p-8 text-center text-gray-400 text-sm">Нет провайдеров в данной категории.</div>';
                return;
            }

            let html = '';
            filtered.forEach(p => {
                const isCompleted = p.status === 'COMPLETED' || p.status === 'VERIFIED_ACTIVE';
                const isAwaiting = p.status === 'AWAITING_HUMAN';
                const hasVault = p.has_vault_key;

                let badgeColor = 'bg-gray-500/20 text-gray-300';
                if (p.priority === 'A') badgeColor = 'bg-[#D4EC98]/20 text-[#D4EC98] border border-[#D4EC98]/30';
                else if (p.priority === 'B') badgeColor = 'bg-sky-500/20 text-sky-300 border border-sky-500/30';
                else if (p.priority === 'C') badgeColor = 'bg-amber-500/20 text-amber-300 border border-amber-500/30';
                else if (p.priority === 'D') badgeColor = 'bg-purple-500/20 text-purple-300 border border-purple-500/30';

                let statusBadge = `<span class="px-2 py-0.5 rounded text-[11px] font-medium bg-gray-500/10 text-gray-400">${escapeHtml(p.status)}</span>`;
                if (isCompleted) {
                    statusBadge = `<span class="px-2 py-0.5 rounded text-[11px] font-semibold bg-[#D4EC98]/20 text-[#D4EC98] border border-[#D4EC98]/40">✓ ПОДКЛЮЧЕН</span>`;
                } else if (isAwaiting) {
                    statusBadge = `<span class="px-2 py-0.5 rounded text-[11px] font-semibold bg-amber-500/20 text-amber-300 border border-amber-500/40 animate-pulse">⚠️ ТРЕБУЕТ ДЕЙСТВИЯ</span>`;
                } else if (p.status === 'IN_PROGRESS') {
                    statusBadge = `<span class="px-2 py-0.5 rounded text-[11px] font-semibold bg-blue-500/20 text-blue-300 border border-blue-500/40">⏳ ПОДКЛЮЧЕНИЕ...</span>`;
                }

                html += `
                    <div class="p-4 flex flex-col md:flex-row md:items-center justify-between gap-3 hover:bg-white/[0.02] transition">
                        <div class="flex items-start gap-3">
                            <span class="px-2 py-1 rounded-lg text-xs font-mono font-bold ${badgeColor}">${escapeHtml(p.priority)}</span>
                            <div>
                                <div class="flex items-center gap-2">
                                    <span class="font-semibold text-white text-sm">${escapeHtml(p.name)}</span>
                                    <span class="text-xs text-gray-500 font-mono">(${escapeHtml(p.provider_slug)})</span>
                                    ${statusBadge}
                                </div>
                                <div class="text-xs text-gray-400 mt-1 flex flex-wrap items-center gap-x-3 gap-y-1">
                                    <span>Этап: <strong class="text-gray-300">${escapeHtml(p.current_step)}</strong></span>
                                    ${p.latency_ms > 0 ? `<span class="text-[#D4EC98]">Пинг: ${p.latency_ms}ms</span>` : ''}
                                    ${hasVault ? `<span class="text-emerald-400 font-mono">Ключ DPAPI: ${escapeHtml(p.masked_key || 'Защищен')}</span>` : '<span class="text-gray-500">Без сохраненного ключа</span>'}
                                </div>
                                ${isAwaiting && p.manual_instructions ? `
                                    <div class="mt-2 p-2.5 rounded-xl bg-amber-500/10 border border-amber-500/30 text-xs text-amber-200">
                                        <strong>Инструкция:</strong> ${escapeHtml(p.manual_instructions)}
                                        <div class="mt-2 flex items-center gap-2">
                                            <button onclick="continueOnboardingStep('${escapeHtml(p.provider_slug)}')" class="px-3 py-1 rounded-lg bg-amber-500 text-black font-semibold hover:bg-amber-400 active:scale-95 transition">
                                                Я выполнил, продолжить
                                            </button>
                                            <button onclick="promptManualKey('${escapeHtml(p.provider_slug)}', '${escapeHtml(p.name)}')" class="px-3 py-1 rounded-lg bg-white/10 hover:bg-white/20 text-white transition">
                                                Ввести ключ вручную
                                            </button>
                                        </div>
                                    </div>
                                ` : ''}
                            </div>
                        </div>

                        <!-- Actions -->
                        <div class="flex items-center gap-1.5 flex-wrap flex-shrink-0">
                            <button onclick="triggerSingleOnboarding('${escapeHtml(p.provider_slug)}')" class="p-2 rounded-xl bg-white/5 hover:bg-white/10 text-white text-xs font-medium transition" title="Запустить авто-подключение">
                                🚀 Старт
                            </button>
                            <button onclick="promptManualKey('${escapeHtml(p.provider_slug)}', '${escapeHtml(p.name)}')" class="p-2 rounded-xl bg-white/5 hover:bg-white/10 text-[#D4EC98] text-xs font-medium transition" title="Ввести API-ключ в Vault">
                                🔑 Ключ
                            </button>
                            <button onclick="triggerVerify('${escapeHtml(p.provider_slug)}')" class="p-2 rounded-xl bg-white/5 hover:bg-white/10 text-sky-300 text-xs font-medium transition" title="Тест соединения">
                                🔄 Тест
                            </button>
                            ${hasVault ? `
                                <button onclick="triggerDeleteKey('${escapeHtml(p.provider_slug)}')" class="p-2 rounded-xl bg-red-500/10 hover:bg-red-500/20 text-red-300 text-xs font-medium transition" title="Удалить ключ из Vault">
                                    🗑️
                                </button>
                            ` : ''}
                        </div>
                    </div>
                `;
            });

            listEl.innerHTML = html;
        }

        async function startBatchOnboarding(prio) {
            try {
                const res = await fetch('/api/onboarding/start-batch', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ priority: prio, headless: false })
                });
                const data = await res.json();
                if (res.ok) {
                    alert(`Запущено пакетное подключение для ${data.target_count} провайдеров группы ${data.priority_group}`);
                    await refreshOnboardingData();
                } else {
                    alert(`Ошибка: ${data.detail || 'Не удалось запустить пакет'}`);
                }
            } catch (e) {
                alert(`Ошибка: ${e.message}`);
            }
        }

        async function triggerSingleOnboarding(slug) {
            try {
                const res = await fetch('/api/onboarding/start-single', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ slug: slug, headless: false })
                });
                const data = await res.json();
                if (res.ok) {
                    await refreshOnboardingData();
                } else {
                    alert(data.detail || 'Ошибка запуска');
                }
            } catch (e) {
                alert(e.message);
            }
        }

        async function promptManualKey(slug, name) {
            const rawKey = prompt(`Введите API-ключ для провайдера "${name}" (${slug}):\nКлюч будет зашифрован Windows DPAPI в защищенном хранилище.`);
            if (!rawKey || !rawKey.trim()) return;
            try {
                const res = await fetch('/api/onboarding/manual-key', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ slug: slug, api_key: rawKey.trim() })
                });
                const data = await res.json();
                if (res.ok) {
                    alert(`Ключ сохранен в Vault (${data.vault_result.masked}). Статус проверки: ${data.verification.status}`);
                    await refreshOnboardingData();
                } else {
                    alert(`Ошибка сохранения: ${data.detail || 'Неизвестная ошибка'}`);
                }
            } catch (e) {
                alert(`Ошибка: ${e.message}`);
            }
        }

        async function triggerVerify(slug) {
            try {
                const res = await fetch(`/api/onboarding/verify/${encodeURIComponent(slug)}`, { method: 'POST' });
                const data = await res.json();
                alert(`Результат проверки ${slug}: ${data.status} (Пинг: ${data.latency_ms || 0}ms)\n${data.response || data.error || ''}`);
                await refreshOnboardingData();
            } catch (e) {
                alert(`Ошибка проверки: ${e.message}`);
            }
        }

        async function triggerDeleteKey(slug) {
            if (!confirm(`Вы действительно хотите удалить ключ для ${slug} из хранилища Vault?`)) return;
            try {
                const res = await fetch(`/api/onboarding/key/${encodeURIComponent(slug)}`, { method: 'DELETE' });
                if (res.ok) {
                    await refreshOnboardingData();
                }
            } catch (e) {
                alert(e.message);
            }
        }

        async function continueOnboardingStep(slug) {
            try {
                await fetch('/api/onboarding/step-continue', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ slug: slug })
                });
                await refreshOnboardingData();
            } catch (e) {
                alert(e.message);
            }
        }
"""

if "AUTONOMOUS PROVIDER ONBOARDING DASHBOARD" not in tpl_content:
    tpl_content = tpl_content.replace("    </script>\n</body>", dashboard_js + "\n    </script>\n</body>")
    print("Injected Dashboard JavaScript into index.html.")

with open(tpl_path, "w", encoding="utf-8") as f:
    f.write(tpl_content)

# Now synchronize with versus_ai_engine/server.py HTML_CONTENT
with open(srv_path, "r", encoding="utf-8") as f:
    srv_content = f.read()

start_marker = "HTML_CONTENT = r\"\"\""
end_marker = "\"\"\"\n"
s_idx = srv_content.find(start_marker)
if s_idx != -1:
    e_idx = srv_content.find(end_marker, s_idx + len(start_marker))
    if e_idx != -1:
        new_srv_content = srv_content[:s_idx + len(start_marker)] + tpl_content + srv_content[e_idx:]
        with open(srv_path, "w", encoding="utf-8") as f:
            f.write(new_srv_content)
        print("Synchronized HTML_CONTENT in server.py successfully.")
    else:
        print("Error: Could not find end_marker in server.py")
else:
    print("Error: Could not find start_marker in server.py")
