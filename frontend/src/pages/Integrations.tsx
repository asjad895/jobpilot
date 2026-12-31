import { useEffect, useState } from 'react';
import { Mail, Plug, Search, CheckCircle2, Clock, Plus, Trash2, Loader2, RefreshCw } from 'lucide-react';
import {
  listMCPServers,
  createMCPServer,
  toggleMCPServer,
  testMCPServer,
  deleteMCPServer,
  type MCPServerItem,
} from '../lib/api';

interface IntegrationCard {
  id: string;
  name: string;
  description: string;
  status: 'connected' | 'ready' | 'coming_soon';
  category: 'email' | 'tools';
}

const STATIC_INTEGRATIONS: IntegrationCard[] = [
  {
    id: 'gmail_compose',
    name: 'Gmail Compose Link',
    description: 'Open any approved outreach draft in Gmail with one click. Zero OAuth setup.',
    status: 'connected',
    category: 'email',
  },
  {
    id: 'gmail_oauth',
    name: 'Gmail API (OAuth 2.0)',
    description: 'Save real drafts directly in your Gmail account using least-privilege gmail.compose scope.',
    status: 'coming_soon',
    category: 'email',
  },
  {
    id: 'resend',
    name: 'Resend / Brevo',
    description: 'Optional API-key provider for one-click approved outreach sending.',
    status: 'coming_soon',
    category: 'email',
  },
  {
    id: 'jobspy',
    name: 'JobSpy (LinkedIn / Indeed)',
    description: 'Multi-board job scraper wrapped with allowlists, retries, and caching.',
    status: 'connected',
    category: 'tools',
  },
  {
    id: 'exa',
    name: 'Exa Semantic Web Search',
    description: 'Semantic discovery for startup careers pages and AI engineering roles.',
    status: 'ready',
    category: 'tools',
  },
  {
    id: 'yc',
    name: 'Y Combinator Startups',
    description: 'Direct startup job discovery via the YC search connector.',
    status: 'connected',
    category: 'tools',
  },
  {
    id: 'multimodal',
    name: 'URL Fetch · Vision · Resume PDF',
    description: 'SSRF-safe webpage reader, screenshot extractor, and extract_resume PDF tool.',
    status: 'connected',
    category: 'tools',
  },
];

