import { useState, useEffect } from 'react';
import { BrowserRouter as Router, Routes, Route, Link, Navigate, useLocation, useNavigate } from 'react-router-dom';
import { Activity, Briefcase, FileText, Settings as SettingsIcon, Rocket, Send, LogIn, LogOut, Loader2 } from 'lucide-react';
import { UserProvider, useUser } from './context/UserContext';
import { getAccessToken, getStoredAuthUser, logoutUser, type AuthUser } from './lib/api';

const Sidebar = () => {
  const location = useLocation();
  const navigate = useNavigate();
  const [authUser, setAuthUser] = useState<AuthUser | null>(() => getStoredAuthUser());

  useEffect(() => {
    const sync = () => setAuthUser(getStoredAuthUser());
    window.addEventListener('auth_changed', sync);
    return () => window.removeEventListener('auth_changed', sync);
  }, []);

  const navItems = [
    { name: 'Dashboard', path: '/', icon: <Activity size={20} /> },
    { name: 'Agent Workspace', path: '/workspace', icon: <Rocket size={20} /> },
    { name: 'Sourced Jobs', path: '/jobs', icon: <Briefcase size={20} /> },
    { name: 'Outreach Hub', path: '/outreach', icon: <Send size={20} /> },
    { name: 'My Profile', path: '/profile', icon: <FileText size={20} /> },
    { name: 'Integrations', path: '/integrations', icon: <Rocket size={20} /> },
    { name: 'Settings', path: '/settings', icon: <SettingsIcon size={20} /> },
  ];

  return (
    <div className="w-64 h-screen border-r border-white/10 glass-panel fixed left-0 top-0 p-4 flex flex-col">
      <div className="mb-8 px-4 flex items-center gap-3">
        <div className="w-9 h-9 rounded-xl bg-gradient-to-tr from-blue-500 to-emerald-400 flex items-center justify-center shadow-[0_0_18px_rgba(56,189,248,0.45)] shrink-0">
          <Rocket size={17} className="text-white" />
        </div>
        <div className="min-w-0 leading-tight">
          <h1 className="text-xl font-bold tracking-tight neon-text">Jobpilot</h1>
          <p className="mt-0.5 text-[10px] font-medium uppercase tracking-[0.16em] text-emerald-400/75">
            Agentic career search
          </p>
        </div>
      </div>
      
      <nav className="flex-1 space-y-2">
        {navItems.map((item) => {
          const isActive = location.pathname === item.path;
          return (
            <Link
              key={item.path}
              to={item.path}
              className={`flex items-center gap-3 px-4 py-3 rounded-xl transition-all duration-300 ${
                isActive 
                  ? 'bg-white/10 text-emerald-400 shadow-[inset_0_0_10px_rgba(255,255,255,0.05)]' 
                  : 'text-gray-400 hover:text-white hover:bg-white/5'
              }`}
            >
              {item.icon}
              <span className="font-medium">{item.name}</span>
            </Link>
          )
        })}
      </nav>

      <div className="mb-3 px-2">
        {authUser ? (
          <div className="flex items-center justify-between gap-2 px-3 py-2 rounded-xl bg-white/5 border border-white/10 text-xs">
            <span className="truncate text-emerald-300" title={authUser.email}>
              {authUser.name || authUser.email}
            </span>
            <button
              onClick={async () => {
                await logoutUser();
                navigate('/login', { replace: true });
              }}
              className="text-gray-400 hover:text-rose-400 shrink-0"
              title="Sign out"
            >
              <LogOut size={14} />
            </button>
          </div>
        ) : (
          <Link
            to={`/login?next=${encodeURIComponent(location.pathname || '/')}`}
            className="w-full flex items-center justify-center gap-2 px-3 py-2 rounded-xl bg-white/5 hover:bg-white/10 border border-white/10 text-xs font-medium text-gray-200 transition-colors"
          >
            <LogIn size={14} />
            Sign In / Sign Up
          </Link>
        )}
      </div>

    </div>
  );
};

import Dashboard from './pages/Dashboard';
import Settings from './pages/Settings';
import Integrations from './pages/Integrations';

import Profile from './pages/Profile';

import AgentWorkspace from './pages/AgentWorkspace';
import SourcedJobs from './pages/SourcedJobs';
import OutreachHub from './pages/OutreachHub';
import AuthPage from './pages/AuthPage';

const AppLayout = () => {
  const location = useLocation();
  const { isLoading } = useUser();
  const [hasToken, setHasToken] = useState<boolean>(() => Boolean(getAccessToken()));

  useEffect(() => {
    const sync = () => setHasToken(Boolean(getAccessToken()));
    window.addEventListener('auth_changed', sync);
    return () => window.removeEventListener('auth_changed', sync);
  }, []);

  if (location.pathname === '/login' || location.pathname === '/signup') {
    return (
      <Routes>
        <Route path="/login" element={<AuthPage mode="login" />} />
        <Route path="/signup" element={<AuthPage mode="signup" />} />
      </Routes>
    );
  }

  if (isLoading) {
    return (
      <div className="min-h-screen bg-[#0B0F19] text-white flex items-center justify-center">
        <Loader2 className="animate-spin text-emerald-400" size={28} />
      </div>
    );
  }

  if (!hasToken) {
    const next = encodeURIComponent(location.pathname + location.search);
    return <Navigate to={`/login?next=${next}`} replace />;
  }

  return (
    <div className="min-h-screen bg-[#0B0F19] text-white flex overflow-hidden">
      <Sidebar />
      <main className="flex-1 ml-64 p-6 h-screen overflow-y-auto">
        <Routes>
          <Route path="/" element={<Dashboard />} />
          <Route path="/workspace" element={<AgentWorkspace />} />
          <Route path="/radar" element={<AgentWorkspace />} />
          <Route path="/jobs" element={<SourcedJobs />} />
          <Route path="/outreach" element={<OutreachHub />} />
          <Route path="/profile" element={<Profile />} />
          <Route path="/integrations" element={<Integrations />} />
          <Route path="/settings" element={<Settings />} />
        </Routes>
      </main>
    </div>
  );
};

function App() {
  return (
    <Router>
      {/* UserProvider loads user status once on mount; all pages consume via useUser() */}
      <UserProvider>
        <AppLayout />
      </UserProvider>
    </Router>
  )
}

export default App;
