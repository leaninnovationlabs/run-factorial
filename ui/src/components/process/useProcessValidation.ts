import { useEffect, useRef, useState } from "react";
import type { useValidateProcess } from "../../api/queries";
import type { ProcessValidateResult } from "../../api/types/requests";

/** Validates the text a moment after each edit, and says whether the verdict on screen is the
 *  one for the text on screen.
 *
 *  The verdict on screen is the last one that came back, kept while the next check runs: the
 *  mutation clears its own result the moment a new request starts, and the panel would empty and
 *  fill again on every pause in typing. `verdictText` is the text it judged, so a reader of its
 *  line numbers can tell when they no longer match the text. */
export function useProcessValidation(
  validate: ReturnType<typeof useValidateProcess>,
  text: string,
) {
  const validated = useRef<string | null>(null);
  // Set only when a verdict SUCCEEDED; the commit button keys on it, so a failed validate request
  // fails closed instead of leaving the button armed with no verdict.
  const [settled, setSettled] = useState<{ verdict: ProcessValidateResult; text: string } | null>(
    null,
  );
  const { mutate: runValidate } = validate;
  useEffect(() => {
    if (!text.trim() || validated.current === text) return;
    const timer = setTimeout(() => {
      validated.current = text;
      runValidate(text, {
        onSuccess: (verdict) => setSettled({ verdict, text }),
        // Checked, and the check failed: not "still checking", which would never end. The error
        // shows in the problems panel, and the next edit checks again.
        onError: () => {},
      });
    }, 600);
    return () => clearTimeout(timer);
  }, [text, runValidate]);

  const verdict = settled?.verdict;
  const validForText = Boolean(verdict?.valid) && settled?.text === text;
  const checkingValidity = validate.isPending || validated.current !== text;
  const checkFailed = !checkingValidity && validate.isError;
  return { verdict, verdictText: settled?.text, validForText, checkingValidity, checkFailed };
}
