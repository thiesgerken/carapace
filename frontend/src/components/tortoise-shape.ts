// The carapace logo (public/icon.svg) taken apart for the tortoises drawn in code: its colours and the
// parts of its body, in the logo's own coordinates (before its translate). Each component brings its
// own viewBox, markup and animation hooks around them.

export const TORTOISE_COLORS = {
  eye: "#163f50",
  shell: "#236b86",
  plate: "#2f96ad",
  skin: "#53b8c8",
} as const;

// Far legs in the shell colour, near legs in the skin colour; the tortoise faces right, so hind is left.
export const TORTOISE_LEGS = {
  farHind: "M49 80 59 85 55 99H43L42 95Z",
  farFore: "M100 81 111 84 119 98H106L99 93Z",
  nearHind: "M35 80 52 84 45 94 44 100Q44 104 40 104H28Q24 104 26 100L30 89Z",
  nearFore: "M102 80 119 80 121 92 128 100Q131 104 126 104H114Q111 104 109 100Z",
} as const;

export const TORTOISE_TAIL = "M31 77 13 85Q11 87 16 87L29 85Z";
/** Head and neck, which reaches under the shell. */
export const TORTOISE_HEAD = "M115 70Q126 69 132 58L134 53Q138 47 145 48Q157 49 158 59Q159 69 148 71L139 72Q131 86 116 89Z";
export const TORTOISE_EYE = { cx: 148, cy: 56, r: 2.2 } as const;
export const TORTOISE_SHELL = "M24 77C27 48 45 26 74 25C101 24 122 43 129 75L128 84Q107 94 75 94Q44 94 23 85Z";
/** Clockwise from the left. */
export const TORTOISE_PLATES = [
  "M50 39 62 57 54 76 32 76Q36 53 50 39Z",
  "M57 36Q75 26 93 34L101 44 91 56 69 55 55 43Z",
  "M103 40Q116 52 121 75L111 77 98 59 107 47Z",
  "M68 61 91 62 105 77 101 83 62 83 59 78Z",
] as const;
/** The light band along the shell's lower edge. */
export const TORTOISE_RIM = "M29 82 53 82 57 88Q42 87 29 82ZM61 88 104 88 107 84 121 81Q101 91 76 91Z";
