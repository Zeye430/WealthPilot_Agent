"use client";

import { useState } from "react";

import { Icon } from "@/components/ui";
import { sendFeedback, type FeedbackRating, type FeedbackReason } from "@/lib/api";
import { defineCopy, useCopy } from "@/lib/i18n";

const REASONS: FeedbackReason[] = ["INACCURATE", "NOT_HELPFUL", "HARD_TO_UNDERSTAND", "OTHER"];

const COPY = defineCopy({
  zh: {
    up: "有帮助",
    down: "没帮助",
    thanks: "感谢反馈",
    why: "哪里不满意？",
    failed: "反馈没有提交成功，请稍后再试",
    reasons: {
      INACCURATE: "信息不准确",
      NOT_HELPFUL: "没解决我的问题",
      HARD_TO_UNDERSTAND: "看不懂",
      OTHER: "其他",
    } as Record<FeedbackReason, string>,
  },
  en: {
    up: "Helpful",
    down: "Not helpful",
    thanks: "Thanks for the feedback",
    why: "What went wrong?",
    failed: "Couldn't send your feedback. Please try again.",
    reasons: {
      INACCURATE: "Inaccurate",
      NOT_HELPFUL: "Didn't answer my question",
      HARD_TO_UNDERSTAND: "Hard to understand",
      OTHER: "Other",
    } as Record<FeedbackReason, string>,
  },
});

/**
 * Thumbs up / down on an assistant reply. The latest choice replaces the earlier one on the server;
 * a thumbs down can add one reason. Ratings only feed aggregate quality metrics.
 */
export function ReplyFeedback({ messageId }: { messageId: string }) {
  const c = useCopy(COPY);
  const [rating, setRating] = useState<FeedbackRating | null>(null);
  const [reason, setReason] = useState<FeedbackReason | null>(null);
  const [failed, setFailed] = useState(false);

  async function submit(next: FeedbackRating, why?: FeedbackReason) {
    setFailed(false);
    try {
      await sendFeedback(messageId, next, why);
      setRating(next);
      setReason(why ?? null);
    } catch {
      setFailed(true);
    }
  }

  const thumb = (value: FeedbackRating, icon: "thumbUp" | "thumbDown", label: string) => (
    <button
      type="button"
      aria-label={label}
      aria-pressed={rating === value}
      onClick={() => submit(value)}
      className={`flex h-8 w-8 items-center justify-center rounded-full ${
        rating === value ? "bg-ink text-canvas" : "bg-fill text-ink-2 hover:bg-line"
      }`}
    >
      <Icon name={icon} size={15} />
    </button>
  );

  return (
    <div className="flex flex-wrap items-center gap-2">
      {thumb("UP", "thumbUp", c.up)}
      {thumb("DOWN", "thumbDown", c.down)}
      {rating === "DOWN" && !reason && (
        <div role="group" aria-label={c.why} className="flex flex-wrap items-center gap-1.5">
          <span className="text-xs text-ink-3">{c.why}</span>
          {REASONS.map((r) => (
            <button
              key={r}
              type="button"
              onClick={() => submit("DOWN", r)}
              className="h-7 rounded-full bg-fill px-2.5 text-xs font-semibold text-ink hover:bg-line"
            >
              {c.reasons[r]}
            </button>
          ))}
        </div>
      )}
      {rating && (rating === "UP" || reason) && (
        <span role="status" className="text-xs text-ink-3">
          {c.thanks}
        </span>
      )}
      {failed && (
        <span role="alert" className="text-xs text-danger">
          {c.failed}
        </span>
      )}
    </div>
  );
}
