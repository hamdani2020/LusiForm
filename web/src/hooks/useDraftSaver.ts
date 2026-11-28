import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, type Api } from "@/api/client";
import { saveIntake } from "@/api/intake";

export type SaveStatus = "idle" | "saving" | "saved" | "error";

export const AUTOSAVE_DELAY_MS = 1500;

interface Options {
  api: Api;
  projectId: string;
  /** The fields to send now (only valid, non-empty ones). Called at save time. */
  getPayload: () => Record<string, unknown>;
  /** Time of the last save already on the server, if any. */
  initialSavedAt: string | null;
  initialSavedBy: string | null;
  enabled: boolean;
}

export interface DraftSaver {
  status: SaveStatus;
  savedAt: string | null;
  savedBy: string | null;
  errorMessage: string | null;
  /** Save after a quiet period (typing). */
  schedule: () => void;
  /** Save now and wait for it (blur, "Save draft", before creating a version). */
  flush: () => Promise<boolean>;
  /** Save the list of dismissed suggestions now. */
  saveDismissed: (ids: string[]) => Promise<boolean>;
}

/**
 * Debounced draft saves. Saves run one at a time, a payload identical to the last one
 * saved is not sent again, and a save that fails leaves the form as it is.
 */
export function useDraftSaver({
  api,
  projectId,
  getPayload,
  initialSavedAt,
  initialSavedBy,
  enabled,
}: Options): DraftSaver {
  const [status, setStatus] = useState<SaveStatus>("idle");
  const [savedAt, setSavedAt] = useState<string | null>(initialSavedAt);
  const [savedBy, setSavedBy] = useState<string | null>(initialSavedBy);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lastSent = useRef<string | null>(null);
  const queue = useRef<Promise<boolean>>(Promise.resolve(true));
  const payloadRef = useRef(getPayload);
  useEffect(() => {
    payloadRef.current = getPayload;
  }, [getPayload]);

  const run = useCallback(
    (dismissed?: string[]): Promise<boolean> => {
      const task = async (): Promise<boolean> => {
        const intake = payloadRef.current();
        const key = JSON.stringify(intake);
        // Nothing new to send: the same fields as the last save, or nothing valid yet.
        if (dismissed === undefined && (key === lastSent.current || key === "{}")) return true;
        setStatus("saving");
        try {
          const saved = await saveIntake(api, projectId, {
            intake,
            ...(dismissed ? { dismissed_suggestions: dismissed } : {}),
          });
          lastSent.current = key;
          setSavedAt(saved.updated_at);
          setSavedBy(saved.updated_by_name);
          setErrorMessage(null);
          setStatus("saved");
          return true;
        } catch (err) {
          setErrorMessage(
            err instanceof ApiError && err.status === 403
              ? "Your role cannot edit this intake."
              : "The draft could not be saved.",
          );
          setStatus("error");
          return false;
        }
      };
      queue.current = queue.current.then(task, task);
      return queue.current;
    },
    [api, projectId],
  );

  const clearTimer = () => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
  };

  const schedule = useCallback(() => {
    if (!enabled) return;
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      timer.current = null;
      void run();
    }, AUTOSAVE_DELAY_MS);
  }, [enabled, run]);

  const flush = useCallback(async () => {
    if (!enabled) return true;
    clearTimer();
    return run();
  }, [enabled, run]);

  const saveDismissed = useCallback(
    async (ids: string[]) => {
      if (!enabled) return true;
      clearTimer();
      return run(ids);
    },
    [enabled, run],
  );

  // Leaving the page with an edit waiting: save it rather than lose it.
  useEffect(
    () => () => {
      if (timer.current) {
        clearTimer();
        void run();
      }
    },
    [run],
  );

  return { status, savedAt, savedBy, errorMessage, schedule, flush, saveDismissed };
}