const StatusBadge = ({ status }: { status: IntegrationCard['status'] }) => {
  if (status === 'connected') {
    return (
      <span className="inline-flex items-center gap-1 text-[11px] font-medium px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
        <CheckCircle2 size={11} /> Active
      </span>
    );
  }
  if (status === 'ready') {
    return (
      <span className="inline-flex items-center gap-1 text-[11px] font-medium px-2 py-0.5 rounded-full bg-blue-500/15 text-blue-300 border border-blue-500/30">
        <CheckCircle2 size={11} /> Ready
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 text-[11px] font-medium px-2 py-0.5 rounded-full bg-white/5 text-gray-400 border border-white/10">
      <Clock size={11} /> Planned
    </span>
  );
};

const Integrations = () => {
  const [servers, setServers] = useState<MCPServerItem[]>([]);
  const [name, setName] = useState('');
  const [url, setUrl] = useState('');
  const [transport, setTransport] = useState<'http' | 'sse'>('http');
  const [token, setToken] = useState('');
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState('');
  const [testingId, setTestingId] = useState<string | null>(null);

  const loadServers = async () => {
    try {
      const res = await listMCPServers();
      setServers(res.servers ?? []);
    } catch {
      // Unauthenticated or empty
    }
  };

  useEffect(() => {
    void loadServers();
  }, []);

  const handleAdd = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim() || !url.trim()) return;
    setSaving(true);
    setMsg('');
    try {
      const res = await createMCPServer({
        name: name.trim(),
        url: url.trim(),
        transport,
        auth_token: token.trim() || undefined,
      });
      setServers((prev) => [res.server, ...prev]);
      setName('');
      setUrl('');
      setToken('');
      setMsg('MCP server added (disabled until tested).');
    } catch (err) {
      setMsg(err instanceof Error ? err.message : 'Failed to add MCP server.');
    } finally {
      setSaving(false);
    }
  };

  const handleTest = async (id: string) => {
    setTestingId(id);
    setMsg('');
    try {
      const res = await testMCPServer(id);
      setMsg(`${res.ok ? 'OK' : 'Failed'} (${res.detail}, ${res.latency_ms}ms)`);
      await loadServers();
    } catch (err) {
      setMsg(err instanceof Error ? err.message : 'Test failed.');
    } finally {
      setTestingId(null);
    }
  };

  const handleToggle = async (s: MCPServerItem) => {
    try {
      const res = await toggleMCPServer(s.id, !s.enabled);
      setServers((prev) => prev.map((x) => (x.id === s.id ? res.server : x)));
    } catch (err) {
      setMsg(err instanceof Error ? err.message : 'Toggle failed.');
    }
  };

  const handleDelete = async (id: string) => {
    try {
      await deleteMCPServer(id);
      setServers((prev) => prev.filter((x) => x.id !== id));
    } catch (err) {
      setMsg(err instanceof Error ? err.message : 'Delete failed.');
    }
  };

  return (
    <div className="p-8 max-w-5xl mx-auto space-y-8 animate-in fade-in duration-500">
      <div>
        <h2 className="text-3xl font-bold mb-2 flex items-center gap-3">
          <Plug className="text-emerald-400" size={28} />
          Integrations
        </h2>
        <p className="text-gray-400">
          Manage your connected email providers, per-user MCP tool servers, and search/ingestion connectors.
        </p>
      </div>

      {/* Per-User MCP Servers Form + List */}
      <div className="space-y-4">
        <h3 className="text-sm font-semibold text-gray-200 uppercase tracking-wide flex items-center gap-2">
          <Plug size={16} className="text-emerald-400" />
          MCP Servers (Per-User)
        </h3>

        <form onSubmit={handleAdd} className="glass-panel p-5 border border-emerald-500/20 space-y-3">
          <div className="grid grid-cols-1 md:grid-cols-4 gap-3">
            <input
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Server name (e.g. GitHub MCP)"
              className="rounded-xl bg-black/40 border border-white/10 px-3 py-2 text-sm text-white focus:outline-none focus:border-emerald-400"
              required
            />
            <input
              type="url"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              placeholder="https://mcp.example.com"
              className="md:col-span-2 rounded-xl bg-black/40 border border-white/10 px-3 py-2 text-sm text-white focus:outline-none focus:border-emerald-400"
              required
            />
            <select
              value={transport}
              onChange={(e) => setTransport(e.target.value as 'http' | 'sse')}
              className="campaign-select rounded-xl bg-black/40 border border-white/10 px-3 py-2 text-sm text-white"
            >
              <option value="http">HTTP</option>
              <option value="sse">SSE</option>
            </select>
          </div>
          <div className="flex flex-col sm:flex-row gap-3">
            <input
              type="password"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              placeholder="Optional Bearer token (write-only, never shown again)"
              className="flex-1 rounded-xl bg-black/40 border border-white/10 px-3 py-2 text-sm text-white focus:outline-none focus:border-emerald-400"
            />
            <button
              type="submit"
              disabled={saving}
              className="inline-flex items-center justify-center gap-2 px-5 py-2 rounded-xl bg-emerald-500 hover:bg-emerald-600 text-white text-sm font-medium disabled:opacity-50"
            >
              {saving ? <Loader2 size={15} className="animate-spin" /> : <Plus size={15} />}
              Add MCP Server
            </button>
          </div>
          {msg && <p className="text-xs text-emerald-300">{msg}</p>}
        </form>

        {servers.length > 0 && (
          <div className="grid grid-cols-1 gap-3">
            {servers.map((s) => (
              <div key={s.id} className="glass-panel p-4 border border-white/10 flex flex-wrap items-center justify-between gap-3">
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="font-semibold text-gray-100">{s.name}</span>
                    <span className="text-[10px] uppercase px-1.5 py-0.5 rounded bg-white/10 text-gray-300">{s.transport}</span>
                    {s.last_test_status === 'ok' && (
                      <span className="text-[10px] px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-300">tested ok</span>
                    )}
                  </div>
                  <p className="text-xs text-gray-400 truncate mt-0.5">{s.url}</p>
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => handleTest(s.id)}
                    disabled={testingId === s.id}
                    className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg border border-white/15 bg-white/5 hover:bg-white/10 text-xs text-gray-200"
                  >
                    {testingId === s.id ? <Loader2 size={12} className="animate-spin" /> : <RefreshCw size={12} />}
                    Test
                  </button>
                  <button
                    type="button"
                    onClick={() => handleToggle(s)}
                    className={`px-3 py-1.5 rounded-lg text-xs font-medium border ${
                      s.enabled
                        ? 'bg-emerald-500/20 border-emerald-500/40 text-emerald-300'
                        : 'bg-white/5 border-white/10 text-gray-400 hover:text-white'
                    }`}
                  >
                    {s.enabled ? 'Enabled' : 'Disabled'}
                  </button>
                  <button
                    type="button"
                    onClick={() => handleDelete(s.id)}
                    className="p-1.5 rounded-lg text-gray-500 hover:text-rose-400 hover:bg-rose-500/10"
                    title="Delete server"
                  >
                    <Trash2 size={14} />
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Email Providers */}
      <div className="space-y-3">
        <h3 className="text-sm font-semibold text-gray-200 uppercase tracking-wide flex items-center gap-2">
          <Mail size={16} className="text-blue-400" />
          Email Providers
        </h3>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {STATIC_INTEGRATIONS.filter((i) => i.category === 'email').map((item) => (
            <div key={item.id} className="glass-panel p-5 border border-white/10 flex flex-col gap-2">
              <div className="flex items-center justify-between gap-2">
                <h4 className="font-semibold text-gray-100">{item.name}</h4>
                <StatusBadge status={item.status} />
              </div>
              <p className="text-xs text-gray-400 leading-relaxed">{item.description}</p>
            </div>
          ))}
        </div>
      </div>

      {/* Search & Ingestion Tools */}
      <div className="space-y-3">
        <h3 className="text-sm font-semibold text-gray-200 uppercase tracking-wide flex items-center gap-2">
          <Search size={16} className="text-amber-400" />
          Search &amp; Ingestion Tools
        </h3>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {STATIC_INTEGRATIONS.filter((i) => i.category === 'tools').map((item) => (
            <div key={item.id} className="glass-panel p-5 border border-white/10 flex flex-col gap-2">
              <div className="flex items-center justify-between gap-2">
                <h4 className="font-semibold text-gray-100">{item.name}</h4>
                <StatusBadge status={item.status} />
              </div>
              <p className="text-xs text-gray-400 leading-relaxed">{item.description}</p>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
};

export default Integrations;
