"use client";

import { useRef, useState } from "react";
import { useInterrupt, useSteer } from "@/lib/queries";

// The steering half of the conversation region: the draft and the two mutations. It lives in
// the Analysis island beside `usePoll`, which is also what keeps a half-written turn alive
// across a layout change that remounts the composer.
//
// A sent turn is in storage from the moment the send returns, and the poll carries it from
// then on, first as a queued turn and then as a line. So nothing is drawn here ahead of the
// poll (docs/design/conversation-view.md, "A sent turn is queued until the run takes it").

/** A failed act, labelled with which one failed so the composer never attributes a
 *  failed stop to the turn it did not send. */
export interface SteeringFailure {
  act: "send" | "stop";
  cause: unknown;
}

export interface Steering {
  draft: string;
  setDraft: (text: string) => void;
  /** False until the first poll resolves, when there is a conversation to send into. */
  ready: boolean;
  /** True from a send until its reply: the draft is the turn being sent, and it cannot be
   *  changed or sent again meanwhile. */
  sending: boolean;
  send: () => void;
  /** Stop what the agent is doing. Safe against an Analysis in which nothing runs (a no-op
   *  there), so the control needs no busy-gating of its own. */
  stop: () => void;
  error: SteeringFailure | null;
}

export function useSteering(analysisId: string, ready: boolean): Steering {
  const steer = useSteer(analysisId);
  const interrupt = useInterrupt(analysisId);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<SteeringFailure | null>(null);
  // The turn whose send was not confirmed. A failed send can have stored the turn, so sending
  // the same text again repeats the same request, which stores nothing new. An edited text is
  // another turn, under an id of its own.
  const unconfirmed = useRef<{ text: string; requestId: string } | null>(null);

  const send = () => {
    const text = draft.trim();
    if (text === "" || !ready || sending) return;
    const requestId =
      unconfirmed.current?.text === text
        ? unconfirmed.current.requestId
        : crypto.randomUUID();
    setError(null);
    setSending(true);
    // `mutateAsync`, not `mutate`: the shared observer drops a superseded call's
    // per-invocation callbacks.
    steer.mutateAsync({ text, requestId }).then(
      () => {
        unconfirmed.current = null;
        setSending(false);
        setDraft("");
      },
      (failure: unknown) => {
        unconfirmed.current = { text, requestId };
        setSending(false);
        setError({ act: "send", cause: failure });
      },
    );
  };

  const stop = () => {
    setError(null);
    // `mutateAsync` for `send`'s reason: a per-invocation callback survives a
    // concurrent call on the shared observer.
    interrupt
      .mutateAsync()
      .catch((failure: unknown) => setError({ act: "stop", cause: failure }));
  };

  const edit = (text: string) => {
    // An emptied field gives the unconfirmed turn up: the same words typed again later are a new
    // turn, and not a repeat of the old request.
    if (text.trim() === "") unconfirmed.current = null;
    setDraft(text);
  };

  return { draft, setDraft: edit, ready, sending, send, stop, error };
}
