/**
 * UserContext — global user/session state loaded once at app mount.
 *
 * Persistence model:
 *   - sessionStorage: current_candidate_id (LangGraph thread_id for this tab)
 *   - localStorage: jobpilot_access_token / jobpilot_auth_user (JWT auth)
 *   - localStorage: rta_user_email (cached account email fallback)
 *
 * Bootstrap on mount:
 *   1. If access JWT is present → validate via GET /api/auth/me
 *   2. Load session UUID → GET /api/user/status
 *   3. If no campaign → restore by verified email (or persisted email)
 */

import { createContext, useContext, useEffect, useState, useCallback, type ReactNode } from 'react';
import {
  getOrCreateSessionId,
  getUserStatus,
  restoreSessionByEmail,
  setSessionCandidateId,
  getPersistedEmail,
  savePersistedEmail,
  resetLocalSession,
  isValidCandidateId,
  getAccessToken,
  getCurrentAuthUser,
  clearAccessToken,
  type UserStatus,
} from '../lib/api';

// ── Types ─────────────────────────────────────────────────────────────────────

export interface UserState {
  candidateId: string;
  hasResume: boolean;
  hasProfile: boolean;
  hasCampaign: boolean;
  campaignStatus: string | null;
  userName: string | null;
  userEmail: string | null;
  isLoading: boolean;
  refreshStatus: () => Promise<void>;
  restoreByEmail: (email: string) => Promise<boolean>;
  startFreshSession: () => void;
  /** Switch active LangGraph thread / campaign for this browser session. */
  switchCampaign: (candidateId: string) => Promise<void>;
}

// ── Context ───────────────────────────────────────────────────────────────────

const UserContext = createContext<UserState | null>(null);

// ── Provider ──────────────────────────────────────────────────────────────────

