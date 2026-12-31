/**
 * Outreach Hub — DB-backed, multi-user safe.
 *
 * Primary data source: getOutreachThreads() (Neon OutreachThread rows).
 * sessionStorage is an optimistic cache so newly approved jobs appear
 * immediately before the first DB poll.
 *
 * Draft detection: poll GET /threads every 4s while any card is drafting.
 * The standalone arq worker (draft_outreach_email) writes DRAFTED + email_draft
 * to the DB — not LangGraph checkpoint, so WebSocket is not used here.
 *
 * Status lifecycle: HUMAN_APPROVED → DRAFTED → APPLIED | REJECTED
 */
import { useState, useEffect } from 'react';
import {
  Send, Loader2, RefreshCw, MessageSquare, CheckCircle2, Clock,
  Mail, Sparkles, ExternalLink,
} from 'lucide-react';
import {
  getOutreachThreads,
  updateOutreachThread,
  submitThreadFeedback,
  approveOpportunity,
  type OutreachThreadRecord,
} from '../lib/api';
import { useUser } from '../context/UserContext';
import type { ApprovedJob } from './SourcedJobs';

// ---------------------------------------------------------------------------
// sessionStorage helpers (optimistic cache only)
// ---------------------------------------------------------------------------

function loadApproved(): ApprovedJob[] {
  try { return JSON.parse(sessionStorage.getItem('approved_jobs') ?? '[]'); } catch { return []; }
}
function saveApproved(list: ApprovedJob[]) {
  sessionStorage.setItem('approved_jobs', JSON.stringify(list));
}

// ---------------------------------------------------------------------------
// Adapter: map OutreachThreadRecord → ApprovedJob so we reuse the card UI
// ---------------------------------------------------------------------------

function threadToJob(t: OutreachThreadRecord): ApprovedJob {
  const emailStatus: 'drafting' | 'ready' | 'sent' =
    t.status === 'DRAFTED' || t.status === 'FINAL_APPROVED' ? 'ready'
    : t.status === 'APPLIED' ? 'sent'
    : 'drafting';

  return {
    id: t.opportunity_id,
    company: t.company,
    title: t.title,
    url: t.url,
    location: '',
    salary_range: '',
    matchScore: t.match_score ?? 0,
    description: '',
    whyItsAMatch: '',
    approvedAt: t.created_at ? new Date(t.created_at).getTime() : Date.now(),
    emailStatus,
    emailDraft: t.email_draft ?? null,
    _threadId: t.thread_id,
  } as ApprovedJob & { _threadId: string };
}

// ---------------------------------------------------------------------------
// Card + Drawer sub-components
// ---------------------------------------------------------------------------

const STATUS_META = {
  drafting: { label: 'AI Drafting…', icon: Loader2, color: 'text-amber-400', bg: 'bg-amber-500/10 border-amber-500/20', pulse: true },
  ready:    { label: 'Ready',  icon: CheckCircle2, color: 'text-emerald-400', bg: 'bg-emerald-500/10 border-emerald-500/20', pulse: false },
  sent:     { label: 'Sent',         icon: Send,    color: 'text-blue-400',    bg: 'bg-blue-500/10 border-blue-500/20',    pulse: false },
};

type ExtendedJob = ApprovedJob & { _threadId?: string };

const CompactJobRow = ({ job, index, isSelected, onClick }: { job: ExtendedJob, index: number, isSelected: boolean, onClick: () => void }) => {
  const { label, icon: Icon, color, bg, pulse } = STATUS_META[job.emailStatus];
  
  return (
    <button
      onClick={onClick}
      className={`w-full text-left p-4 rounded-xl border backdrop-blur-sm transition-all duration-200 cursor-pointer
        ${isSelected 
          ? 'border-blue-500/50 bg-blue-500/10 shadow-[0_0_15px_rgba(59,130,246,0.15)]' 
          : 'border-white/5 bg-white/5 hover:bg-white/10'
        }`}
    >
      <div className="flex items-start justify-between mb-2">
        <h4 className="font-bold text-white text-sm line-clamp-1">{job.company}</h4>
        <span className={`flex items-center gap-1 text-[10px] font-semibold px-2 py-0.5 rounded-full border ${bg} ${color}`}>
          <Icon size={10} className={pulse ? 'animate-spin' : ''} />
          {label}
        </span>
      </div>
      <p className="text-xs text-gray-400 line-clamp-1 mb-2">{job.title}</p>
      <div className="flex items-center justify-between text-[10px]">
        <span className="text-emerald-400 font-medium">{job.matchScore}% Match</span>
        <span className="text-gray-500">#{index + 1} Sourced</span>
      </div>
    </button>
  );
};

