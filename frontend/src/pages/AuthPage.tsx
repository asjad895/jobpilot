import { useState, type FormEvent } from 'react';
import { useNavigate, useSearchParams, Link } from 'react-router-dom';
import {
  Lock,
  Mail,
  User as UserIcon,
  Loader2,
  Rocket,
  Eye,
  EyeOff,
  ArrowRight,
  ArrowLeft,
  CheckCircle2,
} from 'lucide-react';
import { loginUser, signupUser, isValidEmail } from '../lib/api';
import { useUser } from '../context/UserContext';

interface AuthPageProps {
  mode: 'login' | 'signup';
}

/** Reject external / protocol-relative URLs to prevent open-redirect attacks. */
function safeNextPath(raw: string | null): string | null {
  if (!raw) return null;
  if (!raw.startsWith('/') || raw.startsWith('//') || raw.startsWith('/\\')) return null;
  if (raw === '/login' || raw === '/signup') return '/';
  return raw;
}

export default function AuthPage({ mode }: AuthPageProps) {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const { restoreByEmail, refreshStatus } = useUser();

  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [name, setName] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const nextParam = safeNextPath(searchParams.get('next'));
  const isSignup = mode === 'signup';
  const passwordValid = isSignup ? password.length >= 8 : password.length > 0;
  const emailFilled = email.trim().length > 0;
  const canSubmit = !submitting && emailFilled && passwordValid;

  const modeHref = (target: 'login' | 'signup') =>
    nextParam ? `/${target}?next=${encodeURIComponent(nextParam)}` : `/${target}`;

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError('');

    if (!isValidEmail(email)) {
      setError('Please enter a valid email address.');
      return;
    }
    if (isSignup && password.length < 8) {
      setError('Password must be at least 8 characters long.');
      return;
    }

    setSubmitting(true);
    try {
      const resp = isSignup
        ? await signupUser(email, password, name)
        : await loginUser(email, password);

      // Sync campaign/profile session data for the authenticated user
      const restored = await restoreByEmail(resp.user.email);
      if (!restored) {
        await refreshStatus();
      }

      if (nextParam) {
        navigate(nextParam, { replace: true });
      } else {
        navigate(restored ? '/' : '/profile', { replace: true });
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Authentication failed. Please try again.');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="min-h-screen bg-[#0B0F19] text-white flex items-center justify-center p-6 relative overflow-hidden">
      {/* Subtle ambient glow matching Jobpilot theme */}
      <div className="pointer-events-none absolute -top-32 left-1/2 -translate-x-1/2 w-[520px] h-[520px] rounded-full bg-blue-500/10 blur-[120px]" />
      <div className="pointer-events-none absolute -bottom-32 right-1/4 w-[420px] h-[420px] rounded-full bg-emerald-500/10 blur-[120px]" />

      <div className="relative w-full max-w-md">
        <Link
          to="/"
          className="inline-flex items-center gap-1.5 text-xs text-gray-400 hover:text-white mb-4 transition-colors"
        >
          <ArrowLeft size={14} />
          Back to app
        </Link>

        <div className="glass-panel w-full rounded-2xl border border-white/10 p-8 shadow-[0_0_60px_rgba(56,189,248,0.12)]">
          {/* Brand header */}
          <div className="flex items-center gap-3 mb-6">
            <div className="w-11 h-11 rounded-xl bg-gradient-to-tr from-blue-500 to-emerald-400 flex items-center justify-center shadow-[0_0_20px_rgba(56,189,248,0.4)] shrink-0">
              <Rocket size={20} className="text-white" />
            </div>
            <div>
              <h1 className="text-2xl font-bold tracking-tight neon-text">Jobpilot</h1>
              <p className="text-xs text-gray-400">
                {isSignup
                  ? 'Create an account to save campaigns & reports'
                  : 'Sign in to continue your career search'}
              </p>
            </div>
          </div>

          {/* Segmented mode switcher */}
          <div
            role="tablist"
            aria-label="Authentication mode"
            className="grid grid-cols-2 p-1 rounded-xl bg-black/40 border border-white/10 mb-6"
          >
            <Link
              role="tab"
              aria-selected={!isSignup}
              to={modeHref('login')}
              onClick={() => setError('')}
              className={`py-2 text-center text-sm font-medium rounded-lg transition-all ${
                !isSignup
                  ? 'bg-white/10 text-white shadow-sm'
                  : 'text-gray-400 hover:text-white'
              }`}
            >
              Sign In
            </Link>
            <Link
              role="tab"
              aria-selected={isSignup}
              to={modeHref('signup')}
              onClick={() => setError('')}
              className={`py-2 text-center text-sm font-medium rounded-lg transition-all ${
                isSignup
                  ? 'bg-white/10 text-white shadow-sm'
                  : 'text-gray-400 hover:text-white'
              }`}
            >
              Sign Up
            </Link>
          </div>

          <form onSubmit={handleSubmit} className="space-y-4" noValidate>
            {isSignup && (
              <div>
                <label htmlFor="auth-name" className="block text-xs font-medium text-gray-300 mb-1.5">
                  Full name <span className="text-gray-500 font-normal">(optional)</span>
                </label>
                <div className="relative">
                  <UserIcon
                    size={16}
                    className="absolute left-3.5 top-1/2 -translate-y-1/2 text-gray-500 pointer-events-none"
                  />
                  <input
                    id="auth-name"
                    type="text"
                    autoComplete="name"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="Alex Rivera"
                    className="w-full pl-10 pr-3.5 py-3 rounded-xl bg-[#0B0F19]/80 border border-white/10 text-sm text-white placeholder:text-gray-600 focus:outline-none focus:border-blue-400/60 focus:ring-2 focus:ring-blue-500/20 transition"
                  />
                </div>
              </div>
            )}

            <div>
              <label htmlFor="auth-email" className="block text-xs font-medium text-gray-300 mb-1.5">
                Email address
              </label>
              <div className="relative">
                <Mail
                  size={16}
                  className="absolute left-3.5 top-1/2 -translate-y-1/2 text-gray-500 pointer-events-none"
                />
                <input
                  id="auth-email"
                  type="email"
                  autoComplete="email"
                  autoFocus
                  required
                  value={email}
                  onChange={(e) => {
                    setEmail(e.target.value);
                    if (error) setError('');
                  }}
                  placeholder="you@example.com"
                  className="w-full pl-10 pr-3.5 py-3 rounded-xl bg-[#0B0F19]/80 border border-white/10 text-sm text-white placeholder:text-gray-600 focus:outline-none focus:border-blue-400/60 focus:ring-2 focus:ring-blue-500/20 transition"
                />
              </div>
            </div>

            <div>
              <label htmlFor="auth-password" className="block text-xs font-medium text-gray-300 mb-1.5">
                Password
              </label>
              <div className="relative">
                <Lock
                  size={16}
                  className="absolute left-3.5 top-1/2 -translate-y-1/2 text-gray-500 pointer-events-none"
                />
                <input
                  id="auth-password"
                  type={showPassword ? 'text' : 'password'}
                  autoComplete={isSignup ? 'new-password' : 'current-password'}
                  required
                  minLength={isSignup ? 8 : 1}
                  value={password}
                  onChange={(e) => {
                    setPassword(e.target.value);
                    if (error) setError('');
                  }}
                  placeholder={isSignup ? 'At least 8 characters' : 'Enter your password'}
                  className="w-full pl-10 pr-11 py-3 rounded-xl bg-[#0B0F19]/80 border border-white/10 text-sm text-white placeholder:text-gray-600 focus:outline-none focus:border-blue-400/60 focus:ring-2 focus:ring-blue-500/20 transition"
                />
                <button
                  type="button"
                  onClick={() => setShowPassword((v) => !v)}
                  className="absolute right-3 top-1/2 -translate-y-1/2 p-1 text-gray-500 hover:text-gray-200 transition-colors"
                  aria-label={showPassword ? 'Hide password' : 'Show password'}
                >
                  {showPassword ? <EyeOff size={16} /> : <Eye size={16} />}
                </button>
              </div>
              {isSignup && (
                <p
                  className={`mt-1.5 flex items-center gap-1.5 text-[11px] transition-colors ${
                    password.length >= 8 ? 'text-emerald-400' : 'text-gray-500'
                  }`}
                >
                  <CheckCircle2 size={12} />
                  At least 8 characters
                </p>
              )}
            </div>

            {error && (
              <div
                role="alert"
                className="text-xs text-rose-300 bg-rose-500/10 border border-rose-500/30 rounded-xl px-3.5 py-2.5"
              >
                {error}
              </div>
            )}

            <button
              type="submit"
              disabled={!canSubmit}
              className="w-full mt-2 py-3 px-4 rounded-xl bg-gradient-to-r from-blue-500 to-emerald-400 hover:brightness-110 active:scale-[0.99] disabled:opacity-45 disabled:hover:brightness-100 disabled:cursor-not-allowed text-white font-semibold text-sm shadow-[0_0_24px_rgba(56,189,248,0.25)] flex items-center justify-center gap-2 transition-all cursor-pointer"
            >
              {submitting ? (
                <>
                  <Loader2 size={16} className="animate-spin" />
                  {isSignup ? 'Creating account…' : 'Signing in…'}
                </>
              ) : (
                <>
                  {isSignup ? 'Create Account' : 'Sign In'}
                  <ArrowRight size={16} />
                </>
              )}
            </button>
          </form>

          <p className="mt-5 text-center text-[11px] text-gray-500">
            Protected with salted <span className="text-gray-400">scrypt</span> hashing &amp; signed{' '}
            <span className="text-gray-400">HS256 JWT</span> sessions.
          </p>
        </div>
      </div>
    </div>
  );
}
