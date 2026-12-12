import { useEffect, useRef } from "react";

type PollingJob = {
  id?: string;
  status?: string;
};

type UsePollingJobOptions<TJob extends PollingJob> = {
  job: TJob | null | undefined;
  pollMs: number;
  getJob: (jobId: string) => Promise<TJob>;
  onUpdate: (job: TJob) => void;
  onError: (error: unknown) => void;
  onTerminal?: (job: TJob) => void;
  isRunning?: (job: TJob) => boolean;
};

function defaultIsRunning<TJob extends PollingJob>(job: TJob) {
  return job.status === "running";
}

export function usePollingJob<TJob extends PollingJob>({
  job,
  pollMs,
  getJob,
  onUpdate,
  onError,
  onTerminal,
  isRunning = defaultIsRunning
}: UsePollingJobOptions<TJob>) {
  const jobId = job?.id;
  const jobIsRunning = Boolean(job && isRunning(job));
  const callbacks = useRef({ getJob, onUpdate, onError, onTerminal, isRunning });
  useEffect(() => {
    callbacks.current = { getJob, onUpdate, onError, onTerminal, isRunning };
  }, [getJob, onUpdate, onError, onTerminal, isRunning]);

  useEffect(() => {
    if (!jobId || !jobIsRunning) return;
    let cancelled = false;
    // Poll after completion so a slow backend cannot queue requests or regress progress.
    async function poll(id: string) {
      try {
        const next = await callbacks.current.getJob(id);
        if (cancelled) return;
        callbacks.current.onUpdate(next);
        if (!callbacks.current.isRunning(next)) {
          callbacks.current.onTerminal?.(next);
          return;
        }
      } catch (error) {
        if (!cancelled) callbacks.current.onError(error);
      }
      if (!cancelled) timer = window.setTimeout(poll, pollMs, id);
    }
    let timer = window.setTimeout(poll, pollMs, jobId);

    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [jobId, jobIsRunning, pollMs]);
}