export function UserProvider({ children }: { children: ReactNode }) {
  const [candidateId, setCandidateId] = useState(() => getOrCreateSessionId());

  const [isLoading, setIsLoading] = useState(true);
  const [hasCampaign, setHasCampaign] = useState(false);
  const [hasProfile, setHasProfile] = useState(false);
  const [campaignStatus, setCampaignStatus] = useState<string | null>(null);
  const [userName, setUserName] = useState<string | null>(null);
  const [userEmail, setUserEmail] = useState<string | null>(null);

  const [hasResume, setHasResume] = useState(
    () => sessionStorage.getItem('resume_uploaded') === '1'
  );

  const applyStatus = useCallback((status: UserStatus) => {
    setHasCampaign(status.has_campaign);
    setHasProfile(status.has_profile);
    setCampaignStatus(status.campaign_status);
    // Preserve verified JWT user identity when no campaign exists yet
    if (status.user_name) setUserName(status.user_name);
    if (status.user_email) {
      setUserEmail(status.user_email);
      savePersistedEmail(status.user_email);
    }
    if (status.has_profile) {
      sessionStorage.setItem('resume_uploaded', '1');
      setHasResume(true);
    }
  }, []);

  const tryRestoreByEmail = useCallback(async (email: string): Promise<UserStatus | null> => {
    try {
      const restored = await restoreSessionByEmail(email);
      if (!restored.found || !restored.candidate_id) return null;

      savePersistedEmail(email);
      setSessionCandidateId(restored.candidate_id);
      setCandidateId(restored.candidate_id);

      return {
        has_campaign: restored.has_campaign,
        has_profile: restored.has_profile,
        campaign_status: restored.campaign_status,
        user_name: restored.user_name,
        user_email: restored.user_email,
      };
    } catch {
      return null;
    }
  }, []);

  const refreshStatus = useCallback(async () => {
    try {
      const status = await getUserStatus(candidateId);
      applyStatus(status);
    } catch {
      // Network error or first-time visitor
    }
  }, [candidateId, applyStatus]);

  const restoreByEmail = useCallback(async (email: string): Promise<boolean> => {
    const status = await tryRestoreByEmail(email);
    if (!status) return false;
    applyStatus(status);
    return true;
  }, [tryRestoreByEmail, applyStatus]);

  const startFreshSession = useCallback(() => {
    const newId = resetLocalSession();
    setCandidateId(newId);
    setHasCampaign(false);
    setHasProfile(false);
    setHasResume(false);
    setCampaignStatus(null);
    setUserName(null);
    setUserEmail(null);
  }, []);

  const switchCampaign = useCallback(async (nextId: string) => {
    if (!isValidCandidateId(nextId)) return;
    setSessionCandidateId(nextId);
    setCandidateId(nextId);
    // Clear swipe cache so approved jobs don't leak across campaigns
    try { sessionStorage.removeItem('approved_jobs'); } catch { /* ignore */ }
    sessionStorage.setItem('resume_uploaded', '1');
    setHasResume(true);
    try {
      const status = await getUserStatus(nextId);
      applyStatus(status);
    } catch (e) {
      console.error('switchCampaign status failed', e);
    }
  }, [applyStatus]);

  // Bootstrap: validate JWT (if present) + status check + silent email restore
  useEffect(() => {
    let cancelled = false;

    const bootstrap = async () => {
      setIsLoading(true);
      let cid = getOrCreateSessionId();
      setCandidateId(cid);

      try {
        // 1. Validate stored JWT against /api/auth/me before trusting cached user data
        let verifiedEmail: string | null = null;
        if (getAccessToken()) {
          try {
            const me = await getCurrentAuthUser();
            verifiedEmail = me.email;
            if (!cancelled) {
              setUserEmail(me.email);
              if (me.name) setUserName(me.name);
            }
          } catch {
            // Token expired or invalid (e.g. server restarted with new dev secret)
            clearAccessToken();
          }
        }

        let status = await getUserStatus(cid);

        if (!status.has_campaign && sessionStorage.getItem('user_started_new_session') !== '1') {
          const lookupEmail = verifiedEmail || getPersistedEmail();
          if (lookupEmail) {
            const restored = await tryRestoreByEmail(lookupEmail);
            if (restored) status = restored;
          }
        }

        if (!cancelled) {
          applyStatus(status);
        }
      } catch {
        // Network error or backend offline — user can still sign in via /login
      } finally {
        if (!cancelled) setIsLoading(false);
      }
    };

    bootstrap();
    return () => { cancelled = true; };
  }, [applyStatus, tryRestoreByEmail]);

  useEffect(() => {
    const onAuthChanged = () => {
      if (!getAccessToken()) {
        setHasCampaign(false);
        setHasProfile(false);
        setHasResume(false);
        setCampaignStatus(null);
        setUserName(null);
        setUserEmail(null);
      }
    };
    window.addEventListener('auth_changed', onAuthChanged);
    return () => window.removeEventListener('auth_changed', onAuthChanged);
  }, []);

  useEffect(() => {
    const handler = () => setCandidateId(getOrCreateSessionId());
    window.addEventListener('candidate_id_changed', handler);
    return () => window.removeEventListener('candidate_id_changed', handler);
  }, []);

  useEffect(() => {
    const handler = () => {
      setHasResume(sessionStorage.getItem('resume_uploaded') === '1');
    };
    window.addEventListener('resume_uploaded', handler);
    return () => window.removeEventListener('resume_uploaded', handler);
  }, []);

  return (
    <UserContext.Provider value={{
      candidateId,
      hasResume,
      hasProfile,
      hasCampaign,
      campaignStatus,
      userName,
      userEmail,
      isLoading,
      refreshStatus,
      restoreByEmail,
      startFreshSession,
      switchCampaign,
    }}>
      {children}
    </UserContext.Provider>
  );
}

// ── Hook ──────────────────────────────────────────────────────────────────────

export function useUser(): UserState {
  const ctx = useContext(UserContext);
  if (!ctx) throw new Error('useUser() must be called inside <UserProvider>');
  return ctx;
}
