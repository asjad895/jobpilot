import { useState, useEffect } from 'react';
import { Settings as SettingsIcon, Save, Calendar, MousePointerClick, ShieldCheck, Loader2, CheckCircle2, MessageSquare, Mail, Trash2, AlertTriangle } from 'lucide-react';
import {
  getUserSettings,
  saveUserSettings,
  getEmailTemplates,
  clearUserData,
  getUserPolicy,
  saveUserPolicy,
  getPolicyRecommendations,
  getStoredAuthUser,
  isValidEmail,
  type EmailTemplate,
  type PolicyRecommendation,
} from '../lib/api';
import { useUser } from '../context/UserContext';

const Settings = () => {
  const { candidateId, userEmail, hasCampaign, startFreshSession } = useUser();
  const [authEmail, setAuthEmail] = useState<string | null>(() => getStoredAuthUser()?.email ?? null);

  useEffect(() => {
    const sync = () => setAuthEmail(getStoredAuthUser()?.email ?? null);
    window.addEventListener('auth_changed', sync);
    return () => window.removeEventListener('auth_changed', sync);
  }, []);

  const displayLoginEmail = authEmail ?? userEmail;

  const [scheduleMode, setScheduleMode] = useState('manual');
  const [tone, setTone] = useState('professional');
  const [templates, setTemplates] = useState<EmailTemplate[]>([]);
  const [isSaving, setIsSaving] = useState(false);
  const [isLoading, setIsLoading] = useState(true);
  const [confirmEmail, setConfirmEmail] = useState('');
  const [isClearing, setIsClearing] = useState(false);
  const [clearError, setClearError] = useState('');
  const [clearSuccess, setClearSuccess] = useState(false);

  // Policy Engine state
  const [remoteOnly, setRemoteOnly] = useState(false);
  const [excludedCompaniesText, setExcludedCompaniesText] = useState('');
  const [minSalaryUsd, setMinSalaryUsd] = useState('');
  const [maxCostUsd, setMaxCostUsd] = useState('0.50');
  const [deniedTools, setDeniedTools] = useState<string[]>([]);
  const [researchStrategy, setResearchStrategy] = useState<'static' | 'hybrid' | 'dynamic'>('static');
  const [maxHistoryMessages, setMaxHistoryMessages] = useState('6');
  const [hitlMode, setHitlMode] = useState<'always' | 'first_only' | 'off'>('first_only');
  const [citationMode, setCitationMode] = useState<'strict' | 'inline'>('strict');
  const [policySavedMsg, setPolicySavedMsg] = useState('');
  const [recommendations, setRecommendations] = useState<PolicyRecommendation[]>([]);

  useEffect(() => {
    const fetchSettings = async () => {
      // Use allSettled so a settings failure never blocks templates from loading
      const [settingsResult, templatesResult, policyResult, recsResult] = await Promise.allSettled([
        getUserSettings(candidateId),
        getEmailTemplates(),
        getUserPolicy(candidateId),
        getPolicyRecommendations(candidateId),
      ]);

      if (settingsResult.status === 'fulfilled') {
        setTone(settingsResult.value.tone_preference);
        setScheduleMode(settingsResult.value.schedule_mode);
      } else {
        console.warn('Failed to load user settings:', settingsResult.reason);
      }

      if (templatesResult.status === 'fulfilled') {
        setTemplates(templatesResult.value.templates ?? []);
      } else {
        console.error('Failed to load email templates:', templatesResult.reason);
      }

      if (policyResult.status === 'fulfilled' && policyResult.value?.policy) {
        const p = policyResult.value.policy;
        setRemoteOnly(Boolean(p.filters?.remote_only));
        setExcludedCompaniesText((p.filters?.excluded_companies ?? []).join(', '));
        setMinSalaryUsd(p.filters?.min_salary_usd ? String(p.filters.min_salary_usd) : '');
        setMaxCostUsd(p.budget?.max_cost_usd != null ? String(p.budget.max_cost_usd) : '0.50');
        setDeniedTools(p.tools?.denied_tools ?? []);
        setResearchStrategy(p.agent?.research_strategy ?? 'static');
        setMaxHistoryMessages(p.agent?.max_history_messages != null ? String(p.agent.max_history_messages) : '6');
        setHitlMode(p.agent?.hitl_plan_approval ?? 'first_only');
        setCitationMode(p.agent?.citation_mode ?? 'strict');
      }

      if (recsResult.status === 'fulfilled') {
        setRecommendations(recsResult.value?.recommendations ?? []);
      }

      setIsLoading(false);
    };
    fetchSettings();
  }, [candidateId]);

  const toggleTool = (toolName: string) => {
    setDeniedTools((prev) =>
      prev.includes(toolName) ? prev.filter((t) => t !== toolName) : [...prev, toolName],
    );
  };

  const applyRecommendation = async (rec: PolicyRecommendation) => {
    let nextRemote = remoteOnly;
    let nextExcluded = excludedCompaniesText
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean);

    if (rec.field === 'filters.remote_only') {
      nextRemote = Boolean(rec.suggested_value);
      setRemoteOnly(nextRemote);
    } else if (rec.field === 'filters.excluded_companies' && typeof rec.suggested_value === 'string') {
      if (!nextExcluded.includes(rec.suggested_value)) {
        nextExcluded = [...nextExcluded, rec.suggested_value];
        setExcludedCompaniesText(nextExcluded.join(', '));
      }
    }

    setRecommendations((prev) => prev.filter((r) => r.rec_id !== rec.rec_id));
    try {
      await saveUserPolicy({
        candidate_id: candidateId,
        filters: {
          remote_only: nextRemote,
          excluded_companies: nextExcluded,
          min_salary_usd: minSalaryUsd ? Number(minSalaryUsd) : null,
        },
        tools: { denied_tools: deniedTools },
        agent: { research_strategy: researchStrategy, max_history_messages: Math.min(40, Math.max(2, Number(maxHistoryMessages) || 6)), hitl_plan_approval: hitlMode, citation_mode: citationMode, tone_preference: tone },
        budget: { max_cost_usd: Number(maxCostUsd) || 0.5 },
      });
      setPolicySavedMsg('Suggested rule applied.');
      setTimeout(() => setPolicySavedMsg(''), 3000);
    } catch (e) {
      console.error('Failed to apply policy recommendation', e);
    }
  };

  const handleSave = async () => {
    setIsSaving(true);
    setPolicySavedMsg('');
    try {
      const excludedList = excludedCompaniesText
        .split(',')
        .map((s) => s.trim())
        .filter(Boolean);

      await Promise.all([
        saveUserSettings({ tone_preference: tone, schedule_mode: scheduleMode, candidate_id: candidateId }),
        saveUserPolicy({
          candidate_id: candidateId,
          filters: {
            remote_only: remoteOnly,
            excluded_companies: excludedList,
            min_salary_usd: minSalaryUsd ? Number(minSalaryUsd) : null,
          },
          tools: { denied_tools: deniedTools },
          agent: { research_strategy: researchStrategy, max_history_messages: Math.min(40, Math.max(2, Number(maxHistoryMessages) || 6)), hitl_plan_approval: hitlMode, citation_mode: citationMode, tone_preference: tone },
          budget: { max_cost_usd: Number(maxCostUsd) || 0.5 },
        }),
      ]);
      setPolicySavedMsg('Settings & policy saved.');
      setTimeout(() => setPolicySavedMsg(''), 3000);
    } catch (e) {
      console.error('Failed to save settings', e);
    } finally {
      setIsSaving(false);
    }
  };

  const handleClearData = async () => {
    setClearError('');
    setClearSuccess(false);
    if (!isValidEmail(confirmEmail)) {
      setClearError('Enter a valid email address.');
      return;
    }
    setIsClearing(true);
    try {
      const result = await clearUserData(candidateId, confirmEmail);
      if (result.deleted || result.reason === 'no_user') {
        setClearSuccess(true);
        setConfirmEmail('');
        startFreshSession();
      }
    } catch (e) {
      setClearError(e instanceof Error ? e.message : 'Failed to clear data.');
    } finally {
      setIsClearing(false);
    }
  };

  if (isLoading) {
    return (
      <div className="h-full flex flex-col items-center justify-center animate-in fade-in">
        <Loader2 size={40} className="text-emerald-400 animate-spin mb-6" />
        <p className="text-gray-400">Loading your settings...</p>
      </div>
    );
  }

  const selectedTemplate = templates.find(t => t.id === tone);

  return (
    <div className="p-8 max-w-4xl mx-auto space-y-8 animate-in fade-in duration-500">
      <div className="flex justify-between items-end mb-8">
        <div>
          <h2 className="text-3xl font-bold mb-2 flex items-center gap-3">
            <SettingsIcon className="text-emerald-400" size={28} />
            Workspace Settings
          </h2>
          <p className="text-gray-400">Configure how and when the AI Agent operates to manage your token spend.</p>
        </div>

        <button
          onClick={handleSave}
          disabled={isSaving}
          className="flex items-center gap-2 bg-gradient-to-r from-blue-500 to-emerald-400 text-white px-6 py-2.5 rounded-xl font-medium hover:opacity-90 transition-opacity shadow-[0_0_15px_rgba(56,189,248,0.4)] disabled:opacity-50"
        >
          <Save size={18} />
          {isSaving ? 'Saving...' : 'Save Preferences'}
        </button>
      </div>

      <div className="grid grid-cols-1 gap-8">
        {/* Identity & login email */}
        <div className="glass-panel p-8 border border-blue-500/15">
          <h3 className="text-xl font-bold mb-4 flex items-center gap-2">
            <Mail size={20} className="text-blue-400" />
            Login &amp; identity
          </h3>
          <p className="text-sm text-gray-400 leading-relaxed mb-4">
            Your <strong className="text-gray-300">account login email</strong> (created via Sign Up / Sign In) owns your campaigns, job matches, and outreach history.
            Resume contact emails are stored separately on each profile snapshot — uploading a resume with a different email will never switch or overwrite your account.
          </p>
          {displayLoginEmail ? (
            <p className="text-sm text-emerald-400 font-mono bg-emerald-500/10 border border-emerald-500/20 rounded-lg px-4 py-2 inline-block">
              Current login: {displayLoginEmail}
            </p>
          ) : (
            <p className="text-sm text-gray-500 italic">Not signed in — use Sign In / Sign Up in the sidebar to link campaigns to an account.</p>
          )}
        </div>

        {/* Deep Research Policy & Guardrails */}
        <div className="glass-panel p-8 border border-emerald-500/15">
          <div className="flex items-center justify-between mb-4">
            <h3 className="text-xl font-bold flex items-center gap-2">
              <ShieldCheck size={20} className="text-emerald-400" />
              Search Policy &amp; Guardrails
            </h3>
            {policySavedMsg && (
              <span className="text-xs text-emerald-400 bg-emerald-500/10 border border-emerald-500/20 rounded-lg px-3 py-1">
                {policySavedMsg}
              </span>
            )}
          </div>
          <p className="text-sm text-gray-400 mb-6">
            Hard rules are enforced deterministically in Python by the harness — the AI cannot override them.
          </p>

          {/* Suggested Rules (HITL policy promotion) */}
          {recommendations.length > 0 && (
            <div className="mb-6 space-y-2 rounded-xl border border-amber-500/25 bg-amber-500/5 p-4">
              <p className="text-xs font-semibold uppercase tracking-wide text-amber-300 mb-2">
                Suggested Rules from Your Activity
              </p>
              {recommendations.map((rec) => (
                <div
                  key={rec.rec_id}
                  className="flex items-center justify-between gap-3 rounded-lg bg-black/30 px-3 py-2 text-sm"
                >
                  <span className="text-gray-200">{rec.reason}</span>
                  <div className="flex items-center gap-2 shrink-0">
                    <button
                      type="button"
                      onClick={() => applyRecommendation(rec)}
                      className="px-2.5 py-1 rounded bg-emerald-500/20 hover:bg-emerald-500/30 text-emerald-300 text-xs font-medium"
                    >
                      Apply
                    </button>
                    <button
                      type="button"
                      onClick={() =>
                        setRecommendations((prev) => prev.filter((r) => r.rec_id !== rec.rec_id))
                      }
                      className="px-2 py-1 rounded text-gray-400 hover:text-white text-xs"
                    >
                      Dismiss
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}

          <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
            {/* Hard Filters */}
            <div className="space-y-4">
              <h4 className="text-sm font-semibold text-gray-200 uppercase tracking-wide">
                Hard Job Filters
              </h4>
              <label className="flex items-center gap-3 cursor-pointer text-sm text-gray-300">
                <input
                  type="checkbox"
                  checked={remoteOnly}
                  onChange={(e) => setRemoteOnly(e.target.checked)}
                  className="w-4 h-4 accent-emerald-500"
                />
                Remote roles only (drops onsite-only listings)
              </label>
              <div>
                <label className="block text-xs text-gray-400 mb-1">
                  Excluded companies (comma-separated)
                </label>
                <input
                  type="text"
                  value={excludedCompaniesText}
                  onChange={(e) => setExcludedCompaniesText(e.target.value)}
                  placeholder="Acme Corp, ExampleCo"
                  className="w-full rounded-xl bg-black/40 border border-white/10 px-3 py-2 text-sm text-white focus:outline-none focus:border-emerald-400"
                />
              </div>
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-xs text-gray-400 mb-1">Min salary (USD)</label>
                  <input
                    type="number"
                    min={0}
                    step={5000}
                    value={minSalaryUsd}
                    onChange={(e) => setMinSalaryUsd(e.target.value)}
                    placeholder="120000"
                    className="w-full rounded-xl bg-black/40 border border-white/10 px-3 py-2 text-sm text-white focus:outline-none focus:border-emerald-400"
                  />
                </div>
                <div>
                  <label className="block text-xs text-gray-400 mb-1">Max budget / run ($)</label>
                  <input
                    type="number"
                    min={0.05}
                    step={0.05}
                    value={maxCostUsd}
                    onChange={(e) => setMaxCostUsd(e.target.value)}
                    className="w-full rounded-xl bg-black/40 border border-white/10 px-3 py-2 text-sm text-white focus:outline-none focus:border-emerald-400"
                  />
                </div>
              </div>
            </div>

            {/* Tool & Agent Controls */}
            <div className="space-y-4">
              <h4 className="text-sm font-semibold text-gray-200 uppercase tracking-wide">
                Tools &amp; Agent Behavior
              </h4>
              <div className="grid grid-cols-2 gap-2">
                {[
                  { id: 'jobspy', label: 'Job Boards (JobSpy)' },
                  { id: 'exa', label: 'Semantic Web (Exa)' },
                  { id: 'yc', label: 'YC Startups' },
                  { id: 'rag_search', label: 'Saved History (RAG)' },
                ].map((tool) => {
                  const enabled = !deniedTools.includes(tool.id);
                  return (
                    <label
                      key={tool.id}
                      className={`flex items-center gap-2 rounded-lg border px-3 py-2 text-xs cursor-pointer transition ${
                        enabled
                          ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-200'
                          : 'border-white/10 bg-black/30 text-gray-500'
                      }`}
                    >
                      <input
                        type="checkbox"
                        checked={enabled}
                        onChange={() => toggleTool(tool.id)}
                        className="accent-emerald-500"
                      />
                      {tool.label}
                    </label>
                  );
                })}
              </div>

              <div className="grid grid-cols-3 gap-3">
                <div>
                  <label className="block text-xs text-gray-400 mb-1">Research strategy</label>
                  <select
                    value={researchStrategy}
                    onChange={(e) => setResearchStrategy(e.target.value as 'static' | 'hybrid' | 'dynamic')}
                    className="campaign-select w-full rounded-xl bg-black/40 border border-white/10 px-3 py-2 text-sm text-white"
                  >
                    <option value="static">Standard (Fast)</option>
                    <option value="hybrid">Hybrid (Balanced)</option>
                    <option value="dynamic">Deep (Sub-agents)</option>
                  </select>
                </div>
                <div>
                  <label className="block text-xs text-gray-400 mb-1">Plan approval</label>
                  <select
                    value={hitlMode}
                    onChange={(e) => setHitlMode(e.target.value as 'always' | 'first_only' | 'off')}
                    className="campaign-select w-full rounded-xl bg-black/40 border border-white/10 px-3 py-2 text-sm text-white"
                  >
                    <option value="first_only">First pass only</option>
                    <option value="always">Always ask</option>
                    <option value="off">Autonomous</option>
                  </select>
                </div>
                <div>
                  <label className="block text-xs text-gray-400 mb-1">Citations</label>
                  <select
                    value={citationMode}
                    onChange={(e) => setCitationMode(e.target.value as 'strict' | 'inline')}
                    className="campaign-select w-full rounded-xl bg-black/40 border border-white/10 px-3 py-2 text-sm text-white"
                  >
                    <option value="strict">Strict (strip invalid)</option>
                    <option value="inline">Inline</option>
                  </select>
                </div>
                <div>
                  <label className="block text-xs text-gray-400 mb-1">Chat memory (msgs)</label>
                  <input
                    type="number"
                    min={2}
                    max={40}
                    step={2}
                    value={maxHistoryMessages}
                    onChange={(e) => setMaxHistoryMessages(e.target.value)}
                    className="w-full rounded-xl bg-black/40 border border-white/10 px-3 py-2 text-sm text-white focus:outline-none focus:border-emerald-400"
                  />
                </div>
              </div>
            </div>
          </div>
        </div>

        {/* Scheduling Mode */}
        <div className="glass-panel p-8">
          <h3 className="text-xl font-bold mb-6 flex items-center gap-2">
            <div className="w-2 h-2 rounded-full bg-blue-400" />
            Execution Schedule
          </h3>
          <p className="text-sm text-gray-400 mb-6">
            Control when the agent wakes up to search for jobs.{' '}
            <strong>Warning:</strong> Continuous background running consumes LLM tokens. Manual mode is recommended.
          </p>

          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div
              onClick={() => setScheduleMode('manual')}
              className={`p-5 rounded-xl border-2 cursor-pointer transition-all ${
                scheduleMode === 'manual'
                  ? 'border-blue-500 bg-blue-500/10 shadow-[0_0_15px_rgba(59,130,246,0.2)]'
                  : 'border-white/10 hover:border-white/30 bg-black/20'
              }`}
            >
              <MousePointerClick size={24} className={`mb-3 ${scheduleMode === 'manual' ? 'text-blue-400' : 'text-gray-500'}`} />
              <h4 className="font-bold text-lg mb-1">Manual Run</h4>
              <p className="text-xs text-gray-400 leading-relaxed">Agent only runs when you click "Run Campaign" on the dashboard. Zero unexpected token burn.</p>
            </div>

            <div
              onClick={() => setScheduleMode('daily')}
              className={`p-5 rounded-xl border-2 cursor-pointer transition-all ${
                scheduleMode === 'daily'
                  ? 'border-emerald-500 bg-emerald-500/10 shadow-[0_0_15px_rgba(16,185,129,0.2)]'
                  : 'border-white/10 hover:border-white/30 bg-black/20'
              }`}
            >
              <Calendar size={24} className={`mb-3 ${scheduleMode === 'daily' ? 'text-emerald-400' : 'text-gray-500'}`} />
              <h4 className="font-bold text-lg mb-1">Daily Digest</h4>
              <p className="text-xs text-gray-400 leading-relaxed">Agent wakes up once every 24 hours, sources jobs, and waits for your approval.</p>
            </div>

            <div
              onClick={() => setScheduleMode('weekly')}
              className={`p-5 rounded-xl border-2 cursor-pointer transition-all ${
                scheduleMode === 'weekly'
                  ? 'border-amber-500 bg-amber-500/10 shadow-[0_0_15px_rgba(245,158,11,0.2)]'
                  : 'border-white/10 hover:border-white/30 bg-black/20'
              }`}
            >
              <ShieldCheck size={24} className={`mb-3 ${scheduleMode === 'weekly' ? 'text-amber-400' : 'text-gray-500'}`} />
              <h4 className="font-bold text-lg mb-1">Weekly Batch</h4>
              <p className="text-xs text-gray-400 leading-relaxed">Agent runs a deep scrape every Sunday night, providing a large queue for Monday.</p>
            </div>
          </div>
        </div>

        {/* Outreach Tone */}
        <div className="glass-panel p-8">
          <h3 className="text-xl font-bold mb-6 flex items-center gap-2">
            <div className="w-2 h-2 rounded-full bg-emerald-400" />
            Outreach Email Style
          </h3>
          <p className="text-sm text-gray-400 mb-6">
            Select the writing template the AI will use to draft your outreach emails.
          </p>

          {templates.length === 0 && (
            <div className="flex items-center gap-3 mb-6 px-4 py-3 bg-amber-500/5 border border-amber-500/20 rounded-xl text-sm text-amber-300">
              <Loader2 size={14} className="animate-spin flex-shrink-0" />
              Loading tone templates… (start the API server if this persists)
            </div>
          )}

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-8">
            {templates.map(t => (
              <div
                key={t.id}
                onClick={() => setTone(t.id)}
                className={`relative p-5 rounded-xl border-2 cursor-pointer transition-all flex flex-col ${
                  tone === t.id
                    ? 'border-emerald-500 bg-emerald-500/10 shadow-[0_0_15px_rgba(16,185,129,0.2)]'
                    : 'border-white/10 hover:border-white/30 bg-black/20'
                }`}
              >
                {tone === t.id && (
                  <CheckCircle2 className="absolute top-4 right-4 text-emerald-400" size={20} />
                )}
                <h4 className="font-bold text-lg mb-2 pr-8">{t.name}</h4>
                <p className="text-sm text-gray-400 leading-relaxed">{t.description}</p>
              </div>
            ))}
          </div>

          {selectedTemplate && (
            <div className="bg-[#0B0F19] rounded-xl border border-white/10 p-6 relative overflow-hidden">
              <div className="absolute top-0 right-0 p-4 opacity-10 pointer-events-none">
                <MessageSquare size={120} />
              </div>
              <h4 className="text-sm font-bold text-emerald-400 mb-4 tracking-wider uppercase">
                Example Output Preview
              </h4>
              <div className="whitespace-pre-wrap font-mono text-sm text-gray-300 leading-relaxed relative z-10">
                {selectedTemplate.example_output}
              </div>
            </div>
          )}
        </div>

        {/* Danger zone — clear all user data */}
        <div className="glass-panel p-8 border border-rose-500/25">
          <h3 className="text-xl font-bold mb-4 flex items-center gap-2 text-rose-300">
            <AlertTriangle size={20} />
            Start fresh
          </h3>
          <p className="text-sm text-gray-400 mb-6 leading-relaxed">
            Permanently delete <strong className="text-gray-300">all campaigns, jobs, outreach drafts, and profile data</strong> for
            this account. You can upload again afterward with the same or a different resume.
            {hasCampaign && displayLoginEmail && (
              <> Type <span className="text-white font-mono">{displayLoginEmail}</span> to confirm.</>
            )}
          </p>
          {clearSuccess && (
            <p className="text-sm text-emerald-400 mb-4">Data cleared. Upload a new resume from My Profile to begin again.</p>
          )}
          <div className="flex flex-col sm:flex-row gap-3 max-w-xl">
            <input
              type="email"
              value={confirmEmail}
              onChange={(e) => { setConfirmEmail(e.target.value); setClearError(''); }}
              placeholder={displayLoginEmail ?? 'Confirm your account login email'}
              className="flex-1 bg-[#0B0F19] border border-white/10 rounded-xl py-3 px-4 text-sm focus:outline-none focus:border-rose-500/40"
            />
            <button
              type="button"
              onClick={handleClearData}
              disabled={isClearing || !confirmEmail.trim()}
              className="flex items-center justify-center gap-2 px-5 py-3 bg-rose-500/15 border border-rose-500/30 text-rose-300 hover:bg-rose-500/25 disabled:opacity-40 rounded-xl text-sm font-semibold transition-colors"
            >
              {isClearing ? <Loader2 size={16} className="animate-spin" /> : <Trash2 size={16} />}
              {isClearing ? 'Deleting…' : 'Delete all my data'}
            </button>
          </div>
          {clearError && <p className="text-sm text-rose-400 mt-3">{clearError}</p>}
        </div>
      </div>
    </div>
  );
};

export default Settings;
