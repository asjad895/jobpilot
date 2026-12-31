import { useState, useEffect, useRef } from 'react';
import { useLocation } from 'react-router-dom';
import { Terminal, Activity, CheckCircle2, Loader2, AlertCircle, Play, Send, Square, Paperclip, Plus, Mic, MicOff, Search, PanelLeft } from 'lucide-react';
import ReportMarkdown from '../components/ReportMarkdown';
import EmailDraftCard, { type EmailDraftCardData } from '../components/EmailDraftCard';
import { startDemoWorkflow, submitFeedback, sendChatMessage, getChatMessages, cancelWorkflowRun, uploadJobInput, listSessions, makeWsUrl, getCandidateProfile, getStoredAuthUser, type PolicyDecision, type SessionSummary, type CitationItem } from '../lib/api';
import { useUser } from '../context/UserContext';

type LogLevel = 'info' | 'success' | 'warning' | 'error';

interface LogEntry {
  id: string;
  timestamp: string;
  message: string;
  level: LogLevel;
  kind?: 'step' | 'thinking';
}

const AgentWorkspace = () => {
  const location = useLocation();
  const { candidateId: sessionId, userEmail, refreshStatus, switchCampaign } = useUser();
  const [candidateId, setCandidateId] = useState<string>(sessionId);
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [sessionQuery, setSessionQuery] = useState('');
  const [showSidebar, setShowSidebar] = useState(true);

  const activeSession = sessions.find((s) => s.candidate_id === candidateId);
  const activeTitle =
    (activeSession?.title || activeSession?.prompt || '').trim() ||
    (candidateId ? `Session ${candidateId.slice(0, 8)}` : 'New Research Session');

  const formatRelativeTime = (iso: string | null) => {
    if (!iso) return '';
    const diffMs = Date.now() - new Date(iso).getTime();
    const mins = Math.floor(diffMs / 60000);
    if (mins < 60) return `${Math.max(1, mins)}m`;
    const hrs = Math.floor(mins / 60);
    if (hrs < 24) return `${hrs}h`;
    const days = Math.floor(hrs / 24);
    if (days < 30) return `${days}d`;
    return `${Math.floor(days / 30)}mo`;
  };

  useEffect(() => {
    const email = userEmail || getStoredAuthUser()?.email;
    if (!email) return;
    listSessions(email)
      .then((res) => setSessions(res.sessions ?? []))
      .catch(() => { });
  }, [userEmail, candidateId]);

  const filteredSessions = sessions.filter((s) => {
    const q = sessionQuery.trim().toLowerCase();
    if (!q) return true;
    return (
      (s.prompt || '').toLowerCase().includes(q) ||
      s.candidate_id.toLowerCase().includes(q) ||
      (s.status || '').toLowerCase().includes(q)
    );
  });

  // Keep local candidateId in sync with UserContext and load persisted messages safely (no stale overwrite)
  useEffect(() => {
    let cancelled = false;
    pollGenRef.current += 1; // cancel any stale polling loop from previous session
    setCandidateId(sessionId);
    setChatMessages([]);
    setLogs([]);
    if (!sessionId) return;
    getChatMessages(sessionId)
      .then((res) => {
        if (cancelled) return;
        const loaded = (res.messages ?? []).map((m) => ({
          id: m.id,
          role: m.role,
          content: m.content,
          agentName: m.role === 'agent' ? 'JobPilot' : undefined,
        }));
        setChatMessages(loaded);
      })
      .catch(() => { });
    return () => {
      cancelled = true;
    };
  }, [sessionId]);

  const [logs, setLogs] = useState<LogEntry[]>([]);
  // Start telemetry when redirected from Dashboard (#autoStart) or Profile upload (state)
  const fromPipelineStart =
    window.location.hash === '#autoStart' ||
    Boolean((location.state as { candidateId?: string } | null)?.candidateId);
  const [isProcessing, setIsProcessing] = useState<boolean>(fromPipelineStart);
  const [needsHumanInput, setNeedsHumanInput] = useState(false);
  const [feedbackInput, setFeedbackInput] = useState('');
  const [isSubmittingFeedback, setIsSubmittingFeedback] = useState(false);
  const [chatMode, setChatMode] = useState<'validation' | 'refine' | 'plan_approval' | null>(null);
  const [chatMessages, setChatMessages] = useState<{ id: string; role: 'agent' | 'user' | 'system'; content: string; agentName?: string; imageUrl?: string; card?: EmailDraftCardData | null }[]>([]);
  const [, setPolicyAudit] = useState<PolicyDecision[]>([]);
  const [reportCitations, setReportCitations] = useState<CitationItem[]>([]);
  const [isIngestingMedia, setIsIngestingMedia] = useState(false);
  const [isListening, setIsListening] = useState(false);
  const [isDragging, setIsDragging] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const pollGenRef = useRef(0);
  const scrollRef = useRef<HTMLDivElement>(null);
  const chatScrollRef = useRef<HTMLDivElement>(null);

  const toggleVoiceInput = () => {
    const win = window as unknown as {
      SpeechRecognition?: new () => {
        lang: string;
        interimResults: boolean;
        onresult: ((ev: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null;
        onerror: (() => void) | null;
        onend: (() => void) | null;
        start: () => void;
      };
      webkitSpeechRecognition?: new () => {
        lang: string;
        interimResults: boolean;
        onresult: ((ev: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null;
        onerror: (() => void) | null;
        onend: (() => void) | null;
        start: () => void;
      };
    };
    const Rec = win.SpeechRecognition || win.webkitSpeechRecognition;
    if (!Rec) {
      setChatMessages(prev => [...prev, { id: Math.random().toString(), role: 'agent', content: 'Voice input is not supported in this browser.' }]);
      return;
    }
    const rec = new Rec();
    rec.lang = 'en-US';
    rec.interimResults = false;
    setIsListening(true);
    rec.onresult = (ev) => {
      const transcript = ev.results?.[0]?.[0]?.transcript ?? '';
      if (transcript) {
        setFeedbackInput(prev => (prev ? `${prev} ${transcript}` : transcript));
      }
    };
    rec.onerror = () => setIsListening(false);
    rec.onend = () => setIsListening(false);
    rec.start();
  };

  const handleNewSession = () => {
    try { sessionStorage.setItem('user_started_new_session', '1'); } catch { /* ignore */ }
    const newId = crypto.randomUUID();
    setChatMessages([]);
    setLogs([]);
    setPolicyAudit([]);
    setNeedsHumanInput(false);
    setChatMode(null);
    setIsProcessing(false);
    void switchCampaign(newId);
  };

  const handleMultimodalIngest = async (payload: { file?: File; urlOrText?: string }) => {
    setIsIngestingMedia(true);
    const label = payload.file ? `Attached: ${payload.file.name}` : `URL: ${payload.urlOrText}`;
    const previewUrl =
      payload.file && payload.file.type.startsWith('image/')
        ? URL.createObjectURL(payload.file)
        : undefined;
    setChatMessages(prev => [...prev, { id: Math.random().toString(), role: 'user', content: label, imageUrl: previewUrl }]);
    try {
      const res = await uploadJobInput(payload);
      const first = (res.items?.[0] ?? {}) as Record<string, unknown>;
      const title = String(first.title || 'Parsed job input');
      const company = String(first.company || '');
      const summary = company ? `${title} @ ${company}` : title;
      setChatMessages(prev => [
        ...prev,
        {
          id: Math.random().toString(),
          role: 'agent',
          content: `Ingested (${res.kind}): ${summary}\nYou can now ask me to prioritize or search similar roles.`,
        },
      ]);
      setLogs(prev => [
        ...prev,
        { id: Math.random().toString(), timestamp: new Date().toLocaleTimeString(), message: `Multimodal input ingested (${res.kind}): ${summary}`, level: 'success' },
      ]);
    } catch (e) {
      setChatMessages(prev => [
        ...prev,
        { id: Math.random().toString(), role: 'agent', content: `Failed to ingest input: ${e instanceof Error ? e.message : String(e)}` },
      ]);
    } finally {
      setIsIngestingMedia(false);
      if (fileInputRef.current) fileInputRef.current.value = '';
    }
  };

  // Clear the #autoStart hash so a page refresh doesn't re-trigger processing state
  useEffect(() => {
    if (window.location.hash === '#autoStart') {
      window.history.replaceState(null, '', window.location.pathname);
    }
  }, []);

  useEffect(() => {
    if (scrollRef.current) scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
  }, [logs, needsHumanInput]);

  useEffect(() => {
    if (chatScrollRef.current) chatScrollRef.current.scrollTop = chatScrollRef.current.scrollHeight;
  }, [chatMessages, needsHumanInput]);

  // Fetch initial state ONLY for existing saved sessions (prevents 404 spam on brand-new chats)
  useEffect(() => {
    if (!candidateId || isProcessing || fromPipelineStart) return;
    if (!sessions.some((s) => s.candidate_id === candidateId)) return;

    getCandidateProfile(candidateId)
      .then(profile => {
        if (Array.isArray(profile.policy_audit)) {
          setPolicyAudit(profile.policy_audit);
        }
        if (Array.isArray(profile.citations)) {
          setReportCitations(profile.citations);
        }
        if (profile.pipeline_status === 'COMPLETED') {
          setChatMode('refine');
          setNeedsHumanInput(true);
          setChatMessages(prev => prev.length ? prev : [{
            id: 'initial-refine',
            role: 'agent',
            content: 'Search complete. Not happy with the matches? Tell me how to refine — role level, location, remote, industry, or boards to focus on.',
          }]);
        } else if (profile.pipeline_status === 'FAILED_VALIDATION') {
          setChatMode('validation');
          setNeedsHumanInput(true);
          setChatMessages(prev => prev.length ? prev : [{
            id: 'initial-val',
            role: 'agent',
            content: 'Your resume is missing an email address. Please paste it here to continue.',
          }]);
        } else if (profile.pipeline_status === 'AWAITING_PLAN_APPROVAL') {
          setChatMode('plan_approval');
          setNeedsHumanInput(true);
          const outline =
            profile.search_plan?.user_friendly_outline ||
            'I have generated a search plan. Please approve it or suggest refinements.';
          setChatMessages(prev => prev.length ? prev : [{
            id: 'initial-plan',
            role: 'agent',
            content: `I've prepared a search plan:\n\n"${outline}"\n\nTo begin searching, click 'Approve Search Plan' (or type feedback below to refine it).`,
          }]);
        }
      })
      .catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [candidateId, fromPipelineStart]);

  const startManualPipeline = async () => {
    setLogs([]);
    setIsProcessing(true);
    setNeedsHumanInput(false);

    setLogs([{
      id: Math.random().toString(),
      timestamp: new Date().toLocaleTimeString(),
      message: 'Calling demo pipeline start endpoint...',
      level: 'info',
    }]);

    try {
      const data = await startDemoWorkflow();
      setCandidateId(data.candidate_id);
      setLogs(prev => [...prev, {
        id: Math.random().toString(),
        timestamp: new Date().toLocaleTimeString(),
        message: `Pipeline triggered for ${data.candidate_id}. Connecting to telemetry...`,
        level: 'success',
      }]);
    } catch (error: unknown) {
      const msg = error instanceof Error ? error.message : String(error);
      const isDisabled = msg.includes('503') || msg.toLowerCase().includes('disabled');
      setLogs(prev => [...prev, {
        id: Math.random().toString(),
        timestamp: new Date().toLocaleTimeString(),
        message: isDisabled
          ? 'Demo endpoint is disabled. Upload a resume via My Profile to start a real pipeline.'
          : `Error: ${msg}`,
        level: 'error',
      }]);
      setIsProcessing(false);
    }
  };

  const handleFeedbackSubmit = async () => {
    if (!feedbackInput.trim() || isSubmittingFeedback) return;

    const userInput = feedbackInput;
    setFeedbackInput('');
    setIsSubmittingFeedback(true);

    const closeChatPane = () => {
      setNeedsHumanInput(false);
      setChatMode(null);
      setChatMessages([]);
      setIsSubmittingFeedback(false);
    };

    const pollRefineComplete = async () => {
      const myGen = pollGenRef.current;
      const myId = candidateId;
      const deadline = Date.now() + 10 * 60 * 1000;
      while (Date.now() < deadline && pollGenRef.current === myGen) {
        await new Promise(r => setTimeout(r, 3000));
        if (pollGenRef.current !== myGen) return;
        try {
          const profile = await getCandidateProfile(myId);
          const st = profile.pipeline_status;
          if (st === 'COMPLETED' || st === 'SCORING_FAILED') {
            setIsProcessing(false);
            refreshStatus();
            setLogs(prev => [...prev, {
              id: Math.random().toString(),
              timestamp: new Date().toLocaleTimeString(),
              message: st === 'COMPLETED'
                ? 'Refine search complete. Check Sourced Opportunities for new matches.'
                : `Refine search failed: ${st}`,
              level: st === 'COMPLETED' ? 'success' : 'error',
            }]);
            if (st === 'COMPLETED') {
              setChatMode('refine');
              setNeedsHumanInput(true);
              setChatMessages([{
                id: Math.random().toString(),
                role: 'agent',
                content: 'Search updated. Open Sourced Opportunities to review new matches, or tell me how to refine further.',
              }]);
            }
            return;
          }
        } catch { /* retry */ }
      }
      setIsProcessing(false);
      setLogs(prev => [...prev, {
        id: Math.random().toString(),
        timestamp: new Date().toLocaleTimeString(),
        message: 'Refine search timed out waiting for worker.',
        level: 'warning',
      }]);
    };

    if (!candidateId) { setIsSubmittingFeedback(false); return; }

    setChatMessages(prev => [...prev, { id: Math.random().toString(), role: 'user', content: userInput }]);

    try {
      if (chatMode === 'validation') {
        await submitFeedback({ candidate_id: candidateId, corrected_email: userInput });
        closeChatPane();
        setIsProcessing(true);
        setLogs(prev => [...prev, {
          id: Math.random().toString(),
          timestamp: new Date().toLocaleTimeString(),
          message: 'Email correction submitted. Resuming pipeline...',
          level: 'success',
        }]);
        return;
      }

      if (chatMode === 'plan_approval') {
        await submitFeedback({ candidate_id: candidateId, feedback: userInput });
        closeChatPane();
        setIsProcessing(true);
        setLogs(prev => [...prev, {
          id: Math.random().toString(),
          timestamp: new Date().toLocaleTimeString(),
          message: 'Plan refinement submitted. Resuming pipeline to regenerate plan...',
          level: 'success',
        }]);
        return;
      }

      const chatRes = await sendChatMessage(candidateId, userInput);
      setChatMessages(prev => [
        ...prev,
        {
          id: Math.random().toString(),
          role: 'agent',
          content: chatRes.reply,
          agentName: chatRes.agent_name,
          card: (chatRes.card?.type === 'email_draft' ? (chatRes.card as unknown as EmailDraftCardData) : null),
        },
      ]);
      if (chatRes.action === 'start_research') {
        setIsProcessing(true);
        setLogs(prev => [...prev, {
          id: Math.random().toString(),
          timestamp: new Date().toLocaleTimeString(),
          message: 'Research started. Worker running strategy + scoring...',
          level: 'success',
        }]);
        void pollRefineComplete();
      }
      setIsSubmittingFeedback(false);
    } catch (err) {
      console.error(err);
      setIsSubmittingFeedback(false); // re-enable on real API error so user can retry
    }
  };

  const handleApprovePlan = async () => {
    if (isSubmittingFeedback) return;
    setIsSubmittingFeedback(true);
    try {
      await submitFeedback({ candidate_id: candidateId, feedback: "" });
      setNeedsHumanInput(false);
      setChatMode(null);
      setChatMessages([]);
      setIsSubmittingFeedback(false);
      setIsProcessing(true);
      setLogs(prev => [...prev, {
        id: Math.random().toString(),
        timestamp: new Date().toLocaleTimeString(),
        message: 'Plan approved! Initiating parallel scrapers...',
        level: 'success',
      }]);
    } catch (err) {
      console.error(err);
      setIsSubmittingFeedback(false);
    }
  };

  const handleCancelRun = async () => {
    if (!candidateId) return;
    try {
      await cancelWorkflowRun(candidateId);
      setLogs(prev => [...prev, {
        id: Math.random().toString(),
        timestamp: new Date().toLocaleTimeString(),
        message: 'Cancellation requested. Stopping after the current wave...',
        level: 'warning',
      }]);
    } catch (err) {
      console.error(err);
      setLogs(prev => [...prev, {
        id: Math.random().toString(),
        timestamp: new Date().toLocaleTimeString(),
        message: 'Failed to send cancel request.',
        level: 'error',
      }]);
    }
  };

  // WebSocket progress stream
  useEffect(() => {
    if (!isProcessing || !candidateId) return;

    const ws = new WebSocket(makeWsUrl(candidateId));

    ws.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data);

        // Handle Redis Pub/Sub Telemetry events (AgentTelemetryPayload)
        if (data.event_type) {
          const type = data.event_type;
          const node = data.node_name || 'AGENT';
          const msg = data.payload?.message || '';
          const extraData = data.payload?.data || {};
          const timestamp = new Date(data.timestamp || Date.now()).toLocaleTimeString();

          if (type === 'thinking') {
            setLogs(prev => [...prev, {
              id: data.event_id || Math.random().toString(),
              timestamp,
              message: msg,
              level: 'info',
              kind: 'thinking',
            }]);
          } else if (type === 'log') {
            setLogs(prev => [...prev, {
              id: data.event_id || Math.random().toString(),
              timestamp,
              message: `[${node}] ${msg}`,
              level: 'info',
            }]);
          } else if (type === 'node_status') {
            const level: LogLevel = extraData.status === 'started' ? 'info' : 'success';
            setLogs(prev => [...prev, {
              id: data.event_id || Math.random().toString(),
              timestamp,
              message: `[${node}] ${msg} (${extraData.status || ''})`,
              level,
            }]);

            // Immediately transition to Plan Approval UI when planner pauses on interrupt()
            if (extraData.status === 'awaiting_approval' || (node === 'DEEP_RESEARCH_PLANNER' && extraData.status === 'ended')) {
              const planObj = extraData.search_plan;
              const openApproval = (outline: string) => {
                setIsProcessing(false);
                setChatMode('plan_approval');
                setNeedsHumanInput(true);
                setChatMessages(prev => {
                  const filtered = prev.filter(m => m.id !== 'streaming-plan');
                  if (filtered.some(m => m.id === 'plan-ready')) return filtered;
                  return [...filtered, {
                    id: 'plan-ready',
                    role: 'agent',
                    content: `I've prepared a search plan:\n\n"${outline}"\n\nClick 'Approve Search Plan' to begin searching (or type feedback below to refine it).`,
                  }];
                });
              };

              if (planObj?.user_friendly_outline) {
                openApproval(planObj.user_friendly_outline);
              } else {
                getCandidateProfile(candidateId)
                  .then((profile) => {
                    if (profile.pipeline_status === 'AWAITING_PLAN_APPROVAL' || profile.search_plan) {
                      openApproval(
                        profile.search_plan?.user_friendly_outline ||
                        'I have generated a search plan. Please approve it or suggest refinements.'
                      );
                    }
                  })
                  .catch(() => { });
              }
            }
          } else if (type === 'tool_call') {
            setLogs(prev => [...prev, {
              id: data.event_id || Math.random().toString(),
              timestamp,
              message: `[${node}] Calling tool: ${msg}`,
              level: 'warning',
            }]);
          } else if (type === 'token_delta') {
            const chunk = extraData.chunk || '';
            if (node === 'DEEP_RESEARCH_REPORTER') {
              setChatMessages(prev => {
                const copy = [...prev];
                const last = copy[copy.length - 1];
                if (last && last.id === 'streaming-report') {
                  return [
                    ...copy.slice(0, -1),
                    { ...last, content: last.content + chunk }
                  ];
                } else {
                  return [...copy, {
                    id: 'streaming-report',
                    role: 'agent',
                    content: chunk,
                  }];
                }
              });
            }
          }
          return;
        }

        // Handle standard workflow progress status updates
        if (!data.status) return;

        let level: LogLevel = 'info';
        if (data.status === 'COMPLETED' || data.status === 'EXTRACTED' || data.status === 'JOBS_RETRIEVED') level = 'success';
        if (data.status.includes('FAILED') || data.status === 'RUN_CANCELLED' || data.status === 'BUDGET_EXCEEDED') level = 'error';
        if (data.status === 'EXIT' || data.status === 'OUTREACH_APPROVED') level = 'warning';
        if (data.status === 'RUN_CANCELLED' || data.status === 'BUDGET_EXCEEDED') setIsProcessing(false);

        const newLogs: LogEntry[] = [{
          id: Math.random().toString(),
          timestamp: new Date().toLocaleTimeString(),
          message: `Agent updated status: ${data.status}`,
          level,
        }];

        if (data.error) {
          newLogs.push({
            id: Math.random().toString(),
            timestamp: new Date().toLocaleTimeString(),
            message: `ERROR DETAILS: ${data.error}`,
            level: 'error',
          });
        }

        setLogs(prev => [...prev, ...newLogs]);

        // Refresh global user status when profile is ready
        if (data.status === 'VALIDATED' || data.status === 'COMPLETED') {
          refreshStatus();
        }

        if (data.status === 'FAILED_VALIDATION') {
          setIsProcessing(false);
          setChatMode('validation');
          setNeedsHumanInput(true);
          setChatMessages(prev => [...prev, {
            id: Math.random().toString(),
            role: 'agent',
            content: data.error || 'Your resume is missing an email address. Please paste it here to continue.',
          }]);
        } else if (data.status === 'AWAITING_PLAN_APPROVAL') {
          setIsProcessing(false);
          setChatMode('plan_approval');
          setNeedsHumanInput(true);
          const outline = data.search_plan?.user_friendly_outline || "Review the generated search strategy...";

          setChatMessages(prev => {
            // Remove the temporary streaming-plan message if present
            const filtered = prev.filter(m => m.id !== 'streaming-plan');
            return [...filtered, {
              id: Math.random().toString(),
              role: 'agent',
              content: `I've prepared a search plan:\n\n"${outline}"\n\nTo begin searching, click 'Approve Search Plan' (or type feedback in the box below to refine it).`,
            }];
          });

          setLogs(prev => [...prev, {
            id: Math.random().toString(),
            timestamp: new Date().toLocaleTimeString(),
            message: `Search plan ready for approval: ${outline.slice(0, 140)}${outline.length > 140 ? '…' : ''}`,
            level: 'success',
          }]);
        } else if (data.status === 'COMPLETED') {
          setIsProcessing(false);
          setChatMode('refine');
          setNeedsHumanInput(true);
          setChatMessages([{
            id: Math.random().toString(),
            role: 'agent',
            content: 'Initial search complete. Not happy with the matches? Tell me how to refine — role level, location, remote, industry, or boards to focus on.',
          }]);
        } else if (data.status.includes('FAILED')) {
          setIsProcessing(false);
        }
      } catch (e) {
        console.error('Error parsing WS message', e);
      }
    };

    ws.onclose = () => console.log('WebSocket closed.');

    return () => ws.close();
  }, [isProcessing, candidateId]);

  const getLogIcon = (level: LogLevel) => {
    switch (level) {
      case 'info': return <Activity size={16} className="text-blue-400" />;
      case 'success': return <CheckCircle2 size={16} className="text-emerald-400" />;
      case 'warning': return <AlertCircle size={16} className="text-amber-400" />;
      case 'error': return <AlertCircle size={16} className="text-rose-400" />;
    }
  };

  return (
    <div className="p-8 max-w-7xl mx-auto h-[calc(100vh-4rem)] flex flex-col animate-in fade-in duration-500">
      <div className="flex justify-between items-end mb-8">
        <div>
          <h2 className="text-3xl font-bold mb-2 flex items-center gap-3">
            <Terminal className="text-emerald-400" size={28} />
            Agent Workspace
          </h2>
          <p className="text-gray-400">Chat with your Deep Research agent, paste job URLs, or drop screenshots.</p>
        </div>
        <div className="flex items-center gap-3">
          {!isProcessing && !candidateId && !needsHumanInput && (
            <button
              onClick={startManualPipeline}
              className="flex items-center gap-2 px-4 py-2 bg-blue-500 hover:bg-blue-600 text-white rounded-lg transition-colors font-medium text-sm"
            >
              <Play size={16} />
              Start Test Pipeline
            </button>
          )}

          {(isProcessing || candidateId) && (
            <div className="flex items-center gap-3 glass-panel px-4 py-2 shrink-0 whitespace-nowrap">
              {isProcessing ? (
                <>
                  <Loader2 className="animate-spin text-blue-400" size={18} />
                  <span className="text-sm font-medium text-blue-400">Pipeline Active</span>
                  <button
                    onClick={handleCancelRun}
                    className="ml-2 flex items-center gap-1 px-2.5 py-1 rounded bg-rose-500/20 hover:bg-rose-500/30 text-rose-300 border border-rose-500/40 text-xs font-medium transition-colors"
                    title="Stop active search run"
                  >
                    <Square size={11} />
                    Stop
                  </button>
                </>
              ) : needsHumanInput && chatMode === 'validation' ? (
                <>
                  <div className="w-2.5 h-2.5 rounded-full bg-rose-400 animate-pulse" />
                  <span className="text-sm font-medium text-rose-400">Email Required</span>
                </>
              ) : null}
            </div>
          )}
        </div>
      </div>

      <div className="flex gap-4 flex-1 overflow-hidden">
        {/* Conversations Sidebar (like Antigravity / Cursor) */}
        {showSidebar && (
          <aside className="hidden md:flex w-64 shrink-0 flex-col glass-panel border border-white/10 overflow-hidden">
            <div className="p-3 border-b border-white/5 space-y-2">
              <button
                type="button"
                onClick={handleNewSession}
                className="w-full flex items-center gap-2 px-3 py-2 rounded-lg border border-white/15 bg-white/5 hover:bg-white/10 text-gray-100 text-xs font-medium transition-colors"
              >
                <Plus size={14} />
                New Conversation
              </button>
              <div className="relative">
                <Search size={13} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-gray-500" />
                <input
                  type="text"
                  value={sessionQuery}
                  onChange={(e) => setSessionQuery(e.target.value)}
                  placeholder="Search chats..."
                  className="w-full pl-8 pr-2.5 py-1.5 rounded-lg bg-black/40 border border-white/10 text-xs text-gray-200 placeholder:text-gray-500 focus:outline-none focus:border-emerald-500/50"
                />
              </div>
            </div>
            <div className="flex-1 overflow-y-auto p-2 space-y-1">
              {filteredSessions.length === 0 ? (
                <p className="text-[11px] text-gray-500 px-2 py-4 text-center">No matching conversations</p>
              ) : (
                filteredSessions.map((s) => {
                  const active = s.candidate_id === candidateId;
                  const label = (s.prompt || '').trim() || `Session ${s.candidate_id.slice(0, 8)}`;
                  return (
                    <button
                      key={s.candidate_id}
                      type="button"
                      onClick={() => {
                        try { sessionStorage.removeItem('user_started_new_session'); } catch { /* ignore */ }
                        switchCampaign(s.candidate_id);
                        setChatMessages([]);
                        setLogs([]);
                      }}
                      className={`w-full text-left px-2.5 py-2 rounded-lg text-xs transition-colors truncate ${active
                          ? 'bg-emerald-500/15 text-emerald-200 border border-emerald-500/30'
                          : 'text-gray-300 hover:bg-white/5 border border-transparent'
                        }`}
                      title={label}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate font-medium">{label}</span>
                        {s.created_at && (
                          <span className="text-[10px] text-gray-500 shrink-0">{formatRelativeTime(s.created_at)}</span>
                        )}
                      </div>
                      <div className="text-[10px] text-gray-500 mt-0.5 truncate">{s.status}</div>
                    </button>
                  );
                })
              )}
            </div>
          </aside>
        )}

        {/* Inline-streamed Agent Conversation (tool calls & status appear directly in chat) */}
        <div
          className="flex-1 min-w-0 flex flex-col"
          onDragOver={(e) => { e.preventDefault(); setIsDragging(true); }}
          onDragLeave={() => setIsDragging(false)}
          onDrop={(e) => {
            e.preventDefault();
            setIsDragging(false);
            const file = e.dataTransfer?.files?.[0];
            if (file) handleMultimodalIngest({ file });
          }}
        >
          <div className={`glass-panel flex-1 flex flex-col h-full shadow-[0_0_30px_rgba(0,0,0,0.4)] border transition-colors ${isDragging ? 'border-emerald-400 bg-emerald-500/5' : 'border-white/10'
            }`}>
            <div className="bg-black/40 px-4 py-3 border-b border-white/5 flex items-center justify-between">
              <div className="font-semibold text-gray-100 flex items-center gap-2 truncate">
                <button
                  type="button"
                  onClick={() => setShowSidebar((v) => !v)}
                  title={showSidebar ? 'Hide conversations' : 'Show conversations'}
                  className="hidden md:inline-flex p-1 rounded hover:bg-white/10 text-gray-400 hover:text-white transition-colors"
                >
                  <PanelLeft size={15} />
                </button>
                <span className="truncate">{activeTitle}</span>
                {candidateId && (
                  <span className="text-[10px] font-mono text-gray-500 bg-white/5 px-1.5 py-0.5 rounded shrink-0">
                    {candidateId.slice(0, 8)}
                  </span>
                )}
              </div>
              {isProcessing && (
                <span className="text-xs text-blue-300 flex items-center gap-1.5">
                  <Loader2 size={12} className="animate-spin" />
                  Agent working…
                </span>
              )}
            </div>

            <div ref={chatScrollRef} className="flex-1 overflow-y-auto p-6 space-y-3 bg-[#0a0a0a]/40">
              {chatMessages.length === 0 && logs.length === 0 && (
                <div className="h-full flex flex-col items-center justify-center text-center max-w-md mx-auto gap-2 text-gray-400">
                  <p className="text-base font-medium text-gray-200">Start a Deep Research conversation</p>
                  <p className="text-sm">
                    Ask to refine your search, paste a job URL, or press <kbd className="px-1.5 py-0.5 rounded bg-white/10 text-gray-200 text-xs">Ctrl+V</kbd> with a screenshot.
                  </p>
                  <div className="flex flex-wrap justify-center gap-2 pt-3">
                    {[
                      'Remote AI Engineer roles',
                      'YC startups hiring LLM engineers',
                      'Filter $150k+ backend roles',
                    ].map((prompt) => (
                      <button
                        key={prompt}
                        type="button"
                        onClick={() => setFeedbackInput(prompt)}
                        className="px-3 py-1.5 rounded-full border border-white/10 bg-white/5 hover:bg-emerald-500/15 hover:border-emerald-500/40 text-xs text-gray-300 hover:text-emerald-200 transition-colors"
                      >
                        {prompt}
                      </button>
                    ))}
                  </div>
                </div>
              )}
              {logs.length > 0 && (
                <details
                  open={isProcessing}
                  className="rounded-xl border border-white/10 bg-white/[0.02] px-3 py-2 text-xs"
                >
                  <summary className="cursor-pointer select-none flex items-center gap-2 text-gray-300 font-medium">
                    <Activity size={13} className={isProcessing ? 'text-blue-400 animate-pulse' : 'text-emerald-400'} />
                    <span>
                      {isProcessing
                        ? `Working… (${logs.length} step${logs.length === 1 ? '' : 's'})`
                        : `Completed ${logs.length} step${logs.length === 1 ? '' : 's'}`}
                    </span>
                  </summary>
                  <div className="mt-2 space-y-1.5 pl-1">
                    {logs.map((log) => (
                      log.kind === 'thinking' ? (
                        <details
                          key={`step-${log.id}`}
                          className="rounded-lg bg-white/[0.03] border border-white/10 px-3 py-1.5 text-xs text-gray-400"
                        >
                          <summary className="cursor-pointer select-none text-gray-300 font-medium">
                            Thinking… <span className="font-mono text-[10px] text-gray-500 ml-1">[{log.timestamp}]</span>
                          </summary>
                          <p className="mt-1.5 text-gray-400 whitespace-pre-wrap leading-relaxed">{log.message}</p>
                        </details>
                      ) : (
                        <div
                          key={`step-${log.id}`}
                          className="flex items-start gap-2.5 px-3 py-1.5 rounded-lg bg-white/[0.03] border border-white/5 text-xs text-gray-400"
                        >
                          <span className="shrink-0 mt-0.5">{getLogIcon(log.level)}</span>
                          <span className="font-mono text-[11px] text-gray-500 shrink-0">[{log.timestamp}]</span>
                          <span className="text-gray-300">{log.message}</span>
                        </div>
                      )
                    ))}
                  </div>
                </details>
              )}
              {chatMessages.map(msg => (
                <div key={msg.id} className={`flex flex-col ${msg.role === 'user' ? 'items-end' : 'items-start'}`}>
                  <span className="text-[10px] font-medium text-gray-500 mb-1 px-1">
                    {msg.role === 'user' ? 'You' : msg.agentName || 'JobPilot'}
                  </span>
                  <div className={`max-w-[80%] rounded-2xl px-4 py-2.5 ${msg.role === 'user'
                      ? 'bg-blue-600 text-white rounded-br-sm'
                      : 'bg-gray-800/90 text-gray-200 border border-white/10 rounded-bl-sm'
                    }`}>
                    {msg.imageUrl && (
                      <a href={msg.imageUrl} target="_blank" rel="noopener noreferrer" className="block mb-2">
                        <img
                          src={msg.imageUrl}
                          alt={msg.content}
                          className="h-14 w-20 rounded-md border border-white/15 object-cover hover:opacity-90 transition-opacity"
                        />
                      </a>
                    )}
                    {msg.role === 'agent' ? (
                      <>
                        <ReportMarkdown content={msg.content} citations={reportCitations} />
                        {msg.card && msg.card.type === 'email_draft' && (
                          <EmailDraftCard card={msg.card} />
                        )}
                      </>
                    ) : (
                      <p className="text-sm whitespace-pre-wrap">{msg.content}</p>
                    )}
                  </div>
                </div>
              ))}
              {(isSubmittingFeedback || isIngestingMedia || isProcessing) && (
                <div className="flex flex-col items-start">
                  <span className="text-[10px] font-medium text-gray-500 mb-1 px-1">JobPilot</span>
                  <div className="inline-flex items-center gap-2 rounded-2xl rounded-bl-sm bg-gray-800/90 border border-white/10 px-4 py-2 text-xs text-gray-300">
                    <span className="flex items-center gap-1">
                      <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-bounce [animation-delay:0ms]" />
                      <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-bounce [animation-delay:150ms]" />
                      <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-bounce [animation-delay:300ms]" />
                    </span>
                    <span className="text-gray-400">
                      {isIngestingMedia ? 'Analyzing attachment…' : isProcessing ? 'Researching…' : 'Thinking…'}
                    </span>
                  </div>
                </div>
              )}
            </div>

            {chatMode === 'plan_approval' && needsHumanInput && (
              <div className="px-4 pb-3">
                <button
                  onClick={handleApprovePlan}
                  disabled={isSubmittingFeedback}
                  className="w-full py-2 bg-emerald-500 hover:bg-emerald-600 disabled:bg-gray-700 text-white rounded-xl font-bold text-sm transition-colors shadow-[0_0_15px_rgba(16,185,129,0.3)] flex items-center justify-center gap-2"
                >
                  <CheckCircle2 size={16} />
                  Approve Search Plan
                </button>
              </div>
            )}

            <div className="p-4 bg-black/40 border-t border-white/5">
              <input
                ref={fileInputRef}
                type="file"
                accept="image/png,image/jpeg,image/webp,application/pdf,.txt,.md"
                className="hidden"
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  if (file) handleMultimodalIngest({ file });
                }}
              />
              <div className="flex items-end gap-2">
                <button
                  type="button"
                  onClick={() => fileInputRef.current?.click()}
                  disabled={isIngestingMedia || isSubmittingFeedback}
                  title="Attach job screenshot or file"
                  className="h-[42px] px-2.5 bg-black/60 border border-gray-700 hover:border-emerald-500/50 text-gray-300 hover:text-emerald-300 rounded-xl transition-colors shrink-0 flex items-center justify-center disabled:opacity-50"
                >
                  {isIngestingMedia ? <Loader2 size={16} className="animate-spin" /> : <Paperclip size={16} />}
                </button>
                <button
                  type="button"
                  onClick={toggleVoiceInput}
                  disabled={isIngestingMedia || isSubmittingFeedback}
                  title={isListening ? 'Listening...' : 'Voice input'}
                  className={`h-[42px] px-2.5 bg-black/60 border rounded-xl transition-colors shrink-0 flex items-center justify-center disabled:opacity-50 ${isListening
                      ? 'border-rose-500 text-rose-400 animate-pulse'
                      : 'border-gray-700 hover:border-emerald-500/50 text-gray-300 hover:text-emerald-300'
                    }`}
                >
                  {isListening ? <MicOff size={16} /> : <Mic size={16} />}
                </button>
                <textarea
                  value={feedbackInput}
                  onChange={(e) => setFeedbackInput(e.target.value)}
                  onPaste={(e) => {
                    const items = e.clipboardData?.items;
                    if (!items) return;
                    for (const item of items) {
                      if (item.type.startsWith('image/')) {
                        const imgFile = item.getAsFile();
                        if (imgFile) {
                          e.preventDefault();
                          handleMultimodalIngest({ file: imgFile });
                          return;
                        }
                      }
                    }
                  }}
                  placeholder={
                    isIngestingMedia
                      ? 'Reading image / URL...'
                      : isSubmittingFeedback
                        ? 'Sending...'
                        : chatMode === 'validation'
                          ? 'your.email@example.com'
                          : 'Feedback, job URL, or paste a screenshot (Ctrl+V)...'
                  }
                  disabled={isSubmittingFeedback || isIngestingMedia}
                  className="flex-1 bg-black/60 border border-gray-700 rounded-xl px-3 py-2.5 text-sm text-gray-200 focus:outline-none focus:border-rose-500/50 transition-colors resize-none h-[42px] max-h-32 disabled:opacity-50 disabled:cursor-not-allowed"
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && !e.shiftKey) {
                      e.preventDefault();
                      const trimmed = feedbackInput.trim();
                      if (/^https?:\/\/\S+$/i.test(trimmed)) {
                        setFeedbackInput('');
                        handleMultimodalIngest({ urlOrText: trimmed });
                      } else {
                        handleFeedbackSubmit();
                      }
                    }
                  }}
                />
                <button
                  onClick={() => {
                    const trimmed = feedbackInput.trim();
                    if (/^https?:\/\/\S+$/i.test(trimmed)) {
                      setFeedbackInput('');
                      handleMultimodalIngest({ urlOrText: trimmed });
                    } else {
                      handleFeedbackSubmit();
                    }
                  }}
                  disabled={!feedbackInput.trim() || isSubmittingFeedback || isIngestingMedia}
                  className="h-[42px] px-3 bg-rose-500 hover:bg-rose-600 disabled:bg-gray-700 disabled:text-gray-500 text-white rounded-xl transition-colors shrink-0 flex items-center justify-center"
                >
                  <Send size={18} className="translate-x-[1px]" />
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};

export default AgentWorkspace;
