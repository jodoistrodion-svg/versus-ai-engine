import React, { useCallback, useEffect, useState } from 'react';
import type {
  AuthCallbackDTO,
  PermissionDecisionValue,
  PermissionPromptDTO,
  SyncMessageDTO,
  UpdateStatusDTO,
  UserProfileDTO
} from '../../shared/ipc';
import fonWebVideo from './assets/fonWeb.mp4';
import noirMeshVideo from './assets/noir-mesh.mp4';
import versusIcon from './assets/versus_icon.png';
import { AuthModal } from './components/AuthModal';
import { ChatPanel, type ChatUIMessage } from './components/ChatPanel';
import { PermissionModal } from './components/PermissionModal';
import { ProvidersPanel } from './components/ProvidersPanel';
import { UpdateBanner } from './components/UpdateBanner';

type Screen = 'login' | 'register' | 'dialog';
type Tab = 'chat' | 'files' | 'projects' | 'plugins';

interface SavedChat {
  id: string;
  title: string;
  messages: ChatUIMessage[];
}

function getMessageSortKey(message: SyncMessageDTO): number {
  const normalizedId = message.id.replace(/^u-/, '');
  const requestTimestamp = normalizedId.match(/^req-(\d+)$/)?.[1];
  const timestamp = requestTimestamp ? Number(requestTimestamp) : message.createdAtUnix * 1000;
  return timestamp * 2 + (message.role === 'user' ? 0 : 1);
}

function restoreSavedChats(records: SyncMessageDTO[]): SavedChat[] {
  const grouped = new Map<string, SyncMessageDTO[]>();
  for (const record of records) {
    if (!record.sessionId || (record.role !== 'user' && record.role !== 'assistant')) continue;
    const session = grouped.get(record.sessionId) || [];
    session.push(record);
    grouped.set(record.sessionId, session);
  }

  return [...grouped.entries()]
    .map(([id, sessionRecords]) => {
      const ordered = [...sessionRecords].sort((a, b) => getMessageSortKey(a) - getMessageSortKey(b));
      const messages: ChatUIMessage[] = ordered.map((record) => ({
        id: record.id,
        role: record.role as ChatUIMessage['role'],
        content: record.content,
        phase: 'ready'
      }));
      const firstUserMessage = messages.find((message) => message.role === 'user')?.content || 'Диалог';
      const title = firstUserMessage.slice(0, 24) + (firstUserMessage.length > 24 ? '...' : '');
      return { id, title, messages, lastMessageAt: Math.max(...sessionRecords.map((m) => m.createdAtUnix)) };
    })
    .sort((a, b) => b.lastMessageAt - a.lastMessageAt)
    .map(({ lastMessageAt: _lastMessageAt, ...chat }) => chat);
}

function buildSyncMessages(sessionId: string, messages: ChatUIMessage[]): SyncMessageDTO[] {
  return messages
    .filter((message) => message.role === 'user' || (message.phase === 'ready' && message.content.trim().length > 0))
    .map((message) => {
      const normalizedId = message.id.replace(/^u-/, '');
      const requestTimestamp = normalizedId.match(/^req-(\d+)$/)?.[1];
      const createdAtUnix = requestTimestamp
        ? Math.floor(Number(requestTimestamp) / 1000)
        : Math.floor(Date.now() / 1000);
      return {
        id: message.id,
        sessionId,
        role: message.role,
        content: message.content,
        model: message.role === 'assistant' ? 'auto' : '',
        createdAtUnix
      };
    });
}

