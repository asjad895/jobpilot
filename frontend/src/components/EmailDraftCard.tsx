import { Mail, Copy, ExternalLink, Check } from 'lucide-react';
import { useState } from 'react';

export interface EmailDraftCardData {
  type: 'email_draft';
  thread_id?: string | null;
  company: string;
  to: string;
  subject: string;
  body: string;
  status: string;
  gmail_url?: string | null;
}

const EmailDraftCard = ({ card }: { card: EmailDraftCardData }) => {
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(`Subject: ${card.subject}\n\n${card.body}`);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      // ignore clipboard errors
    }
  };

  return (
    <div className="mt-2 rounded-xl border border-emerald-500/30 bg-black/40 p-4 space-y-2.5 text-left max-w-md">
      <div className="flex items-center justify-between gap-2">
        <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-emerald-300">
          <Mail size={13} />
          Outreach Draft · {card.company}
        </span>
        <span className="text-[10px] uppercase px-1.5 py-0.5 rounded bg-white/10 text-gray-300">
          {card.status}
        </span>
      </div>
      {card.to && <p className="text-[11px] text-gray-400">To: {card.to}</p>}
      <p className="text-xs font-medium text-gray-100">{card.subject}</p>
      <p className="text-xs text-gray-300 whitespace-pre-wrap leading-relaxed max-h-40 overflow-y-auto">
        {card.body}
      </p>
      <div className="flex items-center gap-2 pt-1">
        <button
          type="button"
          onClick={handleCopy}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-[11px] text-gray-200"
        >
          {copied ? <Check size={12} className="text-emerald-400" /> : <Copy size={12} />}
          {copied ? 'Copied' : 'Copy'}
        </button>
        {card.gmail_url && (
          <a
            href={card.gmail_url}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-emerald-500/20 hover:bg-emerald-500/30 border border-emerald-500/40 text-[11px] text-emerald-200"
          >
            <ExternalLink size={12} />
            Open in Gmail
          </a>
        )}
      </div>
    </div>
  );
};

export default EmailDraftCard;