interface ActiveEmailClientProps {
  job: ExtendedJob;
  candidateId: string;
  onEmailChange: (draft: string) => void;
  onMarkSent: () => void;
  onRedraftStarted: () => void;
}

const ActiveEmailClient = ({ job, candidateId, onEmailChange, onMarkSent, onRedraftStarted }: ActiveEmailClientProps) => {
  const [feedback, setFeedback] = useState('');
  const [isSavingFeedback, setIsSavingFeedback] = useState(false);
  const [feedbackSaved, setFeedbackSaved] = useState(false);
  const [localDraft, setLocalDraft] = useState(job.emailDraft ?? '');

  useEffect(() => {
    setLocalDraft(job.emailDraft ?? '');
    setFeedback('');
    setFeedbackSaved(false);
  }, [job.emailDraft, job._threadId]);

  const handleSaveFeedback = async () => {
    if (!feedback.trim() || !job._threadId) return;
    setIsSavingFeedback(true);
    setFeedbackSaved(false);
    try {
      await submitThreadFeedback(job._threadId, feedback.trim(), {
        regenerate: true,
        candidate_id: candidateId,
      });
      setFeedback('');
      setFeedbackSaved(true);
      onRedraftStarted();
    } catch (err) {
      console.error(err);
    } finally {
      setIsSavingFeedback(false);
    }
  };

  const handleSend = async () => {
    if (!job._threadId) return;
    try {
      await updateOutreachThread(job._threadId, {
        status: 'APPLIED',
        corrected_email: localDraft,
      });
      onMarkSent();
    } catch (err) {
      console.error(err);
    }
  };

  return (
    <div className="flex-1 flex flex-col h-full bg-[#0d1120]/40 rounded-2xl border border-white/5 overflow-hidden animate-in fade-in duration-300">
      <div className="flex items-center justify-between p-6 border-b border-white/10 bg-black/20">
        <div className="flex items-center gap-3">
          <div className="w-10 h-10 rounded-xl bg-gradient-to-br from-blue-500 to-indigo-600 flex items-center justify-center text-white font-bold">
            {job.company.charAt(0).toUpperCase()}
          </div>
          <div>
            <h3 className="font-bold text-white text-lg">{job.company}</h3>
            <p className="text-xs text-gray-400">{job.title}</p>
          </div>
        </div>
        <div className="flex items-center gap-3">
          <span className="px-3 py-1 bg-emerald-500/10 border border-emerald-500/20 rounded-full text-xs text-emerald-400 font-semibold">
            {job.matchScore}% Match
          </span>
        </div>
      </div>

      <div className="flex-1 flex flex-col p-6 gap-4 overflow-y-auto custom-scrollbar">
        <div className="flex items-center gap-3 px-4 py-2.5 bg-white/5 rounded-xl border border-white/5 shrink-0">
          <span className="text-xs text-gray-500 font-medium">To:</span>
          <span className="text-sm text-gray-300">
            recruiting@{job.company.toLowerCase().replace(/\s+/g, '')}.com
          </span>
          <a href={job.url} target="_blank" rel="noopener noreferrer" className="ml-auto text-blue-400 hover:text-blue-300 flex items-center gap-1 text-xs">
            View Job <ExternalLink size={12} />
          </a>
        </div>

        {job.emailStatus === 'drafting' ? (
          <div className="flex-1 flex flex-col items-center justify-center gap-4 text-center py-12">
            <div className="w-16 h-16 bg-amber-400/10 rounded-full flex items-center justify-center">
              <Sparkles size={32} className="text-amber-400 animate-pulse" />
            </div>
            <h4 className="font-bold text-white">AI is drafting your email…</h4>
            <p className="text-xs text-gray-400 max-w-xs">
              Refreshes automatically when draft is ready.
            </p>
          </div>
        ) : (
          <textarea
            value={localDraft}
            onChange={(e) => { setLocalDraft(e.target.value); onEmailChange(e.target.value); }}
            placeholder="No email draft generated yet."
            className="flex-1 min-h-[200px] w-full bg-[#0B0F19] border border-white/10 rounded-xl p-5 text-gray-300 resize-none focus:outline-none focus:border-blue-500/40 leading-relaxed font-mono text-sm custom-scrollbar"
          />
        )}

        {job.emailStatus !== 'drafting' && (
          <div className="flex flex-col gap-2 shrink-0">
            <div className="flex gap-3">
              <div className="flex-1 relative">
                <input
                  type="text"
                  value={feedback}
                  onChange={(e) => { setFeedback(e.target.value); setFeedbackSaved(false); }}
                  onKeyDown={(e) => e.key === 'Enter' && handleSaveFeedback()}
                  placeholder="Tell AI how to adjust: tone, hooks, things to emphasize…"
                  className="w-full bg-[#0B0F19] border border-white/10 rounded-xl py-3 pl-10 pr-4 text-sm focus:outline-none focus:border-blue-500/50 transition-colors"
                />
                <MessageSquare size={14} className="absolute left-4 top-1/2 -translate-y-1/2 text-gray-500" />
              </div>
              <button
                onClick={handleSaveFeedback}
                disabled={!feedback.trim() || isSavingFeedback || !job._threadId}
                className="px-4 py-3 bg-blue-500/20 hover:bg-blue-500/30 text-blue-400 disabled:opacity-40 rounded-xl transition-colors flex items-center gap-2 text-sm font-medium cursor-pointer"
              >
                <RefreshCw size={14} className={isSavingFeedback ? 'animate-spin' : ''} />
                Redraft
              </button>
            </div>
            {feedbackSaved && (
              <p className="text-xs text-emerald-400">Redraft queued — the AI is revising your email.</p>
            )}
          </div>
        )}
      </div>

      {job.emailStatus !== 'drafting' && (
        <div className="p-6 border-t border-white/10 bg-black/20 flex justify-end gap-3 shrink-0">
          {job.emailStatus === 'sent' ? (
            <div className="flex items-center gap-2 text-emerald-400 font-semibold text-sm">
              <CheckCircle2 size={18} /> Sent Successfully
            </div>
          ) : (
            <button
              onClick={handleSend}
              disabled={!localDraft}
              className="px-6 py-3 bg-gradient-to-r from-emerald-500 to-teal-500 hover:opacity-90 disabled:opacity-50 text-white rounded-xl font-bold transition-all shadow-[0_0_20px_rgba(16,185,129,0.25)] flex items-center gap-2 text-sm cursor-pointer"
            >
              <Send size={16} />
              Send Pitch
            </button>
          )}
        </div>
      )}
    </div>
  );
};

