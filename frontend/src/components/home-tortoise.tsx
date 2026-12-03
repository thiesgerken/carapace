"use client";

import { useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";

import { TORTOISE_COLORS, TORTOISE_EYE, TORTOISE_HEAD, TORTOISE_LEGS, TORTOISE_PLATES, TORTOISE_RIM, TORTOISE_SHELL, TORTOISE_TAIL } from "@/components/tortoise-shape";
import { cn } from "@/lib/utils";

export type HomeTortoisePose = "waiting" | "napping" | "reading" | "coffee";

// An illustration like the logo, so it keeps the logo's colours in both themes.
const { eye: EYE, shell: SHELL, plate: PLATE, skin: SKIN } = TORTOISE_COLORS;
const PAGE = "#f3fafb";
const PAGE_SHADE = "#dcf0f4";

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
        <path fill={SKIN} d={TORTOISE_HEAD} />
        <g className="eye">
          <circle fill={EYE} {...TORTOISE_EYE} r="2.6" />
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
        <path fill={SKIN} d={TORTOISE_HEAD} />
        <circle className="eye" fill={EYE} {...TORTOISE_EYE} />
        <circle cx={TORTOISE_EYE.cx} cy={TORTOISE_EYE.cy} r="5" fill="#fff" fillOpacity="0.3" stroke={EYE} strokeWidth="1.4" />
        <path d="M143 55.5H136M153 56H156" stroke={EYE} strokeWidth="1.4" strokeLinecap="round" />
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
        <path fill={SKIN} d={TORTOISE_HEAD} />
        <ClosedEye x={TORTOISE_EYE.cx} y={TORTOISE_EYE.cy} />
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
      <path fill={SHELL} d={TORTOISE_LEGS.farHind} />
      <path fill={SHELL} d={TORTOISE_LEGS.farFore} />
      <path fill={SKIN} d={TORTOISE_TAIL} />
      <path fill={SKIN} d={TORTOISE_LEGS.nearHind} />
      <path fill={SKIN} d={TORTOISE_LEGS.nearFore} />
      {head}
      <path fill={SHELL} d={TORTOISE_SHELL} />
      <g fill={PLATE}>
        {TORTOISE_PLATES.map((plate) => <path key={plate} d={plate} />)}
      </g>
      <path fill={SKIN} d={TORTOISE_RIM} />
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
