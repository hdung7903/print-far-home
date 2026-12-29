/** @type {import('tailwindcss').Config} */
const c = (v) => `rgb(var(--${v}) / <alpha-value>)`;

export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    // Type scale: 14 / 16 / 18 / 22 / 28 / 36.
    fontSize: {
      xs: ["14px", "20px"],
      sm: ["14px", "20px"],
      base: ["16px", "24px"],
      lg: ["18px", "26px"],
      xl: ["22px", "28px"],
      "2xl": ["22px", "28px"],
      "3xl": ["28px", "34px"],
      "4xl": ["36px", "42px"],
    },
    // Controls are 10px; real paper is 2px (rounded-paper). Small chips use rounded-sm.
    borderRadius: {
      none: "0",
      paper: "2px",
      sm: "4px",
      DEFAULT: "10px",
      md: "10px",
      lg: "10px",
      xl: "10px",
      "2xl": "10px",
      full: "9999px",
    },
    extend: {
      colors: {
        desk: c("desk"),
        paper: c("paper"),
        sunken: c("sunken"),
        graphite: c("graphite"),
        pencil: { DEFAULT: c("pencil"), deep: c("pencil-deep") },
        rule: { DEFAULT: c("rule"), strong: c("rule-strong") },
        ink: { DEFAULT: c("ink"), hover: c("ink-hover"), tint: c("ink-tint") },
        "on-ink": c("on-ink"),
        ok: { DEFAULT: c("ok"), text: c("ok-text"), soft: c("ok-soft") },
        warn: { DEFAULT: c("warn"), text: c("warn-text"), soft: c("warn-soft") },
        err: { DEFAULT: c("err"), soft: c("err-soft") },
      },
      borderColor: { DEFAULT: c("rule") },
      boxShadow: { sheet: "var(--shadow-sheet)" },
      fontFamily: {
        sans: ['"Be Vietnam Pro"', "system-ui", "-apple-system", "Segoe UI", "Roboto", "Noto Sans", "sans-serif"],
        mono: ["ui-monospace", "SFMono-Regular", "Menlo", "Consolas", "monospace"],
      },
      spacing: {
        nav: "var(--nav-h)",
        bar: "var(--bar-h)",
        safe: "var(--safe-bottom)",
      },
    },
  },
  plugins: [],
};
