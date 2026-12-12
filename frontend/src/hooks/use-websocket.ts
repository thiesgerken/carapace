"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { getWebSocketTicket } from "@/lib/api";
import type { ServerMessage } from "@/lib/types";

type Status = "disconnected" | "connecting" | "connected";

const RECONNECT_DELAYS = [500, 1000, 2000, 4000];
// A connection must stay open at least this long before it counts as "stable"
// and the backoff resets. Prevents a tight reconnect loop when the backend
// accepts the socket then immediately drops it (half-ready after a restart).
const STABLE_CONNECTION_MS = 5000;

function withTicket(url: string, ticket: string): string {
  return `${url}${url.includes("?") ? "&" : "?"}${new URLSearchParams({ ticket })}`;
}

/**
 * A WebSocket to *server* that reconnects on its own; none while *url* is null. Each attempt gets a ticket of its
 * own, since tickets expire after a minute. The socket only receives: actions go over REST.
 * *onReconnect* runs when a connection opens after an earlier one dropped: whatever the server sent in between is
 * lost, so the caller catches up then.
 * *onOpen* runs on every open, the first one included.
 */
export function useWebSocket<Message = ServerMessage>(
  server: string,
  token: string,
  url: string | null,
  onMessage: (msg: Message) => void,
  onDisconnect?: () => void,
  onReconnect?: () => void,
  onOpen?: () => void,
) {
  const [status, setStatus] = useState<Status>("disconnected");
  const wsRef = useRef<WebSocket | null>(null);
  const onMessageRef = useRef(onMessage);
  const onDisconnectRef = useRef(onDisconnect);
  const onReconnectRef = useRef(onReconnect);
  useEffect(() => { onMessageRef.current = onMessage; }, [onMessage]);
  useEffect(() => { onDisconnectRef.current = onDisconnect; }, [onDisconnect]);
  useEffect(() => { onReconnectRef.current = onReconnect; }, [onReconnect]);
  const onOpenRef = useRef(onOpen);
  useEffect(() => { onOpenRef.current = onOpen; }, [onOpen]);
  const everOpenedRef = useRef(false);
  const retriesRef = useRef(0);
  // The running connection attempt. One that finds another here after its ticket arrived has been replaced.
  const attemptRef = useRef<symbol | null>(null);
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const connectRef = useRef<() => void>(() => {});

  const connect = useCallback(async () => {
    if (!url) return;
    const attempt = Symbol();
    attemptRef.current = attempt;
    let opened = false;
    let openedAt = 0;

    // Close any existing connection before opening a new one
    if (wsRef.current) {
      wsRef.current.onclose = null; // prevent stale onclose from firing
      wsRef.current.close();
      wsRef.current = null;
    }

    // Clear any pending reconnect timer
    if (reconnectTimerRef.current !== null) {
      clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }

    const reconnectLater = () => {
      setStatus("connecting");
      const delay =
        RECONNECT_DELAYS[
          Math.min(retriesRef.current, RECONNECT_DELAYS.length - 1)
        ];
      retriesRef.current++;
      reconnectTimerRef.current = setTimeout(() => {
        reconnectTimerRef.current = null;
        connectRef.current();
      }, delay);
    };

    setStatus("connecting");
    let ticket: string;
    try {
      ticket = await getWebSocketTicket(server, token);
    } catch {
      // The server is away, like a socket that does not open.
      if (attempt === attemptRef.current) reconnectLater();
      return;
    }
    if (attempt !== attemptRef.current) return;
    const ws = new WebSocket(withTicket(url, ticket));
    wsRef.current = ws;

    ws.onopen = () => {
      if (wsRef.current !== ws) return; // stale
      opened = true;
      openedAt = Date.now();
      setStatus("connected");
      if (everOpenedRef.current) onReconnectRef.current?.();
      everOpenedRef.current = true;
      onOpenRef.current?.();
      // Do NOT reset retries here: a connection that opens then immediately
      // drops must keep backing off. Reset happens in onclose once the socket
      // has stayed open past STABLE_CONNECTION_MS.
    };

    ws.onclose = () => {
      // Ignore if a newer connection already replaced this one
      if (wsRef.current !== ws) return;
      wsRef.current = null;
      if (opened) {
        onDisconnectRef.current?.();
        if (Date.now() - openedAt >= STABLE_CONNECTION_MS) {
          retriesRef.current = 0;
        }
      }
      reconnectLater();
    };

    ws.onerror = () => {
      // onclose will fire after onerror, reconnect happens there
    };

    ws.onmessage = (event) => {
      if (wsRef.current !== ws) return; // stale
      try {
        const msg = JSON.parse(event.data) as Message;
        onMessageRef.current(msg);
      } catch {
        // ignore unparseable messages
      }
    };
  }, [server, token, url]);
  useEffect(() => { connectRef.current = connect; }, [connect]);

  useEffect(() => {
    retriesRef.current = 0;
    everOpenedRef.current = false;
    // Defer to avoid synchronous setState in effect body
    const timer = setTimeout(() => void connect(), 0);

    return () => {
      clearTimeout(timer);
      attemptRef.current = null;
      if (reconnectTimerRef.current !== null) {
        clearTimeout(reconnectTimerRef.current);
        reconnectTimerRef.current = null;
      }
      if (wsRef.current) {
        wsRef.current.onclose = null; // prevent stale onclose
        wsRef.current.close();
        wsRef.current = null;
      }
    };
  }, [connect]);

  return { status };
}
