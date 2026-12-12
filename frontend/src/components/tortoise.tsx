import type { CSSProperties, ReactNode } from "react";

import { TORTOISE_COLORS, TORTOISE_EYE, TORTOISE_HEAD, TORTOISE_LEGS, TORTOISE_PLATES, TORTOISE_RIM, TORTOISE_SHELL, TORTOISE_TAIL } from "@/components/tortoise-shape";
import { cn } from "@/lib/utils";

export type TortoisePose =
  | "pulse"
  | "munch"
  | "glass"
  | "book"
  | "hourglass"
  | "think"
  | "walk"
  | "turbo"
  | "snail"
  | "scribble"
  | "wrench"
  | "peek"
  | "periscope"
  | "flashlight"
  | "stamp"
  | "barrier"
  | "shades"
  | "terminal"
  | "tea"
  | "crank"
  | "toolbox"
  | "sleep";

// The shell plates take their colour from globals.css, where the poses animate it.
const { shell: SHELL, skin: SKIN, eye: EYE } = TORTOISE_COLORS;
const WOOD = "#7a5230";
const PAPER = "#fbf8f0";
const PAPER_EDGE = "#9a8f7a";
const GRAPHITE = "#3b4a5a";
const SAND = "#e2b860";
const STEEL = "#8a96a3";
const RED = "#c4473a";
const RED_DARK = "#8f2f26";
const LIGHT = "#ffe27a";
// Sunglass lenses and the terminal's screen.
const DARK_GLASS = "#1f2630";
const PHOSPHOR = "#7ee787";
const TEA = "#b5651d";

// Poses that trot: they share the leg, bob and ground motion in globals.css.
const WALKING = new Set<TortoisePose>(["walk", "turbo", "snail"]);

// The pulse lights plate *i* a quarter cycle after plate *i - 1*.
const plateIndex = (i: number) => ({ "--plate": i }) as CSSProperties;

const SQUIGGLE = "q1-2.5 2 0t2 0 2 0 2 0";

/**
 * *children* scaled by *scale* around (*x*, *y*), the point where the tortoise holds the prop, so a pose still
 * reads at 32 to 40 px. A wrapper of its own: the CSS animations transform the groups inside it, about origins
 * in their own boxes, which the scale carries along.
 */
const enlarged = (x: number, y: number, scale: number, children: ReactNode) => (
  // `view-box`: globals.css gives every element a `fill-box`, which would scale it about its own corner.
  <g style={VIEW_BOX} transform={`translate(${x} ${y}) scale(${scale}) translate(${-x} ${-y})`}>{children}</g>
);
const VIEW_BOX: CSSProperties = { transformBox: "view-box" };

