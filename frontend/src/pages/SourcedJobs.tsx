import { useState, useEffect, useMemo } from 'react';
import { Link } from 'react-router-dom';
import { X, Check, ExternalLink, MapPin, DollarSign, Loader2, CheckCircle2, Send, Zap, Sparkles, FileText } from 'lucide-react';
import { approveOpportunity, getOpportunities, refineSearch, getCandidateProfile, type Opportunity, type CitationItem } from '../lib/api';
import { useUser } from '../context/UserContext';
import ReportMarkdown, { extractReportSections } from '../components/ReportMarkdown';

// ── sessionStorage helpers ────────────────────────────────────────────────────

function loadApproved(): ApprovedJob[] {
  try { return JSON.parse(sessionStorage.getItem('approved_jobs') ?? '[]'); } catch { return []; }
}
function saveApproved(list: ApprovedJob[]) {
  sessionStorage.setItem('approved_jobs', JSON.stringify(list));
}

export interface ApprovedJob extends Opportunity {
  approvedAt: number;
  emailStatus: 'drafting' | 'ready' | 'sent';
  emailDraft: string | null;
}

const COLORS = [
  'from-blue-500 to-indigo-600',
  'from-emerald-500 to-teal-600',
  'from-violet-500 to-purple-600',
  'from-amber-500 to-orange-600',
  'from-rose-500 to-pink-600',
];

/** Truncate long headings for the sticky nav — no fixed section name map. */
function navLabel(label: string): string {
  const trimmed = label.trim();
  if (trimmed.length <= 22) return trimmed;
  return `${trimmed.slice(0, 20)}…`;
}