export default function App(): React.ReactElement {
  const [screen, setScreen] = useState<Screen>('login');
  const [tab, setTab] = useState<Tab>('chat');
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [mobileSidebarOpen, setMobileSidebarOpen] = useState(false);

  const [pendingPermission, setPendingPermission] = useState<PermissionPromptDTO | null>(null);
  const [authCallback, setAuthCallback] = useState<AuthCallbackDTO | null>(null);
  const [currentUser, setCurrentUser] = useState<UserProfileDTO | null>(null);
  const [updateStatus, setUpdateStatus] = useState<UpdateStatusDTO>({ state: 'idle' });

  const [savedChats, setSavedChats] = useState<SavedChat[]>([]);
  const [activeChatId, setActiveChatId] = useState<string | null>(null);
  const [activeMessages, setActiveMessages] = useState<ChatUIMessage[]>([]);
  const [chatSyncUserId, setChatSyncUserId] = useState<string | null>(null);
  const currentUserId = currentUser?.id || null;

  useEffect(() => {
    window.versusAPI
      .getCurrentUser()
      .then((res) => {
        if (res.authenticated && res.user) {
          setCurrentUser(res.user);
          setScreen('dialog');
        }
      })
      .catch(() => {});

    const unsubPerm = window.versusAPI.onPermissionPrompt((prompt) => {
      setPendingPermission(prompt);
    });
    const unsubAuth = window.versusAPI.onAuthCallback((cb) => {
      setAuthCallback(cb);
      if (cb.profile) {
        setCurrentUser(cb.profile);
        setScreen('dialog');
      } else if (cb.error) {
        setScreen('login');
      }
    });
    const unsubUpd = window.versusAPI.onUpdateStatus((st) => {
      setUpdateStatus(st);
    });

    return () => {
      unsubPerm();
      unsubAuth();
      unsubUpd();
    };
  }, []);

  useEffect(() => {
    if (!currentUserId) {
      setChatSyncUserId(null);
      return;
    }

    let cancelled = false;
    setChatSyncUserId(null);
    setSavedChats([]);
    setActiveChatId(null);
    setActiveMessages([]);

    void window.versusAPI
      .syncMessages({ sessionId: '' })
      .then(({ messages }) => {
        if (cancelled) return;
        const restored = restoreSavedChats(messages);
        setSavedChats(restored);
        if (restored.length > 0) {
          setActiveChatId(restored[0].id);
          setActiveMessages(restored[0].messages);
        }
      })
      .catch(() => {
        // Keep the desktop usable while the cloud sync service is unavailable.
      })
      .finally(() => {
        if (!cancelled) setChatSyncUserId(currentUserId);
      });

    return () => {
      cancelled = true;
    };
  }, [currentUserId]);

  useEffect(() => {
    if (!currentUserId || chatSyncUserId !== currentUserId || !activeChatId || activeMessages.length === 0) {
      return;
    }

    const pendingMessages = buildSyncMessages(activeChatId, activeMessages);
    if (pendingMessages.length === 0) return;

    const timer = window.setTimeout(() => {
      void window.versusAPI
        .syncMessages({ sessionId: activeChatId, pushMessages: pendingMessages })
        .catch(() => {
          // A later message update retries the idempotent upsert.
        });
    }, 700);

    return () => window.clearTimeout(timer);
  }, [activeChatId, activeMessages, chatSyncUserId, currentUserId]);

  const handlePermissionDecide = async (id: string, decision: PermissionDecisionValue): Promise<void> => {
    await window.versusAPI.decidePermission({ permissionRequestId: id, decision });
    setPendingPermission(null);
  };

  const handleMessagesChange = useCallback(
    (chatId: string | null, nextMessages: ChatUIMessage[], titleHint?: string) => {
      setActiveChatId(chatId);
      setActiveMessages(nextMessages);
      if (!chatId) return;

      setSavedChats((prev) => {
        const idx = prev.findIndex((c) => c.id === chatId);
        if (idx >= 0) {
          const copy = [...prev];
          copy[idx] = { ...copy[idx], messages: nextMessages };
          return copy;
        }
        const firstUser = titleHint || nextMessages.find((m) => m.role === 'user')?.content || 'Диалог';
        const title = firstUser.slice(0, 24) + (firstUser.length > 24 ? '...' : '');
        return [{ id: chatId, title, messages: nextMessages }, ...prev];
      });
    },
    []
  );

  const flushActiveChat = (): void => {
    if (!currentUserId || chatSyncUserId !== currentUserId || !activeChatId) return;
    const pushMessages = buildSyncMessages(activeChatId, activeMessages);
    if (pushMessages.length === 0) return;
    void window.versusAPI.syncMessages({ sessionId: activeChatId, pushMessages }).catch(() => {
      // The next message update retries the idempotent upsert.
    });
  };

  const handleNewChat = (): void => {
    flushActiveChat();
    setTab('chat');
    setMobileSidebarOpen(false);
    setActiveChatId(null);
    setActiveMessages([]);
  };

  const handleSelectChat = (chat: SavedChat): void => {
    flushActiveChat();
    setTab('chat');
    setMobileSidebarOpen(false);
    setActiveChatId(chat.id);
    setActiveMessages(chat.messages);
  };

  const handleLogout = async (): Promise<void> => {
    if (currentUserId && chatSyncUserId === currentUserId && activeChatId) {
      const pushMessages = buildSyncMessages(activeChatId, activeMessages);
      if (pushMessages.length > 0) {
        await window.versusAPI.syncMessages({ sessionId: activeChatId, pushMessages }).catch(() => undefined);
      }
    }
    try {
      await window.versusAPI.logout();
    } catch {
      // ignore logout error
    }
    setCurrentUser(null);
    setActiveChatId(null);
    setActiveMessages([]);
    setSavedChats([]);
    setScreen('login');
  };

  const switchTab = (next: Tab): void => {
    setTab(next);
    setMobileSidebarOpen(false);
  };

  const isAuthScreen = screen !== 'dialog';
  const displayName =
    currentUser?.displayName ||
    currentUser?.email?.split('@')[0] ||
    authCallback?.user ||
    authCallback?.email?.split('@')[0] ||
    'Member';

  const avatarInitial = displayName.charAt(0).toUpperCase() || 'U';
  const avatarUrl = currentUser?.avatarUrl || authCallback?.avatar || '';

  return (
    <div className="relative w-screen h-screen m-0 p-0 overflow-hidden bg-[#090A0B] text-[#E2E8F0]">
      {/* SVG FILTERS (Goo Menu & Goo Thinking) */}
      <svg width="0" height="0" style={{ position: 'absolute', pointerEvents: 'none' }} aria-hidden="true">
        <filter id="goo" x="-50%" y="-50%" width="200%" height="200%">
          <feGaussianBlur in="SourceGraphic" stdDeviation="8" result="b" />
          <feColorMatrix in="b" mode="matrix" values="1 0 0 0 0  0 1 0 0 0  0 0 1 0 0  0 0 0 20 -9" result="g" />
          <feComposite in="SourceGraphic" in2="g" operator="atop" />
        </filter>
        <filter id="dotgoo" x="-50%" y="-50%" width="200%" height="200%">
          <feGaussianBlur in="SourceGraphic" stdDeviation="3.2" result="b" />
          <feColorMatrix in="b" mode="matrix" values="1 0 0 0 0  0 1 0 0 0  0 0 1 0 0  0 0 0 20 -8" />
        </filter>
      </svg>

      {/* VIDEO 1: Step 1 Background (fonWeb.mp4 for Login & Registration) */}
      <video
        id="bgVideoAuth"
        className={`video-bg ${isAuthScreen ? 'opacity-100' : 'opacity-0'}`}
        autoPlay
        loop
        muted
        playsInline
        preload="auto"
      >
        <source src={fonWebVideo} type="video/mp4" />
      </video>

      {/* VIDEO 2: Step 2 Background (noir-mesh.mp4 for Dialog Screen) */}
      <video
        id="bgVideoDialog"
        className={`video-bg ${isAuthScreen ? 'opacity-0' : 'opacity-100'}`}
        autoPlay
        loop
        muted
        playsInline
        preload="auto"
      >
        <source src={noirMeshVideo} type="video/mp4" />
      </video>

      {/* DARK AMBIENT OVERLAY */}
      <div
        id="ambientOverlay"
        className={`fixed inset-0 z-[1] pointer-events-none transition-colors duration-700 ${
          isAuthScreen ? 'bg-black/55' : 'bg-black/75'
        }`}
      />

      {/* SUBTLE RUSSIAN UPDATE TOAST (visible ONLY when state === 'downloaded') */}
      <UpdateBanner
        status={updateStatus}
        onRestart={() => {
          void window.versusAPI.restartToUpdate();
        }}
      />

      {/* STEP 1A & 1B: FULL-SCREEN LEGACY AUTH SCREENS */}
      <AuthModal
        visibleScreen={screen}
        initialError={authCallback?.error}
        onSwitchScreen={(next) => setScreen(next)}
        onAuthenticated={(user) => {
          setCurrentUser(user);
          setScreen('dialog');
          setTab('chat');
        }}
      />

      {/* STEP 2: FLOATING SIDEBAR + DIALOG WORKSPACE */}
      <div
        id="stepDialog"
        className={`${screen === 'dialog' ? '' : 'hidden'} relative z-10 w-full h-full flex overflow-hidden p-3 gap-3 transition-all duration-500`}
      >
        {mobileSidebarOpen && (
          <div
            onClick={() => setMobileSidebarOpen(false)}
            className="fixed inset-0 bg-black/65 backdrop-blur-sm z-[55] md:hidden"
          />
        )}

        {/* FLOATING GLASS SIDEBAR */}
        <aside
          id="sidebar"
          className={`sidebar-container h-full flex flex-col justify-between p-3.5 relative z-20 flex-shrink-0 ${
            sidebarCollapsed ? 'collapsed' : ''
          } ${mobileSidebarOpen ? 'mobile-open' : ''}`}
        >
          <div className="flex flex-col w-full min-w-0">
            {/* TOP HEADER INSIDE SIDEBAR */}
            <div className="flex items-center justify-between mb-4 px-1.5 h-10 w-full">
              <div className="flex items-center gap-2.5 overflow-hidden">
                <img
                  src={versusIcon}
                  alt="Versus"
                  className="w-8 h-8 rounded-xl flex-shrink-0 object-cover shadow-md shadow-[#D4EC98]/10 border border-[#D4EC98]/20"
                />
                <span className="font-bold text-sm text-white tracking-wide whitespace-nowrap">Versus 2.0</span>
              </div>
              <button
                type="button"
                onClick={() => {
                  if (window.innerWidth <= 768) {
                    setMobileSidebarOpen(false);
                  } else {
                    setSidebarCollapsed(true);
                  }
                }}
                className="p-1.5 rounded-xl hover:bg-white/10 text-gray-400 hover:text-white transition flex-shrink-0"
                title="Свернуть / Развернуть"
              >
                <svg
                  className="w-4 h-4 transition-transform duration-300"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2.2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                >
                  <polyline points="15 18 9 12 15 6" />
                </svg>
              </button>
            </div>

            {/* 4 EXACT ORIGINAL SIDEBAR MENU ITEMS */}
            <nav className="flex flex-col gap-1 w-full">
              <button
                type="button"
                onClick={handleNewChat}
                className={`flex items-center gap-3 w-full px-3 py-2.5 rounded-2xl text-sm font-medium transition ${
                  tab === 'chat'
                    ? 'text-white bg-white/10 hover:bg-white/15'
                    : 'text-gray-400 hover:text-white hover:bg-white/5'
                }`}
                title="Новый чат"
              >
                <svg
                  className="w-5 h-5 flex-shrink-0 text-[#D4EC98]"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                >
                  <path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7" />
                  <path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z" />
                </svg>
                <span className="whitespace-nowrap">Новый чат</span>
              </button>

              <button
                type="button"
                onClick={() => switchTab('files')}
                className={`flex items-center gap-3 w-full px-3 py-2.5 rounded-2xl text-sm font-medium transition ${
                  tab === 'files'
                    ? 'text-white bg-white/10 hover:bg-white/15'
                    : 'text-gray-400 hover:text-white hover:bg-white/5'
                }`}
                title="Files"
              >
                <svg
                  className="w-5 h-5 flex-shrink-0"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                >
                  <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
                  <polyline points="14 2 14 8 20 8" />
                  <line x1="16" y1="13" x2="8" y2="13" />
                  <line x1="16" y1="17" x2="8" y2="17" />
                </svg>
                <span className="whitespace-nowrap">Files</span>
              </button>

              <button
                type="button"
                onClick={() => switchTab('projects')}
                className={`flex items-center gap-3 w-full px-3 py-2.5 rounded-2xl text-sm font-medium transition ${
                  tab === 'projects'
                    ? 'text-white bg-white/10 hover:bg-white/15'
                    : 'text-gray-400 hover:text-white hover:bg-white/5'
                }`}
                title="Projects"
              >
                <svg
                  className="w-5 h-5 flex-shrink-0"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                >
                  <rect x="3" y="3" width="7" height="7" rx="1.5" />
                  <rect x="14" y="3" width="7" height="7" rx="1.5" />
                  <rect x="3" y="14" width="7" height="7" rx="1.5" />
                  <rect x="14" y="14" width="7" height="7" rx="1.5" />
                </svg>
                <span className="whitespace-nowrap">Projects</span>
              </button>

              <button
                type="button"
                onClick={() => switchTab('plugins')}
                className={`flex items-center gap-3 w-full px-3 py-2.5 rounded-2xl text-sm font-medium transition ${
                  tab === 'plugins'
                    ? 'text-white bg-white/10 hover:bg-white/15'
                    : 'text-gray-400 hover:text-white hover:bg-white/5'
                }`}
                title="Плагины"
              >
                <svg
                  className="w-5 h-5 flex-shrink-0"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                >
                  <circle cx="12" cy="12" r="10" />
                  <path d="M12 8a4 4 0 0 0-4 4v1a4 4 0 0 0 8 0v-1a4 4 0 0 0-4-4z" />
                  <line x1="12" y1="17" x2="12" y2="21" />
                </svg>
                <span className="whitespace-nowrap">Плагины</span>
              </button>
            </nav>

            {/* RECENT CHATS LIST */}
            <div className="mt-4 pt-3 border-t border-white/5 flex flex-col gap-1 overflow-y-auto max-h-[35vh] custom-scroll">
              <span className="text-[11px] font-semibold uppercase tracking-wider text-gray-500 px-3 mb-1">
                История чатов
              </span>
              {savedChats.map((chat) => {
                const isActive = chat.id === activeChatId && tab === 'chat';
                return (
                  <button
                    key={chat.id}
                    type="button"
                    onClick={() => handleSelectChat(chat)}
                    className={`w-full text-left px-3 py-2 rounded-xl text-xs truncate transition flex items-center gap-2 ${
                      isActive ? 'bg-white/10 text-white font-medium' : 'text-gray-300 hover:text-white hover:bg-white/5'
                    }`}
                  >
                    <svg
                      className={`w-3.5 h-3.5 flex-shrink-0 ${isActive ? 'text-[#D4EC98]' : 'text-gray-500'}`}
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="2"
                    >
                      <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
                    </svg>
                    <span className="truncate">{chat.title}</span>
                  </button>
                );
              })}
            </div>
          </div>

          {/* BOTTOM SECTION: USER PROFILE & LOGOUT ONLY (1:1 legacy) */}
          <div className="pt-3 border-t border-white/5 flex items-center justify-between w-full px-1">
            <div className="flex items-center gap-2.5 overflow-hidden">
              <div className="w-8 h-8 rounded-full bg-[#1A385C] flex items-center justify-center text-xs font-bold text-white uppercase flex-shrink-0 shadow-sm overflow-hidden">
                {avatarUrl ? (
                  <img src={avatarUrl} alt={displayName} className="w-full h-full rounded-full object-cover" />
                ) : (
                  avatarInitial
                )}
              </div>
              <div className="flex flex-col overflow-hidden">
                <span className="text-xs font-semibold text-gray-200 truncate">{displayName}</span>
              </div>
            </div>
            <button
              type="button"
              onClick={handleLogout}
              className="p-1.5 rounded-xl text-gray-400 hover:text-white hover:bg-white/10 transition flex-shrink-0"
              title="Выйти из аккаунта"
            >
              <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" strokeWidth="2">
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  d="M17 16l4-4m0 0l-4-4m4 4H7m6 4v1a3 3 0 01-3 3H6a3 3 0 01-3-3V7a3 3 0 013-3h4a3 3 0 013 3v1"
                />
              </svg>
            </button>
          </div>
        </aside>

        {/* MAIN CONTENT AREA */}
        <div className="flex-1 h-full flex flex-col justify-between overflow-hidden relative">
          {sidebarCollapsed && (
            <button
              type="button"
              onClick={() => setSidebarCollapsed(false)}
              className="hidden md:flex absolute top-4 left-4 z-30 p-2.5 rounded-2xl bg-[#14171A]/80 hover:bg-white/10 text-gray-300 hover:text-white border border-white/10 backdrop-blur-xl shadow-xl transition-all duration-300 items-center justify-center group"
              title="Развернуть боковую панель"
            >
              <svg
                className="w-5 h-5 text-[#D4EC98] group-hover:scale-110 transition-transform"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
              >
                <rect x="3" y="3" width="18" height="18" rx="2" ry="2" />
                <line x1="9" y1="3" x2="9" y2="21" />
                <polyline points="13 10 15 12 13 14" />
              </svg>
            </button>
          )}

          {/* MOBILE TOP BAR */}
          <header className="flex md:hidden items-center justify-between px-3.5 py-2.5 border-b border-white/5 z-20 bg-black/30 backdrop-blur-md flex-shrink-0">
            <button
              type="button"
              onClick={() => setMobileSidebarOpen(true)}
              className="p-2 rounded-xl text-gray-300 hover:text-white hover:bg-white/10 active:scale-95 transition"
              title="Меню"
            >
              <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24" strokeWidth="2">
                <line x1="3" y1="6" x2="21" y2="6" />
                <line x1="3" y1="12" x2="21" y2="12" />
                <line x1="3" y1="18" x2="21" y2="18" />
              </svg>
            </button>
            <div className="flex items-center gap-2">
              <div className="w-6 h-6 rounded-lg bg-gradient-to-tr from-[#D4EC98] to-[#9CD564] flex items-center justify-center flex-shrink-0">
                <svg className="w-3.5 h-3.5 text-black" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
                  <polygon points="12 2 2 7 12 12 22 7 12 2" />
                </svg>
              </div>
              <span className="font-bold text-sm text-white tracking-wide">Versus 2.0</span>
            </div>
            <button
              type="button"
              onClick={handleNewChat}
              className="p-2 rounded-xl text-[#D4EC98] hover:bg-white/10 active:scale-95 transition"
              title="Новый чат"
            >
              <svg
                className="w-5 h-5"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
              >
                <path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7" />
                <path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z" />
              </svg>
            </button>
          </header>

          {tab === 'chat' && (
            <ChatPanel
              userName={displayName}
              chatId={activeChatId}
              messages={activeMessages}
              onMessagesChange={handleMessagesChange}
            />
          )}
          {(tab === 'files' || tab === 'projects') && (
            <section className="w-full h-full flex flex-col items-center justify-center animate-fade-in p-6">
              <div className="text-center">
                <p className="text-sm font-medium text-gray-400 capitalize">{tab}</p>
              </div>
            </section>
          )}
          {tab === 'plugins' && <ProvidersPanel />}
        </div>
      </div>

      <PermissionModal prompt={pendingPermission} onDecide={handlePermissionDecide} />
    </div>
  );
}
