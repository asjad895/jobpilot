import { useState, useRef, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  UploadCloud, Loader2, MapPin, Mail, Phone, Briefcase, GraduationCap,
  Code2, FolderGit2, Award, Globe, ExternalLink, GitBranch, Link2,
  Sparkles, User, Star, Building2, CheckCircle, Clock,
} from 'lucide-react';
import { uploadResume, startWorkflow, getCandidateProfile, getCampaignStats, makeWsUrl, type CandidateProfile, type WsProgressMessage } from '../lib/api';
import { useUser } from '../context/UserContext';

// ── Skill badge ──────────────────────────────────────────────────────────────

const SkillBadge = ({ label }: { label: string }) => (
  <span className="px-3 py-1.5 bg-white/5 border border-white/10 rounded-lg text-sm text-gray-300 hover:bg-blue-500/10 hover:border-blue-400/30 hover:text-blue-300 transition-colors cursor-default">
    {label}
  </span>
);

// ── Section heading ──────────────────────────────────────────────────────────

const SectionHeading = ({ icon: Icon, label, color = 'text-blue-400' }: { icon: React.ElementType; label: string; color?: string }) => (
  <div className="flex items-center gap-2 mb-4">
    <Icon size={18} className={color} />
    <h4 className={`font-bold text-sm uppercase tracking-widest ${color}`}>{label}</h4>
  </div>
);

// ── Empty state pill ─────────────────────────────────────────────────────────

const Empty = ({ label }: { label: string }) => (
  <p className="text-sm text-gray-600 italic">{label}</p>
);

// ── Main ─────────────────────────────────────────────────────────────────────

const SENIORITY_COLORS: Record<string, string> = {
  Intern:     'bg-gray-500/20 text-gray-400 border-gray-500/30',
  Junior:     'bg-blue-500/20 text-blue-400 border-blue-500/30',
  'Mid-Level':'bg-cyan-500/20 text-cyan-400 border-cyan-500/30',
  Senior:     'bg-emerald-500/20 text-emerald-400 border-emerald-500/30',
  Staff:      'bg-violet-500/20 text-violet-400 border-violet-500/30',
  Principal:  'bg-purple-500/20 text-purple-400 border-purple-500/30',
  Lead:       'bg-indigo-500/20 text-indigo-400 border-indigo-500/30',
  Director:   'bg-amber-500/20 text-amber-400 border-amber-500/30',
  VP:         'bg-orange-500/20 text-orange-400 border-orange-500/30',
  'C-Level':  'bg-rose-500/20 text-rose-400 border-rose-500/30',
};