const SourcedJobs = () => {
  const { candidateId, hasCampaign, isLoading: isUserLoading } = useUser();

  // ── ALL hooks declared unconditionally at the top ─────────────────────────
  const [jobs, setJobs] = useState<Opportunity[]>([]);
  const [currentIndex, setCurrentIndex] = useState(0);
  const [isLoading, setIsLoading] = useState(true);
  const [approvedCount, setApprovedCount] = useState(loadApproved().length);
  const [swipeDir, setSwipeDir] = useState<'left' | 'right' | null>(null);
  const [refineStatus, setRefineStatus] = useState<'idle' | 'queued' | 'error'>('idle');
  const [refineError, setRefineError] = useState('');
  const [report, setReport] = useState<string>('');
  const [showReport, setShowReport] = useState<boolean>(true);
  const [citations, setCitations] = useState<CitationItem[]>([]);

  // Only fetch once UserContext confirms a campaign exists
  useEffect(() => {
    if (isUserLoading) return;
    if (!hasCampaign) { setIsLoading(false); return; }
    const fetchJobs = async () => {
      try {
        const [jobsData, profileData] = await Promise.all([
          getOpportunities(candidateId),
          getCandidateProfile(candidateId).catch(() => null)
        ]);
        setJobs(jobsData.opportunities ?? []);
        if (profileData && profileData.market_analysis_report) {
          setReport(profileData.market_analysis_report);
        }
        if (profileData && Array.isArray(profileData.citations)) {
          setCitations(profileData.citations);
        }
      } catch (err) {
        console.error('Failed to fetch opportunities', err);
      } finally {
        setIsLoading(false);
      }
    };
    fetchJobs();
  }, [candidateId, hasCampaign, isUserLoading]);

  // ── Swipe mechanics ───────────────────────────────────────────────────────

  const advance = (dir: 'left' | 'right') => {
    setSwipeDir(dir);
    setTimeout(() => {
      setSwipeDir(null);
      setCurrentIndex(prev => prev + 1);
    }, 280);
  };

  const handleSwipe = (approved: boolean) => {
    const job = jobs[currentIndex];

    if (approved) {
      // Persist approval to DB → creates OutreachThread (HUMAN_APPROVED)
      // and enqueues standalone email draft worker job.
      approveOpportunity(candidateId, job.id).catch(console.error);

      // Optimistic sessionStorage — OutreachHub reads this on mount as fallback
      const current = loadApproved();
      const entry: ApprovedJob = {
        ...job,
        approvedAt: Date.now(),
        emailStatus: 'drafting',
        emailDraft: null,
      };
      saveApproved([...current, entry]);
      setApprovedCount(c => c + 1);
      advance('right');
    } else {
      advance('left');
    }
  };

  const handleMoreLikeThis = async () => {
    const job = jobs[currentIndex];
    setRefineStatus('idle');
    setRefineError('');
    try {
      await refineSearch({
        candidate_id: candidateId,
        message: `Find more roles similar to ${job.title} at ${job.company}. Match the same seniority, skills, and location preferences.`,
        opportunity_id: job.id,
      });
      setRefineStatus('queued');
    } catch (err) {
      setRefineStatus('error');
      setRefineError(err instanceof Error ? err.message : 'Failed to queue refine search');
    }
  };

  const remaining = jobs.length - currentIndex;
  const reportSections = useMemo(
    () => (report ? extractReportSections(report) : []),
    [report],
  );

  // ── Render: Loading ───────────────────────────────────────────────────────

  if (isLoading) {
    return (
      <div className="h-full flex flex-col items-center justify-center animate-in fade-in">
        <Loader2 size={40} className="text-emerald-400 animate-spin mb-6" />
        <h2 className="text-2xl font-bold mb-2">Fetching Opportunities...</h2>
        <p className="text-gray-400">Loading scored jobs from the database.</p>
      </div>
    );
  }

  if (showReport && report) {
    return (
      <div className="w-full max-w-4xl mx-auto pb-16 animate-in fade-in duration-500">
        <div className="sticky top-0 z-20 -mx-2 mb-6 border-b border-white/10 bg-[#0B0F19]/95 px-2 py-4 backdrop-blur-md supports-[backdrop-filter]:bg-[#0B0F19]/80">
          <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
            <div className="min-w-0">
              <h2 className="text-2xl sm:text-3xl font-bold mb-1 tracking-tight">AI Career Coach Analysis</h2>
              <p className="text-gray-400 text-sm">Review your market report, then swipe matches.</p>
            </div>
            <button
              type="button"
              onClick={() => setShowReport(false)}
              className="shrink-0 flex items-center justify-center gap-2 px-5 py-2.5 bg-gradient-to-r from-emerald-500 to-teal-600 hover:from-emerald-600 hover:to-teal-700 text-white rounded-xl font-bold text-sm shadow-lg transition-all cursor-pointer"
            >
              Begin Swiping ({remaining} Match{remaining === 1 ? '' : 'es'})
            </button>
          </div>
          {reportSections.length > 1 && (
            <nav className="mt-4 flex gap-2 overflow-x-auto pb-1 custom-scrollbar" aria-label="Report sections">
              {reportSections.map((s) => (
                <a
                  key={s.id}
                  href={`#${s.id}`}
                  className="shrink-0 rounded-lg border border-white/15 bg-white/[0.06] px-3 py-1.5 text-xs font-medium text-gray-200 hover:border-emerald-500/50 hover:bg-emerald-500/10 hover:text-emerald-300 transition-colors"
                >
                  {navLabel(s.label)}
                </a>
              ))}
            </nav>
          )}
        </div>

        <article className="rounded-2xl border border-white/10 bg-white/[0.03] px-5 py-6 sm:px-8 sm:py-8">
          <ReportMarkdown content={report} citations={citations} />
        </article>

        <div className="mt-8 flex justify-center">
          <button
            type="button"
            onClick={() => setShowReport(false)}
            className="flex items-center gap-2 px-6 py-3 bg-gradient-to-r from-emerald-500 to-teal-600 hover:from-emerald-600 hover:to-teal-700 text-white rounded-xl font-bold text-sm shadow-lg transition-all cursor-pointer"
          >
            Begin Swiping ({remaining} Match{remaining === 1 ? '' : 'es'})
          </button>
        </div>
      </div>
    );
  }

  // ── Render: All caught up ─────────────────────────────────────────────────

  if (jobs.length === 0 || currentIndex >= jobs.length) {
    return (
      <div className="h-full flex flex-col items-center justify-center animate-in fade-in gap-6">
        <div className="w-24 h-24 bg-emerald-400/20 rounded-full flex items-center justify-center">
          <CheckCircle2 size={48} className="text-emerald-400" />
        </div>
        <div className="text-center">
          <h2 className="text-3xl font-bold mb-2">All Caught Up!</h2>
          <p className="text-gray-400">The agent hasn't found new roles yet, or you've reviewed them all.</p>
        </div>
        <div className="flex flex-wrap items-center justify-center gap-3">
          {report && (
            <button
              type="button"
              onClick={() => setShowReport(true)}
              className="flex items-center gap-2 px-5 py-3 border border-white/15 bg-white/5 hover:bg-white/10 text-gray-200 rounded-xl text-sm font-medium transition-colors cursor-pointer"
            >
              <FileText size={16} className="text-emerald-400" />
              View Career Coach report
            </button>
          )}
          {approvedCount > 0 && (
            <Link
              to="/outreach"
              className="flex items-center gap-3 px-8 py-4 bg-gradient-to-r from-blue-500 to-emerald-400 text-white rounded-2xl font-bold text-lg hover:opacity-90 transition-opacity shadow-[0_0_30px_rgba(56,189,248,0.3)]"
            >
              <Send size={20} />
              View {approvedCount} Draft{approvedCount > 1 ? 's' : ''} in Outreach Hub
            </Link>
          )}
        </div>
      </div>
    );
  }

  // ── Render: Swipe card ────────────────────────────────────────────────────

  const job = jobs[currentIndex];
  const colorClass = COLORS[currentIndex % COLORS.length];

  return (
    <div className="p-8 max-w-6xl mx-auto h-full flex flex-col animate-in fade-in duration-500">
      {/* Header */}
      <div className="flex items-center justify-between mb-6">
        <div>
          <h2 className="text-3xl font-bold mb-1">Sourced Opportunities</h2>
          <p className="text-gray-400">Swipe through your AI-scored matches.</p>
        </div>
        <div className="flex items-center gap-4">
          {report && (
            <button
              type="button"
              onClick={() => setShowReport(true)}
              className="flex items-center gap-2 px-4 py-2 bg-white/5 text-gray-300 hover:bg-white/10 border border-white/10 rounded-xl text-sm font-medium transition-colors cursor-pointer"
            >
              <FileText size={15} className="text-emerald-400" />
              Career Coach
            </button>
          )}
          {approvedCount > 0 && (
            <Link
              to="/outreach"
              className="flex items-center gap-2 px-4 py-2 bg-blue-500/20 text-blue-400 hover:bg-blue-500/30 border border-blue-500/30 rounded-xl text-sm font-medium transition-colors"
            >
              <Send size={15} />
              {approvedCount} draft{approvedCount > 1 ? 's' : ''} queued
            </Link>
          )}
          <div className="glass-panel px-4 py-2 text-sm text-gray-400">
            <span className="text-white font-bold">{remaining}</span> remaining
          </div>
        </div>
      </div>

      {/* Progress dots */}
      <div className="flex gap-1.5 mb-6">
        {jobs.map((_, i) => (
          <div
            key={i}
            className={`h-1 flex-1 rounded-full transition-all duration-300 ${
              i < currentIndex ? 'bg-emerald-400' : i === currentIndex ? 'bg-blue-400' : 'bg-white/10'
            }`}
          />
        ))}
      </div>

      {/* Swipe card */}
      <div
        className={`flex-1 grid grid-cols-1 md:grid-cols-2 gap-6 ${
          swipeDir === 'right' ? 'translate-x-12 opacity-0' :
          swipeDir === 'left'  ? '-translate-x-12 opacity-0' : 'translate-x-0 opacity-100'
        }`}
        style={{ transition: 'transform 0.28s ease, opacity 0.28s ease' }}
      >
        {/* Left: Job details */}
        <div className="glass-panel p-8 flex flex-col relative overflow-hidden">
          <div className={`w-12 h-12 rounded-xl bg-gradient-to-br ${colorClass} flex items-center justify-center mb-4 shadow-lg text-white font-bold text-lg`}>
            {job.company.charAt(0).toUpperCase()}
          </div>

          <h3 className="text-2xl font-bold text-white mb-1">{job.company}</h3>
          <h4 className="text-lg text-blue-400 font-medium mb-5">{job.title}</h4>

          <div className="flex flex-wrap gap-3 mb-6">
            {job.location && (
              <span className="flex items-center gap-1.5 text-xs text-gray-400 bg-white/5 px-3 py-1.5 rounded-full border border-white/10">
                <MapPin size={12} /> {job.location}
              </span>
            )}
            {job.salary_range && (
              <span className="flex items-center gap-1.5 text-xs text-gray-400 bg-white/5 px-3 py-1.5 rounded-full border border-white/10">
                <DollarSign size={12} /> {job.salary_range}
              </span>
            )}
          </div>

          <div className="flex-1 overflow-y-auto pr-1 custom-scrollbar">
            <p className="text-gray-300 leading-relaxed text-sm whitespace-pre-wrap">
              {job.description?.slice(0, 800) || 'No description provided.'}
              {(job.description?.length ?? 0) > 800 && (
                <a href={job.url} target="_blank" rel="noopener noreferrer" className="text-blue-400 hover:text-blue-300 ml-1">
                  ...read more
                </a>
              )}
            </p>
          </div>

          <a
            href={job.url}
            target="_blank"
            rel="noopener noreferrer"
            className="flex items-center gap-2 text-sm text-blue-400 hover:text-blue-300 transition-colors mt-5 w-fit"
          >
            <ExternalLink size={14} />
            View Original Posting
          </a>
        </div>

        {/* Right: Match rationale + actions */}
        <div className="flex flex-col gap-5">
          <div className="glass-panel p-8 flex-1 flex flex-col relative overflow-hidden">
            <div className="flex items-center gap-3 mb-5">
              <div className={`px-4 py-1.5 rounded-full text-sm font-bold bg-gradient-to-r ${colorClass} text-white shadow-lg`}>
                {job.matchScore}% Match
              </div>
              <div className="flex items-center gap-1 text-xs text-emerald-400">
                <Zap size={12} fill="currentColor" /> AI-ranked #{currentIndex + 1}
              </div>
            </div>

            <h5 className="text-xs font-bold text-emerald-400 uppercase tracking-widest mb-3 flex items-center gap-2">
              <div className="w-1.5 h-1.5 rounded-full bg-emerald-400" />
              Why it's a match
            </h5>

            <div className="bg-emerald-950/20 rounded-xl p-5 flex-1 border border-emerald-500/10 mb-6 overflow-y-auto">
              <p className="text-gray-200 leading-relaxed text-sm">
                {job.whyItsAMatch || "The AI thinks you're a strong fit for this role."}
              </p>
            </div>

            {/* Pass / Approve buttons */}
            <div className="flex gap-4 h-14">
              <button
                onClick={() => handleSwipe(false)}
                className="flex-1 glass-panel flex items-center justify-center gap-3 hover:bg-rose-500/10 hover:border-rose-500/40 text-rose-400 transition-all group rounded-xl"
              >
                <div className="w-8 h-8 rounded-full bg-rose-500/20 flex items-center justify-center group-hover:scale-110 transition-transform">
                  <X size={16} />
                </div>
                <span className="font-bold">Pass</span>
              </button>
              <button
                onClick={() => handleSwipe(true)}
                className="flex-1 glass-panel flex items-center justify-center gap-3 hover:bg-emerald-500/10 hover:border-emerald-500/40 text-emerald-400 transition-all group rounded-xl"
              >
                <span className="font-bold">Approve</span>
                <div className="w-8 h-8 rounded-full bg-emerald-500/20 flex items-center justify-center group-hover:scale-110 transition-transform">
                  <Check size={16} />
                </div>
              </button>
            </div>

            <button
              type="button"
              onClick={handleMoreLikeThis}
              className="mt-3 w-full py-2.5 glass-panel flex items-center justify-center gap-2 text-sm text-violet-300 hover:bg-violet-500/10 hover:border-violet-500/30 border border-transparent rounded-xl transition-all"
            >
              <Sparkles size={14} />
              More like this
            </button>
            {refineStatus === 'queued' && (
              <p className="mt-2 text-center text-xs text-violet-300">
                Refine queued — new matches appear in Agent Workspace when search completes.
              </p>
            )}
            {refineStatus === 'error' && (
              <p className="mt-2 text-center text-xs text-rose-400">{refineError}</p>
            )}
          </div>

          <p className="text-center text-xs text-gray-600">← Pass &nbsp;|&nbsp; Approve →</p>
        </div>
      </div>
    </div>
  );
};

export default SourcedJobs;