// What a pose holds or shows besides the tortoise itself, drawn on top of it.
const PROPS: Partial<Record<TortoisePose, ReactNode>> = {
  munch: enlarged(161, 74, 2,
    <g className="leaf">
      <path fill="#6bbf59" d="M161 74Q170 56 186 62Q178 82 161 74Z" />
      <path d="M162 73 182 63" stroke="#3f8a33" strokeWidth="1.4" fill="none" />
    </g>,
  ),
  glass: enlarged(157, 74, 1.9,
    <g className="glass">
      <line x1="157" y1="74" x2="166" y2="62" stroke={WOOD} strokeWidth="4" strokeLinecap="round" />
      <circle className="lens stroke-muted-foreground" cx="173" cy="52" r="11" strokeWidth="2.5" />
    </g>,
  ),
  book: enlarged(158, 92, 1.9,
    <g stroke={PAPER_EDGE} strokeWidth="1">
      <path fill="#8c3b3b" stroke="none" d="M172 66 156 63 156 90 172 92 188 90 188 63Z" />
      <path fill={PAPER} d="M172 64Q165 60 158 62L158 87Q165 85 172 89Z" />
      <path fill={PAPER} d="M172 64Q179 60 186 62L186 87Q179 85 172 89Z" />
      <path stroke="#b5ab96" strokeWidth="1.4" strokeLinecap="round" d="M161 68H169M161 73H169M161 78H167M175 68H183M175 73H183M175 78H181" />
      {/* The page that turns, over its resting copy. */}
      <path className="turning-page" fill="#fff" d="M172 64Q179 60 186 62L186 87Q179 85 172 89Z" />
    </g>,
  ),
  hourglass: enlarged(165, 98, 1.25,
    <g className="hourglass">
      <rect fill={WOOD} x="165" y="54" width="22" height="4" rx="1.5" />
      <rect fill={WOOD} x="165" y="96" width="22" height="4" rx="1.5" />
      <path stroke={WOOD} strokeWidth="2" d="M167 58V96M185 58V96" />
      <path className="bulb stroke-muted-foreground" strokeWidth="1.5" d="M169 58 183 58Q183 70 177 77Q183 84 183 96L169 96Q169 84 175 77Q169 70 169 58Z" />
      <path className="sand-top" fill={SAND} d="M170.5 61 181.5 61Q180 71 176 76Q172 71 170.5 61Z" />
      <path className="sand-bottom" fill={SAND} d="M170 95 182 95Q180 86 176 84Q172 86 170 95Z" />
      <line className="stream" x1="176" y1="76" x2="176" y2="94" stroke={SAND} strokeWidth="1.4" />
    </g>,
  ),
  think: (
    <g className="fill-muted stroke-muted-foreground" strokeWidth="1.6">
      <circle cx="156" cy="44" r="3" />
      <circle cx="163" cy="36" r="4.5" />
      {/* Moved right of the head: enlarged where it was, the cloud would leave the top of the viewBox. */}
      <g transform="translate(18 5)">{enlarged(170, 9, 1.8, <g className="puff">
        <ellipse cx="170" cy="9" rx="17" ry="11" />
        <circle className="dot fill-muted-foreground stroke-none" cx="162" cy="9" r="2.4" />
        <circle className="dot fill-muted-foreground stroke-none" cx="170" cy="9" r="2.4" />
        <circle className="dot fill-muted-foreground stroke-none" cx="178" cy="9" r="2.4" />
      </g>)}</g>
    </g>
  ),
  turbo: (
    <>
      {enlarged(19, 84, 1.6,
        <g className="flame">
          <path fill="#f08a24" d="M19 84Q8 73 -2 84Q8 95 19 84Z" />
          <path fill="#ffd34d" d="M17 84Q10 79 5 84Q10 89 17 84Z" />
        </g>,
      )}
      {/* Thicker than before but not enlarged: scaled, they would run past the box's left edge. They end at the shell. */}
      <path className="speed-lines stroke-muted-foreground" strokeWidth="4" strokeLinecap="round" d="M14 38H32M9 52H24M11 66H20" />
    </>
  ),
  snail: (
    <g className="snail">
      {enlarged(40, 106, 1.7, <>
      <path fill="#d9c6a0" d="M6 106Q8 101 16 101L32 101Q36 101 37 96Q38 93 40 96L40 106Z" />
      <path d="M37.5 96 35.5 89M39.5 96 42 90" stroke="#d9c6a0" strokeWidth="1.6" strokeLinecap="round" />
      <circle cx="35.5" cy="89" r="1.4" fill={EYE} />
      <circle cx="42" cy="90" r="1.4" fill={EYE} />
      <circle cx="22" cy="93" r="9" fill="#c98b4a" />
      <path d="M22 93m-1 0a1.5 1.5 0 1 1 3 0a3.5 3.5 0 1 1-7 0a5.5 5.5 0 1 1 11 0" stroke={WOOD} strokeWidth="1.4" fill="none" />
      </>)}
    </g>
  ),
  scribble: enlarged(152, 70, 1.85,
    <>
      <rect fill={PAPER} stroke={PAPER_EDGE} strokeWidth="1.5" x="164" y="54" width="22" height="34" rx="2" />
      <g stroke={GRAPHITE} strokeWidth="1.6" strokeLinecap="round" fill="none">
        {/* pathLength 1 lets the CSS draw each line with a dash offset from 1 to 0. */}
        <path className="ink" pathLength={1} d={`M168 62${SQUIGGLE}`} />
        <path className="ink" pathLength={1} d={`M168 70${SQUIGGLE}`} />
        <path className="ink" pathLength={1} d={`M168 78${SQUIGGLE}`} />
      </g>
      <g className="pencil" strokeLinecap="round">
        <line x1="152" y1="69" x2="166" y2="63.6" stroke="#e9b949" strokeWidth="4" />
        <line x1="166" y1="63.6" x2="169.5" y2="62.2" stroke={GRAPHITE} strokeWidth="2.4" />
      </g>
    </>,
  ),
  wrench: enlarged(151, 70, 1.75,
    <>
      <g className="wrench" stroke={STEEL} strokeLinecap="round" fill="none">
        <line x1="151" y1="70" x2="173" y2="58.5" strokeWidth="5" />
        <path d="M181.9 54.1A5 5 0 1 1 177.9 50.1" strokeWidth="4.5" />
      </g>
      <path className="clank stroke-muted-foreground" strokeWidth="2" strokeLinecap="round" d="M184 42 187 37M185 50 190 49M179 38 180 33" />
    </>,
  ),
  // The head is tucked in (globals.css); the periscope rises out of a hatch in the shell.
  periscope: (
    <>
      <rect fill={STEEL} x="82" y="8" width="10" height="20" />
      <g className="scope-head">
        <rect fill={STEEL} x="77" y="-5" width="33" height="15" rx="2.5" />
        <rect className="lens" x="102" y="-2.5" width="6" height="10" rx="1.5" />
      </g>
      <ellipse fill={GRAPHITE} cx="87" cy="28" rx="9" ry="3.5" />
    </>
  ),
  // Beam and lamp turn together about the mouth, at the left edge of the group's box and 57.5 % down it.
  flashlight: (
    <g className="flashlight">
      <path fill={LIGHT} fillOpacity="0.85" d="M173 69 216 49 216 89Z" />
      {enlarged(156, 72, 1.6,
        <g className="stroke-muted-foreground" strokeLinecap="round">
          <line x1="156" y1="72" x2="164" y2="70.5" strokeWidth="4" />
          <line x1="164" y1="70.5" x2="166.5" y2="70" strokeWidth="6" />
        </g>,
      )}
    </g>
  ),
  stamp: enlarged(148, 104, 1.35,
    <>
      <path fill={PAPER} stroke={PAPER_EDGE} strokeWidth="1.5" d="M148 104H190L196 97H154Z" />
      <rect className="imprint" fill={RED} x="158" y="99.5" width="17" height="2.5" rx="1" />
      <g className="stamp">
        <circle fill={WOOD} cx="166" cy="64" r="6.5" />
        <rect fill={WOOD} x="163" y="68" width="6" height="13" />
        <rect fill={WOOD} x="155" y="80" width="22" height="7" rx="1.5" />
        <rect fill={RED} x="156" y="87" width="20" height="3" />
      </g>
    </>,
  ),
  barrier: (
    <>
      <rect className="fill-muted-foreground" x="166" y="72" width="7" height="32" rx="1" />
      {/* Pivots about its left end, the middle of its box's left edge. */}
      <g className="boom">
        <rect fill={PAPER} stroke={PAPER_EDGE} strokeWidth="1" x="170" y="73" width="46" height="6" rx="1" />
        <line x1="176" y1="76" x2="216" y2="76" stroke={RED} strokeWidth="6" strokeDasharray="7 7" />
      </g>
      <circle fill={STEEL} cx="169.5" cy="76" r="4" />
    </>
  ),
  shades: (
    <g className="stroke-muted-foreground" fill="none" strokeWidth="2" strokeLinecap="round">
      <path d="M139 53 129 55M157 53 159.5 53.5" />
      {/* The rim keeps the dark lenses apart from a dark background. */}
      <path fill={DARK_GLASS} strokeWidth="1.4" d="M139 51H157Q158.5 51 158 53.5L156 60Q155 63 151.5 63H144.5Q141 63 140 60L138 53.5Q137.5 51 139 51Z" />
      <path className="glint" stroke="#fff" strokeWidth="1.8" d="M150 54 154 58" />
    </g>
  ),
  terminal: (
    <>
      <g className="fill-muted-foreground">
        <rect x="187" y="82" width="8" height="18" />
        <rect x="179" y="99" width="24" height="5" rx="1.5" />
        <rect x="166" y="46" width="50" height="38" rx="3" />
      </g>
      <rect fill={DARK_GLASS} x="169" y="49" width="44" height="32" rx="1.5" />
      <g stroke={PHOSPHOR} strokeWidth="3" strokeLinecap="round" fill="none">
        <path strokeOpacity="0.55" d="M174 57H204" />
        <path d="M173 67 177 70.5 173 74" />
        {/* pathLength 1 lets the CSS type it out with a dash offset from 1 to 0. */}
        <path className="typed" pathLength={1} d="M181 71H198" />
      </g>
      <rect className="cursor" fill={PHOSPHOR} x="201" y="66.5" width="4" height="9" />
    </>
  ),
  tea: enlarged(158, 104, 1.4,
    <>
      <ellipse fill={PAPER} stroke={PAPER_EDGE} strokeWidth="1.5" cx="178" cy="101" rx="20" ry="3.5" />
      <path d="M192 84h3.5a5.5 5.5 0 0 1 0 11h-3.5" fill="none" stroke={PAPER_EDGE} strokeWidth="3" />
      <path fill={PAPER} stroke={PAPER_EDGE} strokeWidth="1.5" d="M164 80h28v12a9 9 0 0 1-9 9h-10a9 9 0 0 1-9-9z" />
      <ellipse fill={TEA} cx="178" cy="81" rx="13" ry="2.2" />
      <g className="stroke-muted-foreground" fill="none" strokeWidth="2.2" strokeLinecap="round">
        <path className="steam" d="M172 74q-3-4 0-8t0-8" />
        <path className="steam" d="M178 73q-3-4 0-8t0-8" />
        <path className="steam" d="M184 74q-3-4 0-8t0-8" />
      </g>
    </>,
  ),
  crank: enlarged(153, 104, 1.25,
    <>
      <rect fill={STEEL} x="174" y="70" width="30" height="34" rx="3" />
      <rect fill={GRAPHITE} x="179" y="77" width="20" height="6" rx="1" />
      <path className="stroke-muted-foreground" strokeWidth="3" d="M164 87H174" />
      {/* Everything stays inside the rim, so the box's centre is the axle the CSS turns it about. */}
      <g className="handwheel stroke-muted-foreground">
        <circle cx="164" cy="87" r="11" fill="none" strokeWidth="3" />
        <path strokeWidth="2" d="M153 87H175M164 76V98" />
        <circle fill={WOOD} stroke="none" cx="164" cy="79" r="3.5" />
      </g>
    </>,
  ),
  toolbox: enlarged(158, 104, 1.25,
    <>
      {/* No taller than the box: lowered into it, the tools vanish behind it. */}
      <g className="tools" strokeLinecap="round">
        <path stroke={WOOD} strokeWidth="3.5" d="M184 87 185 75" />
        <rect fill={STEEL} x="179" y="70" width="12" height="5" rx="1" />
        <path stroke={STEEL} strokeWidth="2" d="M169 71V78" />
        <path stroke="#e9b949" strokeWidth="5" d="M169 80V86" />
      </g>
      <rect fill={RED} x="160" y="84" width="40" height="20" rx="2" />
      <rect fill={RED_DARK} x="160" y="92" width="40" height="2.5" />
      {/* Hinged at its right end, the bottom right of its box. */}
      <g className="lid">
        <rect fill={RED_DARK} x="158" y="79" width="44" height="6" rx="1.5" />
        <path className="stroke-muted-foreground" d="M173 79V75H187V79" fill="none" strokeWidth="2.5" />
      </g>
    </>,
  ),
  sleep: (
    <g className="fill-muted-foreground font-mono font-semibold">
      <text className="z" x="128" y="46" fontSize="24">z</text>
      <text className="z" x="144" y="32" fontSize="28">z</text>
      <text className="z" x="162" y="20" fontSize="32">Z</text>
    </g>
  ),
};

