import { useState, useEffect } from 'react';
import {
  Play, Activity, Zap, Clock, Loader2, CheckCircle2,
  Send, AlertCircle, ArrowRight, Eye, FileText, Sparkles, UploadCloud,
} from 'lucide-react';
import { Link, useNavigate } from 'react-router-dom';
import { startWorkflow, getCampaignStats, type CampaignStats } from '../lib/api';
import { useUser } from '../context/UserContext';

// ── Helpers ──────────────────────────────────────────────────────────────────

const STATUS_LABEL: Record<string, string> = {
  HUMAN_APPROVED: 'Approved',
  DRAFTED:        'Email Drafted',
  FINAL_APPROVED: 'Final Approved',
  APPLIED:        'Applied',
  REJECTED:       'Rejected',
  SOURCED:        'Sourced',
};

function statusColor(status: string) {
  if (status === 'APPLIED' || status === 'FINAL_APPROVED') return 'bg-emerald-500/20 text-emerald-400';
  if (status === 'DRAFTED' || status === 'HUMAN_APPROVED') return 'bg-blue-500/20 text-blue-400';
  if (status === 'REJECTED') return 'bg-rose-500/20 text-rose-400';
  return 'bg-amber-500/20 text-amber-400';
}

function relativeTime(iso: string | null): string {
  if (!iso) return 'Recently';
  const diff = Date.now() - new Date(iso).getTime();
  const mins = Math.floor(diff / 60_000);
  if (mins < 1)  return 'Just now';
  if (mins < 60) return `${mins} min${mins > 1 ? 's' : ''} ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24)  return `${hrs} hour${hrs > 1 ? 's' : ''} ago`;
  const days = Math.floor(hrs / 24);
  return `${days} day${days > 1 ? 's' : ''} ago`;
}

function campaignStatusMeta(status: string | null) {
  switch (status) {
    case 'running':
      return { label: 'Agent Running', color: 'text-emerald-400', dot: 'bg-emerald-400 animate-pulse', icon: <Zap size={15} fill="currentColor" /> };
    case 'waiting_feedback':
      return { label: 'Waiting for Your Input', color: 'text-amber-400', dot: 'bg-amber-400 animate-pulse', icon: <AlertCircle size={15} /> };
    case 'completed':
      return { label: 'Campaign Completed', color: 'text-blue-400', dot: 'bg-blue-400', icon: <CheckCircle2 size={15} /> };
    case 'failed':
      return { label: 'Campaign Failed', color: 'text-rose-400', dot: 'bg-rose-400', icon: <AlertCircle size={15} /> };
    case 'cancelled':
    case 'RUN_CANCELLED':
      return { label: 'Run Cancelled', color: 'text-amber-400', dot: 'bg-amber-400', icon: <AlertCircle size={15} /> };
    case 'budget_exceeded':
    case 'BUDGET_EXCEEDED':
      return { label: 'Budget Limit Hit', color: 'text-amber-400', dot: 'bg-amber-400', icon: <AlertCircle size={15} /> };
    default:
      return { label: 'Agent Idle', color: 'text-gray-400', dot: 'bg-gray-500', icon: <Clock size={15} /> };
  }
}

// ── Funnel step component ─────────────────────────────────────────────────────

function FunnelStep({
  label, count, color, isLast = false,
}: { label: string; count: number; color: string; isLast?: boolean }) {
  return (
    <div className="flex items-center gap-3 flex-1">
      <div className="flex-1 text-center">
        <p className={`text-3xl font-bold ${color}`}>{count}</p>
        <p className="text-xs text-gray-400 mt-1 uppercase tracking-wider">{label}</p>
      </div>
      {!isLast && <ArrowRight size={18} className="text-gray-600 flex-shrink-0" />}
    </div>
  );
}

// ── Main component ────────────────────────────────────────────────────────────

const Dashboard = () => {
  const navigate = useNavigate();
  const { candidateId, hasResume: hasUploadedResume, hasCampaign, campaignStatus, isLoading: isUserLoading } = useUser();
  const [isStarting, setIsStarting] = useState(false);
  const [startError, setStartError] = useState<string | null>(null);
  const [stats, setStats] = useState<CampaignStats | null>(null);
  const [isLoadingStats, setIsLoadingStats] = useState(false);

  const statusMeta = campaignStatusMeta(stats?.campaign_status ?? campaignStatus ?? null);

  // Only fetch stats once we know a campaign exists (from UserContext)
  useEffect(() => {
    if (!hasCampaign || isUserLoading) return;
    setIsLoadingStats(true);
    getCampaignStats(candidateId)
      .then(setStats)
      .catch(console.error)
      .finally(() => setIsLoadingStats(false));
  }, [candidateId, hasCampaign, isUserLoading]);

  const startManualCampaign = async () => {
    // If no resume uploaded yet, send user to Profile page to upload first
    if (!hasUploadedResume) {
      navigate('/profile');
      return;
    }

    setIsStarting(true);
    setStartError(null);
    try {
      // Real workflow: starts the pipeline with the user's uploaded PDF
      await startWorkflow(candidateId);
      setTimeout(() => {
        setIsStarting(false);
        window.location.assign('/radar#autoStart');
      }, 1000);
    } catch (e) {
      console.error(e);
      setStartError(e instanceof Error ? e.message : String(e));
      setIsStarting(false);
    }
  };

  return (
    <div className="p-8 max-w-6xl mx-auto space-y-6 animate-in fade-in duration-500">

      {/* ── Header ── */}
      <div className="flex justify-between items-end gap-6 flex-wrap">
        <div>
          <h2 className="text-3xl font-bold mb-2 flex items-center gap-3">
            <Activity className="text-emerald-400" size={28} />
            Command Center
          </h2>
          <p className="text-gray-400">Your AI job search agent at a glance.</p>
        </div>
        <div className="flex items-end gap-4 flex-wrap justify-end">
          <button
            onClick={startManualCampaign}
            disabled={isStarting}
            className="flex items-center gap-2 bg-gradient-to-r from-blue-500 to-emerald-400 text-white px-7 py-3 rounded-xl font-bold hover:opacity-90 transition-opacity shadow-[0_0_20px_rgba(56,189,248,0.35)] disabled:opacity-50"
          >
            {isStarting
              ? <Loader2 size={17} className="animate-spin" />
              : hasUploadedResume
                ? <Play fill="currentColor" size={17} />
                : <UploadCloud size={17} />}
          {isStarting
            ? 'Initializing…'
            : hasUploadedResume
              ? 'Start Research'
              : 'Upload Resume First'}
          </button>
        </div>
      </div>

      {startError && (
        <div className="bg-rose-500/10 border border-rose-500/20 text-rose-400 p-4 rounded-xl flex items-center gap-3">
          <AlertCircle size={18} />
          <p className="text-sm font-medium">Failed to start campaign: {startError}</p>
        </div>
      )}

      {/* ── Campaign Status Banner ── */}
      <div className="glass-panel p-5 flex items-center justify-between gap-4">
        <div className="flex items-center gap-3">
          <div className={`w-2.5 h-2.5 rounded-full flex-shrink-0 ${hasCampaign ? statusMeta.dot : 'bg-gray-600'}`} />
          <div>
            <p className={`font-semibold ${hasCampaign ? statusMeta.color : 'text-gray-500'}`}>
              {hasCampaign ? statusMeta.label : 'No Campaign Running'}
            </p>
            {stats?.campaign_created_at && (
              <p className="text-xs text-gray-500 mt-0.5">
                Started {relativeTime(stats.campaign_created_at)}
              </p>
            )}
          </div>
        </div>

        {/* Contextual CTA — only show first-run prompt when no campaign exists */}
        {hasCampaign && stats?.campaign_status === 'running' && (
          <Link
            to="/radar"
            className="flex items-center gap-2 px-4 py-2 bg-emerald-500/15 border border-emerald-500/30 text-emerald-400 rounded-lg text-sm font-medium hover:bg-emerald-500/25 transition-colors"
          >
            <Zap size={14} fill="currentColor" /> Watch Live
          </Link>
        )}
        {hasCampaign && stats?.campaign_status !== 'running' && (stats?.pending_review_count ?? 0) > 0 && (
          <Link
            to="/jobs"
            className="flex items-center gap-2 px-4 py-2 bg-amber-500/15 border border-amber-500/30 text-amber-400 rounded-lg text-sm font-medium hover:bg-amber-500/25 transition-colors"
          >
            <Eye size={14} /> Review Jobs Now
          </Link>
        )}
        {!hasUploadedResume ? (
          <Link
            to="/profile"
            className="flex items-center gap-2 px-4 py-2 bg-blue-500/15 border border-blue-500/30 text-blue-400 rounded-lg text-sm font-medium hover:bg-blue-500/25 transition-colors"
          >
            <UploadCloud size={14} /> Upload Resume to Start
          </Link>
        ) : !hasCampaign ? (
          <button
            onClick={startManualCampaign}
            disabled={isStarting}
            className="flex items-center gap-2 px-4 py-2 bg-blue-500/15 border border-blue-500/30 text-blue-400 rounded-lg text-sm font-medium hover:bg-blue-500/25 transition-colors disabled:opacity-50"
          >
            <Play size={14} fill="currentColor" /> Start Your First Campaign
          </button>
        ) : null}
      </div>

      {/* ── Action Items ── */}
      {hasCampaign && ((stats?.pending_review_count ?? 0) > 0 || (stats?.pending_draft_count ?? 0) > 0) && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {(stats?.pending_review_count ?? 0) > 0 && (
            <Link
              to="/jobs"
              className="glass-panel p-5 flex items-center gap-4 border border-amber-500/30 hover:border-amber-500/60 hover:bg-amber-500/5 transition-all group"
            >
              <div className="w-10 h-10 rounded-xl bg-amber-500/15 flex items-center justify-center flex-shrink-0">
                <Eye size={20} className="text-amber-400" />
              </div>
              <div className="flex-1">
                <p className="font-semibold text-amber-300">
                  {stats!.pending_review_count} job{stats!.pending_review_count !== 1 ? 's' : ''} waiting for your review
                </p>
                <p className="text-sm text-gray-400 mt-0.5">Swipe to approve or reject</p>
              </div>
              <ArrowRight size={18} className="text-gray-600 group-hover:text-amber-400 transition-colors" />
            </Link>
          )}

          {(stats?.pending_draft_count ?? 0) > 0 && (
            <Link
              to="/outreach"
              className="glass-panel p-5 flex items-center gap-4 border border-blue-500/30 hover:border-blue-500/60 hover:bg-blue-500/5 transition-all group"
            >
              <div className="w-10 h-10 rounded-xl bg-blue-500/15 flex items-center justify-center flex-shrink-0">
                <FileText size={20} className="text-blue-400" />
              </div>
              <div className="flex-1">
                <p className="font-semibold text-blue-300">
                  {stats!.pending_draft_count} email draft{stats!.pending_draft_count !== 1 ? 's' : ''} being prepared
                </p>
                <p className="text-sm text-gray-400 mt-0.5">Check Outreach Hub to review & send</p>
              </div>
              <ArrowRight size={18} className="text-gray-600 group-hover:text-blue-400 transition-colors" />
            </Link>
          )}
        </div>
      )}

      {/* ── Funnel ── */}
      <div className="glass-panel p-6">
        <div className="flex items-center justify-between mb-5">
          <h3 className="font-bold text-lg flex items-center gap-2">
            <Sparkles size={18} className="text-emerald-400" />
            Job Search Funnel
          </h3>
          {stats?.avg_match_score != null && (
            <span className="text-sm px-3 py-1 rounded-full bg-emerald-500/15 text-emerald-400 border border-emerald-500/30">
              Avg match score: {stats.avg_match_score}%
            </span>
          )}
        </div>

        {isLoadingStats ? (
          <div className="flex justify-center py-6">
            <Loader2 size={22} className="animate-spin text-gray-500" />
          </div>
        ) : !hasCampaign ? (
          <p className="text-gray-500 text-center py-6">No campaign data yet.</p>
        ) : (
          <div className="flex items-center gap-2 py-2">
            <FunnelStep label="Sourced"  count={stats?.total_sourced   ?? 0} color="text-gray-200" />
            <FunnelStep label="Reviewed" count={stats?.total_reviewed  ?? 0} color="text-amber-400" />
            <FunnelStep label="Approved" count={stats?.total_approved  ?? 0} color="text-blue-400" />
            <FunnelStep label="Drafted"  count={stats?.total_drafted   ?? 0} color="text-violet-400" />
            <FunnelStep label="Applied"  count={stats?.total_applied   ?? 0} color="text-emerald-400" isLast />
          </div>
        )}
      </div>

      {/* ── Recent Activity ── */}
      <div className="glass-panel p-6">
        <h3 className="text-lg font-bold mb-5 flex items-center gap-2">
          <div className="w-2 h-2 rounded-full bg-emerald-400" />
          Recent Agentic Activity
        </h3>

        {isLoadingStats ? (
          <div className="flex items-center gap-3 text-gray-400 py-6 justify-center">
            <Loader2 size={18} className="animate-spin" /> Loading activity…
          </div>
        ) : !hasCampaign ? (
          <div className="flex flex-col items-center gap-3 py-8 text-center">
            <AlertCircle size={32} className="text-gray-600" />
            <p className="text-gray-400">No active campaign selected. Use the campaign picker or click <strong>Run New Campaign</strong>.</p>
          </div>
        ) : !stats || stats.recent_activity.length === 0 ? (
          <div className="flex flex-col items-center gap-3 py-8 text-center">
            <Clock size={32} className="text-gray-600" />
            <p className="text-gray-400">No activity yet. Events appear here as the pipeline runs.</p>
            <Link to="/radar" className="text-blue-400 hover:text-blue-300 text-sm font-medium">
              Watch live on Agent Workspace →
            </Link>
          </div>
        ) : (
          <div className="space-y-3">
            {stats.recent_activity.map((item, i) => (
              <div
                key={i}
                className="flex items-center justify-between p-4 bg-white/5 border border-white/10 rounded-xl hover:bg-white/10 transition-colors"
              >
                <div>
                  <p className="text-xs text-gray-500 mb-1">{relativeTime(item.timestamp)}</p>
                  <p className="font-medium text-sm">{item.action}</p>
                </div>
                <div className="flex items-center gap-3 flex-shrink-0">
                  <span className={`text-xs px-2.5 py-1 rounded-full ${statusColor(item.status)}`}>
                    {STATUS_LABEL[item.status] ?? item.status}
                  </span>
                  {item.url && (
                    <a
                      href={item.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="text-blue-400 hover:text-blue-300 text-xs font-medium"
                    >
                      View
                    </a>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* ── Quick Links (no campaign state) ── */}
      {hasCampaign && (
        <div className="grid grid-cols-3 gap-4">
          {[
            { to: '/jobs',     label: 'Sourced Jobs',   icon: <Eye size={18} />,      color: 'text-amber-400',   bg: 'bg-amber-500/10  border-amber-500/20'  },
            { to: '/outreach', label: 'Outreach Hub',   icon: <Send size={18} />,     color: 'text-blue-400',    bg: 'bg-blue-500/10   border-blue-500/20'    },
            { to: '/profile',  label: 'My Profile',     icon: <Sparkles size={18} />, color: 'text-violet-400',  bg: 'bg-violet-500/10 border-violet-500/20' },
          ].map(({ to, label, icon, color, bg }) => (
            <Link
              key={to}
              to={to}
              className={`glass-panel p-4 flex items-center gap-3 border ${bg} hover:opacity-80 transition-opacity`}
            >
              <span className={color}>{icon}</span>
              <span className="text-sm font-medium">{label}</span>
              <ArrowRight size={14} className="text-gray-600 ml-auto" />
            </Link>
          ))}
        </div>
      )}
    </div>
  );
};

export default Dashboard;
