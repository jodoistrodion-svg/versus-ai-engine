import React, { useEffect, useRef, useState } from 'react';
import type { ChatMessageInput } from '../../../shared/ipc';

export interface ChatUIMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  phase?: 'hopping' | 'merging' | 'sinking' | 'ready';
}

interface Props {
  userName: string;
  chatId: string | null;
  messages: ChatUIMessage[];
  onMessagesChange: (chatId: string | null, nextMessages: ChatUIMessage[], titleHint?: string) => void;
}

const GOO_ACTIONS = [
  {
    name: 'Файл',
    label: 'Файл добавлен',
    path: (
      <>
        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
        <polyline points="14 2 14 8 20 8" />
      </>
    )
  },
  {
    name: 'Фото',
    label: 'Фото прикреплено',
    path: (
      <>
        <rect x="3" y="3" width="18" height="18" rx="3" />
        <circle cx="8.5" cy="8.5" r="1.5" />
        <polyline points="21 15 16 10 5 21" />
      </>
    )
  },
  {
    name: 'Код',
    label: 'Фрагмент кода',
    path: (
      <>
        <polyline points="16 18 22 12 16 6" />
        <polyline points="8 6 2 12 8 18" />
      </>
    )
  },
  {
    name: 'Ссылка',
    label: 'Ссылка вставлена',
    path: (
      <>
        <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71" />
        <path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71" />
      </>
    )
  }
] as const;

const GOO_HOMES = [
  { x: -6, y: -64 },
  { x: 30, y: -68 },
  { x: 70, y: -52 },
  { x: 96, y: -16 }
];

function renderFormattedLines(text: string): React.ReactNode {
  const parts = text.split(/(```[\s\S]*?```)/g);
  return parts.map((part, idx) => {
    if (part.startsWith('```') && part.endsWith('```')) {
      const inner = part.slice(3, -3);
      const newlineIdx = inner.indexOf('\n');
      const code = newlineIdx >= 0 ? inner.slice(newlineIdx + 1) : inner;
      return (
        <pre
          key={idx}
          className="my-3 p-4 rounded-xl bg-[#090A0B] border border-white/10 font-mono text-xs overflow-x-auto text-[#D4EC98]"
        >
          <code>{code}</code>
        </pre>
      );
    }
    return (
      <span key={idx} className="whitespace-pre-wrap">
        {part}
      </span>
    );
  });
}

