import { useSyncExternalStore } from "react";

import { getSessionEmojiStyle, subscribeSessionEmojiStyle, type SessionEmojiStyle } from "@/lib/storage";

/** The browser's session emoji style, following changes made anywhere (settings page, other tabs). */
export function useSessionEmojiStyle(): SessionEmojiStyle {
  return useSyncExternalStore(subscribeSessionEmojiStyle, getSessionEmojiStyle, () => "color");
}
