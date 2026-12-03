"use client";

import { useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";

import { cn } from "@/lib/utils";

export type HomeTortoisePose = "waiting" | "napping" | "reading" | "coffee";

// The logo's colours (public/icon.svg). This is an illustration like the logo, so it keeps them in both themes.
const EYE = "#163f50";
const SHELL = "#236b86";
const PLATE = "#2f96ad";
const SKIN = "#53b8c8";
const PAGE = "#f3fafb";
const PAGE_SHADE = "#dcf0f4";

const HEAD = "M115 70Q126 69 132 58L134 53Q138 47 145 48Q157 49 158 59Q159 69 148 71L139 72Q131 86 116 89Z";
const SMILE = "M149.5 64Q153.5 67.5 157.5 63.5";

/**
 * Relative odds of each pose at a local *hour*: coffee in the morning, a book in the evening and a nap
 * at night, but every pose keeps a chance at every hour.
 */
function poseWeights(hour: number): Record<HomeTortoisePose, number> {
  return {
    waiting: 3,
    coffee: hour >= 6 && hour < 11 ? 6 : 1,
    reading: hour >= 18 && hour < 22 ? 3 : 1,
    napping: hour >= 22 || hour < 6 ? 6 : 1,
  };
}

/** A weighted pick for *hour*, with *random* in [0, 1) as from `Math.random()`. */
export function pickHomeTortoisePose(hour: number, random: number): HomeTortoisePose {
  const weights = Object.entries(poseWeights(hour)) as [HomeTortoisePose, number][];
  const total = weights.reduce((sum, [, weight]) => sum + weight, 0);
  let remaining = random * total;
  for (const [pose, weight] of weights) {
    remaining -= weight;
    if (remaining < 0) return pose;
  }
  return weights[weights.length - 1][0];
}

function ClosedEye({ x, y }: { x: number; y: number }) {
  return <path d={`M${x - 3.5} ${y - 0.5}Q${x} ${y + 3} ${x + 3.5} ${y - 0.5}`} fill="none" stroke={EYE} strokeWidth="1.8" strokeLinecap="round" />;
}

function Smile() {
  return <path d={SMILE} fill="none" stroke={EYE} strokeWidth="1.6" strokeLinecap="round" />;
}

function Z({ x, y, size, width }: { x: number; y: number; size: number; width: number }) {
  return <path className="z" d={`M${x} ${y}h${size}l-${size} ${size}h${size}`} fill="none" stroke={PLATE} strokeWidth={width} strokeLinecap="round" strokeLinejoin="round" />;
}

// Per pose: the head (drawn under the shell, so a lowered neck tucks in) and what lies in front of the tortoise.
const POSES: Record<HomeTortoisePose, { head: ReactNode; props?: ReactNode }> = {
  waiting: {
    head: (
      <>
        <path fill={SKIN} d={HEAD} />
        <g className="eye">
          <circle fill={EYE} cx="148" cy="56" r="2.6" />
          <circle fill="#fff" cx="148.9" cy="55.1" r="0.9" />
        </g>
        <Smile />
      </>
    ),
  },
  napping: {
    head: (
      <>
        <path fill={SKIN} d="M115 70Q128 72 135 84Q140 86 147 86Q158 87 158 95Q158 104 148 104H136Q126 100 116 89Z" />
        <ClosedEye x={148} y={92} />
      </>
    ),
    props: (
      <g>
        <Z x={156} y={74} size={5} width={1.6} />
        <Z x={164} y={61} size={7} width={1.8} />
        <Z x={174} y={45} size={9} width={2} />
      </g>
    ),
  },
  reading: {
    head: (
      <g transform="rotate(26 122 78)">
        <path fill={SKIN} d={HEAD} />
        <circle className="eye" fill={EYE} cx="149" cy="57" r="2.2" />
        <circle cx="149" cy="57" r="5" fill="#fff" fillOpacity="0.3" stroke={EYE} strokeWidth="1.4" />
        <path d="M144 56.5H137M154 57H157" stroke={EYE} strokeWidth="1.4" strokeLinecap="round" />
      </g>
    ),
    props: (
      <>
        <path fill={SHELL} d="M149 100L174 106L199 100L197 90L174 96L151 90Z" />
        <path fill={PAGE} d="M151 89Q163 84 174 92V102Q163 95 151 97Z" />
        <path fill={PAGE_SHADE} d="M174 92Q185 84 197 89L198 97Q185 95 174 102Z" />
        <path d="M155 91Q163 88 171 92.5M155 94.5Q163 91.5 171 96M177 92.5Q185 88 193 91M177 96Q185 91.5 193 94.5" fill="none" stroke={SKIN} strokeWidth="1.1" strokeLinecap="round" />
      </>
    ),
  },
  coffee: {
    head: (
      <g transform="rotate(-4 122 78)">
        <path fill={SKIN} d={HEAD} />
        <ClosedEye x={148} y={56} />
        <Smile />
      </g>
    ),
    props: (
      <>
        <path d="M184 86h3.5a6 6 0 0 1 0 12h-3.5" fill="none" stroke={PLATE} strokeWidth="3" />
        <path fill={PLATE} d="M162 82h23v15a7 7 0 0 1-7 7h-9a7 7 0 0 1-7-7z" />
        <ellipse fill={EYE} cx="173.5" cy="82.6" rx="10" ry="2" />
        <path className="steam" d="M168 77q-3-4 0-8t0-8M174 76q-3-4 0-8t0-8M180 77q-3-4 0-8t0-8" fill="none" stroke={SKIN} strokeWidth="1.8" strokeLinecap="round" opacity="0.85" />
      </>
    ),
  },
};

/** The carapace tortoise in *pose*, drawn after the logo; the motion lives in the `.home-tortoise` rules in globals.css. */
function HomeTortoiseArt({ pose, className }: { pose: HomeTortoisePose; className?: string }) {
  const { head, props } = POSES[pose];
  return (
    // Every pose shares the viewBox, so the caption below never moves.
    <svg viewBox="8 22 194 86" aria-hidden="true" data-pose={pose} className={cn("home-tortoise", className)}>
      <path fill={SHELL} d="M49 80 59 85 55 99H43L42 95ZM100 81 111 84 119 98H106L99 93Z" />
      <path fill={SKIN} d="M31 77 13 85Q11 87 16 87L29 85ZM35 80 52 84 45 94 44 100Q44 104 40 104H28Q24 104 26 100L30 89ZM102 80 119 80 121 92 128 100Q131 104 126 104H114Q111 104 109 100Z" />
      {head}
      <path fill={SHELL} d="M24 77C27 48 45 26 74 25C101 24 122 43 129 75L128 84Q107 94 75 94Q44 94 23 85Z" />
      <g fill={PLATE}>
        <path d="M57 36Q75 26 93 34L101 44 91 56 69 55 55 43Z" />
        <path d="M50 39 62 57 54 76 32 76Q36 53 50 39Z" />
        <path d="M68 61 91 62 105 77 101 83 62 83 59 78Z" />
        <path d="M103 40Q116 52 121 75L111 77 98 59 107 47Z" />
      </g>
      <path fill={SKIN} d="M29 82 53 82 57 88Q42 87 29 82ZM61 88 104 88 107 84 121 81Q101 91 76 91Z" />
      {props}
    </svg>
  );
}

/** The home page's tortoise and its caption, in a pose picked once per visit. */
export function HomeTortoise({ className }: { className?: string }) {
  const t = useTranslations("home.tortoise");
  const [pose] = useState(() => pickHomeTortoisePose(new Date().getHours(), Math.random()));
  return (
    <figure className={cn("flex flex-col items-center gap-3", className)}>
      <HomeTortoiseArt pose={pose} className="h-auto w-48 sm:w-60" />
      <figcaption className="text-center text-sm text-muted-foreground">{t(pose)}</figcaption>
    </figure>
  );
}