const Profile = () => {
  const navigate = useNavigate();
  const { candidateId, hasProfile, hasCampaign, isLoading: isUserLoading, refreshStatus } = useUser();

  const [isUploading, setIsUploading]   = useState(false);
  const [uploadStage, setUploadStage]   = useState('');
  const [profile, setProfile]           = useState<CandidateProfile | null>(null);
  const [pipelineStatus, setPipelineStatus] = useState<string>('');
  const [isLoadingProfile, setIsLoadingProfile] = useState(true);
  const [avgMatchScore, setAvgMatchScore] = useState<number | null>(null);
  const [report, setReport] = useState<string>('');
  const fileInputRef = useRef<HTMLInputElement>(null);

  // ── Load existing profile on mount (only if UserContext says profile exists) ─
  useEffect(() => {
    if (isUserLoading) return;
    if (!hasProfile) { setIsLoadingProfile(false); return; }

    Promise.all([
      getCandidateProfile(candidateId),
      getCampaignStats(candidateId).catch(() => null)
    ])
      .then(([profileRes, statsRes]) => {
        setProfile(profileRes.profile);
        setPipelineStatus(profileRes.pipeline_status);
        setReport(profileRes.market_analysis_report || '');
        if (statsRes && statsRes.avg_match_score) {
          setAvgMatchScore(Math.round(statsRes.avg_match_score));
        }
      })
      .catch(() => { /* no profile yet */ })
      .finally(() => setIsLoadingProfile(false));
  }, [candidateId, hasProfile, isUserLoading]);

  // ── Listen on WS only when a campaign is active (avoid stale-id connections) ─
  useEffect(() => {
    if (!hasCampaign && !isUploading) return;

    const ws = new WebSocket(makeWsUrl(candidateId));
    ws.onmessage = (ev) => {
      try {
        const data: WsProgressMessage = JSON.parse(ev.data);
        if (data.extracted_profile) {
          setProfile(data.extracted_profile);
          setPipelineStatus(data.status);
          refreshStatus();
        }
      } catch { /* noop */ }
    };
    return () => ws.close();
  }, [candidateId, hasCampaign, isUploading, refreshStatus]);

  // ── Upload handler ────────────────────────────────────────────────────────
  const handleFileUpload = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;

    setIsUploading(true);
    setUploadStage('Uploading resume file to server...');

    try {
      await uploadResume(file, candidateId);
      sessionStorage.setItem('resume_uploaded', '1');
      window.dispatchEvent(new Event('resume_uploaded'));

      setUploadStage('Instantiating LangGraph checkpointer...');
      await startWorkflow(candidateId);

      setUploadStage('Pipeline started! Routing to Agent Workspace...');
      await refreshStatus();
      setTimeout(() => navigate('/radar', { state: { candidateId } }), 1200);
    } catch (error) {
      alert('Upload failed: ' + (error instanceof Error ? error.message : String(error)));
      setIsUploading(false);
    }
  };

  // ── Helpers ───────────────────────────────────────────────────────────────
  const seniorityClass = profile?.seniority_level
    ? SENIORITY_COLORS[profile.seniority_level] ?? 'bg-gray-500/20 text-gray-400 border-gray-500/30'
    : '';

  const initials = profile?.name
    ? profile.name.split(' ').map(p => p[0]).join('').slice(0, 2).toUpperCase()
    : '?';

  return (
    <div className="p-8 max-w-6xl mx-auto space-y-8 animate-in fade-in duration-500 relative">

      {/* ── Upload overlay ─────────────────────────────────────────────── */}
      {isUploading && (
        <div className="fixed inset-0 bg-[#0B0F19]/80 backdrop-blur-md z-50 flex items-center justify-center animate-in fade-in duration-300">
          <div className="glass-panel p-8 max-w-md w-full mx-4 flex flex-col items-center text-center space-y-6 shadow-[0_0_50px_rgba(56,189,248,0.2)] border border-blue-500/20">
            <div className="w-16 h-16 rounded-full bg-gradient-to-tr from-blue-500 to-emerald-400 flex items-center justify-center shadow-[0_0_20px_rgba(56,189,248,0.4)] animate-pulse">
              <Loader2 className="text-white animate-spin" size={32} />
            </div>
            <div>
              <h3 className="text-xl font-bold text-white mb-2">Analyzing Resume</h3>
              <p className="text-sm text-gray-400 font-mono tracking-wide">{uploadStage}</p>
            </div>
            <div className="w-full bg-white/5 h-1.5 rounded-full overflow-hidden">
              <div
                className="bg-gradient-to-r from-blue-500 to-emerald-400 h-full rounded-full transition-all duration-500"
                style={{
                  width: uploadStage.includes('Uploading')     ? '25%'  :
                         uploadStage.includes('checkpointer')  ? '55%'  :
                         uploadStage.includes('Launching')     ? '85%'  : '100%',
                }}
              />
            </div>
          </div>
        </div>
      )}

      {/* ── Page header ────────────────────────────────────────────────── */}
      <div className="flex justify-between items-end">
        <div>
          <h2 className="text-3xl font-bold mb-2">My Profile</h2>
          <p className="text-gray-400">AI-extracted from your resume. Upload a new version anytime.</p>
          {profile && (
            <p className="text-xs text-blue-300/80 mt-2 max-w-lg leading-relaxed">
              The contact email below is used for <strong className="text-blue-200">outreach drafts &amp; replies</strong> and never affects your login email.
            </p>
          )}
        </div>
        <div className="flex items-center gap-3">
          {pipelineStatus && (
            <div className="flex items-center gap-2 text-xs text-gray-500 glass-panel px-3 py-1.5">
              <CheckCircle size={12} className="text-emerald-400" />
              Pipeline: {pipelineStatus}
            </div>
          )}
          <input
            type="file"
            ref={fileInputRef}
            onChange={handleFileUpload}
            accept="application/pdf"
            className="hidden"
          />
          {profile && (
            <button
              onClick={() => fileInputRef.current?.click()}
              disabled={isUploading}
              className="flex items-center gap-2 bg-gradient-to-r from-blue-500 to-emerald-400 text-white px-6 py-2.5 rounded-xl font-medium hover:opacity-90 transition-opacity shadow-[0_0_15px_rgba(56,189,248,0.4)] disabled:opacity-50"
            >
              {isUploading ? <Loader2 size={20} className="animate-spin" /> : <UploadCloud size={20} />}
              {isUploading ? 'Uploading...' : 'Upload New Version'}
            </button>
          )}
        </div>
      </div>

      {/* ── Loading ─────────────────────────────────────────────────────── */}
      {isLoadingProfile && (
        <div className="flex items-center justify-center py-24">
          <Loader2 size={36} className="text-blue-400 animate-spin" />
        </div>
      )}

      {/* ── No profile yet ──────────────────────────────────────────────── */}
      {!isLoadingProfile && !profile && (
        <div className="glass-panel p-12 flex flex-col items-center text-center gap-4">
          <div className="w-20 h-20 rounded-full bg-blue-500/10 flex items-center justify-center">
            <User size={40} className="text-blue-400" />
          </div>
          <h3 className="text-xl font-bold text-white">No Profile Yet</h3>
          <p className="text-gray-400 max-w-sm">
            Upload your PDF resume to extract your skills, experience, projects, and social links automatically.
          </p>
          <button
            onClick={() => fileInputRef.current?.click()}
            disabled={isUploading}
            className="flex items-center gap-2 mt-2 px-6 py-3 bg-gradient-to-r from-blue-500 to-emerald-400 text-white hover:opacity-90 rounded-xl font-medium transition-opacity shadow-[0_0_15px_rgba(56,189,248,0.35)] disabled:opacity-50"
          >
            {isUploading ? <Loader2 size={18} className="animate-spin" /> : <UploadCloud size={18} />}
            {isUploading ? 'Uploading...' : 'Upload Resume'}
          </button>
        </div>
      )}

      {/* ── Full profile ─────────────────────────────────────────────────── */}
      {!isLoadingProfile && profile && (
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">

          {/* Left column */}
          <div className="space-y-6">

            {/* Hero card */}
            <div className="glass-panel p-6 flex flex-col items-center text-center gap-3">
              <div className="w-20 h-20 rounded-full bg-gradient-to-br from-blue-500 to-emerald-400 flex items-center justify-center text-2xl font-bold text-white shadow-[0_0_20px_rgba(56,189,248,0.3)]">
                {initials}
              </div>
              <div>
                <h3 className="text-xl font-bold text-white">{profile.name}</h3>
                {profile.target_roles?.[0] && (
                  <p className="text-sm text-blue-400 mt-0.5">{profile.target_roles[0]}</p>
                )}
              </div>
              {profile.seniority_level && (
                <span className={`text-xs font-bold px-3 py-1 rounded-full border ${seniorityClass}`}>
                  {profile.seniority_level}
                </span>
              )}
              {profile.total_years_experience != null && (
                <div className="flex items-center gap-1.5 text-sm text-gray-400">
                  <Briefcase size={14} />
                  {profile.total_years_experience}+ years experience
                </div>
              )}
            </div>

            {/* Contact */}
            <div className="glass-panel p-6 space-y-3">
              <SectionHeading icon={Mail} label="Contact" />
              {profile.email && (
                <div className="flex items-center gap-2 text-sm text-gray-300 truncate">
                  <Mail size={14} className="text-blue-400 flex-shrink-0" />
                  <span className="truncate">{profile.email}</span>
                </div>
              )}
              {profile.phone && (
                <div className="flex items-center gap-2 text-sm text-gray-300">
                  <Phone size={14} className="text-blue-400 flex-shrink-0" />
                  {profile.phone}
                </div>
              )}
              {profile.location && (
                <div className="flex items-center gap-2 text-sm text-gray-300">
                  <MapPin size={14} className="text-blue-400 flex-shrink-0" />
                  {profile.location}
                </div>
              )}
              {!profile.email && !profile.phone && !profile.location && <Empty label="No contact info extracted" />}
            </div>

            {/* Social links */}
            <div className="glass-panel p-6 space-y-3">
              <SectionHeading icon={Globe} label="Online Presence" color="text-violet-400" />
              {profile.linkedin_url && (
                <a href={profile.linkedin_url} target="_blank" rel="noopener noreferrer"
                  className="flex items-center gap-2 text-sm text-blue-400 hover:text-blue-300 transition-colors">
                  <Link2 size={16} className="flex-shrink-0" />
                  <span className="truncate">LinkedIn</span>
                  <ExternalLink size={12} className="ml-auto flex-shrink-0" />
                </a>
              )}
              {profile.github_url && (
                <a href={profile.github_url} target="_blank" rel="noopener noreferrer"
                  className="flex items-center gap-2 text-sm text-gray-300 hover:text-white transition-colors">
                  <GitBranch size={16} className="flex-shrink-0" />
                  <span className="truncate">GitHub</span>
                  <ExternalLink size={12} className="ml-auto flex-shrink-0" />
                </a>
              )}
              {profile.portfolio_url && (
                <a href={profile.portfolio_url} target="_blank" rel="noopener noreferrer"
                  className="flex items-center gap-2 text-sm text-emerald-400 hover:text-emerald-300 transition-colors">
                  <Globe size={16} className="flex-shrink-0" />
                  <span className="truncate">Portfolio</span>
                  <ExternalLink size={12} className="ml-auto flex-shrink-0" />
                </a>
              )}
              {!profile.linkedin_url && !profile.github_url && !profile.portfolio_url && (
                <Empty label="No social links found in resume" />
              )}
            </div>

            {/* Languages */}
            {profile.languages?.length > 0 && (
              <div className="glass-panel p-6">
                <SectionHeading icon={Globe} label="Languages" color="text-amber-400" />
                <div className="space-y-1.5">
                  {profile.languages.map(lang => (
                    <div key={lang} className="text-sm text-gray-300 flex items-center gap-2">
                      <div className="w-1.5 h-1.5 rounded-full bg-amber-400" />
                      {lang}
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Certifications */}
            {profile.certifications?.length > 0 && (
              <div className="glass-panel p-6">
                <SectionHeading icon={Award} label="Certifications" color="text-amber-400" />
                <div className="space-y-3">
                  {profile.certifications.map((cert, i) => (
                    <div key={i} className="text-sm">
                      <p className="font-medium text-white">{cert.name}</p>
                      <p className="text-gray-500">
                        {cert.issuer}{cert.issuer && cert.year ? ' · ' : ''}{cert.year}
                      </p>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>

          {/* Right column (2/3) */}
          <div className="lg:col-span-2 space-y-6">

            {/* Market Alignment Widget */}
            {avgMatchScore !== null && (
              <div className="glass-panel p-6 bg-gradient-to-br from-blue-900/10 to-emerald-900/10 border border-blue-500/10 flex items-center justify-between gap-6 animate-in fade-in duration-300">
                <div className="flex-1">
                  <h4 className="font-bold text-sm uppercase tracking-widest text-blue-400 mb-2 flex items-center gap-2">
                    <Sparkles size={16} /> Market Alignment Score
                  </h4>
                  <p className="text-gray-300 text-sm leading-relaxed">
                    Based on your AI-scored matches, your profile has a solid alignment with current job postings. 
                    {report && " You can view your comprehensive gap analysis in the Sourced Opportunities tab."}
                  </p>
                </div>
                <div className="flex flex-col items-center gap-1 shrink-0">
                  <div className="relative w-20 h-20 flex items-center justify-center">
                    <svg className="w-full h-full transform -rotate-90">
                      <circle cx="40" cy="40" r="34" className="stroke-white/5 fill-transparent" strokeWidth="6" />
                      <circle cx="40" cy="40" r="34" className="stroke-emerald-400 fill-transparent" strokeWidth="6"
                        strokeDasharray={2 * Math.PI * 34}
                        strokeDashoffset={2 * Math.PI * 34 * (1 - avgMatchScore / 100)}
                      />
                    </svg>
                    <span className="absolute text-lg font-bold text-white">{avgMatchScore}%</span>
                  </div>
                  <span className="text-[10px] text-gray-500 font-mono">Alignment</span>
                </div>
              </div>
            )}

            {/* AI Summary */}
            {profile.summary && (
              <div className="glass-panel p-6">
                <SectionHeading icon={Sparkles} label="AI Career Summary" color="text-emerald-400" />
                <p className="text-gray-300 leading-relaxed text-sm">{profile.summary}</p>
                {profile.industries?.length > 0 && (
                  <div className="flex flex-wrap gap-2 mt-4">
                    {profile.industries.map(ind => (
                      <span key={ind} className="text-xs px-2.5 py-1 bg-emerald-500/10 border border-emerald-500/20 rounded-full text-emerald-400">
                        {ind}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            )}

            {/* Target roles */}
            {profile.target_roles?.length > 0 && (
              <div className="glass-panel p-6">
                <SectionHeading icon={Star} label="Best Fit Roles" color="text-amber-400" />
                <div className="flex flex-wrap gap-2">
                  {profile.target_roles.map(role => (
                    <span key={role} className="text-sm px-3 py-1.5 bg-amber-500/10 border border-amber-500/20 rounded-lg text-amber-300">
                      {role}
                    </span>
                  ))}
                </div>
              </div>
            )}

            {/* Skills */}
            <div className="glass-panel p-6">
              <SectionHeading icon={Code2} label="Skills" color="text-blue-400" />
              {profile.skills?.length > 0
                ? <div className="flex flex-wrap gap-2">{profile.skills.map(s => <SkillBadge key={s} label={s} />)}</div>
                : <Empty label="No skills extracted yet" />
              }
            </div>

            {/* Experience */}
            <div className="glass-panel p-6">
              <SectionHeading icon={Briefcase} label="Work Experience" color="text-blue-400" />
              {profile.experience?.length > 0 ? (
                <div className="space-y-6">
                  {profile.experience.map((exp, i) => (
                    <div key={i} className="relative pl-6 border-l border-white/10 last:border-transparent">
                      <div className="absolute -left-1.5 top-1 w-3 h-3 rounded-full bg-blue-400 ring-4 ring-[#0B0F19]" />
                      <div className="flex items-start justify-between gap-4 mb-1">
                        <div>
                          <p className="font-bold text-white">{exp.role}</p>
                          <div className="flex items-center gap-1.5 text-sm text-gray-400">
                            <Building2 size={13} />
                            {exp.company}
                          </div>
                        </div>
                        <div className="flex items-center gap-1 text-xs text-gray-500 flex-shrink-0">
                          <Clock size={12} />
                          {exp.duration}
                        </div>
                      </div>
                      {exp.responsibilities?.length > 0 && (
                        <ul className="mt-2 space-y-1">
                          {exp.responsibilities.map((r, j) => (
                            <li key={j} className="text-sm text-gray-400 flex gap-2">
                              <span className="text-blue-400 flex-shrink-0 mt-1">›</span>
                              {r}
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>
                  ))}
                </div>
              ) : <Empty label="No work experience extracted" />}
            </div>

            {/* Projects */}
            {profile.projects?.length > 0 && (
              <div className="glass-panel p-6">
                <SectionHeading icon={FolderGit2} label="Projects" color="text-violet-400" />
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                  {profile.projects.map((proj, i) => (
                    <div key={i} className="bg-white/3 border border-white/8 rounded-xl p-4 hover:border-violet-500/20 transition-colors group">
                      <div className="flex items-start justify-between mb-2">
                        <p className="font-bold text-white text-sm">{proj.name}</p>
                        {proj.url && (
                          <a href={proj.url} target="_blank" rel="noopener noreferrer"
                            className="text-violet-400 hover:text-violet-300 flex-shrink-0 ml-2">
                            <ExternalLink size={14} />
                          </a>
                        )}
                      </div>
                      <p className="text-xs text-gray-400 leading-relaxed mb-3">{proj.description}</p>
                      {proj.tech_stack?.length > 0 && (
                        <div className="flex flex-wrap gap-1">
                          {proj.tech_stack.map(t => (
                            <span key={t} className="text-xs px-2 py-0.5 bg-violet-500/10 border border-violet-500/20 rounded text-violet-300">
                              {t}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Education */}
            <div className="glass-panel p-6">
              <SectionHeading icon={GraduationCap} label="Education" color="text-emerald-400" />
              {profile.education?.length > 0 ? (
                <div className="space-y-4">
                  {profile.education.map((edu, i) => (
                    <div key={i} className="flex items-start gap-4">
                      <div className="w-10 h-10 rounded-xl bg-emerald-500/10 border border-emerald-500/20 flex items-center justify-center flex-shrink-0">
                        <GraduationCap size={18} className="text-emerald-400" />
                      </div>
                      <div>
                        <p className="font-bold text-white text-sm">{edu.degree}</p>
                        <p className="text-gray-400 text-sm">{edu.institution}</p>
                        <div className="flex items-center gap-3 mt-0.5 text-xs text-gray-500">
                          <span>{edu.year}</span>
                          {edu.gpa && <span>GPA: {edu.gpa}</span>}
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              ) : <Empty label="No education info extracted" />}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

export default Profile;
