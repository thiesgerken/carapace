import emojiRegex from "emoji-regex";

import { bundledEmojiCodepoints, emojiSet } from "./emoji.generated";

export { emojiSet };

type TextSegment = {
  kind: "text";
  value: string;
};

type EmojiSegment = {
  kind: "emoji";
  value: string;
  src: string;
};

export type EmojiTextSegment = TextSegment | EmojiSegment;

const bundledEmojiSet = new Set<string>(bundledEmojiCodepoints);

export function resolveBundledEmojiAsset(value: string): string | null {
  for (const candidate of getCodepointCandidates(value)) {
    if (bundledEmojiSet.has(candidate)) {
      return `/emoji/${candidate}.svg`;
    }
  }

  return null;
}

/** Shown as an emoji, not as a text symbol: an emoji-presentation character, a variation selector 16 or a keycap. */
const EMOJI_PRESENTATION = /\p{Emoji_Presentation}|\uFE0F|\u20E3/u;

/** One emoji shown as an emoji, and nothing else: what an automation's icon may be, as the server checks it. */
export function isSingleEmoji(value: string): boolean {
  const match = emojiRegex().exec(value);
  return match !== null && match.index === 0 && match[0] === value && EMOJI_PRESENTATION.test(value);
}

/**
 * A title's leading emoji and the text after it, for rows that show the emoji in a column of its own. One emoji is
 * one grapheme as emoji-regex matches it (ZWJ sequences, flags, keycaps, skin tones, variation selectors), and the
 * whitespace after it goes with it. A title that does not start with one keeps its text whole, and so does one that
 * starts with a text symbol (© or ™ without a variation selector) or is nothing but the emoji.
 */
export function splitLeadingEmoji(title: string): { emoji: string | null; text: string } {
  const match = emojiRegex().exec(title);
  if (match === null || match.index !== 0 || !EMOJI_PRESENTATION.test(match[0])) {
    return { emoji: null, text: title };
  }
  const text = title.slice(match[0].length).trimStart();
  return text ? { emoji: match[0], text } : { emoji: null, text: title };
}

export function splitEmojiText(value: string): EmojiTextSegment[] {
  if (!value) {
    return [{ kind: "text", value }];
  }

  const segments: EmojiTextSegment[] = [];
  const pattern = emojiRegex();
  let lastIndex = 0;

  for (const match of value.matchAll(pattern)) {
    const emoji = match[0];
    const start = match.index ?? 0;
    const asset = resolveBundledEmojiAsset(emoji);

    if (start > lastIndex) {
      pushTextSegment(segments, value.slice(lastIndex, start));
    }

    if (asset) {
      segments.push({ kind: "emoji", value: emoji, src: asset });
    } else {
      pushTextSegment(segments, emoji);
    }

    lastIndex = start + emoji.length;
  }

  if (lastIndex === 0) {
    return [{ kind: "text", value }];
  }

  if (lastIndex < value.length) {
    pushTextSegment(segments, value.slice(lastIndex));
  }

  return segments;
}

function getCodepointCandidates(value: string): string[] {
  const exact = Array.from(
    value,
    (char) => char.codePointAt(0)?.toString(16) ?? "",
  )
    .filter(Boolean)
    .join("-")
    .toLowerCase();
  const withoutVariationSelectors = exact.replace(/-fe0f/g, "");

  return exact === withoutVariationSelectors
    ? [exact]
    : [exact, withoutVariationSelectors];
}

function pushTextSegment(segments: EmojiTextSegment[], value: string): void {
  if (!value) {
    return;
  }

  const previous = segments.at(-1);
  if (previous?.kind === "text") {
    previous.value += value;
    return;
  }

  segments.push({ kind: "text", value });
}