const THREAD_POLL_MS = 4000;

const OutreachHub = () => {
  const { candidateId, hasCampaign, isLoading: isUserLoading } = useUser();

  const [jobs, setJobs] = useState<ExtendedJob[]>(() => loadApproved());
  const [isLoadingDb, setIsLoadingDb] = useState(true);
  const [selectedIndex, setSelectedIndex] = useState<number | null>(null);

  useEffect(() => {
    if (jobs.length > 0 && selectedIndex === null) {
      setSelectedIndex(0);
    }
  }, [jobs, selectedIndex]);

  const syncThreadsFromDb = async () => {
    const { threads } = await getOutreachThreads(candidateId);
    if (threads.length === 0) return false;

    const dbJobs = threads.map(threadToJob);
    setJobs(dbJobs);
    saveApproved(dbJobs);

    threads
      .filter(t => t.status === 'HUMAN_APPROVED')
      .forEach(t => approveOpportunity(candidateId, t.opportunity_id).catch(console.error));

    return true;
  };

  useEffect(() => {
    if (isUserLoading) return;
    if (!hasCampaign) { setIsLoadingDb(false); return; }

    syncThreadsFromDb()
      .then(found => { if (!found) setJobs(loadApproved()); })
      .catch(() => setJobs(loadApproved()))
      .finally(() => setIsLoadingDb(false));
  }, [candidateId, hasCampaign, isUserLoading]);

  const hasDrafting = jobs.some(j => j.emailStatus === 'drafting');

  useEffect(() => {
    if (isUserLoading || !hasCampaign || !hasDrafting) return;

    const poll = () => {
      syncThreadsFromDb().catch(() => { /* keep current cards */ });
    };

    poll();
    const id = setInterval(poll, THREAD_POLL_MS);
    return () => clearInterval(id);
  }, [candidateId, hasCampaign, isUserLoading, hasDrafting]);

  const handleRetryDrafts = () => {
    jobs
      .filter(j => j.emailStatus === 'drafting')
      .forEach(j => approveOpportunity(candidateId, j.id).catch(console.error));
  };

  const handleEmailChange = (idx: number, draft: string) => {
    setJobs(prev => {
      const updated = prev.map((j, i) => i === idx ? { ...j, emailDraft: draft, emailStatus: 'ready' as const } : j);
      saveApproved(updated);
      return updated;
    });
  };

  const handleMarkSent = (idx: number) => {
    setJobs(prev => {
      const updated = prev.map((j, i) => i === idx ? { ...j, emailStatus: 'sent' as const } : j);
      saveApproved(updated);
      return updated;
    });
  };

  const handleRedraftStarted = (idx: number) => {
    setJobs(prev => {
      const updated = prev.map((j, i) =>
        i === idx ? { ...j, emailStatus: 'drafting' as const, emailDraft: null } : j
      );
      saveApproved(updated);
      return updated;
    });
  };

  const draftingCount = jobs.filter(j => j.emailStatus === 'drafting').length;
  const readyCount    = jobs.filter(j => j.emailStatus === 'ready').length;
  const sentCount     = jobs.filter(j => j.emailStatus === 'sent').length;

  if (isLoadingDb) {
    return (
      <div className="h-full flex flex-col items-center justify-center animate-in fade-in gap-4">
        <Loader2 size={36} className="text-blue-400 animate-spin" />
        <p className="text-gray-400">Loading outreach drafts…</p>
      </div>
    );
  }

  if (jobs.length === 0) {
    return (
      <div className="h-full flex flex-col items-center justify-center animate-in fade-in gap-6">
        <div className="w-24 h-24 bg-blue-400/10 rounded-full flex items-center justify-center">
          <Mail size={44} className="text-blue-400" />
        </div>
        <div className="text-center">
          <h2 className="text-3xl font-bold mb-2">Nothing Here Yet</h2>
          <p className="text-gray-400 max-w-sm">
            Approve jobs in <span className="text-white font-medium">Sourced Opportunities</span> and the AI will draft
            outreach emails here in the background.
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="p-8 max-w-7xl mx-auto h-[calc(100vh-4rem)] flex flex-col animate-in fade-in duration-500">
      <div className="flex items-start justify-between mb-8 shrink-0">
        <div>
          <h2 className="text-3xl font-bold mb-1 flex items-center gap-3">
            <Send className="text-blue-400" size={28} />
            Outreach Hub
          </h2>
          <p className="text-gray-400">Your approved roles, each getting a personalised pitch.</p>
        </div>

        <div className="flex gap-3">
          {draftingCount > 0 && (
            <div className="flex items-center gap-2 px-4 py-2 bg-amber-500/10 border border-amber-500/20 rounded-full text-sm text-amber-400 font-semibold">
              <Loader2 size={14} className="animate-spin" />
              {draftingCount} drafting…
            </div>
          )}
          {readyCount > 0 && (
            <div className="flex items-center gap-2 px-4 py-2 bg-emerald-500/10 border border-emerald-500/20 rounded-full text-sm text-emerald-400 font-semibold">
              <CheckCircle2 size={14} />
              {readyCount} ready
            </div>
          )}
          {sentCount > 0 && (
            <div className="flex items-center gap-2 px-4 py-2 bg-blue-500/10 border border-blue-500/20 rounded-full text-sm text-blue-400 font-semibold">
              <Send size={14} />
              {sentCount} sent
            </div>
          )}
        </div>
      </div>

      {draftingCount > 0 && (
        <div className="mb-6 flex items-center justify-between gap-3 px-5 py-3 bg-amber-500/5 border border-amber-500/20 rounded-xl text-sm text-amber-300 shrink-0">
          <div className="flex items-center gap-3">
            <Clock size={16} />
            The AI is drafting {draftingCount} email{draftingCount > 1 ? 's' : ''} in the background.
            Cards update automatically from the database.
          </div>
          <button
            onClick={handleRetryDrafts}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-amber-500/10 hover:bg-amber-500/20 border border-amber-500/30 text-amber-200 transition-colors shrink-0 cursor-pointer"
          >
            <RefreshCw size={14} />
            Retry draft
          </button>
        </div>
      )}

      {/* Split-Screen Email Client Layout */}
      <div className="flex-1 flex gap-6 overflow-hidden min-h-0">
        {/* Left Side: Inbox List */}
        <div className="w-80 flex flex-col gap-3 overflow-y-auto custom-scrollbar pr-1 shrink-0">
          {jobs.map((job, idx) => (
            <CompactJobRow
              key={`${job.id}-${idx}`}
              job={job}
              index={idx}
              isSelected={selectedIndex === idx}
              onClick={() => setSelectedIndex(idx)}
            />
          ))}
        </div>

        {/* Right Side: Active Email Client details */}
        <div className="flex-1 h-full overflow-hidden">
          {selectedIndex !== null && jobs[selectedIndex] ? (
            <ActiveEmailClient
              key={selectedIndex}
              job={jobs[selectedIndex]}
              candidateId={candidateId}
              onEmailChange={(draft) => handleEmailChange(selectedIndex, draft)}
              onMarkSent={() => handleMarkSent(selectedIndex)}
              onRedraftStarted={() => handleRedraftStarted(selectedIndex)}
            />
          ) : (
            <div className="flex-1 h-full flex flex-col items-center justify-center border border-white/5 rounded-2xl bg-white/5 text-gray-500 font-medium">
              Select an email draft from the inbox to edit and send.
            </div>
          )}
        </div>
      </div>
    </div>
  );
};

export default OutreachHub;
