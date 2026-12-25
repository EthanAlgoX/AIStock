type PollReason = "initial" | "timer" | "resume";

/**
 * Run one request at a time. The caller handles its own error UI and can
 * return a different delay based on the latest response.
 */
export function pollWhileVisible(
  load: (reason: PollReason) => Promise<number | void>,
  intervalMs: number,
) {
  let disposed = false;
  let pending = false;
  let resumeRequested = false;
  let timer: ReturnType<typeof setTimeout> | undefined;

  const tick = async (reason: PollReason) => {
    if (disposed || document.hidden) return;
    if (pending) {
      resumeRequested = true;
      return;
    }
    pending = true;
    let delay = intervalMs;
    try {
      const next = await load(reason);
      if (typeof next === "number") delay = next;
    } finally {
      pending = false;
      if (!disposed && !document.hidden) {
        const resume = resumeRequested;
        resumeRequested = false;
        timer = setTimeout(() => void tick(resume ? "resume" : "timer"), resume ? 0 : delay);
      }
    }
  };

  const onVisibility = () => {
    clearTimeout(timer);
    resumeRequested = false;
    if (!document.hidden) void tick("resume");
  };
  document.addEventListener("visibilitychange", onVisibility);
  void tick("initial");
  return () => {
    disposed = true;
    clearTimeout(timer);
    document.removeEventListener("visibilitychange", onVisibility);
  };
}