/**
 * The carapace tortoise as the chat's waiting mark, doing *pose*. Every pose shares one viewBox, so
 * switching poses never shifts the line; the motion lives in the `.tortoise-*` rules in globals.css.
 */
export function Tortoise({ pose, className }: { pose: TortoisePose; className?: string }) {
  const walking = WALKING.has(pose);
  return (
    <svg
      viewBox="6 -6 213 118"
      aria-hidden="true"
      data-pose={pose}
      className={cn("tortoise", `tortoise-${pose}`, walking && "tortoise-walking", className)}
    >
      {walking && (
        <line className="ground stroke-border" x1="10" y1="106" x2="160" y2="106" strokeWidth="3" strokeDasharray="14 10" strokeLinecap="round" />
      )}
      {/* Legs pair up diagonally (leg-a, leg-b) so the walk is a trot. */}
      <path className="leg leg-a" fill={SHELL} d={TORTOISE_LEGS.farHind} />
      <path className="leg leg-b" fill={SHELL} d={TORTOISE_LEGS.farFore} />
      <g className="body">
        <path fill={SKIN} d={TORTOISE_TAIL} />
        {/* Drawn before the shell, so a retracted head disappears under it. */}
        <g className="head">
          <path fill={SKIN} d={TORTOISE_HEAD} />
          <circle fill={EYE} {...TORTOISE_EYE} />
        </g>
        <path fill={SHELL} d={TORTOISE_SHELL} />
        {/* Clockwise from the left, the order the pulse lights them in. */}
        {TORTOISE_PLATES.map((plate, i) => <path key={plate} className="plate" style={plateIndex(i)} d={plate} />)}
        <path fill={SKIN} d={TORTOISE_RIM} />
      </g>
      <path className="leg leg-b" fill={SKIN} d={TORTOISE_LEGS.nearHind} />
      <path className="leg leg-a" fill={SKIN} d={TORTOISE_LEGS.nearFore} />
      {PROPS[pose]}
    </svg>
  );
}
