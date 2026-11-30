import React, { useState } from 'react';
import type { UserProfileDTO } from '../../../shared/ipc';
import versusIcon from '../assets/versus_icon.png';

interface Props {
  visibleScreen: 'login' | 'register' | 'dialog';
  initialError?: string;
  onSwitchScreen: (screen: 'login' | 'register') => void;
  onAuthenticated: (user: UserProfileDTO) => void;
}

function ratePassword(p: string): number {
  if (!p || p.length < 6) return 0;
  let s = 1;
  if (p.length >= 8 && /[a-z]/.test(p) && /[A-Z]/.test(p)) s++;
  if (/[0-9]/.test(p)) s++;
  if (/[^A-Za-z0-9]/.test(p) && p.length >= 10) s++;
  return s;
}

const PW_COLORS = ['#ff5a5f', '#ff9f0a', '#ffd23f', '#34d17a'];
const PW_WORDS = ['Слишком короткий', 'Слабый', 'Нормальный', 'Хороший', 'Надёжный'];

export const AuthModal: React.FC<Props> = ({
  visibleScreen,
  initialError,
  onSwitchScreen,
  onAuthenticated
}) => {
  const [loginValue, setLoginValue] = useState('');
  const [loginPassword, setLoginPassword] = useState('');
  const [loginError, setLoginError] = useState(initialError || '');

  const [regUsername, setRegUsername] = useState('');
  const [regEmail, setRegEmail] = useState('');
  const [regPassword, setRegPassword] = useState('');
  const [regPasswordRepeat, setRegPasswordRepeat] = useState('');
  const [showRegPw, setShowRegPw] = useState(false);
  const [showRegPwRepeat, setShowRegPwRepeat] = useState(false);
  const [regError, setRegError] = useState('');
  const [busy, setBusy] = useState(false);

  const pwScore = ratePassword(regPassword);
  const pwActiveColor = pwScore > 0 ? PW_COLORS[Math.min(pwScore - 1, 3)] : '#828282';

  const handleGoogleLogin = async (): Promise<void> => {
    setLoginError('');
    setBusy(true);
    try {
      const res = await window.versusAPI.startOAuth('google');
      if (!res.started && res.message) {
        setLoginError(res.message);
      }
    } catch (err) {
      setLoginError(err instanceof Error ? err.message : 'Ошибка входа через Google');
    } finally {
      setBusy(false);
    }
  };

  const handleGithubInfo = (): void => {
    setLoginError('Вход через GitHub временно недоступен. Используйте Google или Email.');
  };

  const handleLoginSubmit = async (e: React.FormEvent): Promise<void> => {
    e.preventDefault();
    setLoginError('');
    setBusy(true);
    try {
      const res = await window.versusAPI.loginPassword({
        login: loginValue.trim(),
        password: loginPassword
      });
      if (res.authenticated && res.user) {
        onAuthenticated(res.user);
      } else {
        setLoginError('Неверный логин или пароль');
      }
    } catch (err) {
      setLoginError(err instanceof Error ? err.message : 'Ошибка входа');
    } finally {
      setBusy(false);
    }
  };

  const handleRegisterSubmit = async (e: React.FormEvent): Promise<void> => {
    e.preventDefault();
    setRegError('');
    if (regPassword !== regPasswordRepeat) {
      setRegError('Пароли не совпадают');
      return;
    }
    setBusy(true);
    try {
      const res = await window.versusAPI.registerPassword({
        username: regUsername.trim(),
        email: regEmail.trim(),
        password: regPassword
      });
      if (res.authenticated && res.user) {
        onAuthenticated(res.user);
      } else {
        setRegError('Ошибка регистрации');
      }
    } catch (err) {
      setRegError(err instanceof Error ? err.message : 'Ошибка регистрации');
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      {/* STEP 1A: ВХОД В СИСТЕМУ (LOGIN) */}
      <div
        id="stepLogin"
        className={`${visibleScreen === 'login' ? '' : 'hidden'} relative z-10 w-full h-full flex flex-col items-center justify-center p-4 transition-all duration-500`}
      >
        <div className="mb-5 flex items-center gap-3 animate-fade-in">
          <img
            src={versusIcon}
            alt="Versus"
            className="w-10 h-10 rounded-2xl shadow-xl shadow-[#D4EC98]/20 object-cover border border-[#D4EC98]/30"
          />
          <span className="text-xl font-bold tracking-wider text-white">VERSUS</span>
        </div>

        <div className="glass-card w-full max-w-[420px] rounded-2xl p-7 flex flex-col items-center animate-fade-in">
          <h1 className="text-2xl font-bold text-white text-center tracking-tight">Добро пожаловать</h1>
          <p className="text-sm text-gray-400 text-center mt-1.5 mb-6">Войдите в интеллект-платформу Versus</p>

          <div className="w-full flex flex-col gap-2.5">
            <button
              type="button"
              disabled={busy}
              onClick={handleGoogleLogin}
              className="w-full flex items-center justify-center gap-3 py-2.5 px-4 rounded-xl bg-white/5 hover:bg-white/10 active:scale-[0.98] border border-white/10 text-white font-medium text-sm transition-all duration-200 disabled:opacity-50"
            >
              <svg className="w-5 h-5" viewBox="0 0 24 24">
                <path
                  fill="#EA4335"
                  d="M12 5c1.56 0 2.97.54 4.08 1.43l3.06-3.06C17.29 1.63 14.83 1 12 1 7.42 1 3.51 3.61 1.6 7.37l3.69 2.86C6.18 7.35 8.85 5 12 5z"
                />
                <path
                  fill="#4285F4"
                  d="M23.49 12.27c0-.79-.07-1.54-.19-2.27H12v4.51h6.47c-.29 1.48-1.14 2.73-2.4 3.58l3.71 2.88c2.16-1.99 3.71-4.92 3.71-8.7z"
                />
                <path
                  fill="#FBBC05"
                  d="M5.29 14.77C5.03 13.99 4.88 13.01 4.88 12s.15-1.99.41-2.77L1.6 6.37C.58 8.41 0 10.64 0 12c0 1.36.58 3.59 1.6 5.63l3.69-2.86z"
                />
                <path
                  fill="#34A853"
                  d="M12 23c3.24 0 5.95-1.08 7.93-2.91l-3.71-2.88c-1.07.72-2.45 1.16-4.22 1.16-3.15 0-5.82-2.35-6.71-5.23L1.6 15.97C3.51 19.73 7.42 23 12 23z"
                />
              </svg>
              <span>Продолжить с Google</span>
            </button>

            <button
              type="button"
              disabled={busy}
              onClick={handleGithubInfo}
              className="w-full flex items-center justify-center gap-3 py-2.5 px-4 rounded-xl bg-white/5 hover:bg-white/10 active:scale-[0.98] border border-white/10 text-white font-medium text-sm transition-all duration-200 disabled:opacity-50"
            >
              <svg className="w-5 h-5 fill-current text-white" viewBox="0 0 24 24">
                <path
                  fillRule="evenodd"
                  clipRule="evenodd"
                  d="M12 2C6.477 2 2 6.484 2 12.017c0 4.425 2.865 8.18 6.839 9.504.5.092.682-.217.682-.483 0-.237-.008-.868-.013-1.703-2.782.605-3.369-1.343-3.369-1.343-.454-1.158-1.11-1.466-1.11-1.466-.908-.62.069-.608.069-.608 1.003.07 1.53 1.032 1.53 1.032.892 1.53 2.341 1.088 2.91.832.092-.647.35-1.088.636-1.338-2.22-.253-4.555-1.113-4.555-4.951 0-1.093.39-1.988 1.029-2.688-.103-.253-.446-1.272.098-2.65 0 0 .84-.27 2.75 1.026A9.564 9.564 0 0112 6.844c.85.004 1.705.115 2.504.337 1.909-1.296 2.747-1.027 2.747-1.027.546 1.379.202 2.398.1 2.651.64.7 1.028 1.595 1.028 2.688 0 3.848-2.339 4.695-4.566 4.943.359.309.678.92.678 1.855 0 1.338-.012 2.419-.012 2.747 0 .268.18.58.688.482A10.019 10.019 0 0022 12.017C22 6.484 17.522 2 12 2z"
                />
              </svg>
              <span>Продолжить с GitHub</span>
            </button>
          </div>

          <div className="w-full flex items-center my-5 gap-3">
            <div className="flex-1 h-px bg-white/10" />
            <span className="text-xs text-gray-500 uppercase tracking-widest font-medium">или</span>
            <div className="flex-1 h-px bg-white/10" />
          </div>

          {(loginError || initialError) && (
            <div className="w-full mb-3 px-3.5 py-2 rounded-xl bg-red-500/15 border border-red-500/30 text-red-300 text-xs text-center">
              {loginError || initialError}
            </div>
          )}

          <form onSubmit={handleLoginSubmit} className="w-full flex flex-col gap-3">
            <div className="flex flex-col gap-1.5">
              <label className="text-xs font-medium text-gray-300 ml-0.5">Логин или Email</label>
              <input
                type="text"
                required
                value={loginValue}
                onChange={(e) => setLoginValue(e.target.value)}
                placeholder="username или name@example.com"
                className="glass-input w-full px-4 py-2.5 rounded-xl text-sm placeholder-gray-500"
              />
            </div>

            <div className="flex flex-col gap-1.5">
              <label className="text-xs font-medium text-gray-300 ml-0.5">Пароль</label>
              <input
                type="password"
                required
                value={loginPassword}
                onChange={(e) => setLoginPassword(e.target.value)}
                placeholder="••••••••"
                className="glass-input w-full px-4 py-2.5 rounded-xl text-sm placeholder-gray-500"
              />
            </div>

            <button
              type="submit"
              disabled={busy}
              className="w-full mt-2 py-2.5 px-4 rounded-xl bg-[#D4EC98] hover:bg-[#c6e282] active:scale-[0.98] text-[#090A0B] font-semibold text-sm transition-all duration-200 flex items-center justify-center gap-2 shadow-lg shadow-[#D4EC98]/15 disabled:opacity-50"
            >
              <span>Войти в систему</span>
              <svg
                className="w-4 h-4"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2.5"
                strokeLinecap="round"
                strokeLinejoin="round"
              >
                <line x1="5" y1="12" x2="19" y2="12" />
                <polyline points="12 5 19 12 12 19" />
              </svg>
            </button>
          </form>

          <div className="w-full text-center mt-4 pt-2 border-t border-white/5">
            <p className="text-xs text-gray-400">
              Нет аккаунта?{' '}
              <button
                type="button"
                onClick={() => onSwitchScreen('register')}
                className="text-[#D4EC98] font-medium hover:underline ml-1"
              >
                Зарегистрироваться
              </button>
            </p>
          </div>
        </div>
      </div>

      {/* STEP 1B: ОКНО РЕГИСТРАЦИИ (REGISTER) */}
      <div
        id="stepRegister"
        className={`${visibleScreen === 'register' ? '' : 'hidden'} relative z-10 w-full h-full flex flex-col items-center justify-center p-4 transition-all duration-500`}
      >
        <div className="mb-4 flex items-center gap-3 animate-fade-in">
          <img
            src={versusIcon}
            alt="Versus"
            className="w-10 h-10 rounded-2xl shadow-xl shadow-[#D4EC98]/20 object-cover border border-[#D4EC98]/30"
          />
          <span className="text-xl font-bold tracking-wider text-white">VERSUS</span>
        </div>

        <div className="glass-card w-full max-w-[430px] rounded-2xl p-6 flex flex-col items-center animate-fade-in">
          <h1 className="text-2xl font-bold text-white text-center tracking-tight">Создать аккаунт</h1>
          <p className="text-xs text-gray-400 text-center mt-1 mb-5">Зарегистрируйтесь в платформе Versus</p>

          {regError && (
            <div className="w-full mb-3 px-3.5 py-2 rounded-xl bg-red-500/15 border border-red-500/30 text-red-300 text-xs text-center">
              {regError}
            </div>
          )}

          <form onSubmit={handleRegisterSubmit} className="w-full flex flex-col gap-2.5">
            <div className="flex flex-col gap-1">
              <label className="text-xs font-medium text-gray-300 ml-0.5">Имя пользователя</label>
              <input
                type="text"
                required
                value={regUsername}
                onChange={(e) => setRegUsername(e.target.value)}
                placeholder="alex_dev"
                className="glass-input w-full px-3.5 py-2 rounded-xl text-sm placeholder-gray-500"
              />
            </div>

            <div className="flex flex-col gap-1">
              <label className="text-xs font-medium text-gray-300 ml-0.5">Почта</label>
              <input
                type="email"
                required
                value={regEmail}
                onChange={(e) => setRegEmail(e.target.value)}
                placeholder="name@example.com"
                className="glass-input w-full px-3.5 py-2 rounded-xl text-sm placeholder-gray-500"
              />
            </div>

            <div className="flex flex-col gap-1">
              <label className="text-xs font-medium text-gray-300 ml-0.5">Пароль</label>
              <div className="relative flex items-center">
                <input
                  type={showRegPw ? 'text' : 'password'}
                  required
                  autoComplete="new-password"
                  value={regPassword}
                  onChange={(e) => setRegPassword(e.target.value)}
                  placeholder="••••••••"
                  className="glass-input w-full px-3.5 py-2 pr-10 rounded-xl text-sm placeholder-gray-500"
                />
                <button
                  type="button"
                  onClick={() => setShowRegPw((v) => !v)}
                  className="absolute right-2.5 p-1 text-gray-400 hover:text-white transition"
                  title="Показать/скрыть"
                >
                  <svg className="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                    <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z" />
                    <circle cx="12" cy="12" r="3" />
                  </svg>
                </button>
              </div>
            </div>

            <div className="flex flex-col gap-1">
              <label className="text-xs font-medium text-gray-300 ml-0.5">Повторный пароль</label>
              <div className="relative flex items-center">
                <input
                  type={showRegPwRepeat ? 'text' : 'password'}
                  required
                  autoComplete="new-password"
                  value={regPasswordRepeat}
                  onChange={(e) => setRegPasswordRepeat(e.target.value)}
                  placeholder="••••••••"
                  className="glass-input w-full px-3.5 py-2 pr-10 rounded-xl text-sm placeholder-gray-500"
                />
                <button
                  type="button"
                  onClick={() => setShowRegPwRepeat((v) => !v)}
                  className="absolute right-2.5 p-1 text-gray-400 hover:text-white transition"
                  title="Показать/скрыть"
                >
                  <svg className="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                    <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z" />
                    <circle cx="12" cy="12" r="3" />
                  </svg>
                </button>
              </div>
            </div>

            <div className="w-full mt-1 px-0.5">
              <div className="bars">
                {[0, 1, 2, 3].map((idx) => (
                  <i key={idx}>
                    <b
                      style={{
                        width: idx < pwScore ? '100%' : '0%',
                        background: pwActiveColor
                      }}
                    />
                  </i>
                ))}
              </div>
              <div className="pw-foot">
                <span className="pw-word" style={{ color: regPassword ? pwActiveColor : '#828282' }}>
                  {regPassword ? PW_WORDS[pwScore] : PW_WORDS[0]}
                </span>
                <span className="pw-rules">8+ симв., цифра, регистр, спецсимвол</span>
              </div>
            </div>

            <button
              type="submit"
              disabled={busy}
              className="w-full mt-3 py-2.5 px-4 rounded-xl bg-[#D4EC98] hover:bg-[#c6e282] active:scale-[0.98] text-[#090A0B] font-semibold text-sm transition-all duration-200 flex items-center justify-center gap-2 shadow-lg shadow-[#D4EC98]/15 disabled:opacity-50"
            >
              <span>Зарегистрироваться</span>
              <svg
                className="w-4 h-4"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2.5"
                strokeLinecap="round"
                strokeLinejoin="round"
              >
                <line x1="5" y1="12" x2="19" y2="12" />
                <polyline points="12 5 19 12 12 19" />
              </svg>
            </button>
          </form>

          <div className="w-full text-center mt-3 pt-2 border-t border-white/5">
            <p className="text-xs text-gray-400">
              Уже есть аккаунт?{' '}
              <button
                type="button"
                onClick={() => onSwitchScreen('login')}
                className="text-[#D4EC98] font-medium hover:underline ml-1"
              >
                Войти
              </button>
            </p>
          </div>
        </div>
      </div>
    </>
  );
};
