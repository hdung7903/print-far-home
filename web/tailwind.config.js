/** @type {import('tailwindcss').Config} */
const c = (v) => `rgb(var(--${v}) / <alpha-value>)`;

export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  darkMode: "media",
  theme: {
    // Only the type scale from the design system: 13 / 15 / 17 / 22 / 28.
    fontSize: {
      xs: ["13px", "18px"],
      sm: ["15px", "22px"],
      base: ["15px", "22px"],
      lg: ["17px", "24px"],
      xl: ["22px", "28px"],
      "2xl": ["22px", "28px"],
      "3xl": ["28px", "34px"],
    },
    // Two radii only (6 / 10). Legacy rounded-xl/2xl collapse to 10.
    borderRadius: {
      none: "0",
      sm: "4px",
      DEFAULT: "6px",
      md: "6px",
      lg: "10px",
      xl: "10px",
      "2xl": "10px",
      full: "9999px",
    },
    extend: {
      colors: {
        paper: c("paper"),
        surface: c("surface"),
        sunken: c("sunken"),
        line: c("line"),
        "line-strong": c("line-strong"),
        ink: c("ink"),
        "on-ink": c("on-ink"),
        muted: c("muted"),
        accent: c("accent"),
        "accent-soft": c("accent-soft"),
        ok: c("ok"),
        "ok-soft": c("ok-soft"),
        warn: c("warn"),
        "warn-soft": c("warn-soft"),
        err: c("err"),
        "err-soft": c("err-soft"),
      },
      fontFamily: {
        sans: ['"Be Vietnam Pro"', "system-ui", "-apple-system", "Segoe UI", "Roboto", "Noto Sans", "sans-serif"],
        mono: ["ui-monospace", "SFMono-Regular", "Menlo", "Consolas", "monospace"],
      },
      spacing: {
        nav: "var(--nav-h)",
        rail: "var(--rail-w)",
        safe: "var(--safe-bottom)",
      },
    },
  },
  plugins: [],
};