export const ChatPanel: React.FC<Props> = ({ userName, chatId, messages, onMessagesChange }) => {
  const [input, setInput] = useState('');
  const [placeholder, setPlaceholder] = useState('Спросите что угодно...');
  const [activeRequestId, setActiveRequestId] = useState<string | null>(null);
  const [gooOpen, setGooOpen] = useState(false);
  const [gooToast, setGooToast] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const activeReqRef = useRef<string | null>(null);
  const chatIdRef = useRef<string | null>(chatId);
  const messagesRef = useRef<ChatUIMessage[]>(messages);
  const scrollAreaRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const gooWrapRef = useRef<HTMLDivElement | null>(null);
  const toastTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const morphTriggeredRef = useRef<Set<string>>(new Set());

  chatIdRef.current = chatId;
  messagesRef.current = messages;

  const triggerGooMorph = (reqId: string, finalContent: string): void => {
    if (morphTriggeredRef.current.has(reqId)) {
      onMessagesChange(
        chatIdRef.current,
        messagesRef.current.map((m) => (m.id === reqId ? { ...m, content: finalContent, phase: 'ready' } : m))
      );
      return;
    }
    morphTriggeredRef.current.add(reqId);

    onMessagesChange(
      chatIdRef.current,
      messagesRef.current.map((m) => (m.id === reqId ? { ...m, content: finalContent, phase: 'merging' } : m))
    );
    setTimeout(() => {
      onMessagesChange(
        chatIdRef.current,
        messagesRef.current.map((m) => (m.id === reqId ? { ...m, phase: 'sinking' } : m))
      );
    }, 300);
    setTimeout(() => {
      onMessagesChange(
        chatIdRef.current,
        messagesRef.current.map((m) => (m.id === reqId ? { ...m, phase: 'ready' } : m))
      );
    }, 500);
  };

  useEffect(() => {
    return window.versusAPI.onChatStream((evt) => {
      if (evt.requestId !== activeReqRef.current) return;

      const cur = messagesRef.current.find((m) => m.id === evt.requestId);
      const nextText = evt.error
        ? [cur?.content, `⚠️ ${evt.error}`].filter(Boolean).join('\\n\\n')
        : (cur?.content || '') + evt.deltaContent;

      if (cur && cur.phase !== 'ready' && cur.phase !== 'merging' && cur.phase !== 'sinking') {
        if (nextText.length > 0 || evt.done) {
          triggerGooMorph(evt.requestId, nextText || 'Ответ получен от ядра Versus AI.');
        }
      } else {
        onMessagesChange(
          chatIdRef.current,
          messagesRef.current.map((m) => (m.id === evt.requestId ? { ...m, content: nextText } : m))
        );
      }

      if (evt.done) {
        activeReqRef.current = null;
        setActiveRequestId(null);
      }
    });
  }, [onMessagesChange]);

  useEffect(() => {
    const el = scrollAreaRef.current;
    if (el) {
      el.scrollTop = el.scrollHeight;
    }
  }, [messages.length, activeRequestId]);

  useEffect(() => {
    const onDocClick = (e: MouseEvent): void => {
      if (gooOpen && gooWrapRef.current && !gooWrapRef.current.contains(e.target as Node)) {
        setGooOpen(false);
      }
    };
    document.addEventListener('click', onDocClick);
    return () => document.removeEventListener('click', onDocClick);
  }, [gooOpen]);

  const handleGooAction = (idx: number): void => {
    setGooOpen(false);
    const act = GOO_ACTIONS[idx];
    setGooToast(act.label);
    if (toastTimerRef.current) clearTimeout(toastTimerRef.current);
    toastTimerRef.current = setTimeout(() => setGooToast(null), 2200);
    setPlaceholder(`Прикреплено: [${act.name}]. Спросите что угодно...`);
    setTimeout(() => inputRef.current?.focus(), 120);
  };

  const handleSend = async (e: React.FormEvent): Promise<void> => {
    e.preventDefault();
    const prompt = input.trim();
    if (!prompt || activeReqRef.current) return;

    const reqId = `req-${Date.now()}`;
    const resolvedChatId = chatIdRef.current || `chat-${Date.now()}`;
    const userMsg: ChatUIMessage = { id: `u-${reqId}`, role: 'user', content: prompt };
    const assistantPlaceholder: ChatUIMessage = {
      id: reqId,
      role: 'assistant',
      content: '',
      phase: 'hopping'
    };

    const history: ChatMessageInput[] = [
      {
        role: 'system',
        content: 'You are Versus AI Assistant. Answer in Russian, concise, direct, helpful, and professional.'
      },
      ...messagesRef.current.map((m) => ({ role: m.role, content: m.content })),
      { role: 'user', content: prompt }
    ];

    const nextMessages = [...messagesRef.current, userMsg, assistantPlaceholder];
    setInput('');
    setPlaceholder('Спросите что угодно...');
    activeReqRef.current = reqId;
    setActiveRequestId(reqId);
    onMessagesChange(resolvedChatId, nextMessages, prompt);

    try {
      await window.versusAPI.startChatStream({
        requestId: reqId,
        model: 'auto',
        messages: history,
        sessionId: resolvedChatId,
        clientEnv: 'desktop'
      });
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Сервер Versus временно недоступен.';
      triggerGooMorph(reqId, `⚠️ Ошибка соединения с ядром Versus: ${msg}`);
      activeReqRef.current = null;
      setActiveRequestId(null);
    }
  };

  const handleCancel = async (): Promise<void> => {
    if (!activeRequestId) return;
    await window.versusAPI.cancelChatStream(activeRequestId);
  };

  const handleCopy = (id: string, text: string): void => {
    if (navigator.clipboard?.writeText) {
      void navigator.clipboard.writeText(text);
      setCopiedId(id);
      setTimeout(() => setCopiedId((prev) => (prev === id ? null : prev)), 1500);
    }
  };

  const hasPromptText = input.trim().length > 0;

  return (
    <section id="chatViewContainer" className="w-full h-full flex flex-col justify-between overflow-hidden">
      {/* Scrollable chat area */}
      <main
        id="chatScrollArea"
        ref={scrollAreaRef}
        className="flex-1 w-full max-w-2xl mx-auto overflow-y-auto px-4 py-8 custom-scroll flex flex-col justify-between"
      >
        {messages.length === 0 ? (
          <div id="greetingContainer" className="my-auto flex flex-col items-center justify-center text-center py-16 animate-fade-in">
            <h2 className="text-2xl sm:text-3xl font-semibold text-white tracking-tight">
              Рады вас видеть, <span id="greetingUserName" className="text-white font-semibold">{userName}</span>.
            </h2>
          </div>
        ) : (
          <div id="messagesList" className="flex flex-col gap-6 w-full">
            {messages.map((m) =>
              m.role === 'user' ? (
                <div key={m.id} className="flex justify-end w-full animate-fade-in">
                  <div className="max-w-[80%] bg-[#1A385C] text-white px-5 py-3 rounded-2xl rounded-tr-sm shadow-md text-sm leading-relaxed break-words">
                    {m.content}
                  </div>
                </div>
              ) : (
                <div key={m.id} className="flex gap-3.5 w-full items-start animate-fade-in">
                  <div className="w-8 h-8 rounded-xl bg-white/10 flex items-center justify-center flex-shrink-0 text-white mt-1 border border-white/10">
                    <svg
                      className="w-4 h-4 text-[#D4EC98]"
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="2.5"
                    >
                      <polygon points="12 2 2 7 12 12 22 7 12 2" />
                    </svg>
                  </div>
                  <div className="flex-1 flex flex-col gap-2 min-w-0">
                    <div className="text-xs font-semibold text-gray-400">Versus</div>

                    {m.phase && m.phase !== 'ready' ? (
                      <div className="bubble-think" role="status" aria-label="Thinking">
                        <div className={`goo-think ${m.phase}`}>
                          <i />
                          <i />
                          <i />
                        </div>
                      </div>
                    ) : (
                      <>
                        <div className="assistant-content text-sm text-gray-200 leading-relaxed break-words">
                          {renderFormattedLines(m.content || '...')}
                        </div>
                        <div className="flex items-center gap-2 mt-2 pt-1 text-gray-400">
                          <button
                            type="button"
                            onClick={() => handleCopy(m.id, m.content)}
                            className="p-1.5 rounded-lg hover:text-white hover:bg-white/5 transition flex items-center gap-1 text-[11px]"
                            title="Копировать"
                          >
                            <svg
                              className="w-4 h-4"
                              viewBox="0 0 24 24"
                              fill="none"
                              stroke="currentColor"
                              strokeWidth="2"
                            >
                              <rect x="9" y="9" width="13" height="13" rx="2" ry="2" />
                              <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
                            </svg>
                            {copiedId === m.id && <span className="text-[#D4EC98]">Скопировано</span>}
                          </button>
                        </div>
                      </>
                    )}
                  </div>
                </div>
              )
            )}
          </div>
        )}
      </main>

      {/* Floating bottom pill input bar with Goo Menu */}
      <footer className="w-full max-w-2xl mx-auto px-4 pb-6 pt-2 z-20">
        <form onSubmit={handleSend} className="chat-input-pill w-full px-4 py-2.5 flex items-center gap-3 relative">
          <div className="goo-menu-wrap" ref={gooWrapRef}>
            <div className={`goo-floating-toast ${gooToast ? 'show' : ''}`}>
              {gooToast && (
                <span className="flex items-center gap-1.5">
                  <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
                    <polyline points="20 6 9 17 4 12" />
                  </svg>
                  {gooToast}
                </span>
              )}
            </div>

            <div className="goo-layer">
              <div className="goo-anchor-blob" />
              {GOO_ACTIONS.map((_, idx) => {
                const home = GOO_HOMES[idx];
                return (
                  <div
                    key={idx}
                    className="goo-blob"
                    style={{
                      transform: gooOpen ? `translate(${home.x}px, ${home.y}px)` : 'translate(0px, 0px)',
                      transitionDelay: gooOpen ? `${idx * 35}ms` : `${(GOO_ACTIONS.length - 1 - idx) * 25}ms`
                    }}
                  />
                );
              })}
            </div>

            <div className="goo-ui">
              {GOO_ACTIONS.map((act, idx) => {
                const home = GOO_HOMES[idx];
                return (
                  <button
                    key={act.name}
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      handleGooAction(idx);
                    }}
                    className={`goo-btn ${gooOpen ? 'open' : ''}`}
                    style={{
                      transform: gooOpen ? `translate(${home.x}px, ${home.y}px)` : 'translate(0px, 0px)',
                      transitionDelay: gooOpen ? `${idx * 35}ms` : `${(GOO_ACTIONS.length - 1 - idx) * 25}ms`
                    }}
                  >
                    <svg className="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                      {act.path}
                    </svg>
                    <span className="goo-tip">{act.name}</span>
                  </button>
                );
              })}
            </div>

            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                setGooOpen((prev) => !prev);
              }}
              className="w-8 h-8 rounded-full border border-white/20 bg-[#242424] hover:bg-white/10 active:scale-95 flex items-center justify-center text-white transition-all flex-shrink-0 z-30 relative"
              title="Прикрепить"
            >
              <svg
                className="w-4 h-4 transition-transform duration-300"
                style={{ transform: gooOpen ? 'rotate(135deg)' : 'rotate(0deg)' }}
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2.2"
                strokeLinecap="round"
                strokeLinejoin="round"
              >
                <line x1="12" y1="5" x2="12" y2="19" />
                <line x1="5" y1="12" x2="19" y2="12" />
              </svg>
            </button>
          </div>

          <input
            ref={inputRef}
            id="chatInput"
            type="text"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder={placeholder}
            autoComplete="off"
            className="flex-1 bg-transparent border-none text-white text-sm placeholder-gray-400 focus:outline-none"
          />

          {activeRequestId ? (
            <button
              type="button"
              onClick={handleCancel}
              className="w-8 h-8 rounded-full flex items-center justify-center transition-all duration-200 flex-shrink-0 bg-red-500/20 border border-red-500/40 text-red-200 hover:scale-105 active:scale-95"
              title="Остановить"
            >
              <svg className="w-3.5 h-3.5 fill-current" viewBox="0 0 24 24">
                <rect x="6" y="6" width="12" height="12" rx="2" />
              </svg>
            </button>
          ) : (
            <button
              type="submit"
              className={`w-8 h-8 rounded-full flex items-center justify-center transition-all duration-200 flex-shrink-0 hover:scale-105 active:scale-95 ${
                hasPromptText
                  ? 'bg-white text-black shadow-md'
                  : 'bg-transparent text-[#c084fc] hover:text-[#d8b4fe]'
              }`}
              title="Отправить"
            >
              <svg
                className="w-5 h-5"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2.5"
                strokeLinecap="round"
                strokeLinejoin="round"
              >
                {hasPromptText ? (
                  <>
                    <line x1="12" y1="19" x2="12" y2="5" />
                    <polyline points="5 12 12 5 19 12" />
                  </>
                ) : (
                  <>
                    <line x1="5" y1="12" x2="19" y2="12" />
                    <polyline points="12 5 19 12 12 19" />
                  </>
                )}
              </svg>
            </button>
          )}
        </form>

        <p className="text-[11px] text-gray-500 text-center mt-2.5">
          Versus AI может допускать неточности. Проверяйте важную информацию.
        </p>
      </footer>
    </section>
  );
};
